// Experimental, independent tick-only port of the Boreal idea. Not a verified release.
// Target: BDS Windows x64 1.26.65.1, SHA256 1dd638ca380b1f30156a814e7bf568932f04f977b504601817961f782609dc4e.
#include <endstone/inventory/item_stack.h>
#include <endstone/server.h>
#include <endstone/boss/boss_bar.h>
#include <endstone/player.h>
#include <endstone/level/dimension.h>
#include <endstone/level/chunk.h>
#include <endstone/level/location.h>
#include <endstone/block/block.h>
#include <endstone/block/block_data.h>
#include "chunk_probe.h"
#include "player_rate.h"
#include "freeze_clock.h"
#include <endstone/event/server/packet_receive_event.h>
#include <endstone/event/server/packet_send_event.h>
#include <unordered_map>
#include <endstone/event/player/player_quit_event.h>
#include <endstone/inventory/item_type.h>
#include <endstone/event/player/player_join_event.h>
#include <filesystem>
#include <memory>
#include <endstone/scheduler/scheduler.h>
#include <atomic>
#include <array>
#include <endstone/event/block/block_break_event.h>
#include <endstone/event/event_priority.h>
#include <fstream>
#include <cstdlib>
#include <sstream>
#include <endstone/event/player/player_move_event.h>
#include <endstone/event/player/player_interact_event.h>
#include <endstone/event/block/block_place_event.h>
#include <endstone/event/actor/actor_spawn_event.h>
#include "step_gate.h"
#include <endstone/plugin/plugin.h>
#include <endstone/command/command.h>
#include <endstone/command/command_sender.h>
#include <funchook.h>
#include <windows.h>
#include <intrin.h>
#include <algorithm>
#include <chrono>
#include <cmath>
#include <stdexcept>
#include <cstdint>
#include <cstring>
#include <mutex>
#include <string>
#include <vector>
#include "tick_duration.h"
#include "java_tick.h"

namespace {
using Advance = void (*)(void *, float, bool);
constexpr std::uintptr_t timerRva = 0x143e3d0;
constexpr std::uintptr_t simReturn = 0x97dd26;
constexpr std::uintptr_t realReturn = 0x97dd39;
// Verified in Timer::advanceTime on this specific PE: native accumulator and step path.
constexpr std::size_t rateOffset = 0x00, tickCountOffset = 0x04,
    alphaOffset = 0x08, timeScaleOffset = 0x0c, fractionOffset = 0x10, alignmentOffset = 0x14, elapsedOffset = 0x18,
    overflowOffset = 0x1c, stepOffset = 0x3c;
std::uintptr_t base = 0;
Advance original = nullptr;
funchook_t *hook = nullptr;
std::mutex lock;
float rate = 20.0f;
bool frozen = false, sprint = false, interacting = false;
int pending = 0;
std::atomic<bool> ready{false};
std::atomic<std::uint64_t> callbacks{0};
std::uint64_t callbackBaseline = 0, scheduledBaseline = 0;
using Clock = std::chrono::steady_clock;
Clock::time_point nextStep{}, sampleStart = Clock::now();
std::uint64_t simCalls = 0, realCalls = 0, simScheduled = 0, realScheduled = 0;
std::uint64_t sampleSim = 0, sampleReal = 0;
float observedSim = 0.0f, observedReal = 0.0f;
bool wasManual = false, wasNative = false, nativePause = false;
bool clockPause = false, wasClockIdle = false;
boreal::StepGate gate;
std::atomic<std::uint64_t> moves{0}, interactions{0}, placements{0}, spawns{0};
std::atomic<std::uint64_t> breaks{0}, moveCancelled{0}, interactCancelled{0}, placeCancelled{0}, breakCancelled{0}, spawnCancelled{0};
std::array<std::atomic<std::uint64_t>,4> interactionKinds{};
std::atomic<std::uint64_t> detailSkipped{0};
// Metadata only, never store payloads, player addresses or authentication data.
// IDs verified against Endstone v0.11.16 src/bedrock/network/packet.h.
std::atomic<std::uint64_t> rxAuth{0}, rxTx{0}, rxAction{0}, rxStack{0}, rxInteract{0};
std::atomic<std::uint64_t> txCorrect{0}, txMove{0}, txBlock{0}, txAttr{0};
std::atomic<std::uint64_t> rxCancelled{0}, txCancelled{0};

// World-split freeze (v0.4.0): the simulation timer keeps running so the server still
// processes player networking, while world-only subsystems are skipped at their native entry points.
std::atomic<bool> splitFrozen{false};
// Java-style /tick state. Decided once per Level::tick on the server thread; all world detours obey worldRuns.
std::atomic<bool> worldRuns{true};
// The entity-system ticks (sites 3,4) carry player bookkeeping (bow/trident draw charge, position commits) but also move
// launched projectiles. While frozen they therefore run only inside a "draw window": from the moment a player starts
// using a bow/trident/crossbow until the projectile spawns (or the release arrives), so fired projectiles stay suspended.
// Entity system B (site 4) is never called by this server build (counter sc_eb stays 0), so it is irrelevant. Entity system A
// (site 3) moves launched projectiles and stays held while frozen unless the draw window is enabled for bow/trident charging.
constexpr bool kDrawWindowForA = false;  // unnecessary now: entity system A runs while frozen with only the projectile mover skipped
std::atomic<unsigned> allowMask{0};  // sites that keep running while the world is held (bit i = site i)
std::atomic<bool> drawActive{false};
std::atomic<int> heldPhase{0};  // -1: skip entity system A entirely while held; 0..3: run it with phase skip bits (1 = group loop, 2 = system graph)
std::atomic<std::uint64_t> phaseRuns{0};
std::uintptr_t graphExecutorRva = 0, graphVtableRva = 0;
constexpr int maxSystemId = 1024;
// Found with the real client (Client-Experiment.py bisect over 604 systems): the ECS system whose functor vtable is at RVA 0xae5cf20 (id 530)
// integrates projectile motion. While frozen every other system keeps running, which keeps player movement/actions accepted by the server.
constexpr std::uint64_t kProjectileMoverFp = 0xae5cf20;
std::atomic<bool> projectileMoverSeen{false};
std::atomic<std::uint64_t> sysCalls[maxSystemId]{};
std::atomic<std::uint64_t> skipBits[maxSystemId / 64]{};
std::atomic<std::uint64_t> systemsSkipped{0};
std::atomic<std::uint64_t> sysFp[maxSystemId]{};  // fingerprint per system id: RVA of the functor object vtable (1 = not in image)
inline bool systemSkipped(unsigned id) { return id < maxSystemId && ((skipBits[id / 64].load(std::memory_order_relaxed) >> (id % 64)) & 1u); }
std::atomic<std::uint64_t> levelTicks{0};
std::atomic<std::uint64_t> drawEndTick{0}, drawStartTick{0}, drawWindows{0};
inline bool drawOpen() {
    if (!drawActive.load(std::memory_order_relaxed)) return false;
    const auto end = drawEndTick.load(std::memory_order_relaxed);
    const auto now = levelTicks.load(std::memory_order_relaxed);
    if (end != 0 && now > end) return false;
    return now - drawStartTick.load(std::memory_order_relaxed) <= 200;  // hard cap: 10 s at 20 TPS
}
inline bool held(int site) {
    if (worldRuns.load(std::memory_order_relaxed) || ((allowMask.load(std::memory_order_relaxed) >> site) & 1u)) return false;
    if (kDrawWindowForA && site == 3 && drawOpen()) return false;
    return true;
}
std::atomic<int> stepRemaining{0}, stepTotal{0}, sprintRemaining{0}, sprintTotal{0};
std::atomic<std::uint64_t> worldTicksRun{0}, worldTicksHeld{0};
std::atomic<bool> sprintActive{false};
constexpr int msptSamples = 100;
std::atomic<std::uint32_t> msptRingUs[msptSamples]{};
std::atomic<std::uint32_t> msptIndex{0};
std::atomic<std::int64_t> sprintStartMs{0}, sprintLastElapsedMs{0};
std::atomic<int> sprintLastTicks{0};
constexpr int splitSites = 7;
std::atomic<std::uint64_t> splitCalls[splitSites]{}, splitSkips[splitSites]{};
const char *const splitNames[splitSites] = {"chunk_tick","redstone_graph","weather","entity_systems_a","entity_systems_b","level_tick","run_system"};

int requestSize=0;
std::uint64_t requestStartMs=0;
std::ofstream trace;
bool tracing = false;
bool rateManaged = false;
// Only the explicit rate command scales movement abilities. Manual world modes
// restore ordinary movement speeds. Do not write to the real-time timer.
bool playerScaleEnabled = true;
float desiredPlayerFactor() {
    return boreal::playerFactor(rate,playerScaleEnabled,frozen||splitFrozen.load(),sprint||sprintActive.load(),interacting,gate.draining);
}
Clock::time_point traceEnd{}, lastTrace{}, lastMoveDetail{};
std::uint64_t millis(Clock::time_point t) { return std::chrono::duration_cast<std::chrono::milliseconds>(t.time_since_epoch()).count(); }
void logLine(const std::string &line) {
    if (!trace) return;
    trace << millis(Clock::now()) << " " << line << std::endl;

}
std::string counts() {
    return " callbacks="+std::to_string(callbacks.load())+" move="+std::to_string(moves.load())+
        " interact="+std::to_string(interactions.load())+" place="+std::to_string(placements.load())+
        " spawn="+std::to_string(spawns.load())+" break="+std::to_string(breaks.load())+
        " move_cancel="+std::to_string(moveCancelled.load())+" interact_cancel="+std::to_string(interactCancelled.load())+
        " place_cancel="+std::to_string(placeCancelled.load())+" break_cancel="+std::to_string(breakCancelled.load())+
        " spawn_cancel="+std::to_string(spawnCancelled.load())+" detail_skipped="+std::to_string(detailSkipped.load())+
        " left_block="+std::to_string(interactionKinds[0].load())+" right_block="+std::to_string(interactionKinds[1].load())+
        " left_air="+std::to_string(interactionKinds[2].load())+" right_air="+std::to_string(interactionKinds[3].load())+" sim_out="+std::to_string(simScheduled)+
        " real_out="+std::to_string(realScheduled)+" remaining="+std::to_string(pending)+
        " outstanding="+std::to_string(gate.outstanding)+" draining="+std::to_string(gate.draining)+" failed="+std::to_string(gate.failed)+
        " frozen="+std::to_string(frozen)+" sprint="+std::to_string(sprint)+" interacting="+std::to_string(interacting)+
        " target_rate="+std::to_string(rate)+" player_factor="+std::to_string(desiredPlayerFactor())+" playerscale="+std::to_string(playerScaleEnabled)+
        " clock_pause="+std::to_string(clockPause)+" native_pause="+std::to_string(nativePause)+
        " rx_auth="+std::to_string(rxAuth.load())+" rx_tx="+std::to_string(rxTx.load())+" rx_action="+std::to_string(rxAction.load())+
        " rx_stack="+std::to_string(rxStack.load())+" rx_interact="+std::to_string(rxInteract.load())+
        " tx_correct="+std::to_string(txCorrect.load())+" tx_move="+std::to_string(txMove.load())+
        " tx_block="+std::to_string(txBlock.load())+" tx_attr="+std::to_string(txAttr.load())+
        " rx_cancelled="+std::to_string(rxCancelled.load())+" tx_cancelled="+std::to_string(txCancelled.load())+
        " split="+std::to_string(splitFrozen.load())+
        " sc_chunk="+std::to_string(splitCalls[0].load())+" ss_chunk="+std::to_string(splitSkips[0].load())+
        " sc_red="+std::to_string(splitCalls[1].load())+" ss_red="+std::to_string(splitSkips[1].load())+
        " sc_wea="+std::to_string(splitCalls[2].load())+" ss_wea="+std::to_string(splitSkips[2].load())+
        " sc_ea="+std::to_string(splitCalls[3].load())+" ss_ea="+std::to_string(splitSkips[3].load())+
        " sc_eb="+std::to_string(splitCalls[4].load())+" ss_eb="+std::to_string(splitSkips[4].load())+
        " level_ticks="+std::to_string(levelTicks.load())+" world_run="+std::to_string(worldTicksRun.load())+" world_held="+std::to_string(worldTicksHeld.load())+
        " sys_skipped="+std::to_string(systemsSkipped.load())+" phase_runs="+std::to_string(phaseRuns.load())+" graph_exec_rva="+std::to_string(graphExecutorRva)+" graph_vt_rva="+std::to_string(graphVtableRva)+" draw_windows="+std::to_string(drawWindows.load())+" draw_open="+std::to_string(drawOpen())+" step_left="+std::to_string(stepRemaining.load())+" sprint_left="+std::to_string(sprintRemaining.load());
}
float lastNativeStep = -1.0f;
void resetSample() {
    sampleStart = Clock::now(); sampleSim = sampleReal = 0;
    observedSim = observedReal = 0.0f;
    callbackBaseline = callbacks.load(std::memory_order_relaxed);
    scheduledBaseline = simScheduled;
}
void sample(Clock::time_point now) {
    const auto seconds = std::chrono::duration<float>(now - sampleStart).count();
    if (seconds >= 1.0f) {
        observedSim = static_cast<float>(sampleSim) / seconds;
        observedReal = static_cast<float>(sampleReal) / seconds;
        sampleStart = now; sampleSim = sampleReal = 0;
    }
}

template <typename T> T read(void *ptr, std::size_t offset) {
    T out{}; std::memcpy(&out, static_cast<unsigned char *>(ptr) + offset, sizeof(out)); return out;
}
template <typename T> void write(void *ptr, std::size_t offset, T value) {
    std::memcpy(static_cast<unsigned char *>(ptr) + offset, &value, sizeof(value));
}

// Update the elapsed-time clock even during a hard pause, but never let
// fractional carry or overflow generate simulation ticks. The real timer
// stays independent. This is a timer-output gate, not a player physics hook.
void clearCarry(void *timer) {
    write<float>(timer, alphaOffset, 0.0f);
    write<float>(timer, fractionOffset, 0.0f);
    write<float>(timer, alignmentOffset, 0.0f);
    write<float>(timer, overflowOffset, 0.0f);
}
__declspec(noinline) void detour(void *timer, float frame, bool single) {
    const auto caller = reinterpret_cast<std::uintptr_t>(_ReturnAddress());
    const bool sim = caller == base + simReturn;
    const bool real = caller == base + realReturn;
    if ((!sim && !real) || !timer) { original(timer, frame, single); return; }
    std::lock_guard guard(lock);
    const auto now = Clock::now();
    if (sim) sample(now);
    if (real) {
        // Never pause or accelerate the real-time timer with the world.
        // Observe the real timer without modifying its native configuration.
        original(timer, frame, single);
        const int n = std::max(0, read<int>(timer, tickCountOffset));
        ++realCalls; realScheduled += n; sampleReal += n;
        return;
    }
    ++simCalls;
    const auto cb = callbacks.load(std::memory_order_relaxed);
    const bool wasDraining=gate.draining;
    const auto result = gate.poll(cb, millis(now));
    if (result == boreal::StepGate::Result::acknowledged) {
        pending = gate.remaining;
        if (wasDraining) {
            logLine("REQUEST_DRAINED"+counts());
        } else {
            if (requestSize<=32 || pending==0 || pending==requestSize-1 || (requestSize-pending)%100==0) logLine("ACK" + counts());
            if (!pending) logLine("REQUEST_COMPLETE requested="+std::to_string(requestSize)+" elapsed_ms="+std::to_string(millis(now)-requestStartMs)+counts());
        }
        if (!pending) { sprint = false; interacting = false; }
    } else if (result == boreal::StepGate::Result::timeout || result == boreal::StepGate::Result::extra) {
        frozen = true; sprint = false; interacting = false; pending = 0;
        logLine(std::string(result == boreal::StepGate::Result::timeout ? "STEP_TIMEOUT" : "STEP_EXTRA_CALLBACKS") + counts());
    }
    const bool manual = boreal::manualGate(frozen,sprint,gate.remaining,gate.outstanding,gate.draining);
    // Experimental idle clock: retain normal Timer::advanceTime bookkeeping,
    // but discard all scheduled world ticks. Requests always use the old exact gate.
    const bool clockIdle = boreal::preserveIdleClock(clockPause,frozen,sprint,interacting,gate.remaining,gate.outstanding,gate.draining,gate.failed);
    // Use normal clock bookkeeping throughout. Do not leave the native
    // pause sentinel set on a frame that requests a world tick.
    if (boreal::clearBeforeAdvance(manual,wasManual,wasNative,clockIdle,wasClockIdle)) clearCarry(timer);
    const float beforeScale = read<float>(timer, timeScaleOffset);
    const float beforeStep = read<float>(timer, stepOffset);
    const float beforeRate = read<float>(timer, rateOffset);
    // In ordinary 20 TPS mode, preserve the native base rate and scale.
    // For manual mode, keep scale positive to avoid confusing downstream code.
    if (manual || wasManual || wasNative || rateManaged || sprintActive.load()) {
        write<float>(timer, rateOffset, 20.0f);
        write<float>(timer, timeScaleOffset, manual ? 1.0f : (sprintActive.load() ? 1000.0f : rate) / 20.0f);
        write<float>(timer, stepOffset, -1.0f);
    }
    original(timer, frame, single);
    const int nativeOutput = read<int>(timer, tickCountOffset);
    if (manual) {
        if (!clockIdle) clearCarry(timer);
        int scheduled = 0;
        if (gate.canIssue() && (sprint || now >= nextStep)) {
            // Exactly one outstanding tick. Acknowledge it on a later frame;
            // never decrement remaining merely because we wrote the timer.
            scheduled = 1;
            gate.issue(cb,millis(now));
            // Maintain deadline phase without accumulating per-frame rounding error.
            if (!sprint) {
                const auto interval = std::chrono::milliseconds(50);
                nextStep = now - nextStep >= interval ? now + interval : nextStep + interval;
            }
            if (requestSize<=32 || gate.remaining==requestSize || gate.remaining==1 || (requestSize-gate.remaining)%100==0) logLine("ISSUE" + counts());
        }
        write<int>(timer, tickCountOffset, scheduled);
        // Supply a normal simulation timestep on a step, not zero elapsed.
        if (!clockIdle) write<float>(timer, elapsedOffset, scheduled ? 0.05f : 0.0f);
        if (!scheduled && nativePause && !gate.outstanding) {
            // Optional comparison mode. The normal clock has already been
            // rebased this frame. Next frame restores -1 before advancing.
            write<float>(timer, stepOffset, 0.0f);
        }
    }
    wasManual = manual; wasNative = manual && nativePause; wasClockIdle = clockIdle;
    lastNativeStep = read<float>(timer, stepOffset);
    const int n = std::max(0, read<int>(timer, tickCountOffset));
    simScheduled += n; sampleSim += n;
    if (tracing && now >= traceEnd) { tracing = false; logLine("TRACE_END" + counts()); }
    if (tracing && (now-lastTrace >= std::chrono::seconds(1))) {
        lastTrace=now;
        std::ostringstream line;
        line << "SAMPLE" << counts() << " sim_calls=" << simCalls << " real_calls=" << realCalls
             << " base_in=" << beforeRate << " scale_in=" << beforeScale << " sentinel_in=" << beforeStep
             << " native_out=" << nativeOutput << " gate_out=" << n << " sentinel_out=" << lastNativeStep
             << " elapsed_out=" << read<float>(timer, elapsedOffset)
             << " alpha_out=" << read<float>(timer, alphaOffset) << " fraction_out=" << read<float>(timer, fractionOffset)
             << " clock_idle=" << clockIdle << " sim_tps=" << observedSim << " real_tps=" << observedReal;
        logLine(line.str());
    }

}

bool matches(std::uintptr_t rva, const unsigned char *bytes, std::size_t size) {
    return std::memcmp(reinterpret_cast<void *>(base + rva), bytes, size) == 0;
}
bool checkBinary() {
    base = reinterpret_cast<std::uintptr_t>(GetModuleHandleW(nullptr));
    if (!base) return false;
    const auto *dos = reinterpret_cast<const IMAGE_DOS_HEADER *>(base);
    if (dos->e_magic != IMAGE_DOS_SIGNATURE) return false;
    const auto *nt = reinterpret_cast<const IMAGE_NT_HEADERS64 *>(base + dos->e_lfanew);
    if (nt->Signature != IMAGE_NT_SIGNATURE || nt->FileHeader.Machine != IMAGE_FILE_MACHINE_AMD64 || nt->OptionalHeader.SizeOfImage != 0x0e04d000) return false;
    constexpr unsigned char timerBytes[] = {0x56,0x53,0x48,0x83,0xec,0x38,0x0f,0x29,0x74,0x24,0x20,0x0f,0x28,0xf1,0x48,0x89,0xce,0xf3,0x0f,0x10,0x41,0x3c};
    constexpr unsigned char simBytes[] = {0x48,0x8b,0x8f,0xd8,0x00,0x00,0x00,0x0f,0x57,0xc9,0x45,0x31,0xc0,0xe8,0xaa,0x06,0xac,0x00};
    constexpr unsigned char realBytes[] = {0x48,0x8b,0x8f,0xe0,0x00,0x00,0x00,0x0f,0x57,0xc9,0x45,0x31,0xc0,0xe8,0x97,0x06,0xac,0x00};
    return matches(timerRva,timerBytes,sizeof(timerBytes)) && matches(0x97dd14,simBytes,sizeof(simBytes)) && matches(0x97dd27,realBytes,sizeof(realBytes));
}

// ---- Native world-split hooks. Every site is verified against exact prologue bytes of
// BDS 1.26.65.1 (SHA256 1dd638ca...). RVAs from Endstone's own symbol table (names) and
// RTTI/xref analysis (entity systems); see Auto-Test/re/*.py.
struct SplitSite { std::uintptr_t rva; std::size_t sigLen; unsigned char sig[24]; void *orig; };
SplitSite sites[splitSites] = {
    {0x3122a00, 20, {0x55,0x41,0x57,0x41,0x56,0x41,0x55,0x41,0x54,0x56,0x57,0x53,0x48,0x81,0xec,0xd8,0x02,0x00,0x00,0x48}, nullptr}, // LevelChunk::tickImpl
    {0x31e70e0, 20, {0x55,0x41,0x57,0x41,0x56,0x41,0x55,0x41,0x54,0x56,0x57,0x53,0x48,0x81,0xec,0x08,0x03,0x00,0x00,0x48}, nullptr}, // CircuitSceneGraph::update
    {0x11c2e00, 16, {0x55,0x56,0x57,0x53,0x48,0x81,0xec,0x48,0x01,0x00,0x00,0x48,0x8d,0xac,0x24,0x80}, nullptr},                     // WeatherManager::updateWeather
    {0x304c730, 16, {0x55,0x56,0x57,0x53,0x48,0x81,0xec,0xe8,0x00,0x00,0x00,0x48,0x8d,0xac,0x24,0x80}, nullptr},                     // entity systems (mode 0)
    {0x304cea0, 18, {0x55,0x41,0x56,0x56,0x57,0x53,0x48,0x81,0xec,0xc0,0x00,0x00,0x00,0x48,0x8d,0xac,0x24,0x80}, nullptr},           // entity systems (mode 1)
    {0x7bb3d0, 19, {0x55,0x56,0x57,0x53,0x48,0x81,0xec,0xb8,0x00,0x00,0x00,0x48,0x8d,0xac,0x24,0x80,0x00,0x00,0x00}, nullptr},      // Level::tick (tick boundary)
    {0x23748f0, 24, {0x55, 0x41, 0x57, 0x41, 0x56, 0x41, 0x55, 0x41, 0x54, 0x56, 0x57, 0x53, 0x48, 0x81, 0xec, 0x88, 0x00, 0x00, 0x00, 0x48, 0x8d, 0xac, 0x24, 0x80}, nullptr},   // ECS system-graph: run one system (stage, cursor)
};
bool splitInstalled[splitSites]{};
__declspec(noinline) void dChunk(void *a, void *b, void *c, void *d) {
    ++splitCalls[0];
    if (held(0)) { ++splitSkips[0]; return; }
    reinterpret_cast<void (*)(void *, void *, void *, void *)>(sites[0].orig)(a, b, c, d);
}
__declspec(noinline) void dRedstone(void *a, void *b) {
    ++splitCalls[1];
    if (held(1)) { ++splitSkips[1]; return; }
    reinterpret_cast<void (*)(void *, void *)>(sites[1].orig)(a, b);
}
__declspec(noinline) void dWeather(void *a, float f1, int i1, float f2, int i2) {
    ++splitCalls[2];
    if (held(2)) { ++splitSkips[2]; return; }
    reinterpret_cast<void (*)(void *, float, int, float, int)>(sites[2].orig)(a, f1, i1, f2, i2);
}
// Call sites inside entity system A (0x304c730): [0] loop over system groups (vf+8), [1] system-graph execution (vf+0x20).
// Both are 6-byte `call [rip+disp]` instructions, verified byte-for-byte before use.
struct PhaseSite { std::uintptr_t rva; unsigned char orig[6]; bool ok; };
PhaseSite phaseSites[2] = {{0x304c85b, {0xff, 0x15, 0x7f, 0x2c, 0x40, 0x08}, false}, {0x304c908, {0xff, 0x15, 0xd2, 0x2b, 0x40, 0x08}, false}};
void patchBytes(std::uintptr_t rva, const unsigned char *bytes) {
    void *addr = reinterpret_cast<void *>(base + rva);
    DWORD old = 0;
    if (!VirtualProtect(addr, 6, PAGE_EXECUTE_READWRITE, &old)) return;
    std::memcpy(addr, bytes, 6);
    FlushInstructionCache(GetCurrentProcess(), addr, 6);
    DWORD tmp = 0; VirtualProtect(addr, 6, old, &tmp);
}
// One-time discovery of the system-graph executor (virtual call at 0x304c908 inside entity system A): this->[+0x28]->vftable[4].
bool readable(const void *p, std::size_t n) {
    MEMORY_BASIC_INFORMATION mbi{};
    if (!VirtualQuery(p, &mbi, sizeof mbi) || mbi.State != MEM_COMMIT || (mbi.Protect & (PAGE_NOACCESS | PAGE_GUARD))) return false;
    return reinterpret_cast<const unsigned char *>(p) + n <= reinterpret_cast<const unsigned char *>(mbi.BaseAddress) + mbi.RegionSize;
}
std::atomic<bool> graphLogged{false};
void discoverGraphExecutor(void *self) {
    if (graphLogged.exchange(true)) return;
    auto *obj = readable(static_cast<char *>(self) + 0x28, 8) ? *reinterpret_cast<void **>(static_cast<char *>(self) + 0x28) : nullptr;
    if (!obj || !readable(obj, 8)) return;
    auto *vt = *reinterpret_cast<void ***>(obj);
    if (!readable(vt, 8 * 8)) return;
    graphVtableRva = reinterpret_cast<std::uintptr_t>(vt) - base;
    graphExecutorRva = reinterpret_cast<std::uintptr_t>(vt[4]) - base;
}
__declspec(noinline) void dEntA(void *a, void *b) {
    ++splitCalls[3];
    discoverGraphExecutor(a);
    if (held(3)) {
        const int ph = heldPhase.load(std::memory_order_relaxed);
        if (ph < 0) { ++splitSkips[3]; return; }
        ++phaseRuns;
        static const unsigned char nop6[6] = {0x66, 0x0f, 0x1f, 0x44, 0x00, 0x00};
        for (int i = 0; i < 2; ++i) if (((ph >> i) & 1) && phaseSites[i].ok) patchBytes(phaseSites[i].rva, nop6);
        reinterpret_cast<void (*)(void *, void *)>(sites[3].orig)(a, b);
        for (int i = 0; i < 2; ++i) if (((ph >> i) & 1) && phaseSites[i].ok) patchBytes(phaseSites[i].rva, phaseSites[i].orig);
        return;
    }
    reinterpret_cast<void (*)(void *, void *)>(sites[3].orig)(a, b);
}
__declspec(noinline) void dEntB(void *a, void *b) {
    ++splitCalls[4];
    if (held(4)) { ++splitSkips[4]; return; }
    reinterpret_cast<void (*)(void *, void *)>(sites[4].orig)(a, b);
}
// Tick boundary: one decision per Level::tick. Runs on the server thread before any world subsystem of that tick.
__declspec(noinline) void dLevelTick(void *a) {
    ++splitCalls[5];
    ++levelTicks;
    bool run = true;
    if (sprintRemaining.load() > 0) {
        run = true; sprintRemaining.fetch_sub(1);
    } else if (splitFrozen.load()) {
        const int left = stepRemaining.load();
        if (left > 0) { stepRemaining.store(left - 1); run = true; } else run = false;
    }
    worldRuns.store(run);
    if (run) ++worldTicksRun; else { ++worldTicksHeld; ++splitSkips[5]; }
    const auto t0 = Clock::now();
    reinterpret_cast<void (*)(void *)>(sites[5].orig)(a);
    const auto us = std::chrono::duration_cast<std::chrono::microseconds>(Clock::now() - t0).count();
    msptRingUs[msptIndex.fetch_add(1) % msptSamples].store(static_cast<std::uint32_t>(std::min<long long>(us, 0xFFFFFFFFLL)), std::memory_order_relaxed);
}
// ECS: run one system. stage->[+8] = system id list, stage->[+0x20] = per-cursor step table; the skip path replicates the original epilogue
// (cursor += step[cursor]). Systems are skipped only while the world is held AND entity system A is being run for diagnostics/partial freeze.
__declspec(noinline) void dRunSystem(void *self, void *stage, std::uint64_t *cursor, void *ctx) {
    ++splitCalls[6];
    const auto *ids = *reinterpret_cast<const std::uint32_t *const *>(static_cast<char *>(stage) + 8);
    const unsigned id = ids[*cursor];
    if (id < maxSystemId) {
        ++sysCalls[id];
        if (sysFp[id].load(std::memory_order_relaxed) == 0) {
            std::uint64_t fp = 1;
            const char *table = *reinterpret_cast<const char *const *>(static_cast<char *>(self) + 0x20);
            if (readable(table + static_cast<std::size_t>(id) * 0x20, 0x20)) {
                const void *functor = *reinterpret_cast<void *const *>(table + static_cast<std::size_t>(id) * 0x20 + 0x10);
                if (functor && readable(functor, 8)) {
                    const auto vt = *reinterpret_cast<const std::uintptr_t *>(functor);
                    if (vt > base && vt < base + 0x0e04d000) fp = vt - base;
                }
            }
            sysFp[id].store(fp, std::memory_order_relaxed);
        }
    }
    const bool mover = id < maxSystemId && sysFp[id].load(std::memory_order_relaxed) == kProjectileMoverFp;
    if (mover) projectileMoverSeen.store(true, std::memory_order_relaxed);
    if (!worldRuns.load(std::memory_order_relaxed) && (mover || systemSkipped(id))) {
        const auto *steps = *reinterpret_cast<const std::uint32_t *const *>(static_cast<char *>(stage) + 0x20);
        *cursor += steps[*cursor];
        ++systemsSkipped; ++splitSkips[6];
        return;
    }
    reinterpret_cast<void (*)(void *, void *, std::uint64_t *, void *)>(sites[6].orig)(self, stage, cursor, ctx);
}
void *const splitDetours[splitSites] = {reinterpret_cast<void *>(&dChunk), reinterpret_cast<void *>(&dRedstone), reinterpret_cast<void *>(&dWeather), reinterpret_cast<void *>(&dEntA), reinterpret_cast<void *>(&dEntB), reinterpret_cast<void *>(&dLevelTick), reinterpret_cast<void *>(&dRunSystem)};
// Compare bytes of the on-disk executable (section raw data) against an expected prologue.
bool diskMatches(std::uintptr_t rva, const unsigned char *bytes, std::size_t size) {
    wchar_t path[MAX_PATH]{};
    if (!GetModuleFileNameW(nullptr, path, MAX_PATH)) return false;
    const auto *dos = reinterpret_cast<const IMAGE_DOS_HEADER *>(base);
    const auto *nt = reinterpret_cast<const IMAGE_NT_HEADERS64 *>(base + dos->e_lfanew);
    const auto *sec = IMAGE_FIRST_SECTION(nt);
    for (unsigned i = 0; i < nt->FileHeader.NumberOfSections; ++i) {
        if (rva >= sec[i].VirtualAddress && rva + size <= sec[i].VirtualAddress + sec[i].SizeOfRawData) {
            std::ifstream in(path, std::ios::binary);
            if (!in) return false;
            in.seekg(static_cast<std::streamoff>(sec[i].PointerToRawData + (rva - sec[i].VirtualAddress)));
            std::vector<unsigned char> buf(size);
            in.read(reinterpret_cast<char *>(buf.data()), static_cast<std::streamsize>(size));
            return in && std::memcmp(buf.data(), bytes, size) == 0;
        }
    }
    return false;
}
// Returns number of installed sites. All-or-nothing is not required: every site is independently validated.
int installSplitHooks(funchook_t *h, std::string &report) {
    int ok = 0;
    for (int i = 0; i < splitSites; ++i) {
        // Endstone may already have replaced the prologue with a jump (it hooks several of these for its events).
        // Accept either the pristine prologue, or a jump while the pristine bytes are verified in the exe file on disk.
        const auto *live = reinterpret_cast<const unsigned char *>(base + sites[i].rva);
        const bool pristine = matches(sites[i].rva, sites[i].sig, sites[i].sigLen);
        const bool jumped = live[0] == 0xE9 || (live[0] == 0xFF && live[1] == 0x25);
        if (!pristine && !(jumped && diskMatches(sites[i].rva, sites[i].sig, sites[i].sigLen))) { report += std::string(splitNames[i]) + ":signature_mismatch "; continue; }
        if (!pristine) report += std::string(splitNames[i]) + ":over_existing_hook ";
        sites[i].orig = reinterpret_cast<void *>(base + sites[i].rva);
        if (funchook_prepare(h, &sites[i].orig, splitDetours[i]) != 0) { report += std::string(splitNames[i]) + ":prepare_failed "; sites[i].orig = nullptr; continue; }
        splitInstalled[i] = true; ++ok; report += std::string(splitNames[i]) + ":ok ";
    }
    for (auto &ps : phaseSites) ps.ok = matches(ps.rva, ps.orig, 6);
    report += std::string("phase_sites:") + (phaseSites[0].ok ? "1" : "0") + (phaseSites[1].ok ? "1" : "0") + " ";
    return ok;
}
}

class BorealTickPreview : public endstone::Plugin {
    std::unique_ptr<endstone::BossBar> progressBar;
    bool barEnabled = true;
    Clock::time_point lastBarUpdate{};
    struct SpeedState { float walk, fly, lastWalk, lastFly, lastFactor; };
    std::unordered_map<std::int64_t,SpeedState> speedStates;
    // Main-thread command / join / scheduler only. No Endstone APIs in timer detour.
    void applyPlayerFactor(endstone::Player &player, float factor) {
        const auto id=player.getId();
        const float walk=player.getWalkSpeed(), fly=player.getFlySpeed();
        if (!std::isfinite(walk) || !std::isfinite(fly) || walk<0 || fly<0) return;
        auto it=speedStates.find(id);
        if (it==speedStates.end()) {
            if (factor==1.0f) return;
            it=speedStates.emplace(id,SpeedState{walk,fly,walk,fly,1.0f}).first;
        }
        auto &state=it->second;
        if (factor!=1.0f && factor==state.lastFactor && boreal::sameSpeed(walk,state.lastWalk) && boreal::sameSpeed(fly,state.lastFly)) return;
        // If another plugin changed a speed since our write, preserve its new baseline.
        if (!boreal::sameSpeed(walk,state.lastWalk)) state.walk=walk;
        if (!boreal::sameSpeed(fly,state.lastFly)) state.fly=fly;
        const float nextWalk=boreal::scaledSpeed(state.walk,factor);
        const float nextFly=boreal::scaledSpeed(state.fly,factor);
        const bool changed=!boreal::sameSpeed(walk,nextWalk) || !boreal::sameSpeed(fly,nextFly);
        if (!boreal::sameSpeed(walk,nextWalk)) player.setWalkSpeed(nextWalk);
        state.lastWalk=player.getWalkSpeed();
        if (!boreal::sameSpeed(fly,nextFly)) player.setFlySpeed(nextFly);
        state.lastFly=player.getFlySpeed();
        state.lastFactor=factor;
        if (changed || factor==1.0f) {
            std::ostringstream line;
            line << "PLAYER_SPEED id=" << id << " factor=" << factor << " walk=" << state.lastWalk
                 << " fly=" << state.lastFly << " baseline_walk=" << state.walk << " baseline_fly=" << state.fly;
            std::lock_guard guard(lock); logLine(line.str()+counts());
        }
        if (factor==1.0f) speedStates.erase(it);
    }
    void refreshPlayerSpeeds(bool restore=false) {
        float factor=1.0f;
        if (!restore) { std::lock_guard guard(lock); factor=desiredPlayerFactor(); }
        if (factor==1.0f && speedStates.empty()) return;
        for (auto *player:getServer().getOnlinePlayers()) {
            if (!player) continue;
            try { applyPlayerFactor(*player,factor); }
            catch (const std::exception &e) {
                getLogger().warning("Player movement sync failed: {}", e.what());
                // Do not disable world timing on a player API failure.
                std::lock_guard guard(lock); logLine("PLAYER_SPEED_ERROR"+counts());
            }
        }
    }
    void saveScaleSetting() {
        std::error_code ec;
        std::filesystem::create_directories(getDataFolder(), ec);
        std::ofstream out(getDataFolder() / "playerscale.txt", std::ios::trunc);
        out << (playerScaleEnabled ? "on" : "off") << '\n';
    }
    void saveBarSetting() {
        std::error_code ec;
        std::filesystem::create_directories(getDataFolder(), ec);
        std::ofstream out(getDataFolder() / "bossbar.txt", std::ios::trunc);
        if (!(out << (barEnabled ? "on" : "off") << '\n'))
            getLogger().warning("Could not save bossbar preference; session preference still applied.");
    }
    void refreshBar(bool force = false) {
        try {
        // Only called by server command / scheduler / join callbacks, never by timer detour.
        if (!progressBar) return;
        int total = 0, left = 0; bool fast = false, window = false;
        {
            std::lock_guard guard(lock);
            if (barEnabled && !gate.failed && !gate.draining && gate.remaining > 0) {
                total = requestSize; left = gate.remaining; fast = sprint; window = interacting;
                // The callback has just entered the tick; the timer acknowledges it next frame.
                if (gate.outstanding && callbacks.load() == gate.baseline + 1) --left;
            }
        }
        if (total <= 0 && barEnabled) {
            const int pt = sprintTotal.load(), pr = sprintRemaining.load(), st = stepTotal.load(), sr = stepRemaining.load();
            if (sprintActive.load() && pt > 0 && pr > 0) { total = pt; left = pr; fast = true; }
            else if (splitFrozen.load() && st > 0 && sr > 0) { total = st; left = sr; }
        }
        if (total <= 0 || left <= 0) {
            if (progressBar->isVisible()) progressBar->setVisible(false);
            return;
        }
        const auto now = Clock::now();
        if (!force && progressBar->isVisible() && now - lastBarUpdate < std::chrono::milliseconds(100)) return;
        lastBarUpdate = now;
        left = std::clamp(left, 0, total);
        progressBar->setColor(fast ? endstone::BarColor::Purple : window ? endstone::BarColor::Yellow : endstone::BarColor::Blue);
        progressBar->setTitle(std::string(fast ? "Boreal | Sprint " : window ? "Boreal | WORLD RUNNING " : "Boreal | Step ") + std::to_string(total-left) + " / " + std::to_string(total) + " ticks");
        progressBar->setProgress(static_cast<float>(total-left)/static_cast<float>(total));
        auto viewers = progressBar->getPlayers();
        for (auto *player : getServer().getOnlinePlayers()) {
            if (player && std::find(viewers.begin(), viewers.end(), player)==viewers.end()) progressBar->addPlayer(*player);
        }
        if (!progressBar->isVisible()) progressBar->setVisible(true);
        } catch (const std::exception &e) {
            // A UI failure must never interfere with simulation or acknowledgment.
            getLogger().warning("Progress bar update failed: {}", e.what());
            try { if(progressBar) { progressBar->setVisible(false); progressBar->removeAll(); } } catch (...) {}
            progressBar.reset();
        }
    }
    void probeBlock(endstone::CommandSender &sender, const std::vector<std::string> &args) {
        try {
            int xyz[3]{};
            for (int i=0;i<3;++i) {
                std::size_t n=0; xyz[i]=std::stoi(args[i+1],&n);
                if (n!=args[i+1].size()) throw std::invalid_argument("coordinate");
            }
            auto players=getServer().getOnlinePlayers();
            if (players.size()!=1 || !players.front()) throw std::runtime_error("expected one player");
            const auto pos=players.front()->getLocation();
            if (std::abs(static_cast<double>(xyz[0])-pos.getX())>16 || std::abs(static_cast<double>(xyz[2])-pos.getZ())>16 ||
                std::abs(static_cast<double>(xyz[1])-pos.getY())>16 || xyz[1]<-64 || xyz[1]>319) throw std::runtime_error("block too far away");
            auto &dim=players.front()->getDimension();
            if (dim.getType()!=endstone::Dimension::Type::Overworld) throw std::runtime_error("overworld only");
            auto chunks=dim.getLoadedChunks();
            bool loaded=false;
            for (const auto &chunk:chunks) if(chunk && chunk->getX()==boreal::chunkCoord(xyz[0]) && chunk->getZ()==boreal::chunkCoord(xyz[2])) {loaded=true;break;}
            if (!loaded) throw std::runtime_error("chunk not loaded");
            auto block=dim.getBlockAt(xyz[0],xyz[1],xyz[2]);
            if (!block) throw std::runtime_error("block unavailable");
            auto data=block->getData();
            if (!data) throw std::runtime_error("block data unavailable");
            auto msg="BLOCK_PROBE x="+std::to_string(xyz[0])+" y="+std::to_string(xyz[1])+" z="+std::to_string(xyz[2])+" type="+block->getType()+" runtime_id="+std::to_string(data->getRuntimeId());
            { std::lock_guard guard(lock); logLine(msg+counts()); }
            sender.sendMessage(msg);
        } catch (const std::exception &e) {
            { std::lock_guard guard(lock); logLine("BLOCK_PROBE_ERROR"+counts()); }
            sender.sendMessage(std::string("Block snapshot failed: ")+e.what());
        }
    }
    void probeActors(endstone::CommandSender &sender) {
        // Read-only, on server command thread; never inside timer hook.
        try {
            auto players = getServer().getOnlinePlayers();
            if (players.size()!=1 || !players.front()) {
                std::lock_guard guard(lock); logLine("ACTOR_PROBE_ERROR reason=expected_one_player"+counts()); return;
            }
            auto actors = players.front()->getDimension().getActors();
            std::vector<std::string> lines;
            bool truncated=false;
            for (auto *actor : actors) {
                if (!actor) continue;
                const auto type=actor->getType();
                if (type!="minecraft:arrow" && type!="minecraft:thrown_trident" && type!="minecraft:trident" && type!="minecraft:snowball" && type!="minecraft:ender_pearl" && type!="minecraft:thrown_ender_pearl") continue;
                if (lines.size()>=256) { truncated=true; break; }
                const auto pos=actor->getLocation();
                std::ostringstream line;
                line << "ACTOR_PROBE type=" << type << " id=" << actor->getId() << " x=" << pos.getX() << " y=" << pos.getY() << " z=" << pos.getZ();
                lines.push_back(line.str());
            }
            { std::lock_guard guard(lock);
                for (const auto &line : lines) logLine(line);
                logLine("ACTOR_PROBE_DONE count="+std::to_string(lines.size())+" truncated="+std::to_string(truncated)+counts());
            }
            sender.sendMessage("Projectile snapshot: "+std::to_string(lines.size()));
        } catch (const std::exception &e) {
            { std::lock_guard guard(lock); logLine("ACTOR_PROBE_ERROR"+counts()); }
            sender.sendMessage(std::string("Projectile snapshot failed: ")+e.what());
        }
    }
    void probePlayers(endstone::CommandSender &sender) {
        refreshPlayerSpeeds();
        // Explicit command only. Never call world APIs inside Timer::advanceTime.
        try {
            auto players = getServer().getOnlinePlayers();
            if (players.empty()) {
                std::lock_guard guard(lock); logLine("PROBE_EMPTY" + counts());
            }
            for (auto *player : players) {
                if (!player) continue;
                const auto pos = player->getLocation();
                auto &dimension = player->getDimension();
                const int cx = boreal::chunkCoord(pos.getBlockX()), cz = boreal::chunkCoord(pos.getBlockZ());
                const auto chunks = dimension.getLoadedChunks();
                int nearby = 0; bool center = false;
                for (const auto &chunk : chunks) {
                    if (!chunk) continue;
                    if (chunk->getX() == cx && chunk->getZ() == cz) center = true;
                    if (std::abs(chunk->getX()-cx) <= 1 && std::abs(chunk->getZ()-cz) <= 1) ++nearby;
                }
                std::ostringstream line;
                line << "PROBE_PLAYER x=" << pos.getX() << " y=" << pos.getY() << " z=" << pos.getZ()
                     << " cx=" << cx << " cz=" << cz << " loaded=" << center << " nearby=" << nearby
                     << " yaw=" << pos.getYaw() << " pitch=" << pos.getPitch()
                     << " loaded_total=" << chunks.size() << " dimension=" << static_cast<int>(dimension.getType())
                     << " walk_speed=" << player->getWalkSpeed() << " fly_speed=" << player->getFlySpeed() << " flying=" << player->isFlying();
                // Read a block only in a chunk verified loaded; no chunk generation from this command.
                if (center) {
                    const auto block = dimension.getBlockAt(pos.getBlockX(), static_cast<int>(std::floor(pos.getY()))-1, pos.getBlockZ());
                    if (block) line << " floor_type=" << block->getType();
                }
                const auto msg = line.str();
                { std::lock_guard guard(lock); logLine(msg + counts()); }
                sender.sendMessage(msg);
            }
            { std::lock_guard guard(lock); logLine("PROBE_DONE" + counts()); }
        } catch (const std::exception &e) {
            { std::lock_guard guard(lock); logLine("PROBE_ERROR" + counts()); }
            sender.sendMessage(std::string("Probe failed: ") + e.what());
        }
    }
public:
    void onEnable() override {
        if (!checkBinary()) { getLogger().error("Unsupported BDS binary; refusing to hook."); return; }
        original = reinterpret_cast<Advance>(base + timerRva);
        hook = funchook_create();
        if (!hook) { getLogger().error("Unable to create hook."); return; }
        int result = funchook_prepare(hook, reinterpret_cast<void **>(&original), reinterpret_cast<void *>(&detour));
        std::string splitReport; int splitOk = 0;
        if (!result) { splitOk = installSplitHooks(hook, splitReport); }
        if (!result) result = funchook_install(hook, 0);
        if (result) { getLogger().error("Timer hook installation failed: {}", funchook_error_message(hook)); funchook_destroy(hook); hook = nullptr; return; }
        char *path = nullptr;
        std::size_t pathSize = 0;
        _dupenv_s(&path, &pathSize, "BOREAL_DIAG_PATH");
        std::unique_ptr<char, decltype(&std::free)> pathOwner(path, &std::free);
        {
            std::lock_guard guard(lock);
            trace.open(path && *path ? path : "boreal-diagnostics.log", std::ios::out | std::ios::trunc);
            tracing = true; traceEnd = Clock::now() + std::chrono::minutes(10); lastTrace = {};
            logLine("BOOT v0.4.0 timer RVAs 143e3d0/97dd26/97dd39; split_sites="+std::to_string(splitOk)+"/"+std::to_string(splitSites)+" "+splitReport);
        }
        if (!trace.is_open()) getLogger().warning("Could not open Boreal diagnostic log.");
        callbacks.store(0, std::memory_order_relaxed);
        registerEvent<endstone::PacketReceiveEvent>([](auto &e) {
            if (!e.getPlayer()) return;
            switch (e.getPacketId()) {
                case 144: ++rxAuth; break;
                case 30: ++rxTx; break;
                case 36: ++rxAction; if (drawActive.load()) drawEndTick.store(levelTicks.load()+3); break;
                case 147: ++rxStack; break;
                case 33: ++rxInteract; break;
                default: return;
            }
            if (e.isCancelled()) ++rxCancelled;
        },endstone::EventPriority::Monitor);
        registerEvent<endstone::PacketSendEvent>([](auto &e) {
            if (!e.getPlayer()) return;
            switch (e.getPacketId()) {
                case 161: ++txCorrect; break;
                case 19: ++txMove; break;
                case 21: ++txBlock; break;
                case 29: ++txAttr; break;
                default: return;
            }
            if (e.isCancelled()) ++txCancelled;
        },endstone::EventPriority::Monitor);
        registerEvent<endstone::PlayerMoveEvent>([](auto &e) {
            ++moves; if(e.isCancelled()) ++moveCancelled;
            std::unique_lock guard(lock,std::try_to_lock);
            if (!guard.owns_lock()) return; // samples only; no effect on authoritative counters
            const auto now=Clock::now();
            if (!tracing || now-lastMoveDetail < std::chrono::milliseconds(250)) return;
            lastMoveDetail=now;
            const auto &from=e.getFrom(); const auto &to=e.getTo();
            std::ostringstream line;
            line << "MOVE_DETAIL from_x=" << from.getX() << " from_y=" << from.getY() << " from_z=" << from.getZ()
                 << " to_x=" << to.getX() << " to_y=" << to.getY() << " to_z=" << to.getZ()
                 << " cancelled=" << e.isCancelled();
            logLine(line.str()+counts());
        },endstone::EventPriority::Monitor);
        registerEvent<endstone::PlayerInteractEvent>([](auto &e) {
            ++interactions; if(e.isCancelled()) ++interactCancelled;
            const auto i=static_cast<unsigned>(e.getAction()); if(i<interactionKinds.size()) ++interactionKinds[i];
            if ((i==1 || i==3) && e.hasItem() && !e.isCancelled()) {
                const auto id=e.getItem()->getType().getId();
                if (id=="minecraft:bow" || id=="minecraft:trident" || id=="minecraft:crossbow") {
                    drawStartTick.store(levelTicks.load()); drawEndTick.store(0); drawActive.store(true); ++drawWindows;
                }
            }
            const auto type=e.hasItem() ? e.getItem()->getType().getTranslationKey() : std::string("none");
            std::ostringstream line;
            line << "ITEM_EVENT type=" << type << " action=" << i << " cancelled=" << e.isCancelled();
            if (e.hasBlock() && e.getBlock()) {
                const auto &block=*e.getBlock();
                line << " block_type=" << block.getType() << " x=" << block.getX() << " y=" << block.getY() << " z=" << block.getZ();
            }
            std::unique_lock guard(lock,std::try_to_lock);
            if (!guard.owns_lock()) { ++detailSkipped; return; }
            if (tracing) logLine(line.str()+counts());
        },endstone::EventPriority::Monitor);
        registerEvent<endstone::BlockPlaceEvent>([](auto &e) {
            ++placements; if(e.isCancelled()) ++placeCancelled;
            std::unique_lock guard(lock,std::try_to_lock);
            if (!guard.owns_lock()) { ++detailSkipped; return; }
            if (tracing) {
                const auto &block=e.getBlock();
                logLine("BLOCK_PLACE cancelled="+std::to_string(e.isCancelled())+" x="+std::to_string(block.getX())+" y="+std::to_string(block.getY())+" z="+std::to_string(block.getZ())+counts());
            }
        },endstone::EventPriority::Monitor);
        registerEvent<endstone::BlockBreakEvent>([](auto &e) {
            ++breaks; if(e.isCancelled()) ++breakCancelled;
            std::unique_lock guard(lock,std::try_to_lock);
            if (!guard.owns_lock()) { ++detailSkipped; return; }
            if (tracing) {
                const auto &block=e.getBlock();
                logLine("BLOCK_BREAK cancelled="+std::to_string(e.isCancelled())+" x="+std::to_string(block.getX())+" y="+std::to_string(block.getY())+" z="+std::to_string(block.getZ())+counts());
            }
        },endstone::EventPriority::Monitor);
        registerEvent<endstone::ActorSpawnEvent>([](auto &e) {
            ++spawns; if(e.isCancelled()) ++spawnCancelled;
            const auto type=e.getActor().getType();
            if (drawActive.load() && (type=="minecraft:arrow" || type=="minecraft:thrown_trident" || type=="minecraft:trident")) drawActive.store(false);
            std::unique_lock guard(lock,std::try_to_lock);
            if (!guard.owns_lock()) { ++detailSkipped; return; }
            if (tracing) logLine("SPAWN_EVENT type="+type+" cancelled="+std::to_string(e.isCancelled())+counts());
        },endstone::EventPriority::Monitor);
        {
            std::ifstream in(getDataFolder() / "bossbar.txt"); std::string setting;
            if (in >> setting) barEnabled = setting != "off";
        }
        {
            // "Tick rate does not change how fast I move": /btick playerscale off, persisted across restarts.
            std::ifstream in(getDataFolder() / "playerscale.txt"); std::string setting;
            if (in >> setting) playerScaleEnabled = setting != "off";
        }
        try {
            progressBar = getServer().createBossBar("Boreal", endstone::BarColor::Blue, endstone::BarStyle::Solid);
            progressBar->setVisible(false);
        } catch (const std::exception &e) {
            getLogger().warning("Progress bar unavailable: {}", e.what()); progressBar.reset();
        }
        registerEvent<endstone::PlayerJoinEvent>([this](auto &) { refreshPlayerSpeeds(); refreshBar(true); },endstone::EventPriority::Monitor);
        registerEvent<endstone::PlayerQuitEvent>([this](auto &e) {
            try { applyPlayerFactor(e.getPlayer(),1.0f); } catch (const std::exception &ex) {
                getLogger().warning("Could not restore player speed on quit: {}",ex.what());
            }
            speedStates.erase(e.getPlayer().getId());
        },endstone::EventPriority::Monitor);
        getServer().getScheduler().runTaskTimer(*this, [this] {
            callbacks.fetch_add(1, std::memory_order_relaxed);
            if (sprintActive.load() && sprintRemaining.load() <= 0) {
                const auto elapsed = std::max<std::int64_t>(1, static_cast<std::int64_t>(millis(Clock::now())) - sprintStartMs.load());
                const int ticks = sprintTotal.load();
                sprintActive = false; sprintTotal = 0;
                { std::lock_guard guard(lock); resetSample(); logLine("SPRINT_COMPLETE ticks="+std::to_string(ticks)+" elapsed_ms="+std::to_string(elapsed)+counts()); }
                getServer().broadcastMessage(std::string("Sprint completed with ")+std::to_string(static_cast<int>(ticks*1000.0/elapsed))+" ticks per second, or "+std::to_string(static_cast<double>(elapsed)/ticks).substr(0,5)+" ms per tick");
            }
            if (stepTotal.load() > 0 && stepRemaining.load() <= 0) stepTotal = 0;
            static bool moverChecked = false;
            if (!moverChecked && callbacks.load() > 400) {
                moverChecked = true;
                if (!projectileMoverSeen.load()) {
                    heldPhase = -1;
                    getLogger().warning("Projectile-motion system not found in this server build; falling back to holding the whole entity tick while frozen (player movement may stall after ~1 s of freeze).");
                    std::lock_guard guard(lock); logLine("MOVER_NOT_FOUND fallback=hold_entity_tick"+counts());
                } else { std::lock_guard guard(lock); logLine("MOVER_FOUND"+counts()); }
            }
            refreshPlayerSpeeds(); refreshBar();
        }, 1, 1);
        ready = true;
        getLogger().info("Boreal 0.4.0 active for Bedrock 1.26.65.1. Use /btick: query, rate, freeze, unfreeze, step, sprint.");
    }
    void onDisable() override {
        if (!hook) return;
        ready = false;
        splitFrozen = false; worldRuns = true; stepRemaining = 0; sprintRemaining = 0; sprintActive = false;
        getServer().getScheduler().cancelTasks(*this);
        refreshPlayerSpeeds(true);
        if (progressBar) { try { progressBar->setVisible(false); progressBar->removeAll(); } catch (...) {} progressBar.reset(); }
        if (funchook_uninstall(hook, 0) != 0) {
            getLogger().error("Could not remove timer hook. Stop the server; do not hot reload.");
            return;
        }
        funchook_destroy(hook); hook = nullptr;
        { std::lock_guard guard(lock); logLine("SHUTDOWN" + counts()); trace.close(); }
    }
    // Java Edition /tick semantics under /btick. Freeze suspends the world but never the player pipeline.
    bool tickCommand(endstone::CommandSender &sender, std::vector<std::string> args) {
        if (args.size()==2 && args[1].empty()) args.pop_back();
        if (!ready) { sender.sendErrorMessage("Boreal is not active."); return true; }
        if (args.empty()) return false;
        const auto a = args[0];
        { std::lock_guard guard(lock); logLine("COMMAND " + a + counts()); }
        int installed=0; for (bool b : splitInstalled) installed += b;
        if (installed != splitSites) { sender.sendErrorMessage("Boreal: native hooks unavailable on this server build; refusing."); return true; }
        char buf[200];
        auto trace = [&](const std::string &what) { std::lock_guard guard(lock); logLine(what + counts()); };
        try {
            if (a == "query") {
                if (args.size()!=1) return false;
                const bool sp = sprintActive.load(), fr = splitFrozen.load();
                std::vector<double> ms; ms.reserve(msptSamples);
                const auto n = std::min<std::uint32_t>(msptIndex.load(), msptSamples);
                for (std::uint32_t k = 0; k < n; ++k) ms.push_back(msptRingUs[k].load(std::memory_order_relaxed) / 1000.0);
                double avg = 0; for (double v : ms) avg += v; if (!ms.empty()) avg /= ms.size();
                float tps; { std::lock_guard guard(lock); tps = observedSim; }
                const bool lagging = !fr && !sp && tps > 0.5f && tps < rate * 0.9f;
                if (sp) sender.sendMessage("The game is sprinting");
                else if (fr && stepRemaining.load() > 0) sender.sendMessage("The game is frozen, stepping");
                else if (fr) sender.sendMessage("The game is frozen");
                else if (lagging) sender.sendMessage("The game is running, but can't keep up with the target tick rate");
                else sender.sendMessage("The game is running normally");
                if (sp) std::snprintf(buf, sizeof buf, "Current tick rate: %.1f per second (ignores target)", tps);
                else std::snprintf(buf, sizeof buf, "Target tick rate: %.1f per second", rate);
                sender.sendMessage(buf);
                std::snprintf(buf, sizeof buf, "Average time per tick: %.1f ms (Target: %.1f ms)", avg, 1000.0f / rate); sender.sendMessage(buf);
                std::snprintf(buf, sizeof buf, "Percentiles: P50: %.1f ms P95: %.1f ms P99: %.1f ms, sample: %u", boreal::percentile(ms, .50), boreal::percentile(ms, .95), boreal::percentile(ms, .99), static_cast<unsigned>(ms.size()));
                sender.sendMessage(buf);
                trace("TICK_QUERY");
            } else if (a == "rate") {
                if (args.size()!=2) return false;
                const float n = boreal::parseJavaRate(args[1]);
                { std::lock_guard guard(lock); rate = n; rateManaged = true; resetSample(); logLine("TICK_RATE value="+std::to_string(n)+counts()); }
                std::snprintf(buf, sizeof buf, "Set the target tick rate to %.1f per second", n); sender.sendMessage(buf);
            } else if (a == "freeze" || a == "unfreeze") {
                if (args.size()!=1) return false;
                const bool on = a == "freeze";
                // Java: freeze/unfreeze also end a step in progress.
                stepRemaining = 0; stepTotal = 0;
                splitFrozen = on;
                trace(on ? "TICK_FREEZE" : "TICK_UNFREEZE");
                sender.sendMessage(on ? "The game is frozen" : "The game is running normally");
            } else if (a == "step") {
                if (args.size()==2 && args[1]=="stop") {
                    if (stepRemaining.load() <= 0) { sender.sendErrorMessage("Not stepping"); return true; }
                    stepRemaining = 0; stepTotal = 0; trace("TICK_STEP_STOP"); sender.sendMessage("Stopped stepping"); return true;
                }
                if (args.size()>2) return false;
                if (!splitFrozen.load()) { sender.sendErrorMessage("Can't step: the game is not frozen"); return true; }
                const int n = args.size()==2 ? boreal::parseJavaTime(args[1]) : 1;
                stepTotal = n; stepRemaining = n;
                trace("TICK_STEP requested="+std::to_string(n));
                sender.sendMessage("Stepping "+std::to_string(n)+(n==1?" tick":" ticks"));
            } else if (a == "sprint") {
                if (args.size()==2 && args[1]=="stop") {
                    if (!sprintActive.load()) { sender.sendErrorMessage("No sprint in progress"); return true; }
                    sprintRemaining = 0; trace("TICK_SPRINT_STOP"); sender.sendMessage("Interrupted current sprint"); return true;
                }
                if (args.size()>2) return false;
                // Java: runs the requested ticks plus one at full speed, then restores the previous freeze state.
                const int n = (args.size()==2 ? boreal::parseJavaTime(args[1]) : 1) + 1;
                stepRemaining = 0; stepTotal = 0;
                sprintTotal = n; sprintRemaining = n; sprintStartMs = static_cast<std::int64_t>(millis(Clock::now()));
                { std::lock_guard guard(lock); rateManaged = true; resetSample(); logLine("TICK_SPRINT requested="+std::to_string(n)+counts()); }
                sprintActive = true;
                sender.sendMessage("Sprinting "+std::to_string(n-1)+(n==2?" tick":" ticks")+" at full speed");
            } else return false;
        } catch (const std::exception &) {
            if (a == "rate") sender.sendErrorMessage("Tick rate must be between 1.0 and 10000.0");
            else sender.sendErrorMessage("Invalid time: use a number of ticks, or a value with unit t, s or d (minimum 1 tick)");
        }
        refreshPlayerSpeeds(); refreshBar(true);
        return true;
    }
    bool onCommand(endstone::CommandSender &sender, const endstone::Command &command, const std::vector<std::string> &rawArgs) override {
        auto args = rawArgs;
        if (args.size()==2 && args[1].empty()) args.pop_back();
        if (!args.empty() && (args[0]=="query" || args[0]=="rate" || args[0]=="freeze" || args[0]=="unfreeze" || args[0]=="step" || args[0]=="sprint")) return tickCommand(sender, args);
        if (!args.empty() && (args[0]=="strict" || args[0]=="native" || args[0]=="clock" || args[0]=="interact" || args[0]=="stepstop" || args[0]=="sprintstop")) {
            sender.sendErrorMessage("Removed in Boreal 0.4: the timer-gate modes are replaced by the world-split freeze. Use freeze, unfreeze, step, sprint.");
            return true;
        }
        if (args.size()==2 && args[1].empty()) args.pop_back();
        if (args.size()==1 && (args[0]=="stepstop" || args[0]=="sprintstop")) { args[0]=args[0]=="stepstop" ? "step" : "sprint"; args.push_back("stop"); }
        if (!ready) { sender.sendMessage("Tick preview is not active."); return true; }
        if (args.empty()) return false;
        if (args.size()==4 && args[0]=="block") {
            { std::lock_guard guard(lock); logLine("COMMAND block"+counts()); }
            probeBlock(sender,args); return true;
        }
        if (args.size()==1 && args[0]=="actors") {
            { std::lock_guard guard(lock); logLine("COMMAND actors"+counts()); }
            probeActors(sender); return true;
        }
        if (args.size()==1 && args[0]=="actorsall") {
            try {
                auto *level = getServer().getLevel();
                if (!level) throw std::runtime_error("no level");
                std::vector<std::string> lines;
                for (auto *actor : level->getActors()) {
                    if (!actor || lines.size()>=512) continue;
                    const auto pos = actor->getLocation();
                    std::ostringstream line;
                    line << "ACTOR_ALL type=" << actor->getType() << " id=" << actor->getId() << " x=" << pos.getX() << " y=" << pos.getY() << " z=" << pos.getZ();
                    lines.push_back(line.str());
                }
                std::lock_guard guard(lock);
                for (const auto &l : lines) logLine(l);
                logLine("ACTOR_ALL_DONE count="+std::to_string(lines.size())+" gametime="+std::to_string(level->getTime())+counts());
                sender.sendMessage("Actors: "+std::to_string(lines.size()));
            } catch (const std::exception &e) { sender.sendMessage(std::string("actorsall failed: ")+e.what()); }
            return true;
        }
        if (args.size()==1 && args[0]=="systems") {
            std::string line; int n = 0;
            for (int i = 0; i < maxSystemId; ++i) if (sysCalls[i].load()) { line += std::to_string(i) + ":" + std::to_string(sysCalls[i].load()) + ","; ++n; }
            { std::lock_guard guard(lock); logLine("SYSTEMS_LIST count="+std::to_string(n)+" ids="+line+counts()); }
            sender.sendMessage("systems seen: "+std::to_string(n)); return true;
        }
        if (args.size()==1 && args[0]=="sysdump") {
            std::string line;
            for (int i = 0; i < maxSystemId; ++i) if (sysFp[i].load()) line += std::to_string(i) + "=" + std::to_string(sysFp[i].load()) + ",";
            { std::lock_guard guard(lock); logLine("SYSDUMP "+line); }
            sender.sendMessage("sysdump written"); return true;
        }
        if (args.size()==1 && args[0]=="skipclear") {
            for (auto &w : skipBits) w.store(0);
            { std::lock_guard guard(lock); logLine("COMMAND skipclear"+counts()); }
            sender.sendMessage("skip set cleared"); return true;
        }
        if (args.size()==3 && args[0]=="skiprange") {
            const int lo = std::stoi(args[1]), hi = std::stoi(args[2]);
            if (lo < 0 || hi > maxSystemId || lo >= hi) { sender.sendErrorMessage("range must be 0 <= lo < hi <= 1024"); return true; }
            for (auto &w : skipBits) w.store(0);
            for (int i = lo; i < hi; ++i) skipBits[i / 64].fetch_or(1ull << (i % 64));
            { std::lock_guard guard(lock); logLine("COMMAND skiprange lo="+args[1]+" hi="+args[2]+counts()); }
            sender.sendMessage("skipping systems ["+args[1]+","+args[2]+")"); return true;
        }
        if (args.size()==2 && args[0]=="phase") {
            const int v = std::stoi(args[1]);
            if (v < -1 || v > 3) { sender.sendErrorMessage("phase must be -1..3"); return true; }
            heldPhase.store(v);
            { std::lock_guard guard(lock); logLine("COMMAND phase value="+args[1]+counts()); }
            sender.sendMessage("held phase "+args[1]); return true;
        }
        if (args.size()==2 && args[0]=="allow") {
            allowMask.store(static_cast<unsigned>(std::stoul(args[1])));
            { std::lock_guard guard(lock); logLine("COMMAND allow mask="+args[1]+counts()); }
            sender.sendMessage("allow mask "+args[1]); return true;
        }
        if (args.size()==1 && (args[0]=="split" || args[0]=="unsplit")) {
            const bool on = args[0]=="split";
            int installed=0; for (bool b : splitInstalled) installed += b;
            if (on && installed != splitSites) { sender.sendMessage("Split freeze unavailable: only "+std::to_string(installed)+"/"+std::to_string(splitSites)+" native sites verified."); return true; }
            splitFrozen.store(on);
            { std::lock_guard guard(lock); logLine(std::string("COMMAND ")+args[0]+counts()); }
            sender.sendMessage(on ? "World-split freeze ON: world subsystems skipped; player networking still ticks." : "World-split freeze OFF.");
            return true;
        }
        if (args.size()==1 && args[0]=="probe") {
            { std::lock_guard guard(lock); logLine("COMMAND probe"+counts()); }
            probePlayers(sender); return true;
        }
        std::vector<std::string> messages;
        bool saveBar = false, saveScale = false;
        const bool handled = [&]() -> bool {
        std::lock_guard guard(lock);
        const auto &action = args[0];
        try {
            logLine("COMMAND " + action + counts());
            if (args.size()>1 && args[1].size()<=32 && args[1].find_first_of("\r\n")==std::string::npos) logLine("COMMAND_ARG action="+action+" value="+args[1]);
            if (action == "bossbar") {
                if (args.size()>2) return false;
                if (args.size()==2) {
                    if (args[1]=="on") barEnabled=true;
                    else if (args[1]=="off") barEnabled=false;
                    else if (args[1]=="toggle") barEnabled=!barEnabled;
                    else return false;
                    saveBar=true;
                }
                messages.emplace_back(std::string("Boreal progress boss bar: ")+(barEnabled?"on":"off")+(progressBar?"":" (unavailable this session; see log)"));
                logLine(std::string("BOSSBAR ")+(barEnabled?"on":"off"));
            } else if (action == "playerscale") {
                if (args.size()>2) return false;
                if (args.size()==2) {
                    if (args[1]=="on") playerScaleEnabled=true;
                    else if (args[1]=="off") playerScaleEnabled=false;
                    else return false;
                }
                if (args.size()==2) saveScale=true;
                messages.emplace_back(std::string("Tick rate also changes your own speed: ")+(playerScaleEnabled?"on":"off (your movement stays normal at any tick rate)"));
                logLine(std::string("PLAYERSCALE ")+(playerScaleEnabled?"on":"off"));
            } else if (action == "version") {
                messages.emplace_back("Boreal 0.4.0 | Bedrock 26.65 | Java-style tick control: query, rate, freeze, unfreeze, step, sprint | world-split freeze | boss bar");
            } else if (action == "debug") {
                if (args.size()!=2) return false;
                if (args[1]=="start") { tracing=true; traceEnd=Clock::now()+std::chrono::minutes(10); lastTrace={}; logLine("TRACE_START"+counts()); messages.emplace_back("Debug trace enabled for 10 minutes."); }
                else if (args[1]=="stop") { tracing=false; logLine("TRACE_STOP"+counts()); messages.emplace_back("Debug trace stopped."); }
                else return false;
            } else if (action == "mark") {
                if (args.size()!=2) return false;
                const auto &label=args[1];
                if (label!="baseline" && label!="movement" && label!="item" && label!="block" && label!="step" && label!="resume" && label!="bow" && label!="trident" && label!="pearl" && label!="snowball" && label!="chunk" && label!="bossbar") return false;
                logLine("MARK "+label+counts()); messages.emplace_back("Diagnostic marker: "+label);
            } else if (action == "query") {
                messages.emplace_back("Boreal v0.3.0 | Target TPS: " + std::to_string(rate) + "; frozen: " + (frozen ? "yes" : "no") + "; sprint: " + (sprint ? "yes" : "no") + "; interaction window: " + (interacting ? "yes" : "no") + "; remaining: " + std::to_string(pending));
                messages.emplace_back("Scheduled TPS (last sample): simulation " + std::to_string(observedSim) + "; real-time " + std::to_string(observedReal));
                messages.emplace_back("Timer totals: simulation " + std::to_string(simScheduled) + " ticks / " + std::to_string(simCalls) + " calls; real-time " + std::to_string(realScheduled) + " ticks / " + std::to_string(realCalls) + " calls.");
                messages.emplace_back("Since last control change: timer scheduled " + std::to_string(simScheduled - scheduledBaseline) + "; Endstone tick callbacks " + std::to_string(callbacks.load(std::memory_order_relaxed) - callbackBaseline));
                messages.emplace_back("Freeze mode: " + std::string(clockPause ? "clock-preserving gate (experimental)" : nativePause ? "native sentinel comparison (experimental)" : "strict output gate") + "; last native step field: " + std::to_string(lastNativeStep));
                messages.emplace_back("Step acknowledgment: " + std::string(gate.failed ? "FAILED - see log" : gate.outstanding ? "waiting" : "idle") + "; remaining: " + std::to_string(gate.remaining));
                messages.emplace_back(counts());
                messages.emplace_back("Callbacks observe entering the level tick, not completion or every world subsystem.");
            } else if (action == "freeze" || action == "strict" || action == "native" || action == "clock") {
                nativePause = action == "native"; clockPause = action == "clock";
                frozen = true; gate.cancelAfterIssued(); pending = 0; sprint = false; interacting = false; resetSample();
                messages.emplace_back(clockPause ? "Experimental clock-preserving freeze requested; world output remains zero." : nativePause ? "Native sentinel comparison requested." : "Strict output gate requested.");
            } else if (action == "unfreeze") {
                frozen = false; nativePause = false; clockPause = false; gate.cancelAfterIssued(); pending = 0; sprint = false; interacting = false; resetSample();
                messages.emplace_back("Normal ticking requested.");
            } else if (action == "rate" && args.size() == 2) {
                std::size_t used = 0; float n = std::stof(args[1], &used);
                if (used != args[1].size() || !std::isfinite(n) || n < 0.1f || n > 200.0f) throw std::invalid_argument("rate");
                rate = n; rateManaged = true; resetSample();
                messages.emplace_back("Target TPS: " + std::to_string(rate));
            } else if (action == "interact" && args.size() <= 2) {
                if (args.size()==2 && args[1]=="stop") {
                    if (!interacting) { messages.emplace_back("No interaction window is active."); return true; }
                    logLine("REQUEST_CANCEL" + counts());
                    gate.cancelAfterIssued(); pending=0; interacting=false; sprint=false; resetSample();
                    messages.emplace_back("Interaction window stopped; world frozen.");
                    return true;
                }
                if (!frozen) { messages.emplace_back("Freeze first. Interaction windows allow WORLD ticks."); return true; }
                if (gate.failed) {
                    messages.emplace_back("Previous tick request failed. Reset with unfreeze then freeze before starting another request; check debug log."); return true;
                }
                if (gate.outstanding || gate.remaining>0) {
                    messages.emplace_back("A tick request is already active. Stop it first."); return true;
                }
                std::size_t used=0;
                const int seconds = args.size()==2 ? std::stoi(args[1], &used) : 5;
                if ((args.size()==2 && used!=args[1].size()) || seconds<1 || seconds>60) throw std::invalid_argument("seconds");
                interacting=true; sprint=false; pending=seconds*20; gate.start(pending);
                nextStep=Clock::now(); requestSize=pending; requestStartMs=millis(nextStep);
                logLine("REQUEST_START requested="+std::to_string(pending)+counts());
                resetSample();
                messages.emplace_back("WORLD RUNNING: interaction window allows exactly "+std::to_string(pending)+" acknowledged world ticks at 20 TPS. Use interact stop to end early.");
            } else if (action == "step" || action == "sprint") {
                const bool isStep = action == "step";
                if (args.size() > 2 || (!isStep && args.size() != 2)) throw std::invalid_argument("duration");
                if (args.size() == 2 && args[1] == "stop") {
                    const bool running = isStep ? (frozen && pending > 0 && !sprint && !interacting) : (sprint && pending > 0);
                    if (!running) { messages.emplace_back(isStep ? "No step is active." : "No sprint is active."); return true; }
                    logLine("REQUEST_CANCEL" + counts());
                    gate.cancelAfterIssued(); pending = 0; sprint = false; interacting = false; resetSample();
                    messages.emplace_back(isStep ? "Step stopped; world remains frozen." : "Sprint stopped; previous target restored.");
                    return true;
                }
                const int n = args.size() == 2 ? boreal::parseTicks(args[1]) : 1;
                if (isStep && !frozen) { messages.emplace_back("Freeze the world before stepping."); return true; }
                if (isStep && sprint) { messages.emplace_back("Stop the sprint before stepping."); return true; }
                if (gate.failed) {
                    messages.emplace_back("Previous tick request failed. Reset with unfreeze then freeze before starting another request; check debug log."); return true;
                }
                if (gate.outstanding || gate.remaining > 0) {
                    logLine("REQUEST_REJECT active_request"+counts());
                    messages.emplace_back("A tick request is already active. Wait for it, or use step stop / sprint stop before starting another."); return true;
                }
                interacting = false; sprint = !isStep; gate.start(n); pending = n; nextStep = Clock::now();
                requestSize=n; requestStartMs=millis(nextStep);
                logLine("REQUEST_START requested="+std::to_string(n)+counts());
                resetSample();
                messages.emplace_back("Requested acknowledged ticks: " + std::to_string(n));
            } else return false;
        } catch (const std::exception &) {
            messages.emplace_back("Invalid value. Rate: 0.1 to 200 TPS. Step/sprint: 1 to 10000 ticks, t/s/d suffixes, or stop. Interact: 1 to 60 seconds.");
        }
        return true;
        }();
        if (saveBar) saveBarSetting();
        if (saveScale) saveScaleSetting();
        refreshPlayerSpeeds();
        refreshBar(true);
        for (const auto &message : messages) sender.sendMessage(message);
        return handled;
    }
};
ENDSTONE_PLUGIN("boreal_tick_preview", "0.4.0", BorealTickPreview) {
    prefix = "Boreal Tick Preview";
    description = "Experimental tick-only port for BDS 1.26.65.1";
    command("btick")
        .description("Java Edition style tick control: query, rate, freeze, unfreeze, step, sprint")
        .usages("/btick (query)<a: bool>")
        .usages("/btick (rate)<a: bool> <rate: float>")
        .usages("/btick (freeze)<a: bool>")
        .usages("/btick (unfreeze)<a: bool>")
        .usages("/btick (step)<a: bool> [time: message]")
        .usages("/btick (sprint)<a: bool> [time: message]")
        .usages("/btick (probe)<a: bool>")
        .usages("/btick (actors)<a: bool>")
        .usages("/btick (actorsall)<a: bool>")
        .usages("/btick (block)<a: bool> <x: int> <y: int> <z: int>")
        .usages("/btick (bossbar)<a: bool> [mode: message]")
        .usages("/btick (playerscale)<a: bool> [mode: message]")
        .usages("/btick (version)<a: bool>")
        .usages("/btick (allow)<a: bool> <mask: int>")
        .usages("/btick (phase)<a: bool> <n: int>")
        .usages("/btick (systems)<a: bool>")
        .usages("/btick (sysdump)<a: bool>")
        .usages("/btick (skipclear)<a: bool>")
        .usages("/btick (skiprange)<a: bool> <lo: int> <hi: int>")
        .usages("/btick (debug)<a: bool> <mode: string>")
        .usages("/btick (mark)<a: bool> <label: string>")
        .permissions("boreal_tick_preview.op");
    permission("boreal_tick_preview.op").description("Tick controls for operators").default_(endstone::PermissionDefault::Operator);
}
