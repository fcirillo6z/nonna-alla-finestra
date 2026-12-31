"""Reads MediaMTX recordings (fragmented MP4) without going through them from the beginning.

A file is a header followed by independent parts of about one second. The files have no index, but every part states its
time: the wanted one is found by getting closer with a few reads."""
import glob, os, re
from datetime import datetime

NAME = re.compile(r'(\d{4}-\d\d-\d\d)_(\d\d)-(\d\d)-(\d\d)-(\d{6})_([+-]\d{4})\.mp4$')
def files(folder):
    """[(start, path)] in order; only names like the recordPath of mediamtx.example.yml are recognised."""
    L = []
    for p in glob.glob(os.path.join(glob.escape(folder), '*.mp4')):
        m = NAME.search(p)
        if m: L.append((datetime.strptime('{} {}:{}:{}.{} {}'.format(*m.groups()), '%Y-%m-%d %H:%M:%S.%f %z').timestamp(), p))
    return sorted(L)

num = lambda x, i, n=4: int.from_bytes(x[i:i + n], 'big')
def boxes(x, i=0, end=None):
    """(type, start of the content, end) of the MP4 boxes inside x."""
    end = len(x) if end is None else end
    while i + 8 <= end:
        n, h = num(x, i), 8
        if n == 1: n, h = num(x, i + 8, 8), 16
        if n < h or i + n > end: return
        yield x[i + 4:i + 8], i + h, i + n; i += n
def child(x, kind, i=0, end=None):
    return next(((a, b) for k, a, b in boxes(x, i, end) if k == kind), None)

class Recording:
    def __init__(s, path):
        s.f = open(path, 'rb'); s.size = os.fstat(s.f.fileno()).st_size; s.head = b''
        while True:                          # header: everything up to and including "moov"
            a = len(s.head); h = s.at(a, 8); n = num(h, 0)
            if len(h) < 8 or not 8 <= n <= 1 << 20: raise ValueError('not a recording')
            s.head += s.at(a, n)
            if h[4:] == b'moov': break
        a, b = child(s.head, b'moov'); s.first = len(s.head); s.track = None
        for k, i, e in boxes(s.head, a, b):
            if k != b'trak': continue
            t, m = child(s.head, b'tkhd', i, e), child(s.head, b'mdia', i, e); d, h = child(s.head, b'mdhd', *m), child(s.head, b'hdlr', *m)
            if s.head[h[0] + 8:h[0] + 12] == b'vide':
                s.track = num(s.head, t[0] + (20 if s.head[t[0]] else 12)); s.scale = num(s.head, d[0] + (20 if s.head[d[0]] else 12))
        if s.track is None: raise ValueError('no video')
    def __enter__(s): return s
    def __exit__(s, *a): s.f.close()
    def at(s, i, n): s.f.seek(i); return s.f.read(n)
    def part(s, x, i):
        """(seconds from the start of the file, whether it contains a full image) of the video in the part at x[i]."""
        for k, a, e in boxes(x, i + 8, i + num(x, i)):
            if k != b'traf': continue
            h, _ = child(x, b'tfhd', a, e)
            if num(x, h + 4) != s.track: continue
            f = num(x, h, 4) & 0xffffff; j = h + 8 + (8 if f & 1 else 0) + sum(4 for b in (2, 8, 16) if f & b)
            usual = num(x, j) if f & 32 else 0x10000; full = False; d, _ = child(x, b'tfdt', a, e); t = num(x, d + 4, 8 if x[d] else 4) / s.scale
            for k, r, _ in boxes(x, a, e):
                if k != b'trun': continue
                f, n = num(x, r) & 0xffffff, num(x, r + 4); j = r + 8 + (4 if f & 1 else 0); first = None
                if f & 4: first = num(x, j); j += 4
                step = sum(4 for b in (0x100, 0x200, 0x400, 0x800) if f & b); o = sum(4 for b in (0x100, 0x200) if f & b)
                for q in range(n):
                    g = first if q == 0 and first is not None else num(x, j + q * step + o) if f & 0x400 else usual
                    full = full or not g & 0x10000
            return t, full
        return None, False
    def parts(s, start, n):
        """(position, end, seconds, full image) of the complete parts found in n bytes from start."""
        x = s.at(max(start, s.first), n); base = max(start, s.first); i = x.find(b'moof') - 4
        while i >= 0:                        # "moof" could also appear by chance inside the images
            j = i + num(x, i)
            if j > i + 8 and x[j + 4:j + 8] == b'mdat': break
            i = x.find(b'moof', i + 5) - 4
        while 0 <= i and x[i + 4:i + 8] == b'moof':
            j = i + num(x, i); e = j + num(x, j)
            if j + 8 > len(x) or e > len(x): return
            yield (base + i, base + e, *s.part(x, i)); i = e
    def last_image(s, limit=16 << 20):
        """The most recent part with a full image, ready for ffmpeg, and its time."""
        n = 1 << 20
        while True:
            L = [p for p in s.parts(s.size - n, n) if p[3]]
            if L: a, e, t, _ = L[-1]; return s.head + s.at(a, e - a), t
            if n >= limit or n >= s.size: return None, None
            n *= 2
    def image_at(s, t):
        """(position, end, seconds) of the first part with a full image from second t onwards."""
        a, b, ta, tb = s.first, s.size, 0, None
        for k in range(12):                  # a is always before t: it gets closer in proportion, then by halves
            if b - a < 1 << 20: break
            i = a + (b - a) // 2 if tb is None or tb <= ta or k > 5 else a + int((b - a) * min(.95, max(.05, (t - ta) / (tb - ta) - .02)))
            p = next(s.parts(i, 1 << 20), None) or next(s.parts(i, 8 << 20), None)
            if not p or p[2] is None or p[2] >= t: b = i; tb = p[2] if p and p[2] is not None else tb
            else:
                if p[0] <= a: break
                a, ta = p[0], p[2]
        end = min(s.size, a + (64 << 20))
        while a < end:
            last = a
            for n in (1 << 20, 8 << 20):
                for i, e, q, full in s.parts(a, n):
                    last = e
                    if full and q is not None and q >= t: return i, e, q
                if last > a: break
            else: return None
            a = last
