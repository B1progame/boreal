"""List C-string lea references and direct calls in a function range, in address order. usage: strrefs.py exe start_rva end_rva"""
import struct, sys, re
sys.argv_ = sys.argv
exe, a, b = sys.argv[1], int(sys.argv[2],16), int(sys.argv[3],16)
d = open(exe,'rb').read()
pe = struct.unpack_from('<I', d, 0x3c)[0]; n = struct.unpack_from('<H', d, pe+6)[0]; opt = struct.unpack_from('<H', d, pe+20)[0]
S=[]
for k in range(n):
    o=pe+24+opt+k*40; vs,va,rs,rp=struct.unpack_from('<IIII',d,o+8); S.append((va,max(vs,rs),rp,rs))
def r2f(r):
    for va,sz,rp,rs in S:
        if va<=r<va+rs: return r-va+rp
tf=r2f(a); code=d[tf:tf+(b-a)]
for m in re.finditer(rb'[\x48\x4c]\x8d[\x05\x0d\x15\x1d\x25\x2d\x35\x3d]|\xe8', code):
    j=m.start()
    if code[j]==0xe8:
        t=a+j+5+struct.unpack_from('<i',code,j+1)[0]; print(hex(a+j),'call',hex(t))
    else:
        t=a+j+7+struct.unpack_from('<i',code,j+3)[0]; f=r2f(t)
        if f:
            s=d[f:f+60].split(b'\0')[0]
            if len(s)>=4 and all(32<=c<127 for c in s): print(hex(a+j),'str',s.decode())
