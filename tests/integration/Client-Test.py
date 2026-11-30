"""Boreal v0.4.0 real-client regression for the Java-style world freeze (/btick).

You only: start this (Start-Client-Test.bat), join 127.0.0.1:19132 as the account set in BOREAL_TEST_PLAYER, keep Minecraft focused,
press F8 once. Everything else is automatic. Escape cancels; Alt-Tab pauses until F8.

Every case runs twice, 'running' (positive control) and 'frozen' (/btick freeze), and is judged from
authoritative server state (events, block state, actor snapshots, tick counters), never from input delivery.
"""
import datetime as dt
import importlib.util
import shutil
import subprocess
import sys
import time
import traceback
import zipfile
from pathlib import Path

ROOT = Path(r'D:\Game\Boreal-Server')
spec = importlib.util.spec_from_file_location('autotest', ROOT / 'Auto-Test' / 'Auto-Test.py')
at = importlib.util.module_from_spec(spec)
spec.loader.exec_module(at)
at.VERSION = '0.4.0'
CANDIDATE = ROOT / 'Diagnostics-v040' / at.DLL
PLAYER = at.PLAYER
d = at.delta


class Client(at.Runner):
    def frozen_ok(self, before, after):
        # Frozen means: the world did not run, but the server tick (player pipeline) kept going.
        return after['world_run'] == before['world_run'] and after['level_ticks'] - before['level_ticks'] >= 5

    def trial(self, driver, x, y, z, label, item, pitch, target_type, target, mode, attempt):
        frozen = mode == 'frozen'
        driver.check()
        self.btick('unfreeze'); self.btick('rate 20'); self.btick('debug start')
        self.send(f'tell {PLAYER} Auto-test: {label} / {mode.upper()}. No manual input needed.')
        cmds = [f'fill {x-1} {y+1} {z-1} {x+1} {y+3} {z+4} air', f'clear {PLAYER}', f'tp {PLAYER} {x+.5} {y+1} {z+.5} 0 {pitch}']
        if label == 'Block placement': cmds.insert(1, f'setblock {x} {y+2} {z+3} stone')
        if target_type == 'stone': cmds.insert(1, f'setblock {x} {y+1} {z+2} stone')
        if target_type == 'lever': cmds.insert(1, f'setblock {x} {y+1} {z+2} lever ["lever_direction"="up_north_south"]')
        if item: cmds.append(f'replaceitem entity {PLAYER} slot.hotbar 0 minecraft:{item} {64 if item in ("stone", "snowball", "ender_pearl") else 1}')
        if label == 'Bow': cmds.append(f'give {PLAYER} arrow 64')
        replies = self.vanilla_batch(cmds)
        driver.wait(1.0)
        self.probe()
        driver.key(0x31); driver.wait(.65)
        p = self.probe()
        if p.get('loaded') != 1 or p.get('nearby', 0) < 9 or at.distance(p, {'x': x+.5, 'y': y+1, 'z': z+.5}) > 1 or abs(p.get('pitch', 999) - pitch) > 6:
            raise RuntimeError('Initial location, aim or loaded chunk verification failed.')
        block = self.block_probe(*target) if target_type else None
        if block and at.kind_type(block) != target_type: raise RuntimeError('Test block preparation failed.')
        if label == 'Block placement' and any(at.kind_type(self.block_probe(x, y+2, z+i)) != 'air' for i in (0, 1, 2)):
            raise RuntimeError('Placement ray obstructed after cleanup.')
        if frozen: self.btick('freeze'); driver.wait(.5)
        driver.check(); before = self.probe()
        old = self.actor_probe() if label in at.PROJECTILES else []
        start = len(self.rows()); driver.note(f'case={label} mode={mode} attempt={attempt}')
        if label == 'Movement': driver.key(0x57, .65)
        elif label == 'Chunk crossing (loaded path)': driver.key(0x57, 4.7)
        elif label == 'Block breaking': driver.mouse('left', .4)
        elif label in ('Bow', 'Trident'): driver.mouse('right', 1.5)
        elif label == 'Block placement': driver.mouse('right', .25)
        else: driver.mouse('right', .12)
        driver.wait(.35)
        post = self.probe(); block_after = self.block_probe(*target) if block else None
        first = self.actor_probe() if label in at.PROJECTILES else []
        driver.wait(.65)
        second = self.actor_probe() if label in at.PROJECTILES else []
        after = self.probe(); rows = self.rows()[start:]
        events = at.event_counts(rows)
        valid = (before.get('loaded') == after.get('loaded') == 1 and d(before, after, 'detail_skipped') == 0 and before.get('split') == after.get('split') == int(frozen))
        if frozen and not self.frozen_ok(before, after): raise RuntimeError('World ran (or server tick stalled) during freeze; stopping client regression.')
        if label == 'Movement': ok = at.distance(before, after) > .35
        elif label == 'Chunk crossing (loaded path)': ok = (before['cx'], before['cz']) != (after['cx'], after['cz'])
        elif label == 'Block placement':
            ok = at.kind_type(block_after) == 'stone'
            clicked = at.first_block_click(rows)
            if clicked is not None and clicked != (x, y+2, z+3): valid = False
        elif label == 'Block breaking': ok = at.kind_type(block_after) == 'air'
        elif label == 'Lever': ok = block.get('runtime_id') != block_after.get('runtime_id')
        else:
            types = {t.removeprefix('minecraft:') for t in at.PROJECTILES[label]}
            ok = events.get(label, 0) > 0 and (not frozen or bool(at.new_actor_ids(old, first + second, types)))
        types = {t.removeprefix('minecraft:') for t in at.PROJECTILES.get(label, set())}
        motion = at.new_actor_motion(old, first, second, types) if label in at.PROJECTILES else {}
        result = dict(mode=mode, attempt=attempt, valid=valid, success=ok, before=before, after=after, block_after=block_after, events=dict(events),
                      actor_motion=motion, packets=at.packet_deltas(before, after), setup_replies=replies)
        if frozen and label in at.PROJECTILES and ok and motion:
            # Java semantics: step must advance exactly the held projectile, then it must stay put again.
            snap0 = self.actor_probe(); self.btick('step 20'); driver.wait(1.6); snap1 = self.actor_probe()
            m = at.new_actor_motion(old, snap0, snap1, types)
            result['step_motion'] = m
            self.record(label + ' / frozen / step 20 advances it', 'pass' if m and max(m.values()) > .5 else 'fail', f'Max displacement after /btick step 20: {max(m.values()) if m else None}.')
        if frozen:
            idx = len(self.rows()); self.btick('unfreeze'); driver.wait(1.0); resumed = self.probe()
            result['resume'] = dict(before=after, after=resumed, events=dict(at.event_counts(self.rows()[idx:])))
        self.record(f'{label} / {mode} / attempt {attempt}', 'observed' if valid else 'unknown', f'success evidence={ok}; complete measurement={valid}; events={dict(events)}; packets={result["packets"]}.', **result)
        return result

    def run_trial(self, driver, mod, *a):
        for retry in range(3):
            try: return self.trial(driver, *a)
            except mod.Cancelled: raise
            except mod.FocusLost as e:
                if retry == 2: raise
                self.record(a[3] + ' / input interrupted', 'observed', str(e))
                self.btick('unfreeze'); self.btick('rate 20')
                self.send(f'tell {PLAYER} Test paused. Return to the game and press F8 to retry. Escape cancels.')
                print('INPUT PAUSED: return to Minecraft and press F8; Escape cancels.', flush=True)
                driver.arm(lambda: self.proc.poll() is None, timeout=180)

    def walking(self, driver, mod, x, y, z):
        self.vanilla_batch([f'fill {x-2} {y} {z-2} {x+2} {y} {z+30} stone', f'fill {x-2} {y+1} {z-2} {x+2} {y+3} {z+30} air'])
        baseline = None
        for label, setup, expected in (('running 20 TPS', [], 1.0), ('frozen', ['freeze'], 1.0), ('rate 40', ['rate 40'], 2.0), ('rate 10', ['rate 10'], 0.5)):
            self.btick('unfreeze'); self.btick('rate 20'); self.btick('playerscale on')
            self.vanilla_batch([f'tp {PLAYER} {x+.5} {y+1} {z+.5} 0 0']); driver.wait(1.0)
            for s in setup: self.btick(s)
            driver.wait(1.0)
            for n in range(3):
                before = self.probe(); driver.key(0x57, 1.2); driver.wait(.4); after = self.probe()
                dist = at.horizontal_distance(before, after)
                if label == 'running 20 TPS' and dist > .5: baseline = dist if baseline is None else (baseline + dist) / 2
                status, ratio = at.rate_verdict(baseline or 0, dist, expected) if label != 'running 20 TPS' else ('observed', None)
                extra = '' if ratio is None else f' ratio={ratio:.2f} (expected {expected})'
                self.record(f'Walking / {label} / {n+1}', status, f'{dist:.3f} blocks;{extra} tx_correct delta={after["tx_correct"]-before["tx_correct"]} (position corrections).', before=before, after=after)
            self.vanilla_batch([f'tp {PLAYER} {x+.5} {y+1} {z+.5} 0 0'])
        self.btick('unfreeze'); self.btick('rate 20')

    def throw_after_walk(self, driver, mod, x, y, z):
        """Frozen: walk ~5 blocks, throw a snowball; it must appear at the player's NEW position, not the old one."""
        self.btick('unfreeze'); self.btick('rate 20')
        self.vanilla_batch([f'clear {PLAYER}', f'tp {PLAYER} {x+.5} {y+1} {z+.5} 0 -35', f'replaceitem entity {PLAYER} slot.hotbar 0 minecraft:snowball 16'])
        driver.wait(1.5); driver.key(0x31); driver.wait(.5)
        self.btick('freeze'); driver.wait(1.0)
        start = self.probe(); driver.key(0x57, 1.2); driver.wait(.4)
        old = self.actor_probe(); here = self.probe()
        driver.mouse('right', .12); driver.wait(.5)
        snaps = self.actor_probe(); later = self.probe()
        new = [r for r in snaps if r['id'] not in {o['id'] for o in old} and at.kind_type(r) == 'snowball']
        if not new:
            self.record('Frozen: throw after walking', 'unknown', 'No new snowball seen.'); self.btick('unfreeze'); return
        sn = new[0]
        to_new = at.horizontal_distance(sn, here); to_old = at.horizontal_distance(sn, start)
        ok = to_new < 3.0 and to_old > 3.0 and at.horizontal_distance(here, start) > 3.0
        self.record('Frozen: throw after walking', 'pass' if ok else 'fail',
                    f'Player moved {at.horizontal_distance(here, start):.2f} blocks; snowball spawned {to_new:.2f} from the new position and {to_old:.2f} from the old one.')
        self.btick('unfreeze')

    def run_all(self):
        spec2 = importlib.util.spec_from_file_location('ci', ROOT / 'Auto-Test' / 'Client-Input.py')
        mod = importlib.util.module_from_spec(spec2); spec2.loader.exec_module(mod)
        driver = mod.Driver(self.report / 'client-input.txt')
        x, y, z = self.setup_arena()
        self.send(f'tell {PLAYER} Automation ready. Close menus, stay in game, press F8 once. Escape cancels.')
        print('\nPress F8 once IN MINECRAFT. Then do not touch mouse/keyboard. Escape cancels.', flush=True)
        try: driver.arm(lambda: self.proc.poll() is None)
        except mod.FocusLost as e:
            self.record('Automatic client controls', 'not tested', str(e)); return
        self.record('Automatic client controls', 'observed', 'F8 authorised input to a verified foreground Minecraft process.')
        cases = [('Movement', None, 0, None), ('Chunk crossing (loaded path)', None, 0, None), ('Block placement', 'stone', 3, 'air'), ('Block breaking', 'stone', 29, 'stone'),
                 ('Lever', 'stone', 31, 'lever'), ('Bow', 'bow', -35, None), ('Trident', 'trident', -35, None), ('Snowball', 'snowball', -35, None), ('Ender pearl', 'ender_pearl', -35, None)]
        self.vanilla_batch([f'fill {x-2} {y} {z-2} {x+2} {y} {z+30} stone', f'fill {x-2} {y+1} {z-2} {x+2} {y+3} {z+30} air'])
        for label, item, pitch, target_type in cases:
            target = (x, y+2, z+2) if label == 'Block placement' else (x, y+1, z+2)
            try:
                res = {}
                for mode in ('running', 'frozen'):
                    attempts = 3 if mode == 'running' else 3  # frozen is retried too, so a one-off missed input is not reported as a freeze bug; every attempt is kept in the report
                    for attempt in range(1, attempts+1):
                        res[mode] = self.run_trial(driver, mod, x, y, z, label, item, pitch, target_type, target, mode, attempt)
                        if res[mode]['valid'] and res[mode]['success']: break
                st, detail = at.verdict(res['running']['success'], res['frozen']['success'], res['running']['valid'] and res['frozen']['valid'], 'Running versus frozen authoritative result')
                self.record(label + ' / frozen regression', st, detail)
                if label in at.PROJECTILES and res['frozen']['success']:
                    mv = res['frozen']['actor_motion']
                    self.record(label + ' / frozen: projectile stays suspended', 'pass' if mv and max(mv.values()) <= .02 else 'unknown' if not mv else 'fail',
                                f'Max displacement of the new projectile between snapshots while frozen: {max(mv.values()) if mv else None}.')
            except mod.FocusLost as e:
                self.record('Client automation interrupted', 'unknown', str(e)); return
            except (TimeoutError, RuntimeError) as e:
                self.record(label + ' / case incomplete', 'unknown', str(e))
                if 'World ran' in str(e) or self.proc.poll() is not None: raise
        self.walking(driver, mod, x, y, z)
        self.throw_after_walk(driver, mod, x, y, z)
        self.record('Boss bar / chest UI / chunk rendering', 'not tested', 'Visual only. Run /btick step 200 and /btick sprint 400 yourself and look for the boss bar.')
        self.send(f'tell {PLAYER} Automated client controls finished. You may leave the game.')


def prepare(report, world):
    import psutil
    if any((p.info.get('name') or '').lower() == 'bedrock_server.exe' for p in psutil.process_iter(['name'])):
        raise RuntimeError('Stop all existing Minecraft dedicated servers first.')
    source = ROOT / 'Upgrade-26.65' / 'Server'
    exe = ROOT / 'Upgrade-26.65' / '.venv' / 'Scripts' / 'endstone.exe'
    if at.digest(source / 'bedrock_server.exe') != at.BDS_HASH: raise RuntimeError('Unsupported BDS SHA256')
    world.mkdir(parents=True, exist_ok=False)
    rc = subprocess.run(['robocopy.exe', str(source), str(world), '/E', '/COPY:DAT', '/DCOPY:DAT', '/R:2', '/W:1', '/XJ', '/NP', '/NFL', '/NDL', '/NJH', '/NJS',
                         '/XD', 'worlds', 'plugins', 'logs', 'crash_dumps', '/XF', 'allowlist.json', 'permissions.json'], capture_output=True, text=True, errors='replace')
    if rc.returncode >= 8: raise RuntimeError('copy failed')
    (world / 'plugins').mkdir(exist_ok=True)
    shutil.copy2(CANDIDATE, world / 'plugins' / at.DLL); shutil.copy2(CANDIDATE.parent / 'funchook.dll', world / 'funchook.dll')
    props = world / 'server.properties'
    settings = {'server-name': 'Boreal Client Test', 'level-name': 'Boreal-Client-Disposable', 'gamemode': 'creative', 'difficulty': 'easy', 'allow-cheats': 'true', 'online-mode': 'true',
                'allow-list': 'true', 'max-players': '1', 'view-distance': '16', 'tick-distance': '4', 'server-port': '19132', 'server-portv6': '19133', 'content-log-console-output-enabled': 'true'}
    lines = [l for l in props.read_text(encoding='utf-8-sig').splitlines() if l.partition('=')[0].strip() not in set(settings) | {'server-ip', 'server-udp-ports'}]
    props.write_text('\n'.join(lines + [f'{k}={v}' for k, v in settings.items()]) + '\n', encoding='utf-8')
    return exe, {'candidate_sha256': at.digest(CANDIDATE), 'bds_sha256': at.BDS_HASH, 'player': PLAYER}


def main():
    stamp = dt.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    report = ROOT / 'Diagnostics' / ('Client-v040-' + stamp)
    world = at.LABS / ('Boreal-v040-Client-Test-' + stamp)
    report.mkdir(parents=True)
    r = Client(report, world)
    try:
        exe, r.meta = prepare(report, world)
        r.save(); r.start(exe); r.run_all()
    except (Exception, KeyboardInterrupt) as e:
        r.record('Runner stopped', 'unknown', f'{type(e).__name__}: {e}')
        (report / 'runner-error.txt').write_text(traceback.format_exc(), encoding='utf-8')
    finally:
        try: r.close()
        except Exception as e: r.record('Shutdown exception', 'unknown', str(e))
        r.save()
        summary = 'Boreal 0.4.0 client test\n' + '\n'.join(f'{x["status"].upper():10} {x["test"]}: {x["detail"]}' for x in r.results)
        (report / 'SUMMARY.txt').write_text(summary, encoding='utf-8')
        archive = Path.home() / 'Downloads' / ('Boreal-Auto-Report-' + stamp + '.zip')
        with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as z:
            for p in report.iterdir():
                if p.is_file(): z.write(p, p.name)
        print('\n' + summary + '\n\nREPORT: ' + str(archive), flush=True)


if __name__ == '__main__':
    main()
