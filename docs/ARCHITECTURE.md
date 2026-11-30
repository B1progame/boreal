# Boreal architecture (Bedrock 1.26.65.1, `bedrock_server.exe` SHA256 `1DD638CA...DC4E`)

All addresses are RVAs in this exact executable. The plugin refuses to hook anything whose bytes do not match.

## Why a timer gate cannot work

The simulation `Timer::advanceTime` (RVA `0x143e3d0`, simulation call site return `0x97dd26`, real-time `0x97dd39`) drives `Minecraft::update`. Returning zero ticks freezes the world, but also stops processing of `PlayerAuthInput`: the player's own movement, item use and block interaction are handled inside those ticks. Earlier Boreal versions gated the timer (strict, clock and native sentinel modes) and all of them failed player actions while frozen. Those modes are removed.

## Current design

The timer keeps running. One decision is made per server tick and the world subsystems obey it.

| RVA | function | role |
|---|---|---|
| `0x7bb3d0` | `Level::tick` | tick boundary: decides run/hold, counts `step` and `sprint`, measures time per tick |
| `0x3122a00` | `LevelChunk::tickImpl` | chunk ticks (random and scheduled block ticks), skipped while held |
| `0x31e70e0` | `CircuitSceneGraph::update` | redstone circuit update, skipped while held |
| `0x11c2e00` | `WeatherManager::updateWeather` | weather, skipped while held |
| `0x304c730` | ECS tick (mode 0) | **runs while frozen** (player movement acceptance, bow charge) |
| `0x23748f0` | ECS "run one system" | skips the single projectile-motion system while frozen |

Names for the first four come from Endstone's own symbol table inside `endstone_runtime.dll` (24-byte entries `{name, length, rva}`); the ECS addresses were found with RTTI lambda cross references (`tools/re/xref_lambdas.py`) and `.pdata` bounds (`tools/re/pdata.py`).

### The projectile system

`0x304c730` calls the system-graph executor (virtual at vtable `0xae9ddd0` slot 4, `0x2372780` -> `0x23742b0`), which runs 604 systems through `0x23748f0(this, stage, &cursor, ctx)`. Running the whole ECS while frozen restores walking but flies projectiles; skipping it restores projectiles but stalls walking about 1.2 s after the freeze. A client-driven bisect (`tests/integration/Client-Experiment.py`) over system ids found one system whose skipping freezes projectiles while keeping walking and item use intact: id 530, functor vtable RVA `0xae5cf20`. System ids and fingerprints were identical across independent sessions; the plugin matches by fingerprint, not id.

### Hooks over Endstone hooks

Endstone already hooks `Level::tick`, `LevelChunk::tickImpl`, `CircuitSceneGraph::update` and `WeatherManager::updateWeather`; their prologues are `jmp` thunks at runtime. Boreal verifies the pristine prologue from the executable file on disk and then hooks over the jump.

## Step, sprint, rate

- `step N`: while frozen, the next N `Level::tick` calls run the world.
- `sprint N`: N+1 ticks run regardless of the frozen state at a boosted timer scale (about 800-1000 ticks per second measured), then the previous state returns.
- `rate R`: scales the timer; the player's walk and fly speed follow it (`playerscale`).

## Test strategy

Every claim is judged from authoritative server state, never from input delivery: actor snapshots, block states, tick counters, packet counters. `Split-Test.py` is fully offline (disposable world, no client). `Client-Test.py` drives a real client through a local input driver that checks the foreground process on every press and requires an F8 press to start.

## Open items

Riding exemption, game-time freeze, boss bar visuals, and in-motion verification of mob AI and block entities while frozen.
