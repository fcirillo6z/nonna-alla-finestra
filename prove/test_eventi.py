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
        for v in E._stato.values(): v.update(attivo=None, libero_da=0, ultimo_id=None, pausa=C['pausa_senza_persona'], ultima_analisi=0)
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
