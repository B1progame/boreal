<div align="center">

<img src="assets/boreal-1024.png" width="132" alt="Boreal logo">

# Boreal

### Java Edition's `/tick` for Minecraft Bedrock.
**Freeze the world, not yourself.**

[![Bedrock](https://img.shields.io/badge/Bedrock-1.26.65.1-5eead4)](#compatibility)
[![Endstone](https://img.shields.io/badge/Endstone-0.11.16-7c9cff)](https://github.com/EndstoneMC/endstone)
[![C++](https://img.shields.io/badge/C%2B%2B-23-00599c?logo=cplusplus&logoColor=white)](#build)
[![Windows](https://img.shields.io/badge/Windows-x64-0078d4?logo=windows&logoColor=white)](#install)
[![Verified with a real client](https://img.shields.io/badge/verified-real%20client-4ade80)](#verified)
[![License: MIT](https://img.shields.io/badge/License-MIT-green)](LICENSE)

[Commands](#commands) · [How it works](#how-it-works) · [Verified](#verified) · [Install](#install) · [Known gaps](#known-gaps) · [Upgrading](docs/UPGRADING.md)

</div>

---

Boreal is an Endstone plugin that brings the **tick command of Java Edition** to a Bedrock Dedicated Server. Freeze the world and entities, blocks, weather and projectiles stop, while **you** keep walking, flying, building and shooting. A bow shot while frozen spawns the arrow and leaves it hanging in the air until you unfreeze or step. No client mods, no custom blocks.

It is a genuine change to the server's tick pipeline, not a scripted workaround.

## Commands

Everything lives under `/btick` and mirrors Java's `/tick`:

| command | effect |
|---|---|
| `/btick query` | status, target rate, average time per tick, P50 / P95 / P99 |
| `/btick rate <1-10000>` | change the tick rate; your own speed follows it unless you turn that off |
| `/btick freeze` · `unfreeze` | stop or resume the world; you keep moving and acting |
| `/btick step [time]` | run exactly N ticks while frozen (`20`, `5s`, `1d`), `step stop` cancels |
| `/btick sprint [time]` | run N ticks (+1) as fast as possible, then restore the previous state, and print the ticks per second |
| `/btick bossbar on\|off` | optional progress bar for step and sprint |
| `/btick playerscale on\|off` | whether the tick rate also changes your own speed (saved across restarts) |

`time` accepts ticks, `s` (20 ticks) and `d` (24000 ticks), rounded to the nearest tick, minimum 1.

## How it works

A naive timer gate cannot work on Bedrock: the server handles `PlayerAuthInput` inside the same ticks as the world, so stopping the timer also stops you from walking or using items. Boreal keeps the server tick running and holds only the world:

```mermaid
flowchart TD
    T["Server tick<br/>(keeps running at the target rate)"] --> D{"Level::tick<br/>world runs this tick?"}
    D -- "no: frozen, no step left" --> H["World held:<br/>chunk ticks · redstone graph · weather<br/>+ ONE ECS system (projectile motion)"]
    D -- "yes: running, step or sprint" --> R["Everything runs"]
    T --> P["Player pipeline always runs:<br/>movement · items · placing · breaking"]
```

1. **Tick boundary:** `Level::tick` is hooked to decide once per tick whether the world runs. `/btick step` counts these exactly.
2. **Held while frozen:** chunk ticks, the redstone circuit graph, weather, and one ECS system.
3. **The projectile mover:** the entity-component system tick must keep running (it carries player movement and bow charging) but also integrates projectile motion. A real-client bisect over its 604 systems found a single one that flies projectiles; only that one is skipped.

Every hook site is verified byte for byte against the server before installing. Sites that Endstone already hooks are verified against the pristine bytes in the executable on disk. If the projectile system is missing in some build, Boreal falls back to holding the whole entity tick and warns. Full details and addresses: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Verified

Real-client regression (`tests/integration/Client-Test.py`, automatic after one F8 press), frozen versus running:

| area | result |
|---|---|
| Walking and chunk crossing | identical speed, no position corrections |
| Block placing, breaking, lever | works while frozen |
| Bow, trident, snowball, ender pearl | spawn, stay suspended, fly on `step`, resume on `unfreeze` |
| Throwing after walking | spawns at the new position |
| Tick rate 10 / 40 | walking at 0.5x / 2x |
| Offline suite (`Split-Test.py`) | exact step counts, deterministic stepping, sprint speed, rate, rapid transitions |

## Known gaps

- Boss bar and chest UI were not visually verified.
- Vehicles the player rides are not exempt from the freeze yet (Java exempts them).
- Game time still advances while frozen.
- Mob AI, block entities and scheduled redstone ticks are held but only verified with counters and at-rest entities.
- Buttons and pressure plates while stepping: a measurement test exists (`tests/integration/Redstone-Test.py`), results pending.

## Install

Easiest: use **[Rimewright](https://github.com/B1progame/rimewright)**, which installs and updates Boreal for you. By hand: copy `endstone_boreal_tick_preview.dll` into the server's `plugins` folder and `funchook.dll` next to `bedrock_server.exe`.

## Build

Visual Studio with C++ (clang-cl, CMake, Ninja) and git. The build fetches Endstone `v0.11.16` and needs the funchook headers and libs from the original Boreal checkout (`-DBOREAL_ORIGINAL=<path>`).

```powershell
cmake -S . -B build -G Ninja -DCMAKE_CXX_COMPILER=clang-cl -DCMAKE_BUILD_TYPE=Release -DBOREAL_ORIGINAL=<path>
cmake --build build
```

Unit tests (`tests/test_*.cpp`) build with any C++20 compiler.

## Compatibility

| | |
|---|---|
| Bedrock Dedicated Server | 1.26.65.1, exact executable hash |
| Endstone | 0.11.16 |
| OS | Windows x64 |

Native plugins are tied to one exact server build. When Minecraft updates, follow the [upgrade playbook](docs/UPGRADING.md).

<details>
<summary><b>Repository layout</b></summary>

| path | what |
|---|---|
| `src/` | plugin and pure-logic headers |
| `tests/` | unit tests; `tests/integration/` real-server and real-client runners |
| `tools/re/` | reverse-engineering helpers: Endstone symbol table dump, RTTI and xref scripts, string search, function bounds from `.pdata`, prologue finder |
| `docs/` | architecture notes and the upgrade playbook |

</details>

## Roadmap

- [x] Java-style `/btick` (freeze, step, sprint, rate), verified with a real client
- [ ] Redstone step visibility, riding exemption, frozen game time
- [ ] **RedstoneParity**: Java redstone, pistons and technical mechanics on Bedrock, built on this hook layer

## License

MIT. Not affiliated with Mojang, Microsoft or the Endstone project.
