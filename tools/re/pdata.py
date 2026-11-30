"""Lookup function bounds via .pdata and list direct callers. usage: pdata.py exe rva [rva...]"""
import struct, sys, re, bisect
d = open(sys.argv[1], 'rb').read()
pe = struct.unpack_from('<I', d, 0x3c)[0]
n = struct.unpack_from('<H', d, pe+6)[0]; opt = struct.unpack_from('<H', d, pe+20)[0]
S = {}
for k in range(n):
    o = pe+24+opt+k*40; nm = d[o:o+8].rstrip(b'\0'); vs, va, rs, rp = struct.unpack_from('<IIII', d, o+8); S[nm] = (va, rs, rp)
pv, ps, pp = S[b'.pdata']
ents = [struct.unpack_from('<III', d, pp+i*12) for i in range(ps//12)]
starts = [e[0] for e in ents]
def func(rva):
    i = bisect.bisect_right(starts, rva)-1
    return ents[i] if i >= 0 and ents[i][0] <= rva < ents[i][1] else None
tva, trs, trp = S[b'.text']; tx = d[trp:trp+trs]
if __name__ == '__main__':
    callers = {}
    for m in re.finditer(rb'\xe8', tx):
        j = m.start()
        if j+5 > len(tx): break
        t = tva+j+5+struct.unpack_from('<i', tx, j+1)[0]
        callers.setdefault(t, []).append(tva+j)
    for a in sys.argv[2:]:
        r = int(a, 16); f = func(r)
        print(a, '-> func', f and (hex(f[0]), hex(f[1])))
        if f:
            cs = callers.get(f[0], [])
            print('  direct callers:', [hex(c)+'@'+(lambda g: hex(g[0]) if g else '?')(func(c)) for c in cs[:12]], len(cs))
