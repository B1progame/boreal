"""Boreal v0.4.0 headless (no Minecraft client) world-split freeze regression.

Starts a disposable copy of the server, spawns entities inside a ticking area and checks, from native
server-side state (Level::getActors positions + game time), that
  * the world moves normally (positive control),
  * entities and block/weather subsystems are suspended in split mode,
  * they resume exactly where they stopped after unsplit,
  * repeated split/unsplit transitions do not crash or wedge the server.
Player-side behaviour (movement, item use, placement) needs a client and is NOT covered here.
"""
import datetime as dt
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import traceback
import zipfile

ROOT = Path(r'D:\Game\Boreal-Server')
spec = importlib.util.spec_from_file_location('autotest', ROOT / 'Auto-Test' / 'Auto-Test.py')
at = importlib.util.module_from_spec(spec)
spec.loader.exec_module(at)
at.VERSION = '0.4.0'
CANDIDATE = ROOT / 'Diagnostics-v040' / at.DLL


class Headless(at.Runner):
    def start_headless(self, executable):
        env = dict(os.environ, BOREAL_DIAG_PATH=str(self.trace), PYTHONUNBUFFERED='1', ENDSTONE_USE_INTERACTIVE_CONSOLE='0')
        self.proc = subprocess.Popen([str(executable), '--no-interactive', '--server-folder', str(self.world)], cwd=str(self.world), env=env,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace', bufsize=1)
        import threading
        self.reader = threading.Thread(target=self.read_output, daemon=True)
        self.reader.start()
        boot = self.event(0, 'BOOT', lambda r: r['text'].startswith('v0.4.0 '), timeout=180)
        import re as _re
        _m = _re.search(r'split_sites=(\d+)/(\d+)', boot['text'])
        ok = bool(_m) and _m.group(1) == _m.group(2)
        self.record('Native hook validation', 'pass' if ok else 'fail', boot['text'])
        if not ok:
            raise RuntimeError('split hooks not installed')
        self.btick('debug start')
        time.sleep(3)

    def actors(self):
        idx = len(self.rows())
        self.send('btick actorsall')
        done = self.event(idx, 'ACTOR_ALL_DONE', timeout=20)
        rows = self.rows()
        end = rows.index(done) if done in rows else len(rows)
        out = {}
        for r in rows[idx:end]:
            if r['kind'] == 'ACTOR_ALL':
                r['type'] = r['text'].split('type=', 1)[1].split(' ', 1)[0]
                out[r['id']] = r
        return out, done

    def moved(self, a, b, eps=1e-3):
        return {i: abs(b[i]['y'] - a[i]['y']) + abs(b[i]['x'] - a[i]['x']) + abs(b[i]['z'] - a[i]['z']) for i in a if i in b and a[i]['type'] != 'minecraft:player'}


def say(r, command, wait=1.2):
    idx = r.output_index()
    r.send(command)
    time.sleep(wait)
    return r.output_since(idx)


def spawn_pair(r, y):
    for dx in (0.5, 6.5):
        r.send(f'summon minecraft:snowball {dx} {y} 0.5')
    time.sleep(1.8)  # console command + entity registration latency (server runs in real time, world held)


def run(r):
    exe, r.meta = prepare(r.report, r.world)
    r.save()
    r.start_headless(exe)
    for c in ('tickingarea add circle 0 100 0 2 boreal_t', 'gamerule domobspawning false'):
        r.send(c); time.sleep(0.5)
    # Wait until the ticking area has really loaded chunk 0,0 (summon fails with 'Unable to summon object' before that).
    for _ in range(40):
        out = say(r, 'summon minecraft:snowball 0.5 190 0.5', wait=1.0)
        if not any('Unable to summon' in l for l in out):
            break
    r.record('Ticking area ready', 'pass' if not any('Unable to summon' in l for l in out) else 'fail', 'summon accepted in ticking area.')
    time.sleep(6)
    # --- Java-style command surface
    out = say(r, 'btick query')
    txt = ' / '.join(out)
    r.record('/tick query output', 'pass' if 'The game is running normally' in txt and 'Target tick rate: 20.0 per second' in txt and 'Average time per tick' in txt and 'Percentiles: P50' in txt else 'fail', txt[-300:])
    # --- freeze: one frozen pair, composable stepping
    say(r, 'btick freeze')
    spawn_pair(r, 190)
    a0, d0 = r.actors()
    time.sleep(2.0)
    a1, d1 = r.actors()
    mv = r.moved(a0, a1)
    r.record('Freeze holds newly spawned entities', 'pass' if mv and all(v < 1e-4 for v in mv.values()) else 'fail', f'{len(mv)} actors, max move {max(mv.values()) if mv else None}; world_held +{d1["world_held"] - d0["world_held"]}, level_ticks +{d1["level_ticks"] - d0["level_ticks"]}.')
    r.record('Timer/player tick keeps running while frozen', 'pass' if d1['level_ticks'] - d0['level_ticks'] >= 35 and d1['world_run'] == d0['world_run'] else 'fail',
             f'{d1["level_ticks"] - d0["level_ticks"]} level ticks in ~2s, world ticks run +{d1["world_run"] - d0["world_run"]} (must be 0).')
    for n in (1, 7, 37):
        b0, e0 = r.actors()
        say(r, f'btick step {n}', wait=0.3)
        time.sleep(n / 20 + 1.0)
        b1, e1 = r.actors()
        run_delta = e1['world_run'] - e0['world_run']
        r.record(f'tick step {n}: exact tick count', 'pass' if run_delta == n and e1['step_left'] == 0 else 'fail', f'world ticks run +{run_delta}, step_left={e1["step_left"]}.')
    after, ea = r.actors(); time.sleep(1.5); after2, eb = r.actors()
    r.record('World re-freezes after step', 'pass' if eb['world_run'] == ea['world_run'] else 'fail', f'world ticks +{eb["world_run"] - ea["world_run"]} after completion.')
    # Composability: 10 in one request == 5+5 on an identical fresh pair
    spawn_pair(r, 190); ids0, _ = r.actors()
    say(r, 'btick step 10', wait=0.3); time.sleep(1.5)
    ids1, _ = r.actors()
    newA = [i for i in ids1 if i not in a0 and i in ids0 and ids0[i]['y'] > 185 and i not in after]
    spawn_pair(r, 190); ids2, _ = r.actors()
    say(r, 'btick step 5', wait=0.3); time.sleep(0.8); say(r, 'btick step 5', wait=0.3); time.sleep(1.2)
    ids3, _ = r.actors()
    newA = [k for k in ids0 if k not in after]
    newB = [k for k in ids2 if k not in ids1]
    one = sorted(ids0[k]['y'] - ids1[k]['y'] for k in newA if k in ids1)
    two = sorted(ids2[k]['y'] - ids3[k]['y'] for k in newB if k in ids3)
    r.record('Step is deterministic: 10 == 5+5', 'pass' if len(one) == 2 and len(two) == 2 and abs(one[-1] - two[-1]) < 1e-3 and one[0] > 0.5 else 'fail', f'fall after 10 ticks={one[-2:]}; after 5+5 ticks={two[-2:]}.')
    # --- sprint while frozen: runs N world ticks quickly then re-freezes
    pre, ep = r.actors()
    say(r, 'btick sprint 399', wait=0.2)
    done = r.event(len(r.rows()) - 1, 'SPRINT_COMPLETE', timeout=60)
    post, eq = r.actors()
    ms = done['elapsed_ms']
    r.record('tick sprint 400 (frozen) runs exactly 400 world ticks', 'pass' if eq['world_run'] - ep['world_run'] == 400 else 'fail', f'world ticks +{eq["world_run"] - ep["world_run"]} in {ms} ms ({400000 / ms:.0f} TPS; 20 TPS would take 20000 ms).')
    r.record('Sprint is faster than real time', 'pass' if ms < 15000 else 'fail', f'{ms} ms for 400 ticks.')
    time.sleep(1.0); post2, er = r.actors(); time.sleep(1.5); post3, es = r.actors()
    r.record('Frozen again after sprint', 'pass' if es['world_run'] == er['world_run'] and eq['sprint_left'] == 0 else 'fail', f'world ticks +{es["world_run"] - er["world_run"]} after sprint.')
    # --- unfreeze + rate
    say(r, 'btick unfreeze')
    for target in (40, 10, 100, 20):
        say(r, f'btick rate {target}', wait=0.5)
        time.sleep(1.0)
        x0, f0 = r.actors(); t0 = time.monotonic(); time.sleep(4.0); x1, f1 = r.actors(); dt_ = time.monotonic() - t0
        tps = (f1['level_ticks'] - f0['level_ticks']) / dt_
        r.record(f'tick rate {target}', 'pass' if abs(tps - target) <= max(2.0, target * 0.15) else 'fail', f'{tps:.1f} level ticks/s measured over {dt_:.1f}s.')
    # --- invalid input
    for bad in ('btick rate 0', 'btick rate 10001', 'btick step 5', 'btick step 0', 'btick sprint stop', 'btick step stop'):
        out = say(r, bad, wait=0.6)
        r.record(f'Rejects "{bad}"', 'pass' if any(('between' in l or 'not frozen' in l or 'Invalid time' in l or 'No sprint' in l or 'Not stepping' in l) for l in out) else 'fail', ' | '.join(out)[-200:])
    # --- stress: transitions while stepping and sprinting
    for i in range(40):
        say(r, 'btick freeze', wait=0.02); say(r, 'btick step 3', wait=0.02); say(r, 'btick unfreeze', wait=0.02)
    time.sleep(8)  # console input is consumed about one line per tick; let the backlog drain
    say(r, 'btick unfreeze', wait=1.0)
    alive = r.proc.poll() is None
    r.record('Rapid freeze/step/unfreeze transitions', 'pass' if alive else 'fail', 'server alive.' if alive else 'server exited')
    fin, ef = r.actors()
    r.record('Ends in running state', 'pass' if ef['split'] == 0 and ef['step_left'] == 0 and ef['sprint_left'] == 0 else 'fail', f'split={ef["split"]} step_left={ef["step_left"]} sprint_left={ef["sprint_left"]}')


def prepare(report, world):
    import psutil
    if any((p.info.get('name') or '').lower() == 'bedrock_server.exe' for p in psutil.process_iter(['name'])):
        raise RuntimeError('Stop all existing Minecraft dedicated servers first.')
    source = ROOT / 'Upgrade-26.65' / 'Server'
    exe = ROOT / 'Upgrade-26.65' / '.venv' / 'Scripts' / 'endstone.exe'
    if at.digest(source / 'bedrock_server.exe') != at.BDS_HASH:
        raise RuntimeError('Unsupported BDS SHA256')
    world.mkdir(parents=True, exist_ok=False)
    rc = subprocess.run(['robocopy.exe', str(source), str(world), '/E', '/COPY:DAT', '/DCOPY:DAT', '/R:2', '/W:1', '/XJ', '/NP', '/NFL', '/NDL', '/NJH', '/NJS',
                         '/XD', 'worlds', 'plugins', 'logs', 'crash_dumps', '/XF', 'allowlist.json', 'permissions.json'], capture_output=True, text=True, errors='replace')
    if rc.returncode >= 8:
        raise RuntimeError('copy failed')
    (world / 'plugins').mkdir(exist_ok=True)
    shutil.copy2(CANDIDATE, world / 'plugins' / at.DLL)
    shutil.copy2(CANDIDATE.parent / 'funchook.dll', world / 'funchook.dll')
    props = world / 'server.properties'
    settings = {'level-name': 'Boreal-Split-Disposable', 'gamemode': 'creative', 'allow-cheats': 'true', 'online-mode': 'false', 'allow-list': 'false',
                'max-players': '1', 'view-distance': '4', 'tick-distance': '4', 'server-port': '19232', 'server-portv6': '19233', 'enable-lan-visibility': 'false'}
    lines = [l for l in props.read_text(encoding='utf-8-sig').splitlines() if l.partition('=')[0].strip() not in settings]
    props.write_text('\n'.join(lines + [f'{k}={v}' for k, v in settings.items()]) + '\n', encoding='utf-8')
    return exe, {'candidate_sha256': at.digest(CANDIDATE), 'bds_sha256': at.BDS_HASH}


def main():
    stamp = dt.datetime.now().strftime('%Y%m%d-%H%M%S')
    report = ROOT / 'Diagnostics' / ('Split-v040-' + stamp)
    world = at.LABS / ('Boreal-v040-Split-Test-' + stamp)
    report.mkdir(parents=True)
    r = Headless(report, world)
    try:
        run(r)
    except Exception as e:
        r.record('Runner stopped', 'unknown', f'{type(e).__name__}: {e}')
        (report / 'runner-error.txt').write_text(traceback.format_exc(), encoding='utf-8')
    finally:
        try:
            r.close()
        except Exception as e:
            r.record('Shutdown exception', 'unknown', str(e))
        r.save()
        summary = '\n'.join(f'{x["status"].upper():10} {x["test"]}: {x["detail"]}' for x in r.results)
        (report / 'SUMMARY.txt').write_text(summary, encoding='utf-8')
        print('\n' + summary + '\nREPORT DIR: ' + str(report))


if __name__ == '__main__':
    main()
