"""Redstone visibility while frozen: press a button / step on a pressure plate, then step tick by tick and watch every change.

Device powers the stone tile under/behind it; two redstone lamps touch that tile. For each device and for 'running' and 'frozen' the test records
lamp state (lit or not), the device state and when the device releases, immediately after the action and after every /btick step.
Needs the real client (F8 once). Judged from authoritative block states, not from input delivery. Java reference behaviour:
  * frozen: pressing a button or stepping on a plate powers the circuit at once (neighbour updates are immediate), scheduled ticks
    (button release after 20 ticks, plate release check) only advance with /btick step.
"""
import datetime as dt
import importlib.util
import time
import traceback
import zipfile
from pathlib import Path

ROOT = Path(r'D:\Game\Boreal-Server')
spec = importlib.util.spec_from_file_location('clienttest', Path(__file__).with_name('Client-Test.py'))
ct = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ct)
at = ct.at
PLAYER = ct.PLAYER
(ROOT / 'Diagnostics').mkdir(exist_ok=True)


def lit(rows):
    return [at.kind_type(r) for r in rows]


class RS(ct.Client):
    def snap(self, x, y, z, dev):
        l1 = self.block_probe(x + 1, y, z + 2)
        l2 = self.block_probe(x - 1, y, z + 2)
        d = self.block_probe(x, y + 1, z + 2)
        return dict(lamp_a=at.kind_type(l1), lamp_b=at.kind_type(l2), device=at.kind_type(d), device_rid=d.get('runtime_id'))

    def scenario(self, driver, mod, x, y, z, device, mode):
        self.btick('unfreeze'); self.btick('rate 20'); self.btick('debug start')
        blk = 'stone_button ["facing_direction"=1]' if device == 'button' else 'stone_pressure_plate'
        cmds = [f'clear {PLAYER}', f'fill {x-2} {y+1} {z-1} {x+2} {y+3} {z+6} air', f'setblock {x} {y} {z+2} stone',
                f'setblock {x+1} {y} {z+2} redstone_lamp', f'setblock {x-1} {y} {z+2} redstone_lamp', f'setblock {x} {y+1} {z+2} {blk}',
                f'tp {PLAYER} {x+.5} {y+1} {z+.5} 0 {getattr(self, "btn_pitch", 38) if device == "button" else 0}']
        self.vanilla_batch(cmds)
        driver.wait(2.0)
        pre = self.snap(x, y, z, device)
        if pre['lamp_a'] != 'redstone_lamp' or pre['lamp_b'] != 'redstone_lamp':
            raise RuntimeError(f'setup failed: lamps not unlit before the action: {pre}')
        if mode == 'frozen':
            self.btick('freeze'); driver.wait(0.6)
        start = self.probe()
        if device == 'button':
            driver.mouse('right', .12)
        else:
            driver.key(0x57, .45)
        driver.wait(.4)
        seq = [('after action', self.snap(x, y, z, device))]
        if mode == 'frozen':
            for k in range(1, 7):
                self.btick('step 1'); driver.wait(.3)
                seq.append((f'step {k}', self.snap(x, y, z, device)))
        else:
            driver.wait(0.5)
            seq.append(('+0.5 s', self.snap(x, y, z, device)))
        if device == 'plate':
            driver.key(0x53, .6)  # walk off the plate
            driver.wait(.3)
            seq.append(('walked off', self.snap(x, y, z, device)))
        if mode == 'frozen':
            self.btick('step 30'); driver.wait(2.0)
            seq.append(('step 30 more', self.snap(x, y, z, device)))
            self.btick('unfreeze')
        else:
            driver.wait(2.5)
            seq.append(('+2.5 s', self.snap(x, y, z, device)))
        for label, s in seq:
            self.record(f'{device} / {mode} / {label}', 'observed', f'lamps {s["lamp_a"]},{s["lamp_b"]}; device {s["device"]} rid={s["device_rid"]}', **s)
        first = seq[0][1]
        on_now = first['lamp_a'] == 'lit_redstone_lamp' and first['lamp_b'] == 'lit_redstone_lamp'
        became_on_at = next((l for l, s in seq if s['lamp_a'] == 'lit_redstone_lamp'), None)
        self.record(f'{device} / {mode} / summary', 'observed', f'lamps lit right after the action: {on_now}; first lit at: {became_on_at}; final: {seq[-1][1]["lamp_a"]}')
        return seq

    def calibrate_button(self, driver, x, y, z):
        """Eye height is 1.62 above the feet and the button is 2.0 blocks away and about 0.06 above the stone,
        so the exact aim is atan(1.56 / 2.0) = 38 degrees. Try that and neighbours until the button really gets pressed."""
        for pitch in (38, 40, 36, 42, 34, 44, 46, 32):
            self.btn_pitch = pitch
            self.btick('unfreeze'); self.btick('rate 20')
            self.vanilla_batch([f'fill {x-2} {y+1} {z-1} {x+2} {y+3} {z+6} air', f'setblock {x} {y} {z+2} stone', f'setblock {x+1} {y} {z+2} redstone_lamp',
                                f'setblock {x-1} {y} {z+2} redstone_lamp', f'setblock {x} {y+1} {z+2} stone_button ["facing_direction"=1]',
                                f'tp {PLAYER} {x+.5} {y+1} {z+.5} 0 {pitch}'])
            driver.wait(1.5)
            driver.mouse('right', .12); driver.wait(.7)
            s = self.snap(x, y, z, 'button')
            ok = s['lamp_a'] == 'lit_redstone_lamp'
            self.record(f'button aim calibration pitch {pitch}', 'observed', f'lamps {s["lamp_a"]},{s["lamp_b"]}; device {s["device"]}')
            driver.wait(1.5)  # let the button release (20 ticks)
            if ok:
                self.record('button aim calibration', 'pass', f'pitch {pitch} presses the button')
                return True
        self.record('button aim calibration', 'unknown', 'no pitch pressed the button: check that the crosshair is on the button')
        return False

    def run_all(self):
        spec2 = importlib.util.spec_from_file_location('ci', Path(__file__).with_name('Client-Input.py'))
        mod = importlib.util.module_from_spec(spec2); spec2.loader.exec_module(mod)
        driver = mod.Driver(self.report / 'client-input.txt')
        x, y, z = self.setup_arena()
        self.send(f'tell {PLAYER} Redstone test ready. Press F8 once in Minecraft.')
        print('\nPress F8 once IN MINECRAFT. Do not touch anything afterwards (about 3 minutes).', flush=True)
        try:
            driver.arm(lambda: self.proc.poll() is None)
        except mod.FocusLost as e:
            self.record('Automatic client controls', 'not tested', str(e)); return
        self.calibrate_button(driver, x, y, z)
        for device in ('button', 'plate'):
            for mode in ('running', 'frozen'):
                try:
                    self.scenario(driver, mod, x, y, z, device, mode)
                except mod.FocusLost as e:
                    self.record(f'{device} / {mode}', 'unknown', str(e)); return
                except (TimeoutError, RuntimeError) as e:
                    self.record(f'{device} / {mode}', 'unknown', str(e))


def main():
    stamp = dt.datetime.now().strftime('%Y%m%d-%H%M%S')
    report = ROOT / 'Diagnostics' / ('Redstone-' + stamp)
    report.mkdir(parents=True)
    r = RS(report, at.LABS / ('Boreal-Redstone-' + stamp))
    try:
        exe, r.meta = ct.prepare(report, r.world)
        r.save(); r.start(exe); r.run_all()
    except (Exception, KeyboardInterrupt) as e:
        r.record('Runner stopped', 'unknown', f'{type(e).__name__}: {e}')
        traceback.print_exc()
    finally:
        try: r.close()
        except Exception: pass
        r.save()
        s = '\n'.join(f'{x["status"].upper():9} {x["test"]}: {x["detail"]}' for x in r.results)
        (report / 'SUMMARY.txt').write_text(s, encoding='utf-8')
        print('\n' + s + '\nREPORT DIR: ' + str(report))


if __name__ == '__main__':
    main()
