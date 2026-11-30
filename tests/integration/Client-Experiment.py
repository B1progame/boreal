"""Find which ECS system flies projectiles while the world is frozen.
Frozen + entity system A running (phase 0) + a range of systems skipped (/btick skiprange lo hi): bisect on the id range using a
thrown snowball (must spawn AND stay still), then verify the single culprit with sustained walking. Real client, F8 once."""
import datetime as dt, importlib.util, time, traceback
from pathlib import Path
ROOT = Path(r'D:\Game\Boreal-Server')
spec = importlib.util.spec_from_file_location('clienttest', ROOT / 'Auto-Test' / 'Client-Test.py')
ct = importlib.util.module_from_spec(spec); spec.loader.exec_module(ct)
at = ct.at; PLAYER = ct.PLAYER


def experiment(r):
    exe, r.meta = ct.prepare(r.report, r.world); r.save(); r.start(exe)
    spec2 = importlib.util.spec_from_file_location('ci', ROOT / 'Auto-Test' / 'Client-Input.py')
    mod = importlib.util.module_from_spec(spec2); spec2.loader.exec_module(mod)
    driver = mod.Driver(r.report / 'client-input.txt')
    x, y, z = r.setup_arena()
    r.send(f'tell {PLAYER} Experiment ready. Press F8 once in Minecraft.')
    print('\nPress F8 once IN MINECRAFT. Do not touch anything afterwards (about 4 minutes).', flush=True)
    driver.arm(lambda: r.proc.poll() is None)
    r.vanilla_batch([f'fill {x-2} {y} {z-2} {x+2} {y} {z+30} stone', f'fill {x-2} {y+1} {z-2} {x+2} {y+3} {z+30} air'])

    idx = len(r.rows()); r.send('btick systems')
    row = r.event(idx, 'SYSTEMS_LIST')
    ids = sorted(int(p.split(':')[0]) for p in row['text'].split('ids=')[1].split(' ')[0].split(',') if p)
    r.record('System ids seen', 'observed', f'{len(ids)} systems, id range {ids[0]}..{ids[-1]}')

    def prepare(phase=0, lo=0, hi=1):
        r.btick('unfreeze'); r.btick('phase -1'); r.btick('skipclear'); r.btick('rate 20')
        r.vanilla_batch([f'clear {PLAYER}', f'tp {PLAYER} {x+.5} {y+1} {z+.5} 0 -35', f'replaceitem entity {PLAYER} slot.hotbar 0 minecraft:snowball 16'])
        driver.wait(1.8); driver.key(0x31); driver.wait(.4)
        r.btick('freeze'); r.btick(f'phase {phase}')
        if hi > lo: r.btick(f'skiprange {lo} {hi}')

    def throw():
        old = r.actor_probe(); driver.mouse('right', .12); driver.wait(.4)
        first = r.actor_probe(); driver.wait(.8); second = r.actor_probe()
        types = {'snowball'}
        new = at.new_actor_ids(old, first + second, types)
        mv = at.new_actor_motion(old, first, second, types)
        disp = max(mv.values()) if mv else None
        return ('blocked' if not new else 'frozen' if (disp is not None and disp < 0.02) else 'moved'), disp

    cache = {}
    def test(lo, hi):
        if (lo, hi) in cache: return cache[(lo, hi)]
        try:
            prepare(0, lo, hi); driver.wait(.6); res = throw()
        finally:
            if r.proc.poll() is None:
                r.btick('skipclear'); r.btick('phase -1'); r.btick('unfreeze'); r.send('kill @e[type=snowball]')
        r.record(f'skip ids [{lo},{hi})', 'observed', f'snowball: {res[0]} (displacement {res[1]})')
        cache[(lo, hi)] = res[0]; return res[0]

    base = test(0, 0)
    r.record('Control: A fully run, nothing skipped', 'observed', f'snowball {base} (expected moved)')
    allskip = test(ids[0], ids[-1] + 1)
    r.record('Control: every system skipped', 'observed', f'snowball {allskip}')

    def find(lo, hi):
        if hi - lo == 1: return lo
        mid = (lo + hi) // 2
        if test(lo, mid) == 'frozen': return find(lo, mid)
        if test(mid, hi) == 'frozen': return find(mid, hi)
        return None

    culprit = find(ids[0], ids[-1] + 1)
    if culprit is None:
        r.record('Culprit search', 'unknown', 'No single half freezes the snowball: several systems or item use is involved. See the skip-range rows.'); return
    r.record('Culprit system id', 'observed', f'system {culprit} (skipping only it: {test(culprit, culprit + 1)})')
    # verification: walking works and snowball stays frozen with only this system skipped
    try:
        prepare(0, culprit, culprit + 1); driver.wait(3.0)
        before = r.probe(); driver.key(0x57, 1.2); driver.wait(.4); after = r.probe()
        dist = at.horizontal_distance(before, after)
        res = throw()
        r.record(f'Verify: skip only system {culprit}', 'pass' if dist > 4.5 and res[0] == 'frozen' else 'fail',
                 f'walked {dist:.2f} blocks 3s after freeze (normal 5.2); snowball {res[0]} (displacement {res[1]})')
    finally:
        if r.proc.poll() is None:
            r.btick('skipclear'); r.btick('phase -1'); r.btick('unfreeze')


def main():
    stamp = dt.datetime.now().strftime('%Y%m%d-%H%M%S')
    report = ROOT / 'Diagnostics' / ('Client-Exp-' + stamp); report.mkdir(parents=True)
    r = ct.Client(report, ct.at.LABS / ('Boreal-v040-ClientExp-' + stamp))
    try: experiment(r)
    except (Exception, KeyboardInterrupt) as e:
        r.record('Runner stopped', 'unknown', f'{type(e).__name__}: {e}'); traceback.print_exc()
    finally:
        try: r.close()
        except Exception: pass
        r.save(); s = '\n'.join(f'{x["status"].upper():9} {x["test"]}: {x["detail"]}' for x in r.results)
        (report / 'SUMMARY.txt').write_text(s, encoding='utf-8'); print('\n' + s + '\nREPORT DIR: ' + str(report))
if __name__ == '__main__': main()
