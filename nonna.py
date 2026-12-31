#!/usr/bin/env python3
"""Camera event history: receives triggers from Home Assistant, looks for people in the MediaMTX
recordings, stores the outcome and shows it (web page and JSON API)."""
import datetime as D, hmac, json, os, re, secrets, shutil, sqlite3, subprocess, sys, tempfile, threading, time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen
# live video must open quickly and without building up delay (must be set before importing cv2)
os.environ.setdefault('OPENCV_FFMPEG_CAPTURE_OPTIONS', 'rtsp_transport;tcp|fflags;nobuffer|flags;low_delay|analyzeduration;200000|probesize;200000|threads;1')
os.environ.setdefault('OPENCV_FFMPEG_LOGLEVEL', '-8')      # ffmpeg messages could contain the password
import cv2, numpy as np
import recordings

HERE = os.path.dirname(os.path.abspath(__file__))
C = json.load(open(sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, 'config.json')))
DATA = os.path.abspath(C['data'])
_r = C.get('recognition', {})             # camera -> true/false; on if missing
if set(_r) - set(C['cameras']) or not all(isinstance(v, bool) for v in _r.values()):
    sys.exit('config.json: "recognition" accepts only cameras listed in "cameras", with value true or false')
RECOGNIZE = {t for t in C['cameras'] if _r.get(t, True)}
FOLDERS = C.get('recordings', {})            # camera -> folder of its recordings: optional, makes the previews cheaper
if set(FOLDERS) - set(C['cameras']): sys.exit('config.json: "recordings" accepts only cameras listed in "cameras"')
PHOTOS, KEPT = os.path.join(DATA, 'photos'), os.path.join(DATA, 'kept')
for d in (PHOTOS, KEPT): os.makedirs(d, exist_ok=True)
BULK = os.path.abspath(C.get('bulk_data', DATA))      # what is written often and can be made again; optional: another disk, to spare an SSD
CACHE, PREVIEWS = os.path.join(BULK, 'cache'), os.path.join(BULK, 'previews')
def check_bulk():
    """Really writes a file in BULK: if that fails the program stops with an error. It never switches to another folder."""
    try:
        for d in (CACHE, *(os.path.join(PREVIEWS, c) for c in C['cameras'])): os.makedirs(d, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=PREVIEWS, prefix='tmp') as f: f.write(b'x' * 4096); f.flush(); os.fsync(f.fileno())
    except OSError as x:
        print(f'ERROR: cannot write in {BULK} ({x.strerror}): stopping', flush=True); os._exit(1)      # from any thread
check_bulk()
W, H, WINDOW = 1280, 720, 3
MAX_WAIT = 200                                 # seconds at most before answering a request with "wait"
_fs = os.path.join(HERE, 'secrets.json')      # {"live": {"camera": "rtsp://..."}}: optional, never committed
LIVE_URLS = json.load(open(_fs)).get('live', {}) if os.path.exists(_fs) else {}
if set(LIVE_URLS) - set(C['cameras']): sys.exit('secrets.json: "live" accepts only cameras listed in "cameras"')
WATCH, LINGER = C.get('live_seconds', 20), C.get('live_linger', 180)
DOUBT = .4                                  # from here to person_threshold the image gets a second look
LIMIT = 100                                 # seconds: after that, new triggers become another event
ANIMALS = ('cat', 'dog', 'bird')
ID = re.compile(r'^[a-z]+-\d{8}-\d{6}$')
log = lambda *a: print(D.datetime.now().strftime('%H:%M:%S'), *a, flush=True)
iso = lambda t: D.datetime.fromtimestamp(t).astimezone().isoformat(timespec='milliseconds')

# ---------- access key ----------
fk = os.path.join(DATA, 'key')
if not os.path.exists(fk):
    with os.fdopen(os.open(fk, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as f: f.write(secrets.token_urlsafe(24))
KEY = open(fk).read().strip()
USERS = {u.lower() for u in C.get('tailscale_users', []) if u}

# ---------- database ----------
_dbl = threading.Lock()
_db = sqlite3.connect(os.path.join(DATA, 'events.db'), check_same_thread=False)
_db.row_factory = sqlite3.Row
_db.executescript('''PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;
CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, camera TEXT NOT NULL, start REAL NOT NULL, kind TEXT,
 outcome TEXT NOT NULL, confidence REAL, box TEXT, found_at REAL, repeats INTEGER NOT NULL DEFAULT 0,
 last_at REAL, kept INTEGER NOT NULL DEFAULT 0, verdict TEXT, analysis_seconds REAL);
CREATE INDEX IF NOT EXISTS i_start ON events(start);
CREATE TABLE IF NOT EXISTS mutes(camera TEXT PRIMARY KEY, until REAL NOT NULL);''')
def sql(q, a=()):
    with _dbl, _db: return _db.execute(q, a).fetchall()
sql("UPDATE events SET outcome='not_verified' WHERE outcome='analyzing'")

def mutes():
    """Muted cameras: camera -> end of the mute. Events are stored anyway."""
    return {r['camera']: r['until'] for r in sql('SELECT * FROM mutes WHERE until>?', (time.time(),)) if r['camera'] in C['cameras']}

def describe(r):
    e = dict(r); e['box'] = json.loads(e['box']) if e['box'] else None
    e['camera_name'] = C['cameras'].get(e['camera'], e['camera'])
    e['when'] = iso(e['start']); e['kept'] = bool(e['kept'])
    # the photo may be replaced by a better one: its address changes, so the browser does not keep the old one
    try: e['photo'] = f"/photo/{e['id']}.jpg?v={os.stat(PHOTOS + '/' + e['id'] + '.jpg').st_mtime_ns // 10**6}"
    except FileNotFoundError: e['photo'] = None
    e['video'] = f"/video/{e['id']}.mp4"; e['page'] = f"/event/{e['id']}"
    return e

# ---------- analysis ----------
ZONES = {k: [np.array(p, np.float32) for p in v] for k, v in json.load(open(os.path.join(HERE, 'zones.json'))).items()}
def in_zone(cam, b):
    z = ZONES.get(cam)
    if not z: return True
    x, y, w, h = b; p = (float(min(995, (x + w / 2) * 1000 / W)), float(min(995, (y + h) * 1000 / H)))
    return any(cv2.pointPolygonTest(q, p, False) >= 0 for q in z)

def clip_url(cam, start, duration, fmt='fmp4'):
    return f"{C['mediamtx']}/get?" + urlencode({'path': cam, 'start': iso(start), 'duration': duration, 'format': fmt})

def frames(cam, start):
    r = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-threads', '1', '-rw_timeout', '10000000', '-i', clip_url(cam, start, WINDOW), '-an',
                        '-vf', f'fps=1,scale={W}:{H}', '-frames:v', str(WINDOW), '-f', 'rawvideo', '-pix_fmt', 'bgr24', '-'],
                       capture_output=True, timeout=30)
    if r.returncode or not r.stdout: log('missing frames', cam, iso(start), r.stderr.decode(errors='replace').strip()[-160:])
    n = W * H * 3
    return [np.frombuffer(r.stdout, np.uint8, n, i * n).reshape(H, W, 3) for i in range(len(r.stdout) // n)]

_det = None
if RECOGNIZE:                                # if it is off everywhere the model takes no memory
    from detector import Det
    _det = Det(os.path.join(HERE, 'model.onnx'), C['threads'], C.get('model_colors', 'rgb'))
_one = threading.Lock()                      # one analysis at a time: the CPU stays free
_engine = threading.Lock()                   # one image at a time: live video can slip in between
def detect(im):
    with _engine:
        r = _det(im)
        # Without the grey bars, people touching the bottom edge score lower: when in doubt look again at the square image
        if getattr(_det, 'free', False) and max([p for name, p, _ in r if name == 'person'], default=0) < C['person_threshold'] \
                and any(name == 'person' and p >= DOUBT for name, p, _ in r): r = _det(im, square=True)
    time.sleep(.02); return r
_state = {c: {'active': None, 'queue': None, 'found': False, 'until': 0, 'limit': 0, 'free_at': 0, 'pause': C['pause_after_nobody'], 'last_id': None, 'last_analysis': 0} for c in C['cameras']}
_sl = threading.Lock()

def save_photo(i, im):
    for f, m, q in ((f'{PHOTOS}/{i}_m.jpg', cv2.resize(im, (480, 270), interpolation=cv2.INTER_AREA), 75), (f'{PHOTOS}/{i}.jpg', im, 82)):
        cv2.imwrite(f + '.tmp.jpg', m, [cv2.IMWRITE_JPEG_QUALITY, q]); os.replace(f + '.tmp.jpg', f)

def windows(triggers):
    """Start of the windows to check around each trigger, without repeating the shared ones."""
    x = float('-inf')
    for t in triggers:
        x = max(x, t - C['seconds_before'])
        while x < t + C['seconds_after']: yield x; x += WINDOW

class LiveVideo:
    """Low resolution live video: opens on motion and closes by itself."""
    def __init__(s, url): s.url, s.until, s.live, s.last, s.c = url, 0, False, None, threading.Condition()
    def open_until(s, until):
        with s.c:
            s.until = max(s.until, until)
            if not s.live: s.live = True; threading.Thread(target=s.read, daemon=True).start()
    def read(s):
        v = None; log('live video opened')
        try:
            while True:
                with s.c:
                    if time.time() >= s.until: s.live = False; s.last = None; return
                if v is None:
                    v = cv2.VideoCapture(s.url, cv2.CAP_FFMPEG, [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 5000, cv2.CAP_PROP_READ_TIMEOUT_MSEC, 5000])
                if not v.isOpened() or not v.grab():
                    v.release(); v = None; time.sleep(1); continue
                if s.last and time.time() - s.last[0] < .25: continue
                ok, im = v.retrieve()
                if ok:
                    with s.c: s.last = (time.time(), im); s.c.notify_all()
        except Exception as x:
            log('LIVE VIDEO ERROR', type(x).__name__)
            with s.c: s.live = False; s.last = None
        finally:
            if v is not None: v.release()
            log('live video closed')
    def newest(s, after, timeout=1):
        """The first image newer than after, or None."""
        with s.c:
            s.c.wait_for(lambda: s.last and s.last[0] > after, timeout)
            return s.last if s.last and s.last[0] > after else None
LIVE = {c: LiveVideo(u) for c, u in LIVE_URLS.items() if c in RECOGNIZE}

def watch(cam, preview):
    """Watches the live video while there are recent triggers. Returns (outcome with a person or None, whether the video had no gaps)."""
    s, d, last, seen, gap = _state[cam], LIVE[cam], time.time() - .5, 0, 0
    while time.time() < s['until']:
        x = d.newest(last)
        gap = max(gap, (x[0] if x else time.time()) - last)
        if not x: continue
        last, im = x[0], cv2.resize(x[1], (W, H)); seen += 1
        if seen == 1: preview(im)
        P = [(p, b) for name, p, b in detect(im) if name == 'person' and p >= C['person_threshold'] and in_zone(cam, b)]
        if P: p, b = max(P, key=lambda k: k[0]); return ('person', p, b, last, im), True
        time.sleep(.2)
    return None, seen > 0 and gap < 5

def improve(cam, i, t, p0):
    """After the alert, replaces the live photo with the sharper one from the recording."""
    time.sleep(max(0, t + WINDOW + .5 - time.time())); m = None
    for k, im in enumerate(frames(cam, t - 1)):
        for name, p, b in detect(im):
            if name == 'person' and p >= C['person_threshold'] and in_zone(cam, b) and (not m or p > m[0]): m = (p, b, im, t - 1 + k)
    if m:
        save_photo(i, m[2]); q = json.dumps([round(v, 4) for v in (m[1][0] / W, m[1][1] / H, m[1][2] / W, m[1][3] / H)])
        sql('UPDATE events SET confidence=?,box=?,found_at=? WHERE id=?', (max(m[0], p0), q, m[3], i))

def analyze(cam, triggers, preview=lambda im: None, stop=lambda: False):
    """(outcome, confidence, box, time, image). Stops at the first window with a person,
    or returns None if stop() becomes true."""
    animal = first = None; seen = 0; t0 = triggers[0]
    for start in windows(triggers):
        if stop(): return None
        time.sleep(max(0, start + WINDOW + 1.5 - time.time()))
        try: F = frames(cam, start)
        except subprocess.TimeoutExpired: F = []
        if F and not seen: preview(F[min(1, len(F) - 1)])     # something to show while searching
        person = None
        for i, im in enumerate(F):
            seen += 1
            if first is None or (first[3] < t0): first = ('nobody', None, None, start + i, im)
            for name, p, b in detect(im):
                if name == 'person' and p >= C['person_threshold'] and in_zone(cam, b) and (not person or p > person[1]):
                    person = ('person', p, b, start + i, im)
                elif name in ANIMALS and p >= C['animal_threshold'] and in_zone(cam, b) and (not animal or p > animal[1]):
                    animal = (name, p, b, start + i, im)
        if person: return person
    if seen == 0: return ('not_verified', None, None, None, None)
    return animal or first

def photo_only(cam, t0):
    """Recognition off: the camera is trusted and only one frame is saved."""
    time.sleep(max(0, t0 + WINDOW + 1.5 - time.time()))
    try: F = frames(cam, t0)
    except subprocess.TimeoutExpired: F = []
    return ('not_analyzed', None, None, t0 + 1 if len(F) > 1 else t0, F[min(1, len(F) - 1)] if F else None)

class Pending:
    """Triggers received during an analysis or a pause: they are checked later, on the recording."""
    def __init__(s, kind, t0): s.kind, s.triggers, s.id, s.done = kind, [t0], None, threading.Event()

def create(cam, kind, triggers, done):
    """Call it while holding _sl. Returns the id, or None if the event already exists."""
    t0 = triggers[0]; s = _state[cam]; i = f"{cam}-{D.datetime.fromtimestamp(t0):%Y%m%d-%H%M%S}"
    if sql('SELECT 1 FROM events WHERE id=?', (i,)): return None
    s['active'] = (i, done, t0, triggers); s['last_id'] = i; s['until'] = 0
    if cam in LIVE and triggers[-1] > time.time() - 60:
        s['until'] = time.time() + WATCH; s['limit'] = time.time() + LIMIT; LIVE[cam].open_until(s['until'] + 2)
    if time.time() - s['last_analysis'] > 600: s['pause'] = C['pause_after_nobody']
    sql('INSERT INTO events(id,camera,start,kind,outcome,last_at,repeats) VALUES(?,?,?,?,?,?,?)', (i, cam, t0, kind, 'analyzing', triggers[-1], len(triggers) - 1))
    threading.Thread(target=process_event, args=(cam, i, triggers, done), daemon=True).start()
    return i

def trigger(cam, kind, t0):
    """Debounce: returns (id, new, waiter). waiter.done is set when the analysis ends, waiter.id is the final event."""
    with _sl:
        s = _state[cam]; covered = C['seconds_after'] - 6          # beyond this, the analysis would cover too little after the trigger
        active = s['active']; queue = s['queue']
        def repeat(i):
            if i: sql('UPDATE events SET repeats=repeats+1, last_at=? WHERE id=?', (t0, i))
            return i, False, None
        if queue:
            if t0 > queue.triggers[-1] + covered:
                queue.triggers.append(t0)
                if len(queue.triggers) > 4: del queue.triggers[1]   # limits the work: the first and the three most recent
            return s['last_id'], False, None
        if active and s['until'] and time.time() < s['limit']:    # live: keep watching
            s['until'] = min(time.time() + WATCH, s['limit']); LIVE[cam].open_until(s['until'] + 2)
            if t0 > active[3][-1] + covered: active[3].append(t0)
            return repeat(active[0])
        if active and t0 <= active[2] + covered: return repeat(active[0])
        if not active and t0 < s['free_at'] and s['found']: return repeat(s['last_id'])
        if active or t0 < s['free_at']:
            s['queue'] = queue = Pending(kind, t0)
            if not active: threading.Thread(target=resume, args=(cam, queue), daemon=True).start()
            return s['last_id'], False, queue
        waiter = Pending(kind, t0); i = waiter.id = create(cam, kind, [t0], waiter.done)
        return (i, True, waiter) if i else (f"{cam}-{D.datetime.fromtimestamp(t0):%Y%m%d-%H%M%S}", False, None)

def resume(cam, queue):
    """When the pause is over, analyses the queued triggers."""
    s = _state[cam]; time.sleep(max(0, s['free_at'] - time.time()))
    with _sl:
        if s['queue'] is not queue: return
        s['queue'] = None; queue.id = create(cam, queue.kind, queue.triggers, queue.done)
        if not queue.id: queue.done.set()

def live_then_recording(cam, triggers, photo):
    """Live video first, then the recording. A new trigger goes straight back to the live video."""
    s = _state[cam]; unbroken = True
    def stop(): return time.time() < s['until']
    while True:
        r, good = watch(cam, photo); unbroken = unbroken and good
        if r: return r, True
        while not _one.acquire(timeout=.5):
            if stop(): break
        else:
            # if the live video worked, only the first trigger needs to be checked on the recording
            try: r = analyze(cam, triggers[:1] if unbroken else triggers[:1] + triggers[1:][-3:], stop=stop)
            finally: _one.release()
            with _sl:                                             # a trigger arriving right now must not be lost
                if r and (r[0] == 'person' or not stop()): s['limit'] = 0; return r, False

def process_event(cam, i, triggers, done):
    outcome, T, live = 'not_verified', time.time(), False
    try:
        if cam in RECOGNIZE:
            photo = lambda im: save_photo(i, im)
            if _state[cam]['until']: (outcome, p, b, t, im), live = live_then_recording(cam, triggers, photo)
            else:
                with _one: T = time.time(); outcome, p, b, t, im = analyze(cam, triggers, photo)
        else: outcome, p, b, t, im = photo_only(cam, triggers[0])
        if im is not None:
            save_photo(i, im)
        q = json.dumps([round(v, 4) for v in (b[0] / W, b[1] / H, b[2] / W, b[3] / H)]) if b else None
        sql('UPDATE events SET outcome=?,confidence=?,box=?,found_at=?,analysis_seconds=? WHERE id=?', (outcome, p, q, t, round(time.time() - T, 1), i))
    except Exception as x:
        log('ERROR', i, type(x).__name__, x); outcome = 'not_verified'
        sql("UPDATE events SET outcome='not_verified' WHERE id=?", (i,))
    finally:
        with _sl:
            s = _state[cam]; s['active'] = None; now = s['last_analysis'] = time.time()
            s['until'] = s['limit'] = 0; queue = s['queue']; s['found'] = outcome in ('person', 'not_analyzed')
            if s['found']: s['free_at'] = now + C['pause_after_person']; s['pause'] = C['pause_after_nobody']
            elif cam in LIVE: s['free_at'] = now             # watching live is cheap: no pause
            else: s['free_at'] = now + s['pause']; s['pause'] = min(C['max_pause'], s['pause'] * 2)
            if queue and s['found']:                             # the person has already been reported
                s['queue'] = None; queue.done.set()
                sql('UPDATE events SET repeats=repeats+?, last_at=? WHERE id=?', (len(queue.triggers), queue.triggers[-1], i))
            elif queue: threading.Thread(target=resume, args=(cam, queue), daemon=True).start()
        done.set(); log(i, outcome, f'{time.time() - T:.1f}s' + (' live' if live else ''))
    if cam in LIVE and outcome == 'person': LIVE[cam].open_until(time.time() + LINGER)
    if live:
        try: improve(cam, i, t, p)
        except Exception as x: log('PHOTO ERROR', i, type(x).__name__, x)

# ---------- video ----------
_vl, _vf, _two = threading.Lock(), {}, threading.Semaphore(2)     # two videos at a time, never the same one twice
def clip(e, shift=0):
    """Prepares the clip (video copied, audio converted to AAC for phones) and returns its path."""
    kept_path = f"{KEPT}/{e['id']}.mp4"
    if not shift and os.path.exists(kept_path): return kept_path
    a = e['start'] - C['video_before'] + shift; b = a + C['video_before'] + C['video_after']
    if shift: b = a + 30
    end = min(b, time.time() - 2)
    if end - a < 2: return None
    return prepare(e['camera'], a, end, f"{CACHE}/{e['id']}_{shift}.mp4", end >= b)

def prepare(cam, a, end, f, complete=True):
    with _vl:
        if len(_vf) > 500: _vf.clear()
        mine = _vf.setdefault(f, threading.Lock())
    with mine:
        if os.path.exists(f): return f
        tmp = f'{f}.{secrets.token_hex(4)}.mp4'
        with _two:
            r = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-y', '-rw_timeout', '10000000', '-i', clip_url(cam, a, round(end - a, 2)), '-c:v', 'copy',
                                '-c:a', 'aac', '-b:a', '32k', '-movflags', '+faststart', tmp], capture_output=True, timeout=60)
        if r.returncode or not os.path.exists(tmp) or os.path.getsize(tmp) < 2000:
            if os.path.exists(tmp): os.remove(tmp)
            check_bulk(); return None
        if not complete: return tmp          # still incomplete: do not cache it
        os.replace(tmp, f); trim_cache(); return f

BLOCK, MAX_CACHE = 30, 2e9
def recording(cam, start, duration):
    if not 1 <= duration <= BLOCK: raise ValueError(f'duration must be between 1 and {BLOCK} seconds')
    if start + duration > time.time() - 1: return None
    return prepare(cam, start, start + duration, f'{CACHE}/r-{cam}-{start}-{duration}.mp4')

def intervals(cam, a, b):
    """Recorded intervals between a and b, joining gaps shorter than 2 seconds."""
    try: L = json.load(urlopen(f"{C['mediamtx']}/list?" + urlencode({'path': cam, 'start': iso(a), 'end': iso(b)}), timeout=20))
    except HTTPError as x:
        if x.code == 404: return []
        raise
    T = []
    for r in L:
        i = timestamp_of(r['start']); f = i + r['duration']
        if T and i - T[-1][1] < 2: T[-1][1] = max(f, T[-1][1])
        else: T.append([i, f])
    return [[round(i, 2), round(f, 2)] for i, f in T if f - i >= 1]

def trim_cache():
    F = []
    for n in os.listdir(CACHE):
        try: i = os.stat(f'{CACHE}/{n}'); F.append((i.st_mtime, i.st_size, f'{CACHE}/{n}'))
        except FileNotFoundError: pass
    F.sort()
    total = sum(x[1] for x in F)
    for t, n, p in F:
        if total <= MAX_CACHE or time.time() - t < 120: break
        try: os.remove(p); total -= n
        except FileNotFoundError: pass

# ---------- previews: one small image per minute, to browse the recordings without opening videos ----------
def previews(cam, a=0, b=float('inf')):
    """Minutes with a preview between a and b, in order."""
    return sorted(t for t in (int(n[:-4]) for n in os.listdir(f'{PREVIEWS}/{cam}') if re.match(r'\d+\.jpg$', n)) if a <= t < b)

def make_preview(cam, t):
    f = f'{PREVIEWS}/{cam}/{t}.jpg'; tmp = f'{f}.tmp.jpg'
    try:                                     # only the full image before t is decoded: a fraction of a second of CPU
        r = subprocess.run(['nice', '-n', '15', 'ffmpeg', '-v', 'error', '-nostdin', '-y', '-threads', '1', '-skip_frame', 'nokey', '-rw_timeout', '30000000',
                            '-i', clip_url(cam, t, 1), '-an', '-frames:v', '1', '-vf', 'scale=320:180', '-q:v', '6', tmp], capture_output=True, timeout=45)
        if r.returncode or not os.path.exists(tmp) or not os.path.getsize(tmp): return False
        os.replace(tmp, f); return True
    except subprocess.TimeoutExpired: return False
    finally:
        if os.path.exists(tmp): os.remove(tmp)

def trim_previews(cam):
    """Deletes the previews older than the first recording."""
    now = time.time(); T = intervals(cam, now - 90 * 86400, now)
    for t in previews(cam, 0, T[0][0] - 60) if T else (): os.remove(f'{PREVIEWS}/{cam}/{t}.jpg')     # no recordings or no answer: nothing is deleted

SMALL = ['-threads', '1', '-skip_frame', 'nokey', '-skip_loop_filter', 'all']     # full images only, without the final smoothing
def new_previews(minute):
    """Previews of the minute just passed. Only the end of the files is read, by a single ffmpeg for all cameras."""
    P, D, I, O = [], [], [], []; tmp = tempfile.mkdtemp(dir=PREVIEWS)
    try:
        for cam, folder in FOLDERS.items():
            try:
                start, path = recordings.files(folder)[-1]
                with recordings.Recording(path) as f: x, t = f.last_image()
                if x and abs(minute + 30 - start - t) < 60: P.append((cam, x))
            except (OSError, ValueError, IndexError, TypeError) as e: log('recording not readable', cam, type(e).__name__)
        for k, (cam, x) in enumerate(P):
            D.append(os.memfd_create('part'))
            with open(D[-1], 'wb', closefd=False) as f: f.write(x)
            os.lseek(D[-1], 0, 0); I += [*SMALL, '-i', f'/proc/self/fd/{D[-1]}']; O += ['-map', f'{k}:v', '-frames:v', '1', '-vf', 'scale=320:180', '-q:v', '6', f'{tmp}/{cam}.jpg']
        if P: subprocess.run(['nice', '-n', '15', 'ffmpeg', '-v', 'error', '-nostdin', '-y', '-filter_threads', '1', *I, *O], pass_fds=D, capture_output=True, timeout=45)
        done = [cam for cam, x in P if os.path.exists(f'{tmp}/{cam}.jpg') and os.path.getsize(f'{tmp}/{cam}.jpg')]
        for cam in done: os.replace(f'{tmp}/{cam}.jpg', f'{PREVIEWS}/{cam}/{minute}.jpg')
    except subprocess.TimeoutExpired: done = []
    finally:
        for d in D: os.close(d)
        shutil.rmtree(tmp, ignore_errors=True)
    for cam in C['cameras']:                 # no folder, or something went wrong: MediaMTX
        if cam not in done and not make_preview(cam, minute): check_bulk()

def previews_from_files(cam, T):
    """Previews of the minutes T reading only the parts needed; returns the ones created."""
    F = recordings.files(FOLDERS[cam]); done = []
    for k, (start, path) in enumerate(F):
        end = F[k + 1][0] if k + 1 < len(F) else float('inf'); W = [t for t in T if t not in done and start - 60 < t < end]
        if not W: continue
        tmp = tempfile.mkdtemp(dir=PREVIEWS)
        try:
            with recordings.Recording(path) as f:
                Q = {t: f.image_at(max(0, t - start - 1)) for t in W}; Q = {t: q for t, q in Q.items() if q and start + q[2] < t + 60}
                if not Q: continue
                x = f.head + b''.join(f.at(a, b - a) for a, b in sorted({q[:2] for q in Q.values()}))
            subprocess.run(['nice', '-n', '15', 'ffmpeg', '-v', 'error', '-y', '-copyts', *SMALL, '-i', '-', '-an', '-fps_mode', 'passthrough', '-vf', 'scale=320:180,settb=1',
                            '-enc_time_base', '1', '-frame_pts', '1', '-q:v', '6', f'{tmp}/%d.jpg'], input=x, capture_output=True, timeout=90)
            N = sorted(int(n[:-4]) for n in os.listdir(tmp) if os.path.getsize(f'{tmp}/{n}'))      # the name is the second in the file
            for t, q in Q.items():
                n = next((n for n in N if q[2] - 1 <= n <= q[2] + 3), None)
                if n is not None: shutil.copyfile(f'{tmp}/{n}.jpg', f'{tmp}/x'); os.replace(f'{tmp}/x', f'{PREVIEWS}/{cam}/{t}.jpg'); done.append(t)
        finally: shutil.rmtree(tmp, ignore_errors=True)
    return done

def make_previews(cam, T):
    """Previews of consecutive minutes in a single pass; returns the ones created. MediaMTX walks through the file
    at every request: asking for a quarter of an hour once is much faster than asking for fifteen images."""
    if cam in FOLDERS:
        try:
            if done := previews_from_files(cam, T): return done
        except (OSError, ValueError, TypeError, subprocess.TimeoutExpired) as x: log('recording not readable', cam, type(x).__name__)
    if len(T) == 1: return T if make_preview(cam, T[0]) else []
    tmp = tempfile.mkdtemp(dir=PREVIEWS); done = []; one = None
    try:                                     # the first program keeps one full image per minute, the second decodes only those
        one = subprocess.Popen(['nice', '-n', '15', 'ffmpeg', '-v', 'error', '-nostdin', '-rw_timeout', '30000000', '-i', clip_url(cam, T[0], T[-1] + 60 - T[0]), '-an', '-c', 'copy',
                                '-bsf:v', "noise=drop='if(key*gte(pts*tb,ld(0)),st(0,(floor(pts*tb/60)+1)*60)*0,1)'", '-f', 'nut', '-'], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        subprocess.run(['nice', '-n', '15', 'ffmpeg', '-v', 'error', '-y', '-threads', '1', '-i', '-', '-fps_mode', 'passthrough', '-vf', 'scale=320:180,settb=1',
                        '-enc_time_base', '1', '-frame_pts', '1', '-q:v', '6', f'{tmp}/%d.jpg'], stdin=one.stdout, capture_output=True, timeout=90)
        for n in os.listdir(tmp):            # the name is the second it was taken at
            t = T[0] + int(n[:-4]) // 60 * 60
            if t in T and os.path.getsize(f'{tmp}/{n}'): os.replace(f'{tmp}/{n}', f'{PREVIEWS}/{cam}/{t}.jpg'); done.append(t)
    except subprocess.TimeoutExpired: pass
    finally:
        if one: one.kill(); one.stdout.close(); one.wait()
        shutil.rmtree(tmp, ignore_errors=True)
    return done

def batches(T):
    """Splits minutes, in order, into consecutive ones of the same quarter of an hour."""
    L = []
    for t in T:
        if L and t - L[-1][-1] == 60 and t // 900 == L[-1][-1] // 900: L[-1].append(t)
        else: L.append([t])
    return L

def missing_previews(cam, start, now):
    """Recorded minutes from start onwards without a preview."""
    have = set(previews(cam))
    return [t for a, b in intervals(cam, start, now) for t in range(-int(-max(a, start) // 60) * 60, int(min(b, now - 10)), 60) if t not in have]

# past previews are created only on request, from the options of the web page; a restart of the service cancels them
_past = {'state': 'off', 'start': 0, 'todo': [], 'left': 0, 'total': 0}      # state: off, searching, running, done, failed
_pl = threading.Lock()
def past_status():
    with _pl: return {k: _past[k] for k in ('state', 'left', 'total')}

def past_step():
    """One piece of the requested work: the search, or a quarter of an hour of one camera."""
    with _pl: job, state = _past['todo'], _past['state']        # a new request or a stop replaces the list
    if state == 'searching':
        now = time.time()
        try: L = sorted((T, c) for c in C['cameras'] for T in batches(missing_previews(c, _past['start'], now)))
        except Exception as x: log('previews', type(x).__name__, x); L = None
        with _pl:
            if _past['todo'] is not job: return
            n = sum(len(T) for T, c in L or ()); _past.update(todo=L or [], left=n, total=n, state='failed' if L is None else 'running' if n else 'done')
        return log(n, 'past previews to create')
    T, c = job[-1]; began = time.monotonic(); done = make_previews(c, T); rest = [t for t in T if t not in done]
    if rest and not done: rest.pop(0)        # not available: skipped
    with _pl:
        if _past['todo'] is not job: return
        job.pop()
        if rest: job.append((rest, c))       # the recording stops halfway: it goes on from there
        _past['left'] = sum(len(T) for T, c in job)
        if not job: _past['state'] = 'done'; log('past previews finished')
    time.sleep((time.monotonic() - began) / 2)     # leaves room for everything else

def preview_loop():
    """One image per camera every minute. Missed minutes are recovered only on request."""
    last = int(time.time() - 10) // 60 * 60; checked = float('-inf')
    for n in os.listdir(PREVIEWS):           # left behind by a sudden stop
        if n.startswith('tmp'): shutil.rmtree(f'{PREVIEWS}/{n}', ignore_errors=True)
    while True:
        try:
            minute = int(time.time() - 10) // 60 * 60
            if minute > last and not any(s['active'] for s in _state.values()):
                last = minute
                new_previews(minute)
            elif time.monotonic() - checked > 3600:
                checked = time.monotonic()
                for c in C['cameras']: trim_previews(c)
            elif past_status()['state'] in ('searching', 'running') and not any(s['active'] for s in _state.values()): past_step(); continue
        except Exception as x: log('previews', type(x).__name__, x); check_bulk(); time.sleep(60)
        time.sleep(2)

def cleanup():
    while True:
        try:
            now = time.time()
            for n in os.listdir(CACHE):
                p = f'{CACHE}/{n}'
                if now - os.path.getmtime(p) > (3600 if n.count('.') > 1 else 86400): os.remove(p)
            for days, where in ((C['photo_days_without_person'], "outcome NOT IN('person','not_analyzed','analyzing') AND kept=0"), (C['event_days'], 'kept=0')):
                for r in sql(f'SELECT id FROM events WHERE start<? AND {where}', (now - days * 86400,)):
                    for s in ('', '_m'):
                        if os.path.exists(f"{PHOTOS}/{r['id']}{s}.jpg"): os.remove(f"{PHOTOS}/{r['id']}{s}.jpg")
            sql('DELETE FROM events WHERE start<? AND kept=0', (now - C['event_days'] * 86400,))
        except Exception as x: log('cleanup', type(x).__name__, x)
        time.sleep(3600)

# ---------- live view ----------
WEBRTC = C.get('mediamtx_webrtc')            # MediaMTX WebRTC server; the live view is off if missing
def live_view(cam, quality, offer):
    """Forwards the browser's WebRTC offer to MediaMTX and returns (quality, answer). The video does not pass through here.
    Low resolution is the MediaMTX path CAMERA_sd; if it does not exist the main stream is used."""
    if not WEBRTC: raise ValueError('live view not configured')
    for q, path in ((('sd', cam + '_sd'),) if quality == 'sd' else ()) + (('hd', cam),):
        try:
            with urlopen(Request(f'{WEBRTC}/{path}/whep', offer.encode(), {'Content-Type': 'application/sdp'}), timeout=15) as x: return q, x.read().decode()
        except HTTPError as x:
            m = x.read(300).decode(errors='replace')
            if q == 'sd' and 'not configured' in m: continue
            log('live view', cam, q, x.code, m); return None
        except (URLError, TimeoutError) as x: log('live view', cam, q, type(x).__name__); return None

# ---------- web ----------
def timestamp_of(s):
    d = D.datetime.fromisoformat(s); return d.timestamp()

class Web(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'; server_version = 'Nonna'; sys_version = ''; timeout = 60
    def log_message(s, *a): pass
    def send(s, code, body, kind='application/json; charset=utf-8', extra=()):
        if not isinstance(body, bytes): body = json.dumps(body, ensure_ascii=False).encode()
        s.send_response(code); s.send_header('Content-Type', kind); s.send_header('Content-Length', str(len(body)))
        s.send_header('X-Content-Type-Options', 'nosniff'); s.send_header('Referrer-Policy', 'no-referrer')
        for k, v in extra: s.send_header(k, v)
        s.end_headers()
        if s.command != 'HEAD': s.wfile.write(body)
    def is_local(s):
        """True only for programs on this computer (not for what comes through a proxy)."""
        return s.client_address[0] == '127.0.0.1' and not any(h.lower().startswith(('x-forwarded', 'tailscale-', 'forwarded')) for h in s.headers)
    def allowed(s, q):
        if s.is_local(): return True
        # "tailscale serve" runs on this computer and states who is connecting (it strips the header if it comes from outside)
        if s.client_address[0] == '127.0.0.1' and s.headers.get('Tailscale-User-Login', '').lower() in USERS: return True
        try: c = SimpleCookie(s.headers.get('Cookie', '')).get('key')
        except Exception: c = None
        a = s.headers.get('Authorization', '')
        for v in (q.get('k', ''), c.value if c else '', a[7:] if a.startswith('Bearer ') else ''):
            if v and hmac.compare_digest(v.encode(), KEY.encode()): return True
        return False
    def file(s, p, kind, cache='private, max-age=86400'):
        n = os.path.getsize(p); a, b, code = 0, n - 1, 200
        m = re.match(r'bytes=(\d*)-(\d*)$', s.headers.get('Range', ''))
        if m and (m[1] or m[2]):
            if m[1]: a = int(m[1]); b = min(int(m[2]), n - 1) if m[2] else n - 1
            else: a = max(0, n - int(m[2]))
            if a > b: return s.send(416, b'', 'text/plain', [('Content-Range', f'bytes */{n}')])
            code = 206
        s.send_response(code); s.send_header('Content-Type', kind); s.send_header('Content-Length', str(b - a + 1)); s.send_header('Accept-Ranges', 'bytes'); s.send_header('Cache-Control', cache)
        if code == 206: s.send_header('Content-Range', f'bytes {a}-{b}/{n}')
        s.end_headers()
        if s.command == 'HEAD': return
        with open(p, 'rb') as f:
            f.seek(a); left = b - a + 1
            while left > 0:
                d = f.read(min(262144, left))
                if not d: break
                s.wfile.write(d); left -= len(d)
    def event(s, i):
        r = sql('SELECT * FROM events WHERE id=?', (i,)) if ID.match(i) else None
        return r[0] if r else None
    def do_HEAD(s): s.do_GET()
    def do_GET(s):
        try: s.read()
        except (BrokenPipeError, ConnectionResetError, TimeoutError): s.close_connection = True
        except (ValueError, KeyError) as x: s.send(400, {'error': str(x)})
        except Exception as x: log('GET', type(x).__name__, x); s.send(500, {'error': 'internal error'})
    def read(s):
        u = urlsplit(s.path); q = {k: v[0] for k, v in parse_qs(u.query).items()}; P = u.path
        if P == '/health': return s.send(200, {'ok': True})
        if not s.allowed(q): return s.send(403, 'Restricted access: open the link that includes the key.'.encode(), 'text/plain; charset=utf-8')
        if 'k' in q and not P.startswith('/api/'):   # removes the key from the address and remembers it
            del q['k']
            return s.send(303, b'', 'text/plain', [('Location', P + ('?' + urlencode(q) if q else '')), ('Set-Cookie', f'key={KEY}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Lax')])
        if P in ('/', '/recordings', '/live') or P.startswith('/event/'):
            return s.send(200, open(os.path.join(HERE, 'page.html'), 'rb').read(), 'text/html; charset=utf-8', [('Cache-Control', 'no-cache')])
        if P == '/api/cameras': return s.send(200, C['cameras'])
        if P == '/api/previews': return s.send(200, {**past_status(), 'enabled': C.get('previews', True)})
        if P == '/api/mutes': return s.send(200, {c: iso(t) for c, t in mutes().items()})
        if P == '/api/events':
            w, a = [], []
            if q.get('camera'): w.append('camera=?'); a.append(q['camera'])
            if q.get('outcome') == 'animal': w.append("outcome IN('cat','dog','bird')")
            elif q.get('outcome'): w.append('outcome=?'); a.append(q['outcome'])
            if q.get('from'): w.append('start>=?'); a.append(timestamp_of(q['from']))
            if q.get('to'): w.append('start<?'); a.append(timestamp_of(q['to']))
            a.append(max(1, min(500, int(q.get('limit', 100)))))
            R = sql('SELECT * FROM events' + (' WHERE ' + ' AND '.join(w) if w else '') + ' ORDER BY start DESC LIMIT ?', a)
            return s.send(200, {'events': [describe(r) for r in R]})
        if P == '/api/recordings':
            if q.get('camera') not in C['cameras']: raise ValueError('unknown camera')
            g = D.datetime.fromisoformat(q.get('day') or D.date.today().isoformat())
            a = g.timestamp(); b = (g + D.timedelta(days=1)).timestamp()
            return s.send(200, {'camera': q['camera'], 'start': a, 'end': b, 'block': BLOCK, 'previews': previews(q['camera'], a, b), 'intervals': intervals(q['camera'], a, min(b, time.time()))})
        m = re.match(r'/recording/([a-z]+)-(\d{9,11})-(\d{1,3})\.mp4$', P)
        if m:
            if m[1] not in C['cameras']: raise ValueError('unknown camera')
            f = recording(m[1], int(m[2]), int(m[3]))
            return s.file(f, 'video/mp4') if f else s.send(404, {'error': 'recording not available'})
        m = re.match(r'/preview/([a-z]+)-(\d{9,11})\.jpg$', P)
        if m:
            f = f'{PREVIEWS}/{m[1]}/{m[2]}.jpg'
            return s.file(f, 'image/jpeg') if m[1] in C['cameras'] and os.path.exists(f) else s.send(404, {'error': 'no preview'})
        if P == '/api/summary':
            g = q.get('day') or D.date.today().isoformat(); a = timestamp_of(g + 'T00:00:00'); b = (D.datetime.fromisoformat(g) + D.timedelta(days=1)).timestamp()
            R = sql('SELECT camera,outcome,count(*) n,min(start) first_at,max(start) last_at FROM events WHERE start>=? AND start<? GROUP BY 1,2', (a, b))
            return s.send(200, {'day': g, 'totals': [dict(r, first_at=iso(r['first_at']), last_at=iso(r['last_at'])) for r in R]})
        m = re.match(r'/(api/events|photo|video)/([a-z]+-\d{8}-\d{6})(_m)?(\.jpg|\.mp4)?$', P); e = s.event(m[2]) if m else None
        if not e: return s.send(404, {'error': 'not found'})
        if m[1] == 'api/events': return s.send(200, describe(e))
        if m[1] == 'photo':
            f = f"{PHOTOS}/{e['id']}{m[3] or ''}.jpg"
            return s.file(f, 'image/jpeg') if os.path.exists(f) else s.send(404, {'error': 'photo not available'})
        sp = int(q.get('shift', 0))
        if sp % 30 or abs(sp) > 600: raise ValueError('shift must be a multiple of 30, at most 600')
        f = clip(e, sp)
        return s.file(f, 'video/mp4', 'no-store') if f else s.send(404, {'error': 'video not available'})
    def do_POST(s):
        try: s.write()
        except (BrokenPipeError, ConnectionResetError, TimeoutError): s.close_connection = True
        except (ValueError, KeyError) as x: s.send(400, {'error': str(x)})
        except Exception as x: log('POST', type(x).__name__, x); s.send(500, {'error': 'internal error'})
    def write(s):
        n = int(s.headers.get('Content-Length') or 0)
        if n > 50000: s.close_connection = True; return s.send(413, {'error': 'too large'})
        body = s.rfile.read(n); P = urlsplit(s.path).path
        if not s.allowed({}): return s.send(403, {'error': 'restricted access'})
        if 'application/json' not in s.headers.get('Content-Type', ''): return s.send(415, {'error': 'JSON required'})
        d = json.loads(body or b'{}')
        if P == '/api/trigger':
            if not s.is_local(): return s.send(403, {'error': 'only from this computer'})
            cam = d['camera']
            if cam not in C['cameras']: raise ValueError('unknown camera')
            t0 = timestamp_of(d['when']) if d.get('when') else time.time()
            i, new, waiter = trigger(cam, str(d.get('kind', 'motion'))[:20], t0)
            expired = False
            if d.get('wait') and waiter:
                expired = not waiter.done.wait(MAX_WAIT); new = expired or bool(waiter.id); i = waiter.id or i
            e = s.event(i) if i else None
            # notify: only new events with a person, or when the check failed or takes too long
            muted = cam in mutes()
            return s.send(200, {'id': i, 'new': new, 'muted': muted, 'outcome': e['outcome'] if e else None, 'confidence': e['confidence'] if e else None,
                                 'notify': not muted and bool(expired or new and e and e['outcome'] in ('person', 'not_analyzed', 'not_verified'))})
        if P == '/api/previews':
            if not C.get('previews', True): return s.send(409, {'error': 'previews are turned off in config.json'})
            h = d.get('hours', 0)
            if not d.get('stop') and (type(h) not in (int, float) or not 0 <= h <= 2160): raise ValueError('hours must be between 0 (everything) and 2160')
            with _pl:
                if d.get('stop'): _past.update(state='off', todo=[], left=0, total=0)
                elif _past['state'] not in ('searching', 'running'): _past.update(state='searching', todo=[], left=0, total=0, start=time.time() - (h or 2160) * 3600)
            return s.send(200, past_status())
        if P == '/api/live':
            cam, q, offer = d.get('camera'), d.get('quality', 'sd'), d.get('sdp')
            if cam not in C['cameras']: raise ValueError('unknown camera')
            if q not in ('sd', 'hd') or not isinstance(offer, str) or not offer.startswith('v=0'): raise ValueError('invalid value')
            r = live_view(cam, q, offer)
            return s.send(200, {'quality': r[0], 'sdp': r[1]}) if r else s.send(502, {'error': 'camera not available'})
        if P == '/api/mute':
            cam, hours = d.get('camera'), d.get('hours')
            if cam not in C['cameras']: raise ValueError('unknown camera')
            if type(hours) not in (int, float) or not 0 <= hours <= 720: raise ValueError('duration must be between 0 (unmute) and 720 hours')
            if hours: sql('INSERT OR REPLACE INTO mutes VALUES(?,?)', (cam, time.time() + hours * 3600))
            else: sql('DELETE FROM mutes WHERE camera=?', (cam,))
            log(cam, f'muted for {hours:g} hours' if hours else 'unmuted')
            return s.send(200, {c: iso(t) for c, t in mutes().items()})
        m = re.match(r'/api/events/([a-z]+-\d{8}-\d{6})/(keep|verdict)$', P); e = s.event(m[1]) if m else None
        if not e: return s.send(404, {'error': 'not found'})
        if m[2] == 'verdict':
            v = d.get('value')
            if v not in ('right', 'wrong', None): raise ValueError('invalid value')
            sql('UPDATE events SET verdict=? WHERE id=?', (v, e['id']))
        else:
            if time.time() < e['start'] + C['video_after'] + 3: return s.send(409, {'error': 'video still being recorded, try again shortly'})
            f = clip(e)
            if not f: return s.send(404, {'error': 'video no longer available'})
            kept_path = f"{KEPT}/{e['id']}.mp4"
            if f != kept_path: shutil.copyfile(f, kept_path + '.tmp'); os.replace(kept_path + '.tmp', kept_path)
            sql('UPDATE events SET kept=1 WHERE id=?', (e['id'],))
        s.send(200, describe(s.event(e['id'])))

class Server(ThreadingHTTPServer):
    daemon_threads = True
    def handle_error(s, request, client):     # a browser closing a video halfway is normal
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)): super().handle_error(request, client)

if __name__ == '__main__':
    if _det: _det(np.zeros((H, W, 3), np.uint8))       # warm-up run: loads everything now
    threading.Thread(target=cleanup, daemon=True).start()
    if C.get('previews', True): threading.Thread(target=preview_loop, daemon=True).start()
    w = Server((C['listen'], C['port']), Web)
    log(f"ready on {C['listen']}:{C['port']}, data in {DATA}, previews in {PREVIEWS}, recognition: {', '.join(sorted(RECOGNIZE)) or 'off'}"); w.serve_forever()
