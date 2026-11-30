"""Find strings matching regex in exe and the functions that reference them. usage: findstr.py exe regex"""
import struct, sys, re, bisect
exe, rx = sys.argv[1], sys.argv[2].encode()
d = open(exe,'rb').read()
pe = struct.unpack_from('<I', d, 0x3c)[0]; n = struct.unpack_from('<H', d, pe+6)[0]; opt = struct.unpack_from('<H', d, pe+20)[0]
S={}
for k in range(n):
    o=pe+24+opt+k*40; nm=d[o:o+8].rstrip(b'\0'); vs,va,rs,rp=struct.unpack_from('<IIII',d,o+8); S[nm]=(va,max(vs,rs),rp,rs)
pv,ps,pp=S[b'.pdata'][0],S[b'.pdata'][3],S[b'.pdata'][2]
ents=[struct.unpack_from('<III',d,pp+i*12) for i in range(ps//12)]; starts=[e[0] for e in ents]
def func(r):
    i=bisect.bisect_right(starts,r)-1
    return ents[i] if i>=0 and ents[i][0]<=r<ents[i][1] else None
tva,tsz,tp,trs=S[b'.text']; tx=d[tp:tp+trs]
def f2r(f):
    for va,sz,rp,rs in S.values():
        if rp<=f<rp+rs: return f-rp+va
refs={}
for m in re.finditer(rb'[\x48\x4c]\x8d[\x05\x0d\x15\x1d\x25\x2d\x35\x3d]', tx):
    j=m.start(); t=tva+j+7+struct.unpack_from('<i',tx,j+3)[0]; refs.setdefault(t,[]).append(tva+j)
for m in re.finditer(rb'[ -~]*'+rx+rb'[ -~]*\x00', d):
    r=f2r(m.start())
    if m.start()>0 and d[m.start()-1:m.start()]!=b'\0': continue
    xs=refs.get(r,[])
    print(m.group()[:70].decode(), [ (hex(x), hex(func(x)[0]) if func(x) else '?') for x in xs[:4]])
