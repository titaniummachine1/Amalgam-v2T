"""bsp_friction.py — extract per-surface friction from the BSP SURF lump.

LUMP_SURFACE = 13. Each entry is 12 bytes: uint16 friction, uint16 flags,
int32 texname id. Surfedges (lump 14) reference surfaces as int32 indices; face
texinfo (lump 13-adjacent, actually texinfo) maps faces to surfaces. For the
movement sim we only need: what friction is the player standing on. Practical
approach: build a surface->friction table and a face->surface map, then let the
caller query by point via the existing brush soup.

Usage: python ml/bsp_friction.py <bsp> -> prints the friction histogram.
"""
import struct
import sys
from collections import Counter

LUMP_SURFACE = 13
LUMP_SURFEDGES = 14
LUMP_TEXINFO = 6


def read_lump_raw(path, idx):
    """Read a lump straight from the VBSP header directory (lump 13 = SURF)."""
    with open(path, 'rb') as fh:
        hdr = fh.read(8)
        if hdr[:4] != b'VBSP':
            raise ValueError('not VBSP: %r' % hdr[:4])
        ver = struct.unpack('<i', hdr[4:8])[0]
        numlumps = struct.unpack('<i', fh.read(4))[0]
        lumpinfo = struct.unpack('<%di' % (numlumps * 2), fh.read(numlumps * 8))
        if idx >= numlumps:
            return None
        fo, fl = lumpinfo[idx * 2], lumpinfo[idx * 2 + 1]
        if fl == 0 or fo < 0:
            return None
        fh.seek(fo)
        return fh.read(fl)


def main():
    from srctools.bsp import BSP
    path = sys.argv[1]
    b = BSP(path)
    surf = read_lump(b, 'surf')
    if surf is None or len(surf) % 12 != 0:
        print('no SURF lump (len=%s)' % (None if surf is None else len(surf)))
        return
    n = len(surf) // 12
    fr = []
    for i in range(n):
        f, flags, tex = struct.unpack_from('<HHi', surf, i * 12)
        fr.append(f)
    c = Counter(fr)
    print('surfaces=%d  friction values: %s' % (n, dict(c.most_common(12))))
    print('distinct friction: %s' % sorted(set(fr)))


if __name__ == '__main__':
    main()