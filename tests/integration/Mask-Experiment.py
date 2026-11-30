"""Does letting the two entity-system ticks run while frozen (mask 24) leave mobs/tnt/projectiles suspended?
Server-only. Compares mask 0 vs mask 24 on a zombie, a cow, TNT (fuse), an xp orb and a snowball."""
import importlib.util, sys, time
from pathlib import Path
ROOT = Path(r'D:\Game\Boreal-Server')
spec = importlib.util.spec_from_file_location('splittest', ROOT / 'Auto-Test' / 'Split-Test.py')
st = importlib.util.module_from_spec(spec); spec.loader.exec_module(st)
TYPES = ['zombie', 'cow', 'tnt', 'xp_orb', 'snowball', 'arrow']

def experiment(r):
    exe, r.meta = st.prepare(r.report, r.world)
    r.start_headless(exe)
    r.send('tickingarea add circle 0 100 0 2 boreal_t'); r.send('gamerule domobspawning false')
    for _ in range(40):
        out = st.say(r, 'summon minecraft:snowball 0.5 190 0.5', wait=1.0)
        if not any('Unable' in l for l in out): break
    time.sleep(6)
    for mask in (0, 24):
        st.say(r, 'btick unfreeze'); time.sleep(1)
        st.say(r, 'btick freeze'); st.say(r, f'btick allow {mask}', wait=0.3)
        for k, t in enumerate(TYPES):
            r.send(f'summon minecraft:{t} {-20 + 8 * k}.5 150 0.5')
        time.sleep(2.0)
        a, da = r.actors(); time.sleep(6.0); b, db = r.actors()
        for i, v in a.items():
            if i in b and v['type'].split(':')[1] in TYPES:
                mv = abs(b[i]['y'] - v['y']) + abs(b[i]['x'] - v['x']) + abs(b[i]['z'] - v['z'])
                r.record(f'mask {mask}: {v["type"]}', 'observed', f'moved {mv:.3f} in 6s frozen')
        gone = [v['type'] for i, v in a.items() if i not in b and v['type'].split(':')[1] in TYPES]
        r.record(f'mask {mask}: removed/exploded', 'observed', str(gone))
        r.send('kill @e[type=!player]'); time.sleep(1)
    st.say(r, 'btick allow 0'); st.say(r, 'btick unfreeze')

def main():
    import datetime as dt, traceback
    stamp = dt.datetime.now().strftime('%Y%m%d-%H%M%S')
    report = ROOT / 'Diagnostics' / ('Mask-Exp-' + stamp); report.mkdir(parents=True)
    r = st.Headless(report, st.at.LABS / ('Boreal-v040-MaskExp-' + stamp))
    try: experiment(r)
    except Exception as e: traceback.print_exc()
    finally:
        r.close(); print('\n'.join(f'{x["status"].upper():9} {x["test"]}: {x["detail"]}' for x in r.results))
if __name__ == '__main__': main()
