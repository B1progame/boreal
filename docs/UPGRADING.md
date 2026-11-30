# STRUCTURE.md - read this first (AI agents and humans)

How this workspace is organized, what is supported today, **what to do when a new Minecraft version comes out**, and what must be finished **before the RedstoneParity mod can start**.

Machine-readable twin: `versions.json`. Keep both in sync.

## 1. Layout

| path | what |
|---|---|
| `Endstone\<mc-version>\<mod-id>\` | one Endstone mod per folder (`mod.json`, `src\plugin.cpp`, optional `ui\index.html`, `build.ps1`) |
| `Endstone\NEW\` | scratch space for a mod you are starting |
| `Endstone\_template\` | template used by `mod_scaffold` / `New-Endstone-Mod.bat` / Rimewright > New mod |
| `..\MCPacks\projects\<name>\` | Minecraft packs and script add-ons (own engine, no Endstone) |
| `..\MCPacks\dist\` | built `.mcpack` / `.mcaddon` |
| `APPS\Boreal\Boreal` (repo `B1progame/boreal`) | the Boreal tick plugin: sources, tests, reverse-engineering tools |
| `APPS\Boreal\Studio` (repo `B1progame/rimewright`) | the Rimewright app, MCP server and installer |
| `D:\Game\Boreal-Server\Upgrade-26.65` | server + Endstone environment used for testing (`Server`, `.venv`) |
| `D:\Game\Boreal-Server\Boreal-World` | **permanent world: never touch** |

Builds always go to `%LOCALAPPDATA%\Rimewright\build`, never into synced folders.

## 2. What is supported right now

| item | value |
|---|---|
| Bedrock Dedicated Server | 1.26.65.1 (build 53624742, branch r/26_u6) |
| `bedrock_server.exe` SHA256 | `1DD638CA380B1F30156A814E7BF568932F04F977B504601817961F782609DC4E` |
| Endstone | 0.11.16 (Windows x64, MSVC ABI, built with clang-cl) |
| Boreal | 0.4.x: Java-style `/btick` (freeze, step, sprint, rate); verified with a real client |

Native plugins are tied to **one exact server build**. Boreal refuses to hook anything whose bytes do not match; that is the safety net, not a bug.

## 3. When a new Minecraft version comes out

Work through this in order. Stop at the first step that fails and report it. Never touch the permanent world; use the lab server (Rimewright's own instance).

1. **Is there an Endstone release for it?** Check `https://github.com/EndstoneMC/endstone/releases` and `pip index versions endstone`. If not: stop. Native mods cannot load. Packs in `MCPacks` are unaffected (they only depend on the game). Come back when Endstone ships support.
2. **New version folder.** Create `Endstone\<new-version>\`, copy the mods you want to carry over, add the version to `versions.json`. Point Rimewright's mods folder at it (Settings > Paths).
3. **New server + Endstone into the lab.** Put the new server folder and the new Endstone venv where Rimewright's Settings > Paths point. Rimewright will report "unsupported" (hash mismatch). That is expected.
4. **Rebuild every native mod** against the new Endstone tag (change `GIT_TAG` in each `CMakeLists.txt`), using `mod_build`. Compile errors here are Endstone API changes: read the Endstone changelog first.
5. **Boreal hook sites.** Boreal verifies its RVAs and prologue bytes at start-up; expect `signature_mismatch` entries in the BOOT line. Re-derive the addresses, in this order:
   1. Named functions (Level::tick, LevelChunk::tickImpl, CircuitSceneGraph::update, WeatherManager::updateWeather, PlayerTickManager::processPlayerNetworking, PistonBlockActor::tick ...): run `tools\re\endstone_table.py <endstone_runtime.dll>` from the new Endstone. It prints the new RVA of every function Endstone names.
   2. `Timer::advanceTime` and its two callers: find the call sites again from `Minecraft::update` (see `docs\ARCHITECTURE.md`); `tools\re\xref_lambdas.py` and `tools\re\pdata.py` give function bounds and callers.
   3. ECS functions (`0x304c730` tick, `0x23748f0` run-one-system): find the entity-system tick through the `"Level - tick entity systems"` string (`tools\re\findstr.py`) and its callee; then locate the run-system function from the stage loop.
   4. **Do not search for a function by its prologue alone.** `tools\re\find_prologue.py` is only for confirming a candidate: a typical prologue matches over a thousand functions.
   5. **The projectile-motion system fingerprint changes every build.** Redo the bisect: `tests\integration\Client-Experiment.py` (needs the user in the game, about 4 minutes, one F8 press). Update `kProjectileMoverFp`.
6. **Verify.** Offline: `tests\integration\Split-Test.py` (all green: exact step counts, sprint speed, rate, frozen entities). With the user: `tests\integration\Client-Test.py` (walking, items, projectiles stay suspended). Do not call anything working without these runs.
7. **Record it.** Update the table in section 2 and `versions.json` (new hash, build id, Endstone version, new RVAs), bump the version, rebuild the installer (`installer\build.ps1` in the Rimewright repo), tag a release, push.

If step 5 cannot be completed, ship the plugin as "unsupported on <version>" and keep the old server build available; do not weaken the signature checks.

## 4. Until the RedstoneParity mod can start

RedstoneParity (Java redstone, pistons and technical mechanics on Bedrock) builds on Boreal's hook layer. It must **not** start until these are done. Status as of 2026-11-30:

| # | prerequisite | status |
|---|---|---|
| 1 | Reliable tick pipeline with player/world split (freeze, step, sprint) | done, verified with a real client |
| 2 | Reverse-engineering toolbox (`tools\re`) and the hook-verification pattern | done |
| 3 | Redstone step visibility: pressing a button / stepping on a plate while frozen, then stepping tick by tick, must show every redstone change in order | **open**: `tests\integration\Redstone-Test.py` measures it (needs the user once); then fix |
| 4 | Fix remaining Boreal gaps: vehicles the player rides are not exempt, game time still advances while frozen | open |
| 5 | Native research notes for the circuit engine: what `CircuitSceneGraph::update` (`0x31e70e0`) does per tick, how scheduled block ticks are stored, how `PistonBlockActor::tick` (`0x49e2710`) moves blocks, where block events and neighbor updates are dispatched | open (write findings to `docs\RESEARCH-REDSTONE.md`, with verified RVAs only) |
| 6 | A Java reference: recorded tick-by-tick traces of reference machines (observer clocks, zero-tick pistons, flying machines, TNT dupers) to compare against | open (needs the user: Java traces cannot be produced on this PC without a Java client) |
| 7 | Test world with the reference machines and an automatic comparison runner | open |
| 8 | Decision record: hook-and-patch the Bedrock circuit engine vs. replace it. Write `docs\ADR-redstone-engine.md` after item 5 | open |

Rules for the agent: never invent addresses or signatures; verify against the exact binary; document findings in the repo; mark a feature done only after a run that actually executed it.

## 5. MCP tools (Rimewright must be running for server tools)

`studio_status`, `studio_logs`, `studio_command`, `server_start/stop/restart`, `mods_list`, `mod_scaffold`, `mod_build`, `mod_install`, `mod_disable`, `packs_list`, `pack_import`, `endstone_notes`. Setup: `..\MCP-SETUP.md`.
