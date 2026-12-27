"""Prove di debounce, accessi e API, con rilevatore e registrazioni finte. Non servono telecamere."""
import http.client, importlib.util, json, os, shutil, sys, tempfile, threading, time, types, unittest
import numpy as np
RADICE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
T = tempfile.mkdtemp()
for f, d in (('eventi.py', 'eventi.py'), ('pagina.html', 'pagina.html'), ('zone.esempio.json', 'zone.json')): shutil.copy(f'{RADICE}/{f}', f'{T}/{d}')
C = json.load(open(f'{RADICE}/config.esempio.json')); C.update(dati=f'{T}/dati', porta=0, utenti_tailscale=['io@example.com'])
json.dump(C, open(f'{T}/config.json', 'w'))
TROVA = []                                                     # cosa "vede" il rilevatore finto
finto = types.ModuleType('rilevatore'); finto.Det = lambda *a: (lambda im: list(TROVA))
sys.modules['rilevatore'] = finto; _argv, sys.argv = sys.argv, ['eventi', f'{T}/config.json']
_s = importlib.util.spec_from_file_location('eventi', f'{T}/eventi.py'); E = importlib.util.module_from_spec(_s); _s.loader.exec_module(E); sys.argv = _argv
E.fotogrammi = lambda cam, t: [np.zeros((E.H, E.W, 3), np.uint8)] * 3
DENTRO, FUORI = [600, 300, 80, 300], [600, 50, 80, 200]        # piedi dentro e fuori dalla zona di esempio

class Prove(unittest.TestCase):
    @classmethod
    def setUpClass(c):
        c.w = E.Server(('127.0.0.1', 0), E.Web); threading.Thread(target=c.w.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(c): c.w.shutdown(); c.w.server_close(); shutil.rmtree(T)
    def setUp(s):
        TROVA.clear(); E.sql('DELETE FROM eventi')
        for v in E._stato.values(): v.update(attivo=None, coda=None, trovata=False, libero_da=0, ultimo_id=None, pausa=C['pausa_senza_persona'], ultima_analisi=0)
    def chiedi(s, via, corpo=None, **h):
        c = http.client.HTTPConnection('127.0.0.1', s.w.server_port, timeout=10)
        c.request('POST' if corpo is not None else 'GET', via, json.dumps(corpo) if corpo is not None else None, {'Content-Type': 'application/json', **{k.replace('_', '-'): v for k, v in h.items()}})
        r = c.getresponse(); b = r.read(); c.close(); return r.status, b
    def scatta(s, cam, quando):
        return json.loads(s.chiedi('/api/innesco', {'camera': cam, 'quando': E.iso(quando), 'attendi': True})[1])
    def test_persona_e_debounce(s):
        TROVA.append(('persona', .9, DENTRO)); t = time.time() - 100
        a = s.scatta('giardino', t); b = s.scatta('giardino', t + 5)
        s.assertEqual((a['esito'], a['notifica']), ('persona', True))
        s.assertEqual((b['id'], b['nuovo'], b['notifica']), (a['id'], False, False))
        s.assertEqual(json.loads(s.chiedi('/api/eventi/' + a['id'])[1])['ripetizioni'], 1)
    def test_scarti(s):
        TROVA.append(('persona', .9, FUORI)); s.assertEqual(s.scatta('giardino', time.time() - 100)['esito'], 'nessuno')
        TROVA[:] = [('persona', .69, DENTRO)]; s.assertEqual(s.scatta('ingresso', time.time() - 100)['esito'], 'nessuno')
    def test_animale(s):
        TROVA.append(('gatto', .6, DENTRO)); r = s.scatta('giardino', time.time() - 100); s.assertEqual((r['esito'], r['notifica']), ('gatto', False))
    def test_senza_video_avvisa(s):
        v, E.fotogrammi = E.fotogrammi, lambda *a: []
        try: r = s.scatta('giardino', time.time() - 100)
        finally: E.fotogrammi = v
        s.assertEqual((r['esito'], r['notifica']), ('non_verificato', True))
    def test_pausa_crescente(s):
        P = []
        for i in range(4): E._stato['giardino']['libero_da'] = 0; s.scatta('giardino', time.time() - 100 + i * 2); P.append(E._stato['giardino']['pausa'])
        s.assertEqual(P, [20, 40, 60, 60])
    def test_riconoscimento_spento(s):
        E.RICONOSCE.discard('ingresso'); TROVA.append(('persona', .9, DENTRO)); t = time.time() - 100
        try: a, b, g = s.scatta('ingresso', t), s.scatta('ingresso', t + 5), s.scatta('giardino', t)
        finally: E.RICONOSCE.add('ingresso')
        s.assertEqual((a['esito'], a['sicurezza'], a['notifica']), ('non_analizzato', None, True))
        s.assertEqual((b['id'], b['nuovo']), (a['id'], False)); s.assertEqual(g['esito'], 'persona')
        s.assertTrue(json.loads(s.chiedi('/api/eventi/' + a['id'])[1])['foto'])
    def test_foto_provvisoria(s):
        v, passa = E.fotogrammi, threading.Event()
        def lenti(cam, t):
            if lenti.n: passa.wait(10)
            lenti.n += 1; return v(cam, t)
        lenti.n = 0; E.fotogrammi = lenti
        leggi = lambda: json.loads(s.chiedi('/api/eventi/' + i)[1])
        try:
            i = json.loads(s.chiedi('/api/innesco', {'camera': 'giardino', 'quando': E.iso(time.time() - 100)})[1])['id']
            for _ in range(50):
                e = leggi()
                if e['foto']: break
                time.sleep(.1)
            prima = e['foto']; s.assertEqual((e['esito'], prima.split('?')[0]), ('in_analisi', f'/foto/{i}.jpg')); s.assertEqual(s.chiedi(prima)[0], 200)
        finally:
            passa.set()
            while E._stato['giardino']['attivo']: time.sleep(.05)
            E.fotogrammi = v
        e = leggi(); s.assertEqual((e['esito'], e['foto'].split('?')[0]), ('nessuno', f'/foto/{i}.jpg')); s.assertNotEqual(e['foto'], prima)
    def in_corso(s, *scatti, trova):
        """Il primo scatto trova qualcosa solo se trova(istante); gli altri arrivano mentre lo si analizza."""
        v, passa, viste, R = E.fotogrammi, threading.Event(), [], [None] * len(scatti)
        def f(cam, t): passa.wait(10); viste.append(t); TROVA[:] = [('persona', .9, DENTRO)] if trova(t) else []; return v(cam, t)
        def chiama(k): R[k] = s.scatta('giardino', scatti[k])
        E.fotogrammi = f; H = [threading.Thread(target=chiama, args=(k,)) for k in range(len(scatti))]
        p, C2 = E.C['pausa_senza_persona'], E.C; C2['pausa_senza_persona'] = E._stato['giardino']['pausa'] = .2
        try:
            for h in H: h.start(); time.sleep(.15)
            passa.set()
            for h in H: h.join(15)
        finally: E.fotogrammi = v; C2['pausa_senza_persona'] = p
        return R, viste
    def test_persona_dopo_falso_allarme(s):
        t = time.time() - 200; (a, b), _ = s.in_corso(t, t + 30, trova=lambda x: x > t + 25)
        s.assertEqual((a['esito'], a['notifica']), ('nessuno', False)); s.assertEqual((b['esito'], b['notifica'], b['nuovo']), ('persona', True, True)); s.assertNotEqual(a['id'], b['id'])
    def test_scatto_in_pausa(s):
        t = time.time() - 5; a = s.scatta('giardino', time.time() - 100); E._stato['giardino']['libero_da'] = time.time() + .5
        TROVA.append(('persona', .9, DENTRO)); b = s.scatta('giardino', t); s.assertEqual((a['notifica'], b['notifica']), (False, True)); s.assertNotEqual(a['id'], b['id'])
    def test_persona_una_volta_sola(s):
        t = time.time() - 200; (a, b), _ = s.in_corso(t, t + 30, trova=lambda x: True)
        s.assertEqual((a['notifica'], b['notifica'], b['id']), (True, False, a['id'])); s.assertEqual(s.eventi(), 1)
    def test_raffica(s):
        t = time.time() - 300; R, viste = s.in_corso(*[t + 12 * k for k in range(8)], trova=lambda x: False)
        s.assertFalse(any(r['notifica'] for r in R)); s.assertEqual(s.eventi(), 2); s.assertLessEqual(len(viste), 6 * 5)
    def test_attesa_scaduta_avvisa(s):
        v, passa, w = E.fotogrammi, threading.Event(), E.ATTESA; E.ATTESA = .3
        E.fotogrammi = lambda *a: passa.wait(10) and v(*a)
        try: r = s.scatta('giardino', time.time() - 100)
        finally:
            passa.set()
            while E._stato['giardino']['attivo']: time.sleep(.05)
            E.fotogrammi, E.ATTESA = v, w
        s.assertEqual((r['esito'], r['notifica']), ('in_analisi', True))
    def dal_vivo(s, *scatti, persona=(9e9, 9e9), registrata=False, rotta=False, guarda=.6):
        """Camera finta: la persona e' davanti nei secondi indicati. Ritorna risposte e ritardi dall'inizio."""
        T0 = time.time(); v = E.fotogrammi; R = [None] * len(scatti); vere = []
        class Finta(E.Diretta):
            def leggi(d):
                vere.append('aperta')
                while True:
                    with d.c:
                        if time.time() >= d.fino: d.vivo = False; d.ultima = None; vere.append('chiusa'); return
                        if not rotta: d.ultima = (time.time(), np.full((57, 70, 3), 200 if persona[0] <= time.time() - T0 < persona[1] else 0, np.uint8)); d.c.notify_all()
                    time.sleep(.03)
        fin = lambda im: [('persona', .9, DENTRO)] if im[0, 0, 0] == 200 else []
        def reg(cam, t): time.sleep(.05); return [np.full((E.H, E.W, 3), 200 if registrata else 0, np.uint8)] * 3
        def chiama(k):
            time.sleep(scatti[k]); a = time.time(); r = s.scatta('giardino', a - 20); r['dopo'] = time.time() - T0; R[k] = r
        det, E._det, E.fotogrammi, E.GUARDA, E.SORVEGLIA = E._det, fin, reg, guarda, .5; d = E.DIRETTE['giardino'] = Finta('rtsp://finta')
        try:
            H = [threading.Thread(target=chiama, args=(k,)) for k in range(len(scatti))]
            for h in H: h.start()
            for h in H: h.join(20)
            fine = time.time() + 5
            while (d.vivo or E._stato['giardino']['attivo']) and time.time() < fine: time.sleep(.05)
            time.sleep(.2)
        finally: E.DIRETTE.clear(); E._det, E.fotogrammi, E.GUARDA, E.SORVEGLIA = det, v, 20, 180
        s.assertFalse(d.vivo); s.assertEqual(vere.count('aperta'), vere.count('chiusa')); return R
    def test_vivo_persona_subito(s):
        (a,) = s.dal_vivo(0, persona=(0, 5)); s.assertEqual((a['esito'], a['notifica']), ('persona', True)); s.assertLess(a['dopo'], .5)
    def test_vivo_luce_e_poi_persona_senza_scatto(s):
        (a,) = s.dal_vivo(0, persona=(.4, 2)); s.assertEqual((a['esito'], a['notifica']), ('persona', True)); s.assertLess(a['dopo'], .9)
    def test_vivo_luce_e_poi_persona_con_scatto(s):
        a, b = s.dal_vivo(0, .4, persona=(.8, 3)); s.assertEqual((a['notifica'], b['notifica']), (True, False)); s.assertLess(a['dopo'], 1.3); s.assertEqual(s.eventi(), 1)
    def test_vivo_scatto_durante_la_registrazione(s):
        a, b = s.dal_vivo(0, .75, persona=(1, 3)); s.assertEqual([a['notifica'], b['notifica']].count(True), 1); s.assertLess(a['dopo'], 1.5)
    def test_vivo_solo_luce(s):
        (a,) = s.dal_vivo(0); s.assertEqual((a['esito'], a['notifica']), ('nessuno', False))
    def test_vivo_rotto_usa_la_registrazione(s):
        (a,) = s.dal_vivo(0, registrata=True, rotta=True); s.assertEqual((a['esito'], a['notifica']), ('persona', True))
    def eventi(s): return len(json.loads(s.chiedi('/api/eventi')[1])['eventi'])
    def test_silenzia(s):
        TROVA.append(('persona', .9, DENTRO)); t = time.time() - 100; z = lambda **k: s.chiedi('/api/silenzia', k)
        try:
            for k in ({'camera': 'boh', 'ore': 1}, {'camera': 'giardino'}, {'camera': 'giardino', 'ore': -1}, {'camera': 'giardino', 'ore': 721}, {'camera': 'giardino', 'ore': '4'}, {'camera': 'giardino', 'ore': True}, {'camera': 'giardino', 'ore': float('nan')}): s.assertEqual(z(**k)[0], 400, k)
            s.assertEqual(s.chiedi('/api/silenzia', {'camera': 'giardino', 'ore': 1}, X_Forwarded_For='203.0.113.1')[0], 403)
            c, b = z(camera='giardino', ore=4); s.assertEqual((c, list(json.loads(b))), (200, ['giardino'])); s.assertAlmostEqual(E.silenzi()['giardino'], time.time() + 14400, delta=5)
            a, b = s.scatta('giardino', t), s.scatta('ingresso', t); s.assertEqual((a['esito'], a['silenziata'], a['notifica']), ('persona', True, False)); s.assertEqual((b['silenziata'], b['notifica']), (False, True))
            E.sql('UPDATE silenzi SET fino=?', (time.time() - 1,)); s.assertEqual(s.chiedi('/api/silenzi')[1], b'{}')
            z(camera='giardino', ore=24); s.assertEqual(json.loads(z(camera='giardino', ore=0)[1]), {})
        finally: E.sql('DELETE FROM silenzi')
    def test_accessi(s):
        f = {'X_Forwarded_For': '203.0.113.1'}
        s.assertEqual(s.chiedi('/api/eventi', **f)[0], 403)
        s.assertEqual(s.chiedi('/api/eventi', **f, Authorization='Bearer sbagliata')[0], 403)
        s.assertEqual(s.chiedi('/api/eventi', **f, Authorization='Bearer ' + E.CHIAVE)[0], 200)
        s.assertEqual(s.chiedi('/api/eventi', **f, Tailscale_User_Login='io@example.com')[0], 200)
        s.assertEqual(s.chiedi('/api/eventi', **f, Tailscale_User_Login='altro@example.com')[0], 403)
        s.assertEqual(s.chiedi('/api/innesco', {'camera': 'giardino'}, Tailscale_User_Login='io@example.com')[0], 403)
    def test_richieste_errate(s):
        s.assertEqual(s.chiedi('/api/innesco', {'camera': 'altra'})[0], 400)
        s.assertEqual(s.chiedi('/registrazione/giardino-1700000000-31.mp4')[0], 400)
        s.assertEqual(s.chiedi('/api/registrazioni?camera=../x')[0], 400)
        s.assertEqual(s.chiedi('/foto/../config.json')[0], 404)

if __name__ == '__main__': unittest.main()
