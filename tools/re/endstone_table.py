"""List the BDS function RVAs that Endstone knows by name, straight from endstone_runtime.dll.

Endstone embeds a table of 24-byte entries {const char *name, size_t length, uint64 rva} for the Bedrock functions it hooks or calls.
After a Minecraft update this is the fastest way to get the new addresses of Level::tick, LevelChunk::tickImpl, CircuitSceneGraph::update,
WeatherManager::updateWeather and friends: install the new Endstone, run this against its endstone_runtime.dll.

usage: endstone_table.py <path to endstone_runtime.dll> [substring filter] [--max-rva 0x0e04d000]
"""
import re
import struct
import sys


def main():
    path = sys.argv[1]
    flt = next((a for a in sys.argv[2:] if not a.startswith('--')), '')
    max_rva = 0x0E04D000  # SizeOfImage of bedrock_server.exe 1.26.65.1; pass --max-rva for another build
    if '--max-rva' in sys.argv:
        max_rva = int(sys.argv[sys.argv.index('--max-rva') + 1], 16)
    d = open(path, 'rb').read()
    pe = struct.unpack_from('<I', d, 0x3C)[0]
    n = struct.unpack_from('<H', d, pe + 6)[0]
    opt = struct.unpack_from('<H', d, pe + 20)[0]
    image_base = struct.unpack_from('<Q', d, pe + 24 + 24)[0]
    secs = []
    for k in range(n):
        o = pe + 24 + opt + k * 40
        name = d[o:o + 8].rstrip(b'\0')
        vs, va, rs, rp = struct.unpack_from('<IIII', d, o + 8)
        secs.append((name, va, max(vs, rs), rp, rs))

    def r2f(rva):
        for _, va, sz, rp, rs in secs:
            if va <= rva < va + rs:
                return rva - va + rp
        return None

    rd = next(s for s in secs if s[0] == b'.rdata')
    out = {}
    for off in range(rd[3], rd[3] + rd[4] - 24, 8):
        p, ln, val = struct.unpack_from('<QQQ', d, off)
        if not (image_base < p < image_base + 0x2000000 and 4 < ln < 600 and 0 < val < max_rva):
            continue
        f = r2f(p - image_base)
        if f is None:
            continue
        s = d[f:f + ln]
        if len(s) == ln and s.isascii() and s.startswith(b'?') and d[f + ln:f + ln + 1] == b'\0':
            out[s.decode()] = val
    for name, val in sorted(out.items(), key=lambda kv: kv[1]):
        if flt.lower() in name.lower():
            print(f'0x{val:08x}  {name}')
    print(f'# {len(out)} named functions', file=sys.stderr)


if __name__ == '__main__':
    main()
