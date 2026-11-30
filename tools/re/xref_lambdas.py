"""Static RTTI helper for bedrock_server.exe: lambda TypeDescriptor -> target_type thunk -> _Func_impl vtable -> code xrefs.
usage: xref_lambdas.py exe NAME_SUBSTRING"""
import re, struct, sys
exe, pat = sys.argv[1], sys.argv[2].encode()
d = open(exe, 'rb').read()
pe = struct.unpack_from('<I', d, 0x3c)[0]
n = struct.unpack_from('<H', d, pe+6)[0]; opt = struct.unpack_from('<H', d, pe+20)[0]
S = {}
for k in range(n):
    o = pe+24+opt*1+k*40
    nm = d[o:o+8].rstrip(b'\0'); vs, va, rs, rp = struct.unpack_from('<IIII', d, o+8)
    S[nm] = (va, rs, rp)
IB = 0x140000000
def f2r(f):
    for va, rs, rp in S.values():
        if rp <= f < rp+rs: return f-rp+va
tva, trs, trp = S[b'.text']; rva_, rrs, rrp = S[b'.rdata']
tx = d[trp:trp+trs]; rd = d[rrp:rrp+rrs]
def lea_xrefs(target_rva):
    out = []
    for m in re.finditer(rb'[\x48\x4c]\x8d[\x05\x0d\x15\x1d\x25\x2d\x35\x3d]', tx):
        j = m.start(); disp = struct.unpack_from('<i', tx, j+3)[0]
        if tva+j+7+disp == target_rva: out.append(tva+j)
    return out
for m in re.finditer(rb'\.\?AV[ -~]*'+re.escape(pat)+rb'[ -~]*\x00', d):
    td = f2r(m.start())-16
    thunks = lea_xrefs(td)
    print(m.group().decode()[:80], 'TD', hex(td), 'target_type thunks', [hex(t) for t in thunks])
    for t in thunks:
        va = IB+t
        for i in range(0, len(rd)-8, 8):
            if struct.unpack_from('<Q', rd, i)[0] == va:
                # walk back to find vtable start: previous qword is COL ptr (points into .rdata)
                vt = rva_+i - 8*5  # target_type is slot 5 in _Func_impl? report raw as well
                print('   thunk in vtable slot-addr', hex(rva_+i), '-> try vtable starts', [hex(rva_+i-8*k) for k in range(0,8)])
                for k in range(0, 8):
                    vstart = rva_+i-8*k
                    xs = lea_xrefs(vstart)
                    if xs: print('   vtable', hex(vstart), 'xref code', [hex(x) for x in xs])
