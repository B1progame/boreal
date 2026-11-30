<div align="center">

<img src="assets/boreal-1024.png" width="120" alt="Boreal logo">

# Boreal

**Java Edition's `/tick` for Minecraft Bedrock.** Freeze the world, not yourself.

Endstone plugin &nbsp;|&nbsp; Bedrock 1.26.65.1 &nbsp;|&nbsp; Endstone 0.11.16 &nbsp;|&nbsp; Windows x64

</div>

Boreal brings the tick command of Java Edition to a Bedrock Dedicated Server. When the world is frozen, entities, projectiles, blocks and weather stop, while you keep walking, flying, building and shooting like normal. Arrows, tridents, snowballs and ender pearls spawn and hang in the air until you unfreeze or step. It is a genuine change to the server's tick pipeline, not a scripted workaround, and needs no client mods.

## Commands

All under `/btick`, mirroring Java's `/tick`:

| command | effect |
|---|---|
| `/btick query` | status, target rate, average time per tick, P50 / P95 / P99 |
| `/btick rate <1-10000>` | change the tick rate (your own speed follows it unless you turn that off) |
| `/btick freeze` / `unfreeze` | stop / resume the world; you keep moving and acting |
| `/btick step [time]` | run exactly N ticks while frozen (`20`, `5s`, `1d`), `step stop` cancels |
| `/btick sprint [time]` | run N ticks (+1) as fast as possible, then restore the previous state; prints ticks per second |
| `/btick bossbar on\|off` | optional progress bar for step and sprint |
| `/btick playerscale on\|off` | whether the tick rate also changes your own speed; saved across restarts |

`time` accepts ticks, `s` (20 ticks) and `d` (24000 ticks), rounded to the nearest tick, minimum 1.

## How it works

Freezing the global timer also freezes player input processing (the server handles `PlayerAuthInput` inside the same ticks), which is why a naive timer gate makes you unable to walk or use items. Boreal instead keeps the server tick running and holds only the world:

1. **Tick boundary:** `Level::tick` is hooked to decide, once per tick, whether the world runs (`/btick step` counts these exactly).
2. **World subsystems skipped while frozen:** chunk ticks (`LevelChunk::tickImpl`), the redstone circuit graph, weather, and one ECS system.
3. **The projectile mover:** the entity-component system tick must keep running (it carries player movement acceptance and bow charging), but it also integrates projectile motion. Boreal bisected its 604 systems with a real client and found a single one (id 530, functor vtable RVA `0xae5cf20`) that flies projectiles; only that system is skipped while frozen.

Every hook site is verified byte-for-byte against the server before installing; sites that Endstone already hooks are verified against the pristine bytes in the executable on disk. If the projectile system is missing in some build, Boreal falls back to holding the whole entity tick and warns. Details and the full address list: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Verified

Real-client regression (`tests/integration/Client-Test.py`, automatic after one F8 press), frozen vs running: walking (identical speed), chunk crossing, block placing and breaking, lever, bow, trident, snowball and ender pearl (spawn, stay suspended, fly on `step`, resume on unfreeze), throwing after walking spawns at the new position, rate 10 / 40 walking at 0.5x / 2x, no position corrections. Offline suite (`tests/integration/Split-Test.py`): exact step counts, deterministic stepping, sprint speed, rate, rapid transitions.

## Known gaps (honest list)

- Boss bar and chest UI were not visually verified.
- Vehicles the player rides are not exempt from the freeze yet (Java exempts them).
- Game time still advances while frozen.
- Mob AI, block entities and scheduled redstone ticks are held but only verified by counters and at-rest entities.
- Only Bedrock 1.26.65.1 / Endstone 0.11.16 (exact executable hash) is supported.

Redstone, piston and technical-mechanics parity with Java is a separate project (RedstoneParity), planned on top of this plugin.

## Install

Use [Rimewright](https://github.com/B1progame/rimewright) (installs and updates it), or copy `endstone_boreal_tick_preview.dll` into the server's `plugins` folder and `funchook.dll` next to `bedrock_server.exe`.

## Build

Visual Studio with C++ (clang-cl, CMake, Ninja) and git. The build fetches Endstone `v0.11.16` and needs the funchook headers/libs from the original Boreal checkout (`-DBOREAL_ORIGINAL=<path>`).

```powershell
cmake -S . -B build -G Ninja -DCMAKE_CXX_COMPILER=clang-cl -DCMAKE_BUILD_TYPE=Release -DBOREAL_ORIGINAL=<path>
cmake --build build
```

Unit tests (`tests/test_*.cpp`) build with any C++20 compiler.

## Layout

`src/` plugin and pure logic headers, `tests/` unit tests and `tests/integration/` real-server and real-client runners, `tools/re/` reverse-engineering helpers (RTTI and xref scripts, string search, function bounds from `.pdata`), `docs/` architecture notes.

## License

MIT. Not affiliated with Mojang, Microsoft or the Endstone project.
