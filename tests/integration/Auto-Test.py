"""Boreal v0.3.0 automated regression runner. Windows, existing Endstone venv."""
import collections
import datetime as dt
import hashlib
import importlib.metadata
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import zipfile

ROOT = Path(r'D:\Game\Boreal-Server')
LABS = Path(r'D:\Game\Boreal-Lab-Tests')
VERSION = '0.3.0'
RUNNER_VERSION = '1.5-focus-recovery'
BDS_HASH = '1DD638CA380B1F30156A814E7BF568932F04F977B504601817961F782609DC4E'
PLAYER = os.environ.get('BOREAL_TEST_PLAYER', 'YourGamertag')  # set BOREAL_TEST_PLAYER to the account that joins the test server
DLL = 'endstone_boreal_tick_preview.dll'
ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')
KV = re.compile(r'\b([a-z_]+)=([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)(?=\s|$)')
LINE = re.compile(r'^(\d+)\s+(\S+)(?:\s+(.*))?$')


def digest(path):
    with open(path, 'rb') as f:
        h = hashlib.sha256()
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest().upper()


def parse_trace(text):
    rows = []
    for line in text.splitlines():
        m = LINE.match(line)
        if m:
            rows.append({'ms': int(m[1]), 'kind': m[2], 'text': m[3] or '',
                         **{k: float(v) if any(c in v for c in '.eE') else int(v) for k, v in KV.findall(m[3] or '')}})
    return rows


def delta(a, b, field):
    return b[field] - a[field]


def check_exact(start, end, after, n):
    return (end.get('requested') == n and end.get('remaining') == 0
            and end.get('outstanding') == 0 and end.get('failed') == 0
            and delta(start, end, 'callbacks') == n and delta(start, end, 'sim_out') == n
            and delta(end, after, 'callbacks') == 0 and delta(end, after, 'sim_out') == 0
            and after.get('frozen') == 1 and after.get('sprint') == 0)


PROJECTILES = {
    'Bow': {'minecraft:arrow'},
    'Trident': {'minecraft:thrown_trident', 'minecraft:trident'},
    'Snowball': {'minecraft:snowball'},
    'Ender pearl': {'minecraft:ender_pearl', 'minecraft:thrown_ender_pearl'},
}

def event_counts(rows):
    counts = collections.Counter()
    for r in rows:
        if r.get('cancelled') != 0:
            continue
        if r['kind'] == 'SPAWN_EVENT':
            m = re.search(r'\btype=([^\s]+)',r['text'])
            if m:
                for name, types in PROJECTILES.items():
                    if m[1] in types: counts[name] += 1
        elif r['kind'] == 'BLOCK_PLACE': counts['Block placement'] += 1
        elif r['kind'] == 'BLOCK_BREAK': counts['Block breaking'] += 1
    return counts


def compare_event(name, baseline, frozen, attempted, loaded, skipped):
    if not attempted:
        return 'not tested', 'Client round skipped or incomplete.'
    if skipped:
        return 'unknown', 'Detailed trace events were skipped; absence is inconclusive.'
    if not loaded:
        return 'unknown', 'Player chunk was not verified loaded at both endpoints.'
    if frozen.get(name,0):
        return 'observed', f'{frozen[name]} uncancelled event(s) during freeze. Rendering, placement persistence and motion still need verification.'
    if baseline.get(name,0):
        return 'fail', 'Observed in running baseline but absent from frozen trace after reported attempts.'
    return 'unknown', 'No matching baseline event; cannot distinguish an item/setup problem from freeze.'


def kind_type(row, key='type'):
    m=re.search(r'(?:^|\s)'+re.escape(key)+r'=([^\s]+)',row.get('text',''))
    return m.group(1).removeprefix('minecraft:') if m else None


def distance(a,b):
    return sum((a[k]-b[k])**2 for k in ('x','y','z'))**.5


def packet_deltas(a,b):
    # Only metadata counters; a PlayerAuthInput packet can contain multiple action types.
    fields=('rx_auth','rx_tx','rx_action','rx_stack','rx_interact','tx_correct','tx_move','tx_block','tx_attr','rx_cancelled','tx_cancelled')
    return {k:b[k]-a[k] for k in fields if k in a and k in b}


def first_block_click(rows):
    for r in rows:
        if r['kind']=='ITEM_EVENT' and r.get('action')==1 and all(k in r for k in ('x','y','z')):
            return tuple(r[k] for k in ('x','y','z'))
    return None


def new_actor_ids(before,after,types):
    old={r['id'] for r in before}
    return {r['id'] for r in after if r['id'] not in old and kind_type(r) in types}


def horizontal_distance(a,b):
    return math.hypot(a['x']-b['x'],a['z']-b['z'])


def rate_verdict(baseline, measured, expected):
    if baseline <= .5 or not all(math.isfinite(x) for x in (baseline,measured,expected)) or expected<=0:
        return 'unknown', None
    ratio=measured/baseline
    return ('pass' if abs(ratio-expected)<=max(.15,expected*.30) else 'fail'),ratio


def new_actor_motion(before, first, second, types):
    # Compare only IDs absent before the action and present in both post-action snapshots.
    old={r['id'] for r in before}
    newer={r['id']:r for r in first if r['id'] not in old and kind_type(r) in types}
    last={r['id']:r for r in second}
    return {str(i):distance(a,last[i]) for i,a in newer.items() if i in last}


def verdict(baseline, frozen, valid, detail):
    if not valid or not baseline: return 'unknown', detail+'; running positive control or measurement missing.'
    return ('pass' if frozen else 'fail'), detail

class Runner:
    def __init__(self, report, world):
        self.report, self.world = report, world
        self.trace = report / 'boreal-trace.log'
        self.console = report / 'server-console.txt'
        self.results = []
        self.output = collections.deque(maxlen=4000)
        self.serial = 0
        self.outlock = threading.Lock()
        self.proc = None
        self.reader = None
        self.meta = {}

    def record(self, name, status, detail, **data):
        self.results.append(dict(test=name, status=status, detail=detail, **data))
        print(f'[{status.upper()}] {name}: {detail}', flush=True)
        self.save()

    def save(self):
        (self.report / 'results.json').write_text(json.dumps({'version': VERSION, 'runner_version': RUNNER_VERSION, 'world': str(self.world), 'metadata': self.meta, 'results': self.results}, indent=2), encoding='utf-8')

    def read_output(self):
        with self.console.open('w', encoding='utf-8', buffering=1) as log:
            for raw in self.proc.stdout:
                line = ANSI.sub('', raw).rstrip('\r\n')
                log.write(line + '\n')
                with self.outlock:
                    self.serial += 1
                    self.output.append((self.serial, line))
                if 'WARNING' not in line or "Enum 'bool'" not in line:
                    print('  SERVER:', line, flush=True)

    def output_index(self):
        with self.outlock:
            return self.serial

    def output_since(self, index):
        with self.outlock:
            return [line for n, line in self.output if n > index]

    def rows(self):
        try:
            text = self.trace.read_text(encoding='utf-8', errors='replace')
        except FileNotFoundError:
            return []
        # Avoid parsing an incomplete line being appended by the plugin.
        if not text.endswith('\n'):
            text = text.rsplit('\n', 1)[0] if '\n' in text else ''
        return parse_trace(text)

    def wait(self, fn, description, timeout=15):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = fn()
            if result is not None and result is not False:
                return result
            if self.proc is not None and self.proc.poll() is not None:
                raise RuntimeError(f'Server exited ({self.proc.returncode}) while waiting for {description}')
            time.sleep(.10)
        raise TimeoutError(f'No evidence for {description} in {timeout}s')

    def event(self, index, kind, predicate=lambda r: True, timeout=15):
        return self.wait(lambda: next((r for r in self.rows()[index:] if r['kind'] == kind and predicate(r)), None), kind, timeout)

    def send(self, command):
        if self.proc is None or self.proc.poll() is not None:
            raise RuntimeError('Server is not running')
        print('  >', command, flush=True)
        self.proc.stdin.write(command + '\n')
        self.proc.stdin.flush()

    def btick(self, args):
        idx = len(self.rows())
        self.send('btick ' + args)
        action = args.split(' ', 1)[0]
        action = {'stepstop': 'step', 'sprintstop': 'sprint'}.get(action, action)
        return self.event(idx, 'COMMAND', lambda r: r['text'].split(' ', 1)[0] == action)

    def sample(self, after=None, seconds=0, **conditions):
        def find():
            candidates = [r for r in self.rows() if r['kind'] == 'SAMPLE' and (after is None or r['ms'] > after['ms'] + seconds * 1000) and all(r.get(k) == v for k, v in conditions.items())]
            return candidates[0] if candidates else None
        return self.wait(find, f'sample {conditions}', max(12, seconds + 10))

    def snapshot(self):
        return self.sample(self.btick('query'))

    def start(self, executable):
        env = dict(os.environ, BOREAL_DIAG_PATH=str(self.trace), PYTHONUNBUFFERED='1', ENDSTONE_USE_INTERACTIVE_CONSOLE='0')
        self.proc = subprocess.Popen([str(executable), '--no-interactive', '--server-folder', str(self.world)], cwd=str(self.world), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace', bufsize=1)
        self.reader = threading.Thread(target=self.read_output, daemon=True)
        self.reader.start()
        self.event(0, 'BOOT', lambda r: r['text'].startswith('v' + VERSION + ' '), timeout=180)
        self.btick('version')  # proves console transport actually reaches the plugin
        self.record('Startup / console command channel', 'pass', 'Expected BOOT and COMMAND version received.')
        allow_index = self.output_index()
        self.send('allowlist add ' + PLAYER)
        try:
            self.wait(lambda: next((line for line in self.output_since(allow_index) if PLAYER.lower() in line.lower() and 'allowlist' in line.lower()), None), 'allowlist response', 10)
        except TimeoutError:
            print('Allowlist reply not recognized; check the displayed server log before joining.', flush=True)
        print('\nJOIN Minecraft now: 127.0.0.1 : 19132. Stay in the world.\n', flush=True)
        if '--manual' in sys.argv:
            input('Press Enter here once you have joined (Ctrl+C to cancel): ')
        else:
            self.wait(lambda: next((line for line in self.output_since(0) if PLAYER.lower() in line.lower() and 'joined the game' in line.lower()),None), 'player join', timeout=240)
        self.send('list')
        self.send('op ' + PLAYER)
        self.btick('debug start')
        self.btick('unfreeze')
        self.btick('rate 20')
        with self.outlock:
            joined = any(PLAYER.lower() in line.lower() and ('joined the game' in line.lower() or 'player spawned:' in line.lower()) for _,line in self.output)
        self.record('Player connection', 'pass' if joined else 'manual', 'Join/spawn recorded in console.' if joined else 'User confirmed joining; no matching join log captured.')

    def measure_rate(self, rate):
        before = self.btick(f'rate {rate}')
        a = self.sample(before, 2, frozen=0, sprint=0)
        b = self.sample(a, 3, frozen=0, sprint=0)
        seconds = delta(a, b, 'ms') / 1000
        actual = delta(a, b, 'callbacks') / seconds
        sim = delta(a, b, 'sim_out') / seconds
        ok = abs(actual - rate) <= max(2, rate * .2) and abs(sim - rate) <= max(2, rate * .2)
        self.record(f'Rate {rate} TPS', 'pass' if ok else 'fail', f'{actual:.2f} callback TPS; {sim:.2f} scheduled TPS (20% tolerance, minimum 2 TPS).', start=a, end=b)

    def freeze(self, mode):
        command = self.btick(mode)
        expected_mode=dict(clock_pause=int(mode=='clock'),native_pause=int(mode=='native'))
        a = self.sample(command, 1, frozen=1, remaining=0, outstanding=0, **expected_mode)
        b = self.sample(a, 2, frozen=1, remaining=0, outstanding=0, **expected_mode)
        if b.get('clock_idle')!=int(mode=='clock'):
            raise RuntimeError('Requested freeze clock policy not observed.')
        sim, cb, real = (delta(a, b, f) for f in ('sim_out','callbacks','real_out'))
        seconds = delta(a, b, 'ms')/1000
        ok = sim == cb == 0 and 15 <= real/seconds <= 25
        self.record(f'{mode} idle freeze', 'pass' if ok else 'fail', f'{sim} scheduled simulation ticks, {cb} callbacks, {real/seconds:.1f} real TPS.', start=a, end=b)
        if sim or cb:
            raise RuntimeError('World advanced during freeze; stopping automated sequence.')

    def request(self, args, n, timed=False, label=None):
        idx = len(self.rows())
        self.btick(args)
        a = self.event(idx, 'REQUEST_START', lambda r: r.get('requested') == n)
        # Leave ample time for slow machines; still require evidence, never infer success from sleep.
        b = self.event(idx, 'REQUEST_COMPLETE', lambda r: r.get('requested') == n, timeout=max(20, n/10 + 15))
        c = self.sample(b, 2, frozen=1, outstanding=0, remaining=0)
        ok = check_exact(a,b,c,n)
        self.record(label or args, 'pass' if ok else 'fail', f'{delta(a,b,"callbacks")}/{n} callbacks; {delta(a,b,"sim_out")} scheduled; {b.get("elapsed_ms")} ms; post-request idle checked.', start=a,end=b,after=c)
        if timed:
            elapsed = b.get('elapsed_ms', -1)/1000
            expected = (n-1)/20
            pace = abs(elapsed-expected) <= max(.35, expected*.15)
            self.record((label or args)+' pacing', 'pass' if pace else 'fail', f'{elapsed:.3f}s vs ~{expected:.3f}s from immediate first tick to last acknowledgment (15% tolerance).')
        if not ok:
            raise RuntimeError('Exact tick count or post-request idle failed; stopping sequence.')

    def reject(self, args):
        idx = len(self.rows())
        try:
            start = self.btick(args)
        except TimeoutError:
            self.record('Reject '+args, 'unknown', 'No plugin COMMAND evidence; native parser may have rejected input. Raw console retained.')
            self.freeze('strict')
            return
        end = self.sample(start, 2, frozen=1, remaining=0, outstanding=0)
        no_request = not any(r['kind']=='REQUEST_START' for r in self.rows()[idx:])
        ok = no_request and delta(start,end,'callbacks') == 0 and delta(start,end,'sim_out') == 0
        self.record('Reject '+args, 'pass' if ok else 'fail', 'No request/ticks accepted.' if ok else 'Unexpected request or ticks.', start=start,end=end)
        if not ok: raise RuntimeError('Invalid input changed tick state')

    def cancel(self, mode, alias=False):
        idx = len(self.rows())
        self.btick(mode+' 10000')
        a = self.event(idx,'REQUEST_START',lambda r:r.get('requested')==10000)
        self.event(idx,'ACK')
        self.btick(mode+'stop' if alias else mode+' stop')
        b = self.event(idx,'REQUEST_CANCEL')
        c = self.sample(b,1,frozen=1,remaining=0,outstanding=0,sprint=0)
        d = self.sample(c,2,frozen=1,remaining=0,outstanding=0,sprint=0)
        advanced = delta(a,c,'callbacks')
        ok = 0 < advanced < 10000 and delta(c,d,'callbacks') == delta(c,d,'sim_out') == 0 and c.get('failed') == 0
        self.record(mode+('stop alias' if alias else ' stop'), 'pass' if ok else 'fail', f'{advanced} callbacks before settling; subsequent idle checked.', start=a,cancel=b,end=d)
        if not ok: raise RuntimeError('Cancellation did not settle')

    def bar(self, mode, expected):
        idx = len(self.rows())
        self.btick('bossbar '+mode)
        row = self.event(idx,'BOSSBAR',lambda r:r['text'].strip()==expected)
        self.record('Boss bar setting '+mode,'pass','Setting reported '+expected+'; actual rendering not checked.', evidence=row)

    def gametime(self):
        index = self.output_index()
        self.send('time query gametime')
        def find():
            for line in self.output_since(index):
                m = re.search(r'\b(?:the time is|game\s*time is|time is)\s*[:=]?\s*(\d+)\b',line,re.I)
                if m: return int(m[1])
            return None
        try: return self.wait(find,'English game-time reply',5)
        except TimeoutError: return None

    def automatic(self):
        for rate in (20, 10, 40, 20): self.measure_rate(rate)
        self.freeze('strict')
        a = self.gametime()
        time.sleep(2)
        idle = self.gametime()
        if a is None or idle is None:
            self.record('Vanilla game time / idle freeze','unknown','Game-time reply not parsed.')
        else:
            self.record('Vanilla game time / idle freeze','pass' if idle==a else 'fail',f'{a} -> {idle}; expected no change.')
        a = idle
        self.request('step',1)
        b = self.gametime()
        if a is None or b is None:
            self.record('Vanilla game time / single step','unknown','Could not parse game-time reply; raw console retained.')
        else:
            self.record('Vanilla game time / single step','pass' if b-a==1 else 'fail',f'{a} -> {b}; expected +1.', before=a,after=b)
        for args,n,timed in [('step 1',1,False),('step 10t',10,False),('step 0.5s',10,False),('step 5s',100,True),('step 0.001d',24,True),('sprint 200',200,False),('sprint 2s',40,False)]:
            self.request(args,n,timed)
        for arg in ('step 0','step 10001','step nonsense','sprint -1'):
            self.reject(arg)
        for mode in ('step','sprint'):
            self.cancel(mode)
            self.cancel(mode,True)
        self.request('interact 1',20,True)
        self.bar('off','off'); self.bar('toggle','on'); self.bar('on','on')
        self.freeze('native')
        self.request('step 10',10)
        self.freeze('strict')
        self.btick('unfreeze')
        self.measure_rate(20)
        idx = len(self.rows())
        self.btick('sprint 200')
        a = self.event(idx,'REQUEST_START',lambda r:r.get('requested')==200)
        b = self.event(idx,'REQUEST_COMPLETE',lambda r:r.get('requested')==200,timeout=45)
        c = self.sample(b,1,frozen=0,sprint=0,remaining=0,outstanding=0)
        d = self.sample(c,3,frozen=0,sprint=0)
        actual = delta(c,d,'callbacks')/(delta(c,d,'ms')/1000)
        ok = delta(a,b,'callbacks')==delta(a,b,'sim_out')==200 and b.get('failed')==0 and 16<=actual<=24
        self.record('Sprint from running world / return to 20 TPS','pass' if ok else 'fail',f'{delta(a,b,"callbacks")} callbacks; resumed at {actual:.2f} TPS.',start=a,end=b,after=d)
        self.freeze('strict')

    def focused(self):
        self.measure_rate(20)
        self.freeze('strict')
        self.request('step 1',1)
        self.request('step 1s',20,True)
        self.request('sprint 200',200)
        self.request('interact 1',20,True)
        self.cancel('step'); self.cancel('sprint')
        self.bar('off','off'); self.bar('on','on')
        self.clock_checks()

    def clock_checks(self):
        # Independent vanilla game-time check for both experimental modes.
        for mode in ('strict','clock','native'):
            self.freeze(mode)
            before=self.gametime(); time.sleep(1.0); idle=self.gametime()
            self.request('step 1',1,label=mode+' / exact step')
            after=self.gametime()
            known=all(v is not None for v in (before,idle,after))
            good=known and idle==before and after==idle+1
            self.record(mode+' / game-time invariant','pass' if good else 'fail' if known else 'unknown',
                        'Vanilla game time before/after idle/after step: '+str([before,idle,after]), mode=mode)
            if known and not good: raise RuntimeError('World advanced unexpectedly or step missed in '+mode)
        self.freeze('strict')

    def probe(self):
        idx = len(self.rows())
        self.btick('probe')
        self.event(idx,'PROBE_DONE',timeout=12)
        rows = [r for r in self.rows()[idx:] if r['kind']=='PROBE_PLAYER']
        if len(rows)!=1: raise RuntimeError('Expected exactly one connected player in disposable test.')
        return rows[0]

    def vanilla_batch(self, commands):
        # Btick round trip is an ordering barrier for the console, not proof of vanilla command success.
        index = self.output_index()
        for command in commands: self.send(command)
        self.btick('version')
        time.sleep(.2)
        return self.output_since(index)

    def setup_arena(self):
        self.btick('unfreeze')
        self.btick('rate 20')
        self.btick('debug start')
        p = self.probe()
        if p.get('dimension')!=0: raise RuntimeError('Join the fresh disposable Overworld first.')
        # Above ground in a verified loaded chunk. All edits confined to this new test world.
        x,z = int(p['cx'])*16+8,int(p['cz'])*16+8
        y = 250
        self.vanilla_batch([f'tickingarea add circle {x} {y} {z} 2 boreal_auto_arena true',
                           'gamerule doMobSpawning false', f'tp {PLAYER} {x+.5} {y+1} {z+.5}'])
        deadline = time.monotonic()+25
        while time.monotonic()<deadline:
            p = self.probe()
            if p.get('loaded')==1 and p.get('nearby',0)>=9 and abs(p['x']-x)<2 and abs(p['z']-z)<2:
                break
            time.sleep(.5)
        else: raise RuntimeError('Could not verify the preloaded arena. No frozen client checks were run.')
        # A platform inside one chunk, a chest, and a mounted lever. No existing save is copied.
        cmds = [f'fill {x-5} {y} {z-5} {x+5} {y} {z+5} stone',
                f'fill {x-5} {y+1} {z-5} {x+5} {y+3} {z+5} air',
                f'setblock {x+3} {y+1} {z} chest',
                f'setblock {x-3} {y+1} {z} lever ["lever_direction"="up_north_south"]',
                f'tp {PLAYER} {x+.5} {y+1} {z+.5}']
        for item, amount in [('stone',64),('bow',1),('arrow',64),('trident',1),('snowball',16),('ender_pearl',16)]:
            cmds.append(f'give {PLAYER} {item} {amount}')
        log = self.vanilla_batch(cmds)
        time.sleep(1)
        p = self.probe()
        if p.get('loaded')!=1 or p.get('nearby',0)<9 or not re.search(r'\bfloor_type=(?:minecraft:)?stone\b',p['text']) or abs(p['x']-x) >= 2 or abs(p['z']-z) >= 2 or abs(p['y']-(y+1)) >= 2:
            self.record('Preloaded arena setup','unknown','Platform or player position could not be verified. No frozen client checks will run.',probe=p,replies=log)
            raise RuntimeError('Test platform verification failed. Stay at the teleport destination during setup.')
        self.record('Preloaded arena setup','pass','Center and 3x3 surrounding chunks loaded, player above stone platform. Client-side chunk rendering is not established.',probe=p,replies=log)
        return x,y,z

    def client_round(self, name, frozen=False):
        self.btick('debug start')
        self.btick('mark '+('item' if frozen else 'baseline'))
        before = self.probe()
        a = self.snapshot(); start = len(self.rows())
        print('\n'+name+': Stay on the platform. Place and break a stone block, use chest/lever, and use each of the four Minecraft projectile items once. Aim up away from the floor. Do not travel to new chunks yet.',flush=True)
        self.send(f'tell {PLAYER} {name}: stay on the platform; place/break stone, use chest and lever, try bow, trident, snowball and pearl once each.')
        response=input('Press Enter after trying all actions, or S if skipped/incomplete: ').strip().lower()
        end = len(self.rows()); after = self.probe(); b = self.snapshot()
        events = event_counts(self.rows()[start:end])
        loaded = before.get('loaded')==after.get('loaded')==1 and before.get('cx')==after.get('cx') and before.get('cz')==after.get('cz')
        same_ticks = delta(a,b,'callbacks')==delta(a,b,'sim_out')==0
        skipped = delta(a,b,'detail_skipped')>0
        self.record(name+' server evidence','observed',f'Events: {dict(events)}; same loaded chunk endpoints: {loaded}; world callbacks +{delta(a,b,"callbacks")}; detail skipped: {skipped}.',before=before,after=after,counters_start=a,counters_end=b)
        if frozen and not same_ticks: raise RuntimeError('Unexpected world ticks during frozen client round.')
        return events,response=='',loaded,skipped,after

    def manual(self):
        print('\n=== TARGETED CLIENT CHECKS ===\nOnly two short action rounds and an optional chunk check. No Minecraft commands to type.',flush=True)
        if input('Run client checks? [Y/n]: ').strip().lower()=='n':
            self.record('Client checks','not tested','Skipped by user.');return
        x,y,z = self.setup_arena()
        baseline,done,base_loaded,base_skipped,_ = self.client_round('RUNNING baseline')
        self.vanilla_batch([f'tp {PLAYER} {x+.5} {y+1} {z+.5}'])
        self.freeze('strict')
        frozen,attempted,loaded,skipped,where = self.client_round('STRICT freeze',True)
        for name in ['Block placement','Block breaking',*PROJECTILES]:
            status,detail=compare_event(name,baseline,frozen,attempted and done,loaded and base_loaded,skipped or base_skipped)
            self.record(name+' / frozen event',status,detail)
        visual=input('Frozen visual checks: chest/lever and suspended projectiles (2 letters P/F/X/U/S, Enter=unknown): ').strip().lower().replace(' ','')
        if len(visual)!=2 or not all(c in 'pfxus' for c in visual): visual='uu'
        for label,choice in zip(('Chest/lever response','Visible suspended projectiles'),visual):
            self.record(label,{'p':'pass','f':'fail','x':'partial','u':'unknown','s':'not tested'}[choice],'Client observation only.',source='client')
        print('\nDo not use items or move now. Resuming in 4 seconds; watch for rubber-banding or delayed items.',flush=True)
        self.send(f'tell {PLAYER} Stand still. Resuming in 4 seconds; watch for position correction or delayed projectiles.')
        time.sleep(4); pre = self.probe(); start=len(self.rows()); self.btick('unfreeze');time.sleep(3);post=self.probe()
        drift=((post['x']-pre['x'])**2+(post['y']-pre['y'])**2+(post['z']-pre['z'])**2)**.5
        delayed=event_counts(self.rows()[start:]); self.record('Resume position and new events','observed',f'Position delta {drift:.2f} blocks; newly reported events {dict(delayed)}. Movement or falling may explain a delta; delayed spawn requires client confirmation.',before=pre,after=post)
        answer=input('Rubber-band or unexpected delayed projectile? [Y/n/u]: ').strip().lower()
        self.record('Resume visual check',{'y':'fail','n':'pass'}.get(answer,'unknown'),'User observation; standing-still instruction given.',source='client')
        if input('Optional new-chunk test? [y/N]: ').strip().lower()=='y':
            self.vanilla_batch([f'tp {PLAYER} {x+.5} {y+1} {z+.5}']); self.freeze('strict');pre=self.probe()
            print('Fly away until you reach new/unloaded terrain; stop moving, then return to console without flying back.',flush=True)
            input('Press Enter once stationary: ');post=self.probe()
            self.record('Chunk travel','observed',f'Chunk {pre.get("cx")},{pre.get("cz")} -> {post.get("cx")},{post.get("cz")}; destination loaded flag {post.get("loaded")}. A loaded server chunk is not proof of client rendering.',before=pre,after=post)
            choice=input('New chunks appeared normally? [p/f/x/u]: ').strip().lower()
            self.record('New chunks visually load',{'p':'pass','f':'fail','x':'partial'}.get(choice,'unknown'),'Client observation only.',source='client')
        else: self.record('New chunk travel','not tested','Skipped to keep testing short.')

    def block_probe(self, x, y, z):
        idx=len(self.rows()); self.btick(f'block {x} {y} {z}')
        return self.event(idx,'BLOCK_PROBE',lambda r: (r.get('x'),r.get('y'),r.get('z'))==(x,y,z),timeout=8)

    def actor_probe(self):
        idx=len(self.rows()); self.btick('actors')
        end=self.event(idx,'ACTOR_PROBE_DONE',timeout=8)
        if end.get('truncated')!=0: raise RuntimeError('Actor snapshot exceeded its safe limit.')
        rows=[]
        for row in self.rows()[idx:]:
            if row['kind']=='ACTOR_PROBE_DONE': break
            if row['kind']=='ACTOR_PROBE': rows.append(row)
        if len(rows)!=end.get('count'): raise RuntimeError('Incomplete actor snapshot')
        return rows

    def redstone_modes(self,x,y,z):
        """Real scheduled repeater transition, not inferred from timer output."""
        # Supported stone platform extends to x+5 and z+5. Keep away from walking ray.
        tx,ty,tz=x+4,y+1,z+4
        reset=f'fill {tx-1} {ty} {tz-1} {tx+1} {ty} {tz+1} air'
        power=[f'setblock {tx+dx} {ty} {tz+dz} redstone_block' for dx,dz in ((1,0),(-1,0),(0,1),(0,-1))]
        baseline=False
        try:
            for mode in ('running','strict','clock','native'):
                self.btick('unfreeze');self.btick('rate 20')
                setup=self.vanilla_batch([reset,f'setblock {tx} {ty} {tz} unpowered_repeater'])
                start=self.block_probe(tx,ty,tz)
                if kind_type(start)!='unpowered_repeater':
                    self.record('Repeater / '+mode,'unknown','Could not verify an unpowered repeater in the test arena.',setup=setup,before=start)
                    return
                if mode!='running': self.freeze(mode)
                before=self.block_probe(tx,ty,tz)
                replies=self.vanilla_batch(power)
                time.sleep(1)
                idle=self.block_probe(tx,ty,tz)
                powered_neighbors=[self.block_probe(tx+dx,ty,tz+dz) for dx,dz in ((1,0),(-1,0),(0,1),(0,-1))]
                verified=all(kind_type(p)=='redstone_block' for p in powered_neighbors)
                if mode=='running':
                    baseline=verified and kind_type(idle)=='powered_repeater'
                    self.record('Repeater / running positive control','pass' if baseline else 'unknown','Verified powered repeater after power was applied.' if baseline else 'No verified powered repeater; frozen redstone results would be inconclusive.',before=before,after=idle,neighbors=powered_neighbors,replies=replies)
                    if not baseline: return
                else:
                    ticks=delta(before,idle,'callbacks') or delta(before,idle,'sim_out')
                    idle_ok=kind_type(idle)=='unpowered_repeater'
                    if ticks: raise RuntimeError('World advanced during repeater freeze test.')
                    if not verified:
                        self.record('Repeater / '+mode,'unknown','Power source setup not verified.',before=before,after=idle,neighbors=powered_neighbors)
                        continue
                    self.record('Repeater / '+mode+' idle','pass' if idle_ok else 'fail','Power sources placed while frozen; repeater must not execute a scheduled transition until ticks are requested.',before=before,after=idle,neighbors=powered_neighbors)
                    self.request('step 8',8,label='Repeater / '+mode+' exact step')
                    stepped=self.block_probe(tx,ty,tz)
                    self.record('Repeater / '+mode+' after step','pass' if idle_ok and kind_type(stepped)=='powered_repeater' else 'fail','Eight acknowledged ticks should execute the delayed repeater transition.',before=idle,after=stepped)
        except (TimeoutError,RuntimeError) as e:
            self.record('Repeater comparison','unknown',str(e))
            if 'World advanced' in str(e) or 'Exact tick count' in str(e) or self.proc.poll() is not None: raise
        finally:
            if self.proc.poll() is None:
                self.btick('unfreeze');self.vanilla_batch([reset])

    def movement_modes(self,driver,x,y,z):
        # Independent equal-duration walking trials; world TPS and movement speed
        # are measured, not inferred from the speed setting. No input until ready.
        cases=[('20 TPS baseline',20,True,False,False),('10 TPS native control',10,False,False,False),
               ('40 TPS native control',40,False,False,False),('10 TPS synced',10,True,False,False),
               ('40 TPS synced',40,True,False,False),('Freeze from 40 TPS',40,True,False,True),
               ('Freeze from 20 TPS',20,True,False,True),
               ('Freeze from 40 TPS (strict repeat)',40,True,False,True),
               ('Freeze from 40 TPS (clock)',40,True,False,True),
               ('Freeze from 40 TPS (native)',40,True,False,True),
               ('Sprint from 40 TPS',40,True,True,False),('Sprint from frozen 40 TPS',40,True,True,True)]
        baseline=None
        baseline_abilities=None
        for label,rate,sync,fast,frozen in cases:
            try:
                driver.check()
                self.btick('unfreeze'); self.btick('rate 20'); self.btick('playerscale '+('on' if sync else 'off'))
                self.vanilla_batch([f'tp {PLAYER} {x+.5} {y+1} {z+.5} 0 0'])
                driver.wait(.6)
                self.btick(f'rate {rate}')
                driver.wait(.75)
                mode='clock' if '(clock)' in label else 'native' if '(native)' in label else 'strict'
                if frozen: self.freeze(mode)
                if fast:
                    idx=len(self.rows()); self.btick('sprint 10000')
                    self.event(idx,'REQUEST_START',lambda a:a.get('requested')==10000)
                    self.event(idx,'ACK')
                before=self.probe()
                if before.get('loaded')!=1 or before.get('flying')!=0 or horizontal_distance(before,{'x':x+.5,'z':z+.5})>.5:
                    raise RuntimeError('Walking test setup not verified (flying, wrong location or unloaded).')
                driver.note('speed case='+label);driver.key(0x57,1.2);driver.wait(.4)
                after=self.probe()
                moved=horizontal_distance(before,after)
                tps=delta(before,after,'callbacks')/max(.001,delta(before,after,'ms')/1000)
                expected_factor=1 if fast or frozen or not sync else rate/20
                valid=(after.get('loaded')==1 and after.get('flying')==0 and
                       before.get('sprint')==after.get('sprint')==int(fast) and
                       before.get('frozen')==after.get('frozen')==int(frozen) and
                       before.get('clock_pause')==after.get('clock_pause')==int(frozen and mode=='clock') and
                       before.get('native_pause')==after.get('native_pause')==int(frozen and mode=='native') and
                       before.get('playerscale')==after.get('playerscale')==int(sync) and
                       before.get('player_factor')==after.get('player_factor')==expected_factor and
                       (tps>40 if fast else delta(before,after,'callbacks')==delta(before,after,'sim_out')==0 if frozen else abs(tps-rate)<=max(2,rate*.30)))
                if frozen and not fast and (delta(before,after,'callbacks') or delta(before,after,'sim_out')):
                    self.record('Player speed / '+label,'fail','World advanced during the frozen movement test.',before=before,after=after)
                    raise RuntimeError('World advanced during frozen movement test.')
                if label=='20 TPS baseline' and valid and moved>.5:
                    baseline=moved
                    baseline_abilities={k:before[k] for k in ('walk_speed','fly_speed') if k in before}
                if baseline_abilities and len(baseline_abilities)==2 and valid:
                    ability_ok=all(abs(before.get(k,-100)-v*expected_factor)<=.00001 and abs(after.get(k,-100)-v*expected_factor)<=.00001 for k,v in baseline_abilities.items())
                    self.record('Player abilities / '+label,'pass' if ability_ok else 'fail','Read-back compared with original 20 TPS movement abilities, not just requested multiplier.',expected_factor=expected_factor,baseline=baseline_abilities,before=before,after=after)
                if baseline is None or not valid:
                    status,ratio='unknown',None
                else:
                    status,ratio=rate_verdict(baseline,moved,1 if fast or frozen else rate/20)
                # Native comparison trials are evidence, not required to pass when sync disabled.
                if not sync and status!='unknown': status='observed'
                detail=f'{moved:.3f} blocks; {tps:.1f} callback TPS; ratio={ratio}; expected {1 if fast or frozen else rate/20}; walk={before.get("walk_speed")}, fly={before.get("fly_speed")}; valid={valid}.'
                packets=packet_deltas(before,after)
                self.record('Player speed / '+label,status,detail,before=before,after=after,ratio=ratio,displacement=moved,packets=packets)
                if fast:
                    self.btick('sprint stop'); self.sample(after,1,sprint=0,remaining=0,outstanding=0,frozen=int(frozen))
                if frozen:
                    # No movement-speed multiplier while frozen, including after a sprint.
                    stopped=self.probe()
                    freeze_ok=stopped.get('player_factor')==1 and all(abs(stopped.get(k,-100)-before.get(k,100))<=.00001 for k in ('walk_speed','fly_speed'))
                    self.record('Player abilities / '+label+' frozen state','pass' if freeze_ok else 'fail','Compared ability values while frozen, not actual movement.',before=before,stopped=stopped)
                    self.btick('unfreeze'); self.sample(stopped,1,frozen=0,sprint=0,remaining=0,outstanding=0)
                if fast or frozen:
                    restored=self.probe()
                    restored_ok=restored.get('player_factor')==rate/20 and all(abs(restored.get(k,-100)-before.get(k,100)*rate/20)<=.00001 for k in ('walk_speed','fly_speed'))
                    self.record('Player abilities / '+label+f' restore {rate} TPS','pass' if restored_ok else 'fail','Ability values compared with normal-speed snapshot; actual walking measured separately.',normal=before,restored=restored)
            except (TimeoutError,RuntimeError) as e:
                # Never swallow the input driver's focus/cancel exception.
                if type(e).__name__ in ('FocusLost','Cancelled'): raise
                self.record('Player speed / '+label,'unknown',str(e))
                if 'World advanced' in str(e) or self.proc.poll() is not None: raise
            finally:
                self.btick('unfreeze');self.btick('rate 20');self.btick('playerscale on')
        self.send(f'tell {PLAYER} Movement-rate tests complete; starting frozen interactions.')

    def client_trial(self,driver,x,y,z,label,item,pitch,target_type,target,mode,attempt):
        frozen=mode!='running'
        driver.check()
        self.btick('unfreeze'); self.btick('rate 20'); self.btick('debug start')
        self.send(f'tell {PLAYER} Auto-test: {label} / {mode.upper()}. No manual input needed.')
        commands=[f'fill {x-1} {y+1} {z-1} {x+1} {y+3} {z+4} air',f'clear {PLAYER}',f'tp {PLAYER} {x+.5} {y+1} {z+.5} 0 {pitch}']
        if label=='Block placement': commands.insert(1,f'setblock {x} {y+2} {z+3} stone')
        if target_type=='stone': commands.insert(1,f'setblock {x} {y+1} {z+2} stone')
        if target_type=='lever': commands.insert(1,f'setblock {x} {y+1} {z+2} lever ["lever_direction"="up_north_south"]')
        if item: commands.append(f'replaceitem entity {PLAYER} slot.hotbar 0 minecraft:{item} {64 if item in ("stone","snowball","ender_pearl") else 1}')
        if label=='Bow':commands.append(f'give {PLAYER} arrow 64')
        replies=self.vanilla_batch(commands)
        driver.wait(1.0)
        p=self.probe()  # confirm the test player is still connected before input
        driver.key(0x31);driver.wait(.65)
        p=self.probe()
        if p.get('loaded')!=1 or p.get('nearby',0)<9 or distance(p,{'x':x+.5,'y':y+1,'z':z+.5})>1 or abs(p.get('pitch',999)-pitch)>6:
            raise RuntimeError('Initial location, aim or loaded chunk verification failed.')
        block=self.block_probe(*target) if target_type else None
        if block and kind_type(block)!=target_type: raise RuntimeError('Test block preparation failed.')
        if label=='Block placement':
            if kind_type(self.block_probe(x,y+2,z+3))!='stone': raise RuntimeError('Backing block not verified.')
            # The previous running test placed at both z+2 and z+1; both must be air.
            if any(kind_type(self.block_probe(x,y+2,z+i))!='air' for i in (0,1,2)):
                raise RuntimeError('Placement ray obstructed after cleanup.')
        if frozen: self.freeze(mode)
        else: self.snapshot()
        driver.check();before=self.probe()
        old=self.actor_probe() if label in PROJECTILES else []
        start=len(self.rows());driver.note(f'case={label} mode={mode} attempt={attempt}')
        if label=='Movement':driver.key(0x57,.65)
        elif label=='Chunk crossing (loaded path)':driver.key(0x57,4.7)
        elif label=='Block breaking':driver.mouse('left',.4)
        elif label in ('Bow','Trident'):driver.mouse('right',1.5)
        elif label=='Block placement':driver.mouse('right',.25)
        else:driver.mouse('right',.12)
        driver.wait(.35)
        post=self.probe();block_after=self.block_probe(*target) if block else None
        first=self.actor_probe() if label in PROJECTILES else []
        driver.wait(.65)
        second=self.actor_probe() if label in PROJECTILES else []
        after=self.probe(); rows=self.rows()[start:]
        events=event_counts(rows)
        valid=(before.get('loaded')==after.get('loaded')==1 and delta(before,after,'detail_skipped')==0 and
               before.get('frozen')==after.get('frozen')==int(frozen) and
               before.get('sprint')==after.get('sprint')==0 and
               before.get('clock_pause')==after.get('clock_pause')==int(mode=='clock') and
               before.get('native_pause')==after.get('native_pause')==int(mode=='native'))
        tick_ok=not frozen or delta(before,after,'callbacks')==delta(before,after,'sim_out')==0
        if not tick_ok:raise RuntimeError('World advanced during freeze; stopping client regression.')
        # No inference from mere injection: compare authoritative state and positive controls.
        if label=='Movement':ok=distance(before,after)>.35
        elif label=='Chunk crossing (loaded path)':ok=(before['cx'],before['cz'])!=(after['cx'],after['cz'])
        elif label=='Block placement':
            ok=kind_type(block_after)=='stone'
            clicked=first_block_click(rows)
            # A missing interaction remains a valid failure when setup/input are verified.
            # A click on a different block makes the test inconclusive.
            if clicked is not None and clicked!=(x,y+2,z+3): valid=False
        elif label=='Block breaking':ok=kind_type(block_after)=='air'
        elif label=='Lever':ok=block.get('runtime_id')!=block_after.get('runtime_id')
        else:
            types={t.removeprefix('minecraft:') for t in PROJECTILES[label]}
            # An uncancelled spawn event establishes the positive control. Frozen
            # success also requires a genuinely new actor in a server snapshot.
            ok=events.get(label,0)>0 and (not frozen or bool(new_actor_ids(old,first+second,types)))
        motion=new_actor_motion(old,first,second,{t.removeprefix('minecraft:') for t in PROJECTILES.get(label,set())}) if label in PROJECTILES else {}
        packets=packet_deltas(before,after)
        result=dict(mode=mode,attempt=attempt,valid=valid,success=ok,before=before,after=after,post=post,block_before=block,block_after=block_after,events=dict(events),actor_before=old,actor_first=first,actor_second=second,actor_motion=motion,setup_replies=replies,packets=packets,first_block_click=first_block_click(rows))
        # Monitor deferred spawn or position correction without any further input.
        if frozen:
            resume_idx=len(self.rows());self.btick('unfreeze');driver.wait(1.0);resumed=self.probe()
            result['resume']={'before':after,'after':resumed,'events':dict(event_counts(self.rows()[resume_idx:]))}
        self.record(label+' / '+result['mode']+f' / attempt {attempt}','observed' if valid else 'unknown',f'Authoritative success evidence={ok}; complete measurement={valid}; observed events={dict(events)}; packet deltas={packets}.',**result)
        if 'resume' in result:
            resume=result['resume']
            self.record(label+' / '+mode+' / resume','observed',f"Position delta={distance(resume['before'],resume['after']):.3f}; events after resume={resume['events']}.",**resume)
        return result

    def recover_focus(self,driver,mod,label,error):
        # Never resume on Escape, and never inject while a different window is active.
        if isinstance(error,mod.Cancelled): raise error
        self.record(label+' / input interrupted','observed',str(error)+'; interrupted trial discarded, completed trials retained.')
        if self.proc.poll() is not None: raise error
        self.btick('unfreeze'); self.btick('rate 20'); self.btick('playerscale on')
        self.send(f'tell {PLAYER} Test paused. Return to this game, close menus, press F8 to retry current trial. Escape cancels.')
        print('INPUT PAUSED: return to Minecraft and press F8 to retry the current trial; Escape cancels.',flush=True)
        driver.arm(lambda:self.proc.poll() is None, timeout=180)

    def run_client_trial(self,driver,mod,x,y,z,label,item,pitch,target_type,target,mode,attempt):
        for retry in range(3):
            try:
                return self.client_trial(driver,x,y,z,label,item,pitch,target_type,target,mode,attempt)
            except mod.Cancelled:
                raise
            except mod.FocusLost as e:
                if retry==2: raise
                self.recover_focus(driver,mod,label+' / '+mode,e)
        raise RuntimeError('Unreachable retry state')

    def sustained_movement(self,driver,mod,x,y,z):
        self.btick('unfreeze'); self.btick('rate 20')
        self.vanilla_batch([f'fill {x-2} {y} {z-2} {x+2} {y} {z+30} stone', f'fill {x-2} {y+1} {z-2} {x+2} {y+3} {z+30} air'])
        baseline=None
        for mode in ('running','strict','clock','native'):
            for retry in range(3):
                try:
                    self.btick('unfreeze');self.btick('rate 20');self.btick('playerscale on');self.btick('debug start')
                    self.vanilla_batch([f'tp {PLAYER} {x+.5} {y+1} {z+.5} 0 0'])
                    driver.wait(1.0)
                    initial=self.probe()
                    if initial.get('loaded')!=1 or initial.get('flying')!=0 or distance(initial,dict(x=x+.5,y=y+1,z=z+.5))>.5:
                        raise RuntimeError('Sustained movement setup not verified.')
                    if mode!='running': self.freeze(mode)
                    trials=[]
                    for n in range(3):
                        before=self.probe();driver.key(0x57,1.2);driver.wait(.4);after=self.probe()
                        if mode!='running' and (delta(before,after,'callbacks') or delta(before,after,'sim_out')):
                            raise RuntimeError('World advanced during sustained frozen movement.')
                        valid=(before.get('loaded')==after.get('loaded')==1 and before.get('flying')==after.get('flying')==0 and before.get('frozen')==after.get('frozen')==int(mode!='running') and before.get('sprint')==after.get('sprint')==0 and before.get('clock_pause')==after.get('clock_pause')==int(mode=='clock') and before.get('native_pause')==after.get('native_pause')==int(mode=='native'))
                        trials.append(dict(before=before,after=after,valid=valid,distance=horizontal_distance(before,after),packets=packet_deltas(before,after)))
                    if mode=='running':
                        if all(t['valid'] and t['distance']>.5 for t in trials): baseline=sum(t['distance'] for t in trials)/3
                    for n,t in enumerate(trials,1):
                        status,ratio=rate_verdict(baseline or 0,t['distance'],1) if t['valid'] else ('unknown',None)
                        self.record(f'Sustained walking / {mode} / {n}',status,f"{t['distance']:.3f} blocks, ratio={ratio}; no teleport between the three inputs.",**t)
                    break
                except mod.Cancelled: raise
                except mod.FocusLost as e:
                    if retry==2: raise
                    self.recover_focus(driver,mod,'Sustained walking / '+mode,e)
                except (TimeoutError,RuntimeError) as e:
                    if 'World advanced' in str(e) or self.proc.poll() is not None: raise
                    self.record('Sustained walking / '+mode,'unknown',str(e));break
                finally:
                    if self.proc.poll() is None: self.btick('unfreeze');self.btick('rate 20')

    def auto_client(self):
        # Use the same prepared test arena, but isolate each action and its positive control.
        spec=importlib.util.spec_from_file_location('boreal_client_input',Path(__file__).with_name('Client-Input.py'))
        mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
        driver=mod.Driver(self.report/'client-input.txt')
        x,y,z=self.setup_arena()
        if '--remaining' not in sys.argv: self.redstone_modes(x,y,z)
        self.send(f'tell {PLAYER} Automation ready. Stay in game, close menus, press F8 once. Escape cancels; switching windows pauses until F8.')
        print('\nPress F8 once IN MINECRAFT to authorize automatic controls. Do not touch the mouse or keyboard during tests. Escape cancels. Alt-Tab pauses; F8 in Minecraft resumes. Default Minecraft controls required.',flush=True)
        try: driver.arm(lambda:self.proc.poll() is None)
        except mod.FocusLost as e:
            self.record('Automatic client controls','not tested',str(e));return
        self.record('Automatic client controls','observed','F8 authorized input to a verified foreground Minecraft process. Input delivery is not proof of game action.')
        cases=[('Movement',None,0,None),('Block placement','stone',3,'air'),('Block breaking','stone',29,'stone'),('Lever','stone',31,'lever'),('Bow','bow',-35,None),('Trident','trident',-35,None),('Snowball','snowball',-35,None),('Ender pearl','ender_pearl',-35,None)]
        # A long preloaded path isolates server-side chunk crossing from client rendering.
        self.vanilla_batch([f'fill {x-2} {y} {z-2} {x+2} {y} {z+30} stone', f'fill {x-2} {y+1} {z-2} {x+2} {y+3} {z+30} air'])
        cases.insert(1,('Chunk crossing (loaded path)',None,0,None))
        if '--remaining' in sys.argv:
            cases.sort(key=lambda c: 0 if c[0] in PROJECTILES else 1)
        else:
            try: self.movement_modes(driver,x,y,z)
            except mod.FocusLost as e:
                self.record('Movement sequence interrupted','unknown',str(e))
                self.recover_focus(driver,mod,'Movement sequence',e)
        for label,item,pitch,target_type in cases:
            target=(x,y+2,z+2) if label=='Block placement' else (x,y+1,z+2)
            try:
                results=[]
                # Native is an additional control for the item/placement failures. All cases compare strict and clock.
                modes=['running','strict','clock']
                if label in PROJECTILES or label=='Block placement': modes.append('native')
                for mode in modes:
                    attempts=3 if mode=='running' else 1
                    for attempt in range(1,attempts+1):
                        result=self.run_client_trial(driver,mod,x,y,z,label,item,pitch,target_type,target,mode,attempt)
                        if result['valid'] and result['success']: break
                        if attempt<attempts:
                            self.send(f'tell {PLAYER} Retrying the running positive control for {label}.')
                    results.append(result)
                base=results[0]
                for fr in results[1:]:
                    mode=fr['mode']
                    status,detail=verdict(base['success'],fr['success'],base['valid'] and fr['valid'],'Running versus '+mode+' frozen authoritative result')
                    self.record(label+' / '+mode+' regression',status,detail)
                    if label in PROJECTILES:
                        motion=fr['actor_motion']
                        if not fr['success'] or not motion or not fr['valid']:
                            self.record(label+' / '+mode+' remains stationary','unknown','No verified new actor in both post-action snapshots; cannot establish suspension.')
                        else:
                            maxmove=max(motion.values())
                            self.record(label+' / '+mode+' remains stationary','pass' if maxmove<=.02 else 'fail',f'Maximum displacement across matched new actor IDs: {maxmove:.4f} blocks. Server evidence only.',motion=motion)
            except mod.FocusLost as e:
                self.record('Client automation interrupted','unknown',str(e));return
            except (TimeoutError,RuntimeError) as e:
                self.record(label+' / case incomplete','unknown',str(e))
                # A violated strict freeze invariant must halt, not proceed to the next case.
                if 'World advanced' in str(e) or self.proc.poll() is not None: raise
        if '--remaining' in sys.argv:
            self.sustained_movement(driver,mod,x,y,z)
        self.record('Chest screen / chunk rendering / boss bar appearance','not tested','These require visual client confirmation. No visual success inferred from server events. Use --manual for optional client observations.')
        self.send(f'tell {PLAYER} Automated client controls finished. Report will be saved; you may leave the game.')

    def close(self):
        if self.proc is None: return
        if self.proc.poll() is None:
            try:
                self.send('btick unfreeze')
                self.send('btick debug stop')
                self.send('stop')
                self.proc.wait(timeout=45)
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as e:
                self.record('Graceful shutdown','unknown',f'{e}; server may still be running. Do not start another. Close this test server normally; no process was force-killed.')
                return
        if self.reader: self.reader.join(timeout=3)
        self.record('Graceful shutdown','pass' if any(r['kind']=='SHUTDOWN' for r in self.rows()) and self.proc.returncode==0 else 'unknown',f'Process exit {self.proc.returncode}; shutdown trace checked.')


def prepare(report, world):
    import psutil
    if any((p.info.get('name') or '').lower()=='bedrock_server.exe' for p in psutil.process_iter(['name'])):
        raise RuntimeError('Stop all existing Minecraft dedicated servers first.')
    if importlib.metadata.version('endstone') != '0.11.16':
        raise RuntimeError('This runner requires Endstone 0.11.16.')
    upgrade=ROOT/'Upgrade-26.65'
    source=upgrade/'Server'
    candidate=ROOT/'Diagnostics-v030'/DLL
    exe=upgrade/'.venv'/'Scripts'/'endstone.exe'
    for p in (source/'bedrock_server.exe', source/'server.properties', candidate, exe):
        if not p.is_file(): raise FileNotFoundError(p)
    if digest(source/'bedrock_server.exe') != BDS_HASH: raise RuntimeError('Unsupported BDS SHA256; refusing to run.')
    world.mkdir(parents=True,exist_ok=False)
    # No existing world, plugins, credentials/allowlist or log copies. Only this fresh directory is modified.
    rc=subprocess.run(['robocopy.exe',str(source),str(world),'/E','/COPY:DAT','/DCOPY:DAT','/R:2','/W:1','/XJ','/NP','/NFL','/NDL','/NJH','/NJS','/XD','worlds','plugins','logs','crash_dumps','/XF','allowlist.json','permissions.json','server.properties.network-backup'],capture_output=True,text=True,errors='replace')
    (report/'copy.txt').write_text(rc.stdout+rc.stderr,encoding='utf-8')
    if rc.returncode>=8: raise RuntimeError('Server copy failed, see copy.txt')
    if digest(world/'bedrock_server.exe')!=BDS_HASH: raise RuntimeError('Copied server hash mismatch')
    (world/'plugins').mkdir(exist_ok=True)
    shutil.copy2(candidate,world/'plugins'/DLL)
    if digest(candidate)!=digest(world/'plugins'/DLL): raise RuntimeError('Copied plugin hash mismatch')
    dep=candidate.parent/'funchook.dll'
    if dep.exists(): shutil.copy2(dep,world/dep.name)
    props=world/'server.properties'
    settings={'server-name':'Boreal Auto Test','level-name':'Boreal-Auto-Disposable','gamemode':'creative','difficulty':'easy','allow-cheats':'true','online-mode':'true','allow-list':'true','max-players':'1','view-distance':'16','tick-distance':'4','transport':'nethernet','server-port':'19132','server-portv6':'19133','enable-lan-visibility':'true','content-log-console-output-enabled':'true'}
    lines=props.read_text(encoding='utf-8-sig',errors='strict').splitlines()
    lines=[line for line in lines if line.partition('=')[0].strip() not in (set(settings)|{'server-ip','server-udp-ports'})]
    lines.extend(f'{k}={v}' for k,v in settings.items())
    props.write_text('\n'.join(lines)+'\n',encoding='utf-8')
    shutil.copy2(props,report/'server.properties')
    return exe,{'bds_sha256':BDS_HASH,'candidate_sha256':digest(candidate),'endstone':'0.11.16','player':PLAYER,'fresh_world':True}


def main():
    if os.name!='nt': raise RuntimeError('Run on your Windows PC.')
    stamp=dt.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    report=ROOT/'Diagnostics'/('Auto-v030-'+stamp)
    world=LABS/('Boreal-v030-Auto-Test-'+stamp)
    report.mkdir(parents=True,exist_ok=False)
    r=Runner(report,world)
    try:
        exe,r.meta=prepare(report,world)
        r.save()
        r.start(exe)
        if '--full' in sys.argv:
            r.automatic(); r.clock_checks()
        elif '--remaining' in sys.argv:
            r.measure_rate(20); r.freeze('strict'); r.request('step 1',1)
        else:
            r.focused()
        if '--manual' in sys.argv: r.manual()
        else: r.auto_client()
    except (Exception, KeyboardInterrupt) as e:
        r.record('Runner stopped','unknown',f'{type(e).__name__}: {e}')
        (report/'runner-error.txt').write_text(traceback.format_exc(),encoding='utf-8')
    finally:
        try: r.close()
        except Exception as e: r.record('Shutdown exception','unknown',str(e))
        r.save()
        # Include only test evidence, never the world or full server directory.
        counts=collections.Counter(x['status'] for x in r.results)
        summary='Boreal automatic test / '+VERSION+' / runner '+RUNNER_VERSION+'\n'+str(dict(counts))+'\n\n'+'\n'.join(f'{x["status"].upper():12} {x["test"]}: {x["detail"]}' for x in r.results)
        (report/'SUMMARY.txt').write_text(summary,encoding='utf-8')
        downloads=Path.home()/'Downloads'; downloads.mkdir(exist_ok=True)
        archive=downloads/('Boreal-Auto-Report-'+stamp+'.zip')
        with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED) as z:
            for p in report.iterdir():
                if p.is_file(): z.write(p,p.name)
        print('\n'+summary+'\n\nREPORT: '+str(archive),flush=True)
        print('Upload the ZIP. Logs can contain account names and network addresses; review before sharing publicly.',flush=True)
        try: subprocess.Popen(['explorer.exe','/select,',str(archive)])
        except OSError: pass


if __name__=='__main__': main()
