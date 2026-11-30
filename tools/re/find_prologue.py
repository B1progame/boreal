"""Find where a known function prologue lives in a (new) bedrock_server.exe.

After a Minecraft update the byte patterns of the hook sites in docs/ARCHITECTURE.md usually still exist, only moved.
usage: find_prologue.py <bedrock_server.exe> "55 41 57 41 56 ... " [more bytes patterns]
Wildcards: use ?? for a byte that may differ (for example a stack-frame size). Prints the RVA of every match in .text.
"""
import re
import struct
import sys


def main():
    exe = sys.argv[1]
    d = open(exe, 'rb').read()
    pe = struct.unpack_from('<I', d, 0x3C)[0]
    n = struct.unpack_from('<H', d, pe + 6)[0]
    opt = struct.unpack_from('<H', d, pe + 20)[0]
    text = None
    for k in range(n):
        o = pe + 24 + opt + k * 40
        if d[o:o + 8].rstrip(b'\0') == b'.text':
            vs, va, rs, rp = struct.unpack_from('<IIII', d, o + 8)
            text = (va, rp, rs)
    va, rp, rs = text
    code = d[rp:rp + rs]
    for pat in sys.argv[2:]:
        parts = pat.split()
        rx = b''.join(b'.' if p == '??' else re.escape(bytes([int(p, 16)])) for p in parts)
        hits = [m.start() for m in re.finditer(rx, code, re.S)]
        print(f'{pat[:60]}...: {len(hits)} match(es)', ', '.join(f'0x{va + h:08x}' for h in hits[:8]))


if __name__ == '__main__':
    main()
