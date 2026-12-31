"""Tests for debounce, access and API, with a fake detector and fake recordings. No cameras needed."""
import http.client, http.server, importlib.util, json, os, shutil, subprocess, sys, tempfile, threading, time, types, unittest
import numpy as np
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); import recordings
T = tempfile.mkdtemp()
for f, d in (('nonna.py', 'nonna.py'), ('page.html', 'page.html'), ('zones.example.json', 'zones.json')): shutil.copy(f'{ROOT}/{f}', f'{T}/{d}')
C = json.load(open(f'{ROOT}/config.example.json')); C.update(data=f'{T}/data', bulk_data=f'{T}/bulk', port=0, tailscale_users=['io@example.com'])
json.dump(C, open(f'{T}/config.json', 'w'))
FINDS = []                                                     # what the fake detector "sees"
fake = types.ModuleType('detector'); fake.Det = lambda *a: (lambda im: list(FINDS))
sys.modules['detector'] = fake; _argv, sys.argv = sys.argv, ['nonna', f'{T}/config.json']
_s = importlib.util.spec_from_file_location('nonna', f'{T}/nonna.py'); E = importlib.util.module_from_spec(_s); _s.loader.exec_module(E); sys.argv = _argv
E.frames = lambda cam, t: [np.zeros((E.H, E.W, 3), np.uint8)] * 3
INSIDE, OUTSIDE = [600, 300, 80, 300], [600, 50, 80, 200]        # feet inside and outside the example zone

class Tests(unittest.TestCase):
    @classmethod
    def setUpClass(c):
        c.w = E.Server(('127.0.0.1', 0), E.Web); threading.Thread(target=c.w.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(c): c.w.shutdown(); c.w.server_close(); shutil.rmtree(T)
    def setUp(s):
        FINDS.clear(); E.sql('DELETE FROM events')
        for v in E._state.values(): v.update(active=None, queue=None, found=False, free_at=0, last_id=None, pause=C['pause_after_nobody'], last_analysis=0)
    def ask(s, via, body=None, **h):
        c = http.client.HTTPConnection('127.0.0.1', s.w.server_port, timeout=10)
        c.request('POST' if body is not None else 'GET', via, json.dumps(body) if body is not None else None, {'Content-Type': 'application/json', **{k.replace('_', '-'): v for k, v in h.items()}})
        r = c.getresponse(); b = r.read(); c.close(); return r.status, b
    def fire(s, cam, when):
        return json.loads(s.ask('/api/trigger', {'camera': cam, 'when': E.iso(when), 'wait': True})[1])
    def test_person_and_debounce(s):
        FINDS.append(('person', .9, INSIDE)); t = time.time() - 100
        a = s.fire('garden', t); b = s.fire('garden', t + 5)
        s.assertEqual((a['outcome'], a['notify']), ('person', True))
        s.assertEqual((b['id'], b['new'], b['notify']), (a['id'], False, False))
        s.assertEqual(json.loads(s.ask('/api/events/' + a['id'])[1])['repeats'], 1)
    def test_discards(s):
        FINDS.append(('person', .9, OUTSIDE)); s.assertEqual(s.fire('garden', time.time() - 100)['outcome'], 'nobody')
        FINDS[:] = [('person', .69, INSIDE)]; s.assertEqual(s.fire('entrance', time.time() - 100)['outcome'], 'nobody')
    def test_animal(s):
        FINDS.append(('cat', .6, INSIDE)); r = s.fire('garden', time.time() - 100); s.assertEqual((r['outcome'], r['notify']), ('cat', False))
    def test_no_video_notifies(s):
        v, E.frames = E.frames, lambda *a: []
        try: r = s.fire('garden', time.time() - 100)
        finally: E.frames = v
        s.assertEqual((r['outcome'], r['notify']), ('not_verified', True))
    def test_growing_pause(s):
        P = []
        for i in range(4): E._state['garden']['free_at'] = 0; s.fire('garden', time.time() - 100 + i * 2); P.append(E._state['garden']['pause'])
        s.assertEqual(P, [20, 40, 60, 60])
    def test_recognition_off(s):
        E.RECOGNIZE.discard('entrance'); FINDS.append(('person', .9, INSIDE)); t = time.time() - 100
        try: a, b, g = s.fire('entrance', t), s.fire('entrance', t + 5), s.fire('garden', t)
        finally: E.RECOGNIZE.add('entrance')
        s.assertEqual((a['outcome'], a['confidence'], a['notify']), ('not_analyzed', None, True))
        s.assertEqual((b['id'], b['new']), (a['id'], False)); s.assertEqual(g['outcome'], 'person')
        s.assertTrue(json.loads(s.ask('/api/events/' + a['id'])[1])['photo'])
    def test_preview_photo(s):
        v, gate = E.frames, threading.Event()
        def slow(cam, t):
            if slow.n: gate.wait(10)
            slow.n += 1; return v(cam, t)
        slow.n = 0; E.frames = slow
        read = lambda: json.loads(s.ask('/api/events/' + i)[1])
        try:
            i = json.loads(s.ask('/api/trigger', {'camera': 'garden', 'when': E.iso(time.time() - 100)})[1])['id']
            for _ in range(50):
                e = read()
                if e['photo']: break
                time.sleep(.1)
            first = e['photo']; s.assertEqual((e['outcome'], first.split('?')[0]), ('analyzing', f'/photo/{i}.jpg')); s.assertEqual(s.ask(first)[0], 200)
        finally:
            gate.set()
            while E._state['garden']['active']: time.sleep(.05)
            E.frames = v
        e = read(); s.assertEqual((e['outcome'], e['photo'].split('?')[0]), ('nobody', f'/photo/{i}.jpg')); s.assertNotEqual(e['photo'], first)
    def overlapping(s, *shots, finds):
        """A person is found only where finds(time) is true; the other triggers arrive while the first is being analysed."""
        v, det, gate, seen, R = E.frames, E._det, threading.Event(), [], [None] * len(shots)
        # the result travels inside the image: background work left by other tests cannot change it
        def f(cam, t): gate.wait(10); seen.append(t); return [np.full((E.H, E.W, 3), 200 if finds(t) else 0, np.uint8)] * 3
        E._det = lambda im: [('person', .9, INSIDE)] if im[0, 0, 0] == 200 else []
        def call(k): R[k] = s.fire('garden', shots[k])
        E.frames = f; H = [threading.Thread(target=call, args=(k,)) for k in range(len(shots))]
        p, C2 = E.C['pause_after_nobody'], E.C; C2['pause_after_nobody'] = E._state['garden']['pause'] = .2
        try:
            for h in H:
                h.start(); end = time.time() + 5
                while not E._state['garden']['active'] and time.time() < end: time.sleep(.01)
                time.sleep(.15)
            gate.set()
            for h in H: h.join(15)
        finally: E.frames, E._det = v, det; C2['pause_after_nobody'] = p
        return R, seen
    def test_person_after_false_alarm(s):
        t = time.time() - 200; (a, b), _ = s.overlapping(t, t + 30, finds=lambda x: x > t + 25)
        s.assertEqual((a['outcome'], a['notify']), ('nobody', False)); s.assertEqual((b['outcome'], b['notify'], b['new']), ('person', True, True)); s.assertNotEqual(a['id'], b['id'])
    def test_trigger_during_pause(s):
        t = time.time() - 5; a = s.fire('garden', time.time() - 100); E._state['garden']['free_at'] = time.time() + .5
        FINDS.append(('person', .9, INSIDE)); b = s.fire('garden', t); s.assertEqual((a['notify'], b['notify']), (False, True)); s.assertNotEqual(a['id'], b['id'])
    def test_person_notified_once(s):
        t = time.time() - 200; (a, b), _ = s.overlapping(t, t + 30, finds=lambda x: True)
        s.assertEqual((a['notify'], b['notify'], b['id']), (True, False, a['id'])); s.assertEqual(s.events(), 1)
    def test_burst(s):
        t = time.time() - 300; R, seen = s.overlapping(*[t + 12 * k for k in range(8)], finds=lambda x: False)
        s.assertFalse(any(r['notify'] for r in R)); s.assertEqual(s.events(), 2); s.assertLessEqual(len(seen), 6 * 5)
    def test_expired_wait_notifies(s):
        v, gate, w = E.frames, threading.Event(), E.MAX_WAIT; E.MAX_WAIT = .3
        E.frames = lambda *a: gate.wait(10) and v(*a)
        try: r = s.fire('garden', time.time() - 100)
        finally:
            gate.set()
            while E._state['garden']['active']: time.sleep(.05)
            E.frames, E.MAX_WAIT = v, w
        s.assertEqual((r['outcome'], r['notify']), ('analyzing', True))
    def live_then_recording(s, *shots, person=(9e9, 9e9), recorded=False, broken=False, watch=.6):
        """Fake camera: the person is there during the given seconds. Returns answers and delays from the start."""
        T0 = time.time(); v = E.frames; R = [None] * len(shots); calls = []
        class FakeLive(E.LiveVideo):
            def read(d):
                calls.append('opened')
                while True:
                    with d.c:
                        if time.time() >= d.until: d.live = False; d.last = None; calls.append('closed'); return
                        if not broken: d.last = (time.time(), np.full((57, 70, 3), 200 if person[0] <= time.time() - T0 < person[1] else 0, np.uint8)); d.c.notify_all()
                    time.sleep(.03)
        fake_detector = lambda im: [('person', .9, INSIDE)] if im[0, 0, 0] == 200 else []
        def fake_frames(cam, t): time.sleep(.05); return [np.full((E.H, E.W, 3), 200 if recorded else 0, np.uint8)] * 3
        def call(k):
            time.sleep(shots[k]); a = time.time(); r = s.fire('garden', a - 20); r['after'] = time.time() - T0; R[k] = r
        det, E._det, E.frames, E.WATCH, E.LINGER = E._det, fake_detector, fake_frames, watch, .5; d = E.LIVE['garden'] = FakeLive('rtsp://fake')
        try:
            H = [threading.Thread(target=call, args=(k,)) for k in range(len(shots))]
            for h in H: h.start()
            for h in H: h.join(20)
            done = time.time() + 5
            while (d.live or E._state['garden']['active']) and time.time() < done: time.sleep(.05)
            time.sleep(.2)
        finally: E.LIVE.clear(); E._det, E.frames, E.WATCH, E.LINGER = det, v, 20, 180
        s.assertFalse(d.live); s.assertEqual(calls.count('opened'), calls.count('closed')); return R
    def test_live_person_at_once(s):
        (a,) = s.live_then_recording(0, person=(0, 5)); s.assertEqual((a['outcome'], a['notify']), ('person', True)); s.assertLess(a['after'], .5)
    def test_live_light_then_person_without_trigger(s):
        (a,) = s.live_then_recording(0, person=(.4, 2)); s.assertEqual((a['outcome'], a['notify']), ('person', True)); s.assertLess(a['after'], .9)
    def test_live_light_then_person_with_trigger(s):
        a, b = s.live_then_recording(0, .4, person=(.8, 3)); s.assertEqual((a['notify'], b['notify']), (True, False)); s.assertLess(a['after'], 1.3); s.assertEqual(s.events(), 1)
    def test_live_trigger_during_recording_check(s):
        a, b = s.live_then_recording(0, .75, person=(1, 3)); s.assertEqual([a['notify'], b['notify']].count(True), 1); s.assertLess(a['after'], 1.5)
    def test_live_light_only(s):
        (a,) = s.live_then_recording(0); s.assertEqual((a['outcome'], a['notify']), ('nobody', False))
    def test_live_broken_uses_recording(s):
        (a,) = s.live_then_recording(0, recorded=True, broken=True); s.assertEqual((a['outcome'], a['notify']), ('person', True))
    def events(s): return len(json.loads(s.ask('/api/events')[1])['events'])
    def test_live_view(s):
        seen = []
        class F(http.server.BaseHTTPRequestHandler):
            def log_message(s, *a): pass
            def do_POST(s):
                seen.append((s.path, s.rfile.read(int(s.headers['Content-Length'])))); p = s.path.split('/')[1]
                c, b = {'garden_sd': (400, b"path 'garden_sd' is not configured"), 'garden': (201, b'v=0 hd'), 'entrance_sd': (201, b'v=0 sd')}.get(p, (404, b'no stream'))
                s.send_response(c); s.send_header('Content-Length', str(len(b))); s.end_headers(); s.wfile.write(b)
        w = http.server.HTTPServer(('127.0.0.1', 0), F); threading.Thread(target=w.serve_forever, daemon=True).start()
        old, f = E.WEBRTC, lambda c, q, o='v=0 offer', **h: s.ask('/api/live', {'camera': c, 'quality': q, 'sdp': o}, **h)
        try:
            E.WEBRTC = None; s.assertEqual(f('garden', 'sd')[0], 400)
            E.WEBRTC = f'http://127.0.0.1:{w.server_port}'
            s.assertEqual(json.loads(f('entrance', 'sd')[1]), {'quality': 'sd', 'sdp': 'v=0 sd'}); s.assertEqual(seen, [('/entrance_sd/whep', b'v=0 offer')])
            s.assertEqual(json.loads(f('garden', 'sd')[1])['quality'], 'hd'); s.assertEqual(f('entrance', 'hd')[0], 502)
            for c, q, o in (('other', 'sd', 'v=0'), ('garden', '4k', 'v=0'), ('garden', 'sd', 'x'), ('garden', 'sd', None)): s.assertEqual(f(c, q, o)[0], 400)
            n = len(seen); s.assertEqual(f('garden', 'hd', X_Forwarded_For='1.2.3.4')[0], 403); s.assertEqual(len(seen), n)
        finally: E.WEBRTC = old; w.shutdown(); w.server_close()
    def test_mute(s):
        FINDS.append(('person', .9, INSIDE)); t = time.time() - 100; z = lambda **k: s.ask('/api/mute', k)
        try:
            for k in ({'camera': 'nope', 'hours': 1}, {'camera': 'garden'}, {'camera': 'garden', 'hours': -1}, {'camera': 'garden', 'hours': 721}, {'camera': 'garden', 'hours': '4'}, {'camera': 'garden', 'hours': True}, {'camera': 'garden', 'hours': float('nan')}): s.assertEqual(z(**k)[0], 400, k)
            s.assertEqual(s.ask('/api/mute', {'camera': 'garden', 'hours': 1}, X_Forwarded_For='203.0.113.1')[0], 403)
            c, b = z(camera='garden', hours=4); s.assertEqual((c, list(json.loads(b))), (200, ['garden'])); s.assertAlmostEqual(E.mutes()['garden'], time.time() + 14400, delta=5)
            a, b = s.fire('garden', t), s.fire('entrance', t); s.assertEqual((a['outcome'], a['muted'], a['notify']), ('person', True, False)); s.assertEqual((b['muted'], b['notify']), (False, True))
            E.sql('UPDATE mutes SET until=?', (time.time() - 1,)); s.assertEqual(s.ask('/api/mutes')[1], b'{}')
            z(camera='garden', hours=24); s.assertEqual(json.loads(z(camera='garden', hours=0)[1]), {})
        finally: E.sql('DELETE FROM mutes')
    def test_access(s):
        f = {'X_Forwarded_For': '203.0.113.1'}
        s.assertEqual(s.ask('/api/events', **f)[0], 403)
        s.assertEqual(s.ask('/api/events', **f, Authorization='Bearer wrong')[0], 403)
        s.assertEqual(s.ask('/api/events', **f, Authorization='Bearer ' + E.KEY)[0], 200)
        s.assertEqual(s.ask('/api/events', **f, Tailscale_User_Login='io@example.com')[0], 200)
        s.assertEqual(s.ask('/api/events', **f, Tailscale_User_Login='other@example.com')[0], 403)
        s.assertEqual(s.ask('/api/trigger', {'camera': 'garden'}, Tailscale_User_Login='io@example.com')[0], 403)
    def test_bad_requests(s):
        s.assertEqual(s.ask('/api/trigger', {'camera': 'other'})[0], 400)
        s.assertEqual(s.ask('/recording/garden-1700000000-31.mp4')[0], 400)
        s.assertEqual(s.ask('/api/recordings?camera=../x')[0], 400)
        s.assertEqual(s.ask('/photo/../config.json')[0], 404)
    def test_bulk_folder(s):
        """Previews and prepared videos can stay on another disk; if it cannot be written the program stops, without using another folder."""
        s.assertEqual((E.PREVIEWS, E.CACHE), (f'{T}/bulk/previews', f'{T}/bulk/cache')); s.assertFalse(os.path.exists(f'{T}/data/previews'))
        s.assertEqual((E.PHOTOS, E.KEPT), (f'{T}/data/photos', f'{T}/data/kept'))
        with open(f'{T}/file', 'w'): pass
        with open(f'{T}/bad.json', 'w') as f: json.dump({**C, 'data': f'{T}/data3', 'bulk_data': f'{T}/file'}, f)
        r = subprocess.run([sys.executable, f'{T}/nonna.py', f'{T}/bad.json'], capture_output=True, text=True, timeout=60, env={**os.environ, 'PYTHONPATH': ROOT})
        s.assertEqual(r.returncode, 1); s.assertIn(f'ERROR: cannot write in {T}/file', r.stdout); s.assertFalse(os.path.exists(f'{T}/data3/previews'))
    def test_previews(s):
        """Previews older than the first recording are deleted, unless MediaMTX does not answer."""
        d, v, t = f'{E.PREVIEWS}/garden', E.intervals, 1700000400
        for k in (t - 3600, t + 60):
            with open(f'{d}/{k}.jpg', 'wb') as f: f.write(b'jpeg')
        try:
            E.intervals = lambda *a: []; E.trim_previews('garden'); s.assertEqual(E.previews('garden'), [t - 3600, t + 60])
            E.intervals = lambda *a: [[t - 20, t + 600]]; E.trim_previews('garden'); s.assertEqual(E.previews('garden'), [t + 60]); s.assertEqual(E.previews('garden', t + 61), [])
            s.assertEqual(s.ask(f'/preview/garden-{t + 60}.jpg'), (200, b'jpeg'))
            for u in (f'/preview/garden-{t}.jpg', f'/preview/attic-{t + 60}.jpg', '/preview/garden-../../key.jpg'): s.assertEqual(s.ask(u)[0], 404)
            day = time.strftime('%Y-%m-%d', time.localtime(t)); s.assertEqual(json.loads(s.ask('/api/recordings?camera=garden&day=' + day)[1])['previews'], [t + 60])
        finally: E.intervals = v
    def test_past_previews_on_request(s):
        """Nothing is created until it is asked; then the most recent first, and it can be stopped."""
        v, mk, now = E.intervals, E.make_previews, time.time(); made = []; get = lambda: json.loads(s.ask('/api/previews')[1]); post = lambda **d: s.ask('/api/previews', d)
        t = int(now) // 900 * 900 - 1800
        def fake(cam, T): made.append((cam, T)); return [x for x in T if x != t + 60]        # one minute is never available
        try:
            E.make_previews = fake; E.intervals = lambda cam, a, b: [[t, t + 1800]] if cam == 'garden' else []
            s.assertEqual((get()['state'], made), ('off', []))
            for bad in (-1, 5000, 'x', True): s.assertEqual(post(hours=bad)[0], 400)
            s.assertEqual(json.loads(post(hours=24)[1])['state'], 'searching'); E.past_step(); s.assertEqual((get()['state'], get()['left']), ('running', 30))
            E.past_step(); s.assertEqual((made, get()['left']), ([('garden', [t + 900 + 60 * i for i in range(15)])], 15))
            E.past_step(); E.past_step(); s.assertEqual((get()['state'], get()['left']), ('done', 0)); s.assertEqual(made[-1], ('garden', [t + 60]))
            post(hours=0); E.past_step(); post(stop=True); s.assertEqual(get()['state'], 'off')
            E.intervals = lambda *a: 1 / 0; post(hours=1); E.past_step(); s.assertEqual(get()['state'], 'failed')
        finally: E.intervals, E.make_previews = v, mk; post(stop=True)
    def test_preview_batches(s):
        t = 1700000100; s.assertEqual(t % 900, 0)
        s.assertEqual(E.batches([t - 60, t, t + 60, t + 180, t + 240]), [[t - 60], [t, t + 60], [t + 180, t + 240]]); s.assertEqual(E.batches([]), [])
    def test_second_look(s):
        """Only a doubtful person is checked again at the square image, whose answer counts."""
        class Fake:
            free = True
            def __call__(self, im, square=False): calls.append(square); return second if square else first
        det, E._det = E._det, Fake()
        try:
            for free, p, name, n, result in ((True, .9, 'person', 1, .9), (True, .55, 'person', 2, .8), (True, .3, 'person', 1, .3),
                                             (True, .55, 'cat', 1, .55), (False, .55, 'person', 1, .55)):
                calls, first, second, Fake.free = [], [(name, p, INSIDE)], [('person', .8, INSIDE)], free
                s.assertEqual((E.detect(None)[0][1], len(calls)), (result, n))
            calls, first = [], [('person', .9, INSIDE), ('person', .5, INSIDE)]; E.detect(None); s.assertEqual(calls, [False])
        finally: E._det = det

class Recordings(unittest.TestCase):
    """Reading a recording from any point, on a hand-made file: one part per second, a full image every 8 seconds."""
    def make(s, seconds, path, audio=True):
        n = lambda v, k=4: v.to_bytes(k, 'big'); box = lambda k, *b: n(8 + sum(map(len, b))) + k + b''.join(b)
        def trak(i, kind, scale): return box(b'trak', box(b'tkhd', n(0), n(0) * 2, n(i)), box(b'mdia', box(b'mdhd', n(0), n(0) * 2, n(scale)), box(b'hdlr', n(0), n(0), kind)))
        out = box(b'ftyp', b'iso5') + box(b'moov', trak(1, b'vide', 90000), trak(2, b'soun', 8000)); s.head = out
        for t in range(seconds):
            # the sound track comes first and always says "full image": it must not count
            sound = box(b'traf', box(b'tfhd', n(0), n(2)), box(b'tfdt', n(0), n(t * 8000)), box(b'trun', n(0x400), n(1), n(0)))
            video = box(b'traf', box(b'tfhd', n(0x20), n(1), n(0x10000)), box(b'tfdt', n(1 << 24), n(t * 90000, 8)), box(b'trun', n(0x601), n(2), n(0), n(9), n(0x10000), n(9), n(0 if t % 8 == 5 else 0x10000)))
            out += box(b'moof', sound if audio else b'', video) + box(b'mdat', b'..moof....' * 20, bytes([t % 256]) * (500 + t * 37 % 9000))
        with open(path, 'wb') as f: f.write(out + b'\x00\x00\xff\xffmoof')      # a part still being written
    def test_reading(s):
        d = tempfile.mkdtemp(); p = f'{d}/2026-12-30_18-05-00-250000_+0100.mp4'; open(f'{d}/other.mp4', 'w').close()
        try:
            s.make(900, p); s.assertEqual(recordings.files(d), [(1798650300.25, p)]); s.assertEqual(recordings.files(d + '/none'), [])
            with recordings.Recording(p) as f:
                x, t = f.last_image(); s.assertEqual(t, 893); s.assertTrue(x.startswith(s.head)); s.assertEqual(x[-1], 893 % 256)
                for w in (0, 5, 6, 60, 450.5, 885, 893): s.assertEqual(f.image_at(w)[2], next(k for k in range(900) if k % 8 == 5 and k >= w))
                s.assertIsNone(f.image_at(894)); a, b, _ = f.image_at(300); s.assertEqual(f.at(a, b - a)[4:8], b'moof')
            with open(p, 'wb') as f: f.write(b'not a video at all')
            with s.assertRaises(ValueError): recordings.Recording(p)
        finally: shutil.rmtree(d)

class Model(unittest.TestCase):
    """The change of the model header that allows images without grey bars, on a tiny hand-made file."""
    def setUp(s):
        p = importlib.util.spec_from_file_location('real_detector', f"{ROOT}/detector.py")
        s.d = importlib.util.module_from_spec(p); p.loader.exec_module(s.d)
    def model(s, side, cells):
        m = lambda n, b: bytes([n << 3 | 2, len(b)]) + b; v = lambda n: bytes([8, n]) if n < 128 else bytes([8, n & 127 | 128, n >> 7])
        shape = lambda *k: m(2, m(1, b'\x08\x01' + m(2, b''.join(m(1, v(n)) for n in k))))
        g = m(1, b'node') + m(11, m(1, b'images') + shape(1, 3, side, side)) + m(12, m(1, b'out') + shape(1, cells, 85)) + m(13, m(1, b'x') + shape(1, 3, side, side))
        return b'\x08\x08' + m(7, g) + m(8, b'\x10\x0b')
    def test_free_size(s):
        b = s.model(640, 8400); m, side = s.d.free_size(b); s.assertEqual(side, 640)
        g = [m[c:e] for f, a, c, e in s.d.fields(m) if f == 7][0]; F = [f for f, *_ in s.d.fields(g)]
        s.assertEqual(F, [1, 11, 12]); s.assertIn(b'\x12\x01h', g); s.assertIn(b'\x12\x01w', g); s.assertIn(b'\x12\x01n', g)
        s.assertEqual([m[a:e] for f, a, c, e in s.d.fields(m) if f != 7], [b[a:e] for f, a, c, e in s.d.fields(b) if f != 7])
        s.assertEqual(s.d.free_size(s.model(416, 3549))[1], 416)
    def test_other_models_stay_square(s):
        s.assertIsNone(s.d.free_size(s.model(640, 300))); s.assertIsNone(s.d.free_size(s.model(650, 8400))); s.assertIsNone(s.d.free_size(b''))

if __name__ == '__main__': unittest.main()
