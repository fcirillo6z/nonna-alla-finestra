#!/usr/bin/env python3
"""Storico eventi telecamere: riceve gli inneschi da Home Assistant, cerca persone nelle
registrazioni di MediaMTX, salva l'esito e lo mostra (pagina web e API JSON)."""
import datetime as D, hmac, json, os, re, secrets, shutil, sqlite3, subprocess, sys, threading, time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import urlopen
# il video dal vivo va aperto in fretta e senza accumulare ritardo (va detto prima di caricare cv2)
os.environ.setdefault('OPENCV_FFMPEG_CAPTURE_OPTIONS', 'rtsp_transport;tcp|fflags;nobuffer|flags;low_delay|analyzeduration;200000|probesize;200000|threads;1')
os.environ.setdefault('OPENCV_FFMPEG_LOGLEVEL', '-8')      # i messaggi di ffmpeg potrebbero contenere la password
import cv2, numpy as np

QUI = os.path.dirname(os.path.abspath(__file__))
C = json.load(open(sys.argv[1] if len(sys.argv) > 1 else os.path.join(QUI, 'config.json')))
DATI = os.path.abspath(C['dati'])
_r = C.get('riconoscimento', {})             # telecamera -> true/false; se manca, acceso
if set(_r) - set(C['telecamere']) or not all(isinstance(v, bool) for v in _r.values()):
    sys.exit('config.json: "riconoscimento" accetta solo telecamere elencate in "telecamere", con valore true o false')
RICONOSCE = {t for t in C['telecamere'] if _r.get(t, True)}
FOTO, CACHE, SALVATI = (os.path.join(DATI, d) for d in ('foto', 'cache', 'conservati'))
for d in (FOTO, CACHE, SALVATI): os.makedirs(d, exist_ok=True)
W, H, FINESTRA = 1280, 720, 3
ATTESA = 200                                 # secondi al massimo per rispondere a chi chiede "attendi"
_fs = os.path.join(QUI, 'segreti.json')      # {"diretta": {"camera": "rtsp://..."}}: facoltativo, mai in git
DIRETTA = json.load(open(_fs)).get('diretta', {}) if os.path.exists(_fs) else {}
if set(DIRETTA) - set(C['telecamere']): sys.exit('segreti.json: "diretta" accetta solo telecamere elencate in "telecamere"')
GUARDA, SORVEGLIA = C.get('diretta_secondi', 20), C.get('diretta_sorveglia', 180)
LIMITE = 100                                 # secondi: oltre, i nuovi scatti diventano un altro evento
ANIMALI = ('gatto', 'cane', 'uccello')
ID = re.compile(r'^[a-z]+-\d{8}-\d{6}$')
log = lambda *a: print(D.datetime.now().strftime('%H:%M:%S'), *a, flush=True)
iso = lambda t: D.datetime.fromtimestamp(t).astimezone().isoformat(timespec='milliseconds')

# ---------- chiave di accesso ----------
fk = os.path.join(DATI, 'chiave')
if not os.path.exists(fk):
    with os.fdopen(os.open(fk, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as f: f.write(secrets.token_urlsafe(24))
CHIAVE = open(fk).read().strip()
UTENTI = {u.lower() for u in C.get('utenti_tailscale', []) if u}

# ---------- database ----------
_dbl = threading.Lock()
_db = sqlite3.connect(os.path.join(DATI, 'eventi.db'), check_same_thread=False)
_db.row_factory = sqlite3.Row
_db.executescript('''PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;
CREATE TABLE IF NOT EXISTS eventi(id TEXT PRIMARY KEY, camera TEXT NOT NULL, inizio REAL NOT NULL, innesco TEXT,
 esito TEXT NOT NULL, sicurezza REAL, riquadro TEXT, trovato REAL, ripetizioni INTEGER NOT NULL DEFAULT 0,
 ultimo REAL, conservato INTEGER NOT NULL DEFAULT 0, giudizio TEXT, durata_analisi REAL);
CREATE INDEX IF NOT EXISTS i_inizio ON eventi(inizio);
CREATE TABLE IF NOT EXISTS silenzi(camera TEXT PRIMARY KEY, fino REAL NOT NULL);''')
def sql(q, a=()):
    with _dbl, _db: return _db.execute(q, a).fetchall()
sql("UPDATE eventi SET esito='non_verificato' WHERE esito='in_analisi'")

def silenzi():
    """Telecamere silenziate: camera -> fine del silenzio. Gli eventi si registrano comunque."""
    return {r['camera']: r['fino'] for r in sql('SELECT * FROM silenzi WHERE fino>?', (time.time(),)) if r['camera'] in C['telecamere']}

def descrivi(r):
    e = dict(r); e['riquadro'] = json.loads(e['riquadro']) if e['riquadro'] else None
    e['nome_camera'] = C['telecamere'].get(e['camera'], e['camera'])
    e['quando'] = iso(e['inizio']); e['conservato'] = bool(e['conservato'])
    # la foto puo' essere sostituita da una migliore: l'indirizzo cambia, cosi' il browser non tiene la vecchia
    try: e['foto'] = f"/foto/{e['id']}.jpg?v={os.stat(FOTO + '/' + e['id'] + '.jpg').st_mtime_ns // 10**6}"
    except FileNotFoundError: e['foto'] = None
    e['video'] = f"/video/{e['id']}.mp4"; e['scheda'] = f"/evento/{e['id']}"
    return e

# ---------- analisi ----------
ZONE = {k: [np.array(p, np.float32) for p in v] for k, v in json.load(open(os.path.join(QUI, 'zone.json'))).items()}
def in_zona(cam, b):
    z = ZONE.get(cam)
    if not z: return True
    x, y, w, h = b; p = (float(min(995, (x + w / 2) * 1000 / W)), float(min(995, (y + h) * 1000 / H)))
    return any(cv2.pointPolygonTest(q, p, False) >= 0 for q in z)

def url_clip(cam, inizio, durata, formato='fmp4'):
    return f"{C['mediamtx']}/get?" + urlencode({'path': cam, 'start': iso(inizio), 'duration': durata, 'format': formato})

def fotogrammi(cam, inizio):
    r = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-threads', '1', '-rw_timeout', '10000000', '-i', url_clip(cam, inizio, FINESTRA), '-an',
                        '-vf', f'fps=1,scale={W}:{H}', '-frames:v', str(FINESTRA), '-f', 'rawvideo', '-pix_fmt', 'bgr24', '-'],
                       capture_output=True, timeout=30)
    if r.returncode or not r.stdout: log('fotogrammi mancanti', cam, iso(inizio), r.stderr.decode(errors='replace').strip()[-160:])
    n = W * H * 3
    return [np.frombuffer(r.stdout, np.uint8, n, i * n).reshape(H, W, 3) for i in range(len(r.stdout) // n)]

_det = None
if RICONOSCE:                                # se e' spento ovunque il modello non occupa memoria
    from rilevatore import Det
    _det = Det(os.path.join(QUI, 'modello.onnx'), C['thread'], C.get('modello_colori', 'rgb'))
_uno = threading.Lock()                      # un'analisi alla volta: la CPU resta libera
_motore = threading.Lock()                   # un'immagine alla volta: il video dal vivo si inserisce tra una e l'altra
def rileva(im):
    with _motore: r = _det(im)
    time.sleep(.02); return r
_stato = {c: {'attivo': None, 'coda': None, 'trovata': False, 'fino': 0, 'limite': 0, 'libero_da': 0, 'pausa': C['pausa_senza_persona'], 'ultimo_id': None, 'ultima_analisi': 0} for c in C['telecamere']}
_sl = threading.Lock()

def salva_foto(i, im):
    for f, m, q in ((f'{FOTO}/{i}_m.jpg', cv2.resize(im, (480, 270), interpolation=cv2.INTER_AREA), 75), (f'{FOTO}/{i}.jpg', im, 82)):
        cv2.imwrite(f + '.tmp.jpg', m, [cv2.IMWRITE_JPEG_QUALITY, q]); os.replace(f + '.tmp.jpg', f)

def finestre(inneschi):
    """Inizio dei tratti da guardare attorno a ogni scatto, senza ripetere quelli in comune."""
    x = float('-inf')
    for t in inneschi:
        x = max(x, t - C['secondi_prima'])
        while x < t + C['secondi_dopo']: yield x; x += FINESTRA

class Diretta:
    """Video dal vivo a bassa risoluzione: si apre al movimento e si chiude da solo."""
    def __init__(s, url): s.url, s.fino, s.vivo, s.ultima, s.c = url, 0, False, None, threading.Condition()
    def apri(s, fino):
        with s.c:
            s.fino = max(s.fino, fino)
            if not s.vivo: s.vivo = True; threading.Thread(target=s.leggi, daemon=True).start()
    def leggi(s):
        v = None; log('diretta aperta')
        try:
            while True:
                with s.c:
                    if time.time() >= s.fino: s.vivo = False; s.ultima = None; return
                if v is None:
                    v = cv2.VideoCapture(s.url, cv2.CAP_FFMPEG, [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 5000, cv2.CAP_PROP_READ_TIMEOUT_MSEC, 5000])
                if not v.isOpened() or not v.grab():
                    v.release(); v = None; time.sleep(1); continue
                if s.ultima and time.time() - s.ultima[0] < .25: continue
                ok, im = v.retrieve()
                if ok:
                    with s.c: s.ultima = (time.time(), im); s.c.notify_all()
        except Exception as x:
            log('ERRORE diretta', type(x).__name__)
            with s.c: s.vivo = False; s.ultima = None
        finally:
            if v is not None: v.release()
            log('diretta chiusa')
    def nuova(s, dopo, attesa=1):
        """La prima immagine piu' recente di dopo, oppure None."""
        with s.c:
            s.c.wait_for(lambda: s.ultima and s.ultima[0] > dopo, attesa)
            return s.ultima if s.ultima and s.ultima[0] > dopo else None
DIRETTE = {c: Diretta(u) for c, u in DIRETTA.items() if c in RICONOSCE}

def guarda(cam, anteprima):
    """Guarda dal vivo finche' ci sono scatti recenti. Ritorna (esito con persona oppure None, se il video e' stato continuo)."""
    s, d, ultima, viste, buco = _stato[cam], DIRETTE[cam], time.time() - .5, 0, 0
    while time.time() < s['fino']:
        x = d.nuova(ultima)
        buco = max(buco, (x[0] if x else time.time()) - ultima)
        if not x: continue
        ultima, im = x[0], cv2.resize(x[1], (W, H)); viste += 1
        if viste == 1: anteprima(im)
        P = [(p, b) for nome, p, b in rileva(im) if nome == 'persona' and p >= C['soglia_persona'] and in_zona(cam, b)]
        if P: p, b = max(P, key=lambda k: k[0]); return ('persona', p, b, ultima, im), True
        time.sleep(.2)
    return None, viste > 0 and buco < 5

def migliora(cam, i, t, p0):
    """Dopo l'avviso sostituisce la foto dal vivo con quella, piu' nitida, della registrazione."""
    time.sleep(max(0, t + FINESTRA + .5 - time.time())); m = None
    for k, im in enumerate(fotogrammi(cam, t - 1)):
        for nome, p, b in rileva(im):
            if nome == 'persona' and p >= C['soglia_persona'] and in_zona(cam, b) and (not m or p > m[0]): m = (p, b, im, t - 1 + k)
    if m:
        salva_foto(i, m[2]); q = json.dumps([round(v, 4) for v in (m[1][0] / W, m[1][1] / H, m[1][2] / W, m[1][3] / H)])
        sql('UPDATE eventi SET sicurezza=?,riquadro=?,trovato=? WHERE id=?', (max(m[0], p0), q, m[3], i))

def analizza(cam, inneschi, anteprima=lambda im: None, basta=lambda: False):
    """(esito, sicurezza, riquadro, istante, immagine). Si ferma alla prima finestra con una persona,
    oppure ritorna None se basta() diventa vero."""
    animale = prima = None; viste = 0; t0 = inneschi[0]
    for inizio in finestre(inneschi):
        if basta(): return None
        time.sleep(max(0, inizio + FINESTRA + 1.5 - time.time()))
        try: F = fotogrammi(cam, inizio)
        except subprocess.TimeoutExpired: F = []
        if F and not viste: anteprima(F[min(1, len(F) - 1)])     # qualcosa da vedere mentre si cerca
        persona = None
        for i, im in enumerate(F):
            viste += 1
            if prima is None or (prima[3] < t0): prima = ('nessuno', None, None, inizio + i, im)
            for nome, p, b in rileva(im):
                if nome == 'persona' and p >= C['soglia_persona'] and in_zona(cam, b) and (not persona or p > persona[1]):
                    persona = ('persona', p, b, inizio + i, im)
                elif nome in ANIMALI and p >= C['soglia_animale'] and in_zona(cam, b) and (not animale or p > animale[1]):
                    animale = (nome, p, b, inizio + i, im)
        if persona: return persona
    if viste == 0: return ('non_verificato', None, None, None, None)
    return animale or prima

def solo_foto(cam, t0):
    """Riconoscimento spento: ci si fida della telecamera e si salva solo un fotogramma."""
    time.sleep(max(0, t0 + FINESTRA + 1.5 - time.time()))
    try: F = fotogrammi(cam, t0)
    except subprocess.TimeoutExpired: F = []
    return ('non_analizzato', None, None, t0 + 1 if len(F) > 1 else t0, F[min(1, len(F) - 1)] if F else None)

class Coda:
    """Scatti arrivati quando un'analisi era in corso o in pausa: si guardano dopo, dalla registrazione."""
    def __init__(s, tipo, t0): s.tipo, s.inneschi, s.id, s.fine = tipo, [t0], None, threading.Event()

def crea(cam, tipo, inneschi, fine):
    """Da chiamare con _sl preso. Ritorna l'id, oppure None se l'evento esiste gia'."""
    t0 = inneschi[0]; s = _stato[cam]; i = f"{cam}-{D.datetime.fromtimestamp(t0):%Y%m%d-%H%M%S}"
    if sql('SELECT 1 FROM eventi WHERE id=?', (i,)): return None
    s['attivo'] = (i, fine, t0, inneschi); s['ultimo_id'] = i; s['fino'] = 0
    if cam in DIRETTE and inneschi[-1] > time.time() - 60:
        s['fino'] = time.time() + GUARDA; s['limite'] = time.time() + LIMITE; DIRETTE[cam].apri(s['fino'] + 2)
    if time.time() - s['ultima_analisi'] > 600: s['pausa'] = C['pausa_senza_persona']
    sql('INSERT INTO eventi(id,camera,inizio,innesco,esito,ultimo,ripetizioni) VALUES(?,?,?,?,?,?,?)', (i, cam, t0, tipo, 'in_analisi', inneschi[-1], len(inneschi) - 1))
    threading.Thread(target=lavora, args=(cam, i, inneschi, fine), daemon=True).start()
    return i

def innesco(cam, tipo, t0):
    """Debounce: ritorna (id, nuovo, attesa). attesa.fine scatta a fine analisi, attesa.id e' l'evento definitivo."""
    with _sl:
        s = _stato[cam]; coperto = C['secondi_dopo'] - 6          # oltre, l'analisi guarderebbe troppo poco dopo lo scatto
        attivo = s['attivo']; coda = s['coda']
        def ripete(i):
            if i: sql('UPDATE eventi SET ripetizioni=ripetizioni+1, ultimo=? WHERE id=?', (t0, i))
            return i, False, None
        if coda:
            if t0 > coda.inneschi[-1] + coperto:
                coda.inneschi.append(t0)
                if len(coda.inneschi) > 4: del coda.inneschi[1]   # limite al lavoro: il primo e i tre piu' recenti
            return s['ultimo_id'], False, None
        if attivo and s['fino'] and time.time() < s['limite']:    # dal vivo: si continua a guardare
            s['fino'] = min(time.time() + GUARDA, s['limite']); DIRETTE[cam].apri(s['fino'] + 2)
            if t0 > attivo[3][-1] + coperto: attivo[3].append(t0)
            return ripete(attivo[0])
        if attivo and t0 <= attivo[2] + coperto: return ripete(attivo[0])
        if not attivo and t0 < s['libero_da'] and s['trovata']: return ripete(s['ultimo_id'])
        if attivo or t0 < s['libero_da']:
            s['coda'] = coda = Coda(tipo, t0)
            if not attivo: threading.Thread(target=riprendi, args=(cam, coda), daemon=True).start()
            return s['ultimo_id'], False, coda
        attesa = Coda(tipo, t0); i = attesa.id = crea(cam, tipo, [t0], attesa.fine)
        return (i, True, attesa) if i else (f"{cam}-{D.datetime.fromtimestamp(t0):%Y%m%d-%H%M%S}", False, None)

def riprendi(cam, coda):
    """A pausa finita analizza gli scatti rimasti in coda."""
    s = _stato[cam]; time.sleep(max(0, s['libero_da'] - time.time()))
    with _sl:
        if s['coda'] is not coda: return
        s['coda'] = None; coda.id = crea(cam, coda.tipo, coda.inneschi, coda.fine)
        if not coda.id: coda.fine.set()

def dal_vivo(cam, inneschi, foto):
    """Prima il video dal vivo, poi la registrazione. Un nuovo scatto riporta subito a guardare dal vivo."""
    s = _stato[cam]; continuo = True
    def basta(): return time.time() < s['fino']
    while True:
        r, bene = guarda(cam, foto); continuo = continuo and bene
        if r: return r, True
        while not _uno.acquire(timeout=.5):
            if basta(): break
        else:
            # se il video dal vivo ha funzionato, nella registrazione basta ricontrollare il primo scatto
            try: r = analizza(cam, inneschi[:1] if continuo else inneschi[:1] + inneschi[1:][-3:], basta=basta)
            finally: _uno.release()
            with _sl:                                             # uno scatto arrivato proprio adesso non va perso
                if r and (r[0] == 'persona' or not basta()): s['limite'] = 0; return r, False

def lavora(cam, i, inneschi, fine):
    esito, T, vivo = 'non_verificato', time.time(), False
    try:
        if cam in RICONOSCE:
            foto = lambda im: salva_foto(i, im)
            if _stato[cam]['fino']: (esito, p, b, t, im), vivo = dal_vivo(cam, inneschi, foto)
            else:
                with _uno: T = time.time(); esito, p, b, t, im = analizza(cam, inneschi, foto)
        else: esito, p, b, t, im = solo_foto(cam, inneschi[0])
        if im is not None:
            salva_foto(i, im)
        q = json.dumps([round(v, 4) for v in (b[0] / W, b[1] / H, b[2] / W, b[3] / H)]) if b else None
        sql('UPDATE eventi SET esito=?,sicurezza=?,riquadro=?,trovato=?,durata_analisi=? WHERE id=?', (esito, p, q, t, round(time.time() - T, 1), i))
    except Exception as x:
        log('ERRORE', i, type(x).__name__, x); esito = 'non_verificato'
        sql("UPDATE eventi SET esito='non_verificato' WHERE id=?", (i,))
    finally:
        with _sl:
            s = _stato[cam]; s['attivo'] = None; ora = s['ultima_analisi'] = time.time()
            s['fino'] = s['limite'] = 0; coda = s['coda']; s['trovata'] = esito in ('persona', 'non_analizzato')
            if s['trovata']: s['libero_da'] = ora + C['pausa_dopo_persona']; s['pausa'] = C['pausa_senza_persona']
            elif cam in DIRETTE: s['libero_da'] = ora             # guardare dal vivo costa poco: nessuna pausa
            else: s['libero_da'] = ora + s['pausa']; s['pausa'] = min(C['pausa_massima'], s['pausa'] * 2)
            if coda and s['trovata']:                             # la persona e' gia' stata segnalata
                s['coda'] = None; coda.fine.set()
                sql('UPDATE eventi SET ripetizioni=ripetizioni+?, ultimo=? WHERE id=?', (len(coda.inneschi), coda.inneschi[-1], i))
            elif coda: threading.Thread(target=riprendi, args=(cam, coda), daemon=True).start()
        fine.set(); log(i, esito, f'{time.time() - T:.1f}s' + (' dal vivo' if vivo else ''))
    if cam in DIRETTE and esito == 'persona': DIRETTE[cam].apri(time.time() + SORVEGLIA)
    if vivo:
        try: migliora(cam, i, t, p)
        except Exception as x: log('ERRORE foto', i, type(x).__name__, x)

# ---------- video ----------
_vl, _vf, _due = threading.Lock(), {}, threading.Semaphore(2)     # due video alla volta, mai due volte lo stesso
def clip(e, sposta=0):
    """Prepara il clip (video copiato, audio in AAC per i telefoni) e ne ritorna il percorso."""
    fisso = f"{SALVATI}/{e['id']}.mp4"
    if not sposta and os.path.exists(fisso): return fisso
    a = e['inizio'] - C['video_prima'] + sposta; b = a + C['video_prima'] + C['video_dopo']
    if sposta: b = a + 30
    fine = min(b, time.time() - 2)
    if fine - a < 2: return None
    return prepara(e['camera'], a, fine, f"{CACHE}/{e['id']}_{sposta}.mp4", fine >= b)

def prepara(cam, a, fine, f, completo=True):
    with _vl:
        if len(_vf) > 500: _vf.clear()
        mio = _vf.setdefault(f, threading.Lock())
    with mio:
        if os.path.exists(f): return f
        tmp = f'{f}.{secrets.token_hex(4)}.mp4'
        with _due:
            r = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-y', '-rw_timeout', '10000000', '-i', url_clip(cam, a, round(fine - a, 2)), '-c:v', 'copy',
                                '-c:a', 'aac', '-b:a', '32k', '-movflags', '+faststart', tmp], capture_output=True, timeout=60)
        if r.returncode or not os.path.exists(tmp) or os.path.getsize(tmp) < 2000:
            if os.path.exists(tmp): os.remove(tmp)
            return None
        if not completo: return tmp          # ancora incompleto: non va in cache
        os.replace(tmp, f); riduci_cache(); return f

BLOCCO, MAX_CACHE = 30, 2e9
def registrazione(cam, inizio, durata):
    if not 1 <= durata <= BLOCCO: raise ValueError(f'durata tra 1 e {BLOCCO} secondi')
    if inizio + durata > time.time() - 1: return None
    return prepara(cam, inizio, inizio + durata, f'{CACHE}/r-{cam}-{inizio}-{durata}.mp4')

def tratti(cam, a, b):
    """Intervalli registrati tra a e b, unendo le interruzioni sotto i 2 secondi."""
    try: L = json.load(urlopen(f"{C['mediamtx']}/list?" + urlencode({'path': cam, 'start': iso(a), 'end': iso(b)}), timeout=20))
    except HTTPError as x:
        if x.code == 404: return []
        raise
    T = []
    for r in L:
        i = istante(r['start']); f = i + r['duration']
        if T and i - T[-1][1] < 2: T[-1][1] = max(f, T[-1][1])
        else: T.append([i, f])
    return [[round(i, 2), round(f, 2)] for i, f in T if f - i >= 1]

def riduci_cache():
    F = []
    for n in os.listdir(CACHE):
        try: i = os.stat(f'{CACHE}/{n}'); F.append((i.st_mtime, i.st_size, f'{CACHE}/{n}'))
        except FileNotFoundError: pass
    F.sort()
    tot = sum(x[1] for x in F)
    for t, n, p in F:
        if tot <= MAX_CACHE or time.time() - t < 120: break
        try: os.remove(p); tot -= n
        except FileNotFoundError: pass

def pulizia():
    while True:
        try:
            ora = time.time()
            for n in os.listdir(CACHE):
                p = f'{CACHE}/{n}'
                if ora - os.path.getmtime(p) > (3600 if n.count('.') > 1 else 86400): os.remove(p)
            for giorni, dove in ((C['giorni_foto_senza_persona'], "esito NOT IN('persona','non_analizzato','in_analisi') AND conservato=0"), (C['giorni_eventi'], 'conservato=0')):
                for r in sql(f'SELECT id FROM eventi WHERE inizio<? AND {dove}', (ora - giorni * 86400,)):
                    for s in ('', '_m'):
                        if os.path.exists(f"{FOTO}/{r['id']}{s}.jpg"): os.remove(f"{FOTO}/{r['id']}{s}.jpg")
            sql('DELETE FROM eventi WHERE inizio<? AND conservato=0', (ora - C['giorni_eventi'] * 86400,))
        except Exception as x: log('pulizia', type(x).__name__, x)
        time.sleep(3600)

# ---------- web ----------
def istante(s):
    d = D.datetime.fromisoformat(s); return d.timestamp()

class Web(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'; server_version = 'Eventi'; sys_version = ''; timeout = 60
    def log_message(s, *a): pass
    def manda(s, cod, corpo, tipo='application/json; charset=utf-8', extra=()):
        if not isinstance(corpo, bytes): corpo = json.dumps(corpo, ensure_ascii=False).encode()
        s.send_response(cod); s.send_header('Content-Type', tipo); s.send_header('Content-Length', str(len(corpo)))
        s.send_header('X-Content-Type-Options', 'nosniff'); s.send_header('Referrer-Policy', 'no-referrer')
        for k, v in extra: s.send_header(k, v)
        s.end_headers()
        if s.command != 'HEAD': s.wfile.write(corpo)
    def locale(s):
        """Vero solo per i programmi su questo computer (non per ciò che arriva da un proxy)."""
        return s.client_address[0] == '127.0.0.1' and not any(h.lower().startswith(('x-forwarded', 'tailscale-', 'forwarded')) for h in s.headers)
    def permesso(s, q):
        if s.locale(): return True
        # "tailscale serve" gira su questo computer e dichiara chi si collega (toglie l'intestazione se arriva da fuori)
        if s.client_address[0] == '127.0.0.1' and s.headers.get('Tailscale-User-Login', '').lower() in UTENTI: return True
        try: c = SimpleCookie(s.headers.get('Cookie', '')).get('chiave')
        except Exception: c = None
        a = s.headers.get('Authorization', '')
        for v in (q.get('k', ''), c.value if c else '', a[7:] if a.startswith('Bearer ') else ''):
            if v and hmac.compare_digest(v.encode(), CHIAVE.encode()): return True
        return False
    def file(s, p, tipo, cache='private, max-age=86400'):
        n = os.path.getsize(p); a, b, cod = 0, n - 1, 200
        m = re.match(r'bytes=(\d*)-(\d*)$', s.headers.get('Range', ''))
        if m and (m[1] or m[2]):
            if m[1]: a = int(m[1]); b = min(int(m[2]), n - 1) if m[2] else n - 1
            else: a = max(0, n - int(m[2]))
            if a > b: return s.manda(416, b'', 'text/plain', [('Content-Range', f'bytes */{n}')])
            cod = 206
        s.send_response(cod); s.send_header('Content-Type', tipo); s.send_header('Content-Length', str(b - a + 1)); s.send_header('Accept-Ranges', 'bytes'); s.send_header('Cache-Control', cache)
        if cod == 206: s.send_header('Content-Range', f'bytes {a}-{b}/{n}')
        s.end_headers()
        if s.command == 'HEAD': return
        with open(p, 'rb') as f:
            f.seek(a); resta = b - a + 1
            while resta > 0:
                d = f.read(min(262144, resta))
                if not d: break
                s.wfile.write(d); resta -= len(d)
    def evento(s, i):
        r = sql('SELECT * FROM eventi WHERE id=?', (i,)) if ID.match(i) else None
        return r[0] if r else None
    def do_HEAD(s): s.do_GET()
    def do_GET(s):
        try: s.leggi()
        except (BrokenPipeError, ConnectionResetError, TimeoutError): s.close_connection = True
        except (ValueError, KeyError) as x: s.manda(400, {'errore': str(x)})
        except Exception as x: log('GET', type(x).__name__, x); s.manda(500, {'errore': 'errore interno'})
    def leggi(s):
        u = urlsplit(s.path); q = {k: v[0] for k, v in parse_qs(u.query).items()}; P = u.path
        if P == '/salute': return s.manda(200, {'ok': True})
        if not s.permesso(q): return s.manda(403, 'Accesso riservato: apri il link completo di chiave.'.encode(), 'text/plain; charset=utf-8')
        if 'k' in q and not P.startswith('/api/'):   # toglie la chiave dall'indirizzo e la ricorda
            del q['k']
            return s.manda(303, b'', 'text/plain', [('Location', P + ('?' + urlencode(q) if q else '')), ('Set-Cookie', f'chiave={CHIAVE}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Lax')])
        if P in ('/', '/registrazioni') or P.startswith('/evento/'):
            return s.manda(200, open(os.path.join(QUI, 'pagina.html'), 'rb').read(), 'text/html; charset=utf-8', [('Cache-Control', 'no-cache')])
        if P == '/api/telecamere': return s.manda(200, C['telecamere'])
        if P == '/api/silenzi': return s.manda(200, {c: iso(t) for c, t in silenzi().items()})
        if P == '/api/eventi':
            w, a = [], []
            if q.get('camera'): w.append('camera=?'); a.append(q['camera'])
            if q.get('esito') == 'animale': w.append("esito IN('gatto','cane','uccello')")
            elif q.get('esito'): w.append('esito=?'); a.append(q['esito'])
            if q.get('da'): w.append('inizio>=?'); a.append(istante(q['da']))
            if q.get('a'): w.append('inizio<?'); a.append(istante(q['a']))
            a.append(max(1, min(500, int(q.get('limite', 100)))))
            R = sql('SELECT * FROM eventi' + (' WHERE ' + ' AND '.join(w) if w else '') + ' ORDER BY inizio DESC LIMIT ?', a)
            return s.manda(200, {'eventi': [descrivi(r) for r in R]})
        if P == '/api/registrazioni':
            if q.get('camera') not in C['telecamere']: raise ValueError('telecamera sconosciuta')
            g = D.datetime.fromisoformat(q.get('giorno') or D.date.today().isoformat())
            a = g.timestamp(); b = (g + D.timedelta(days=1)).timestamp()
            return s.manda(200, {'camera': q['camera'], 'inizio': a, 'fine': b, 'blocco': BLOCCO, 'tratti': tratti(q['camera'], a, min(b, time.time()))})
        m = re.match(r'/registrazione/([a-z]+)-(\d{9,11})-(\d{1,3})\.mp4$', P)
        if m:
            if m[1] not in C['telecamere']: raise ValueError('telecamera sconosciuta')
            f = registrazione(m[1], int(m[2]), int(m[3]))
            return s.file(f, 'video/mp4') if f else s.manda(404, {'errore': 'registrazione non disponibile'})
        if P == '/api/riepilogo':
            g = q.get('giorno') or D.date.today().isoformat(); a = istante(g + 'T00:00:00'); b = (D.datetime.fromisoformat(g) + D.timedelta(days=1)).timestamp()
            R = sql('SELECT camera,esito,count(*) n,min(inizio) primo,max(inizio) ultimo FROM eventi WHERE inizio>=? AND inizio<? GROUP BY 1,2', (a, b))
            return s.manda(200, {'giorno': g, 'totali': [dict(r, primo=iso(r['primo']), ultimo=iso(r['ultimo'])) for r in R]})
        m = re.match(r'/(api/eventi|foto|video)/([a-z]+-\d{8}-\d{6})(_m)?(\.jpg|\.mp4)?$', P); e = s.evento(m[2]) if m else None
        if not e: return s.manda(404, {'errore': 'non trovato'})
        if m[1] == 'api/eventi': return s.manda(200, descrivi(e))
        if m[1] == 'foto':
            f = f"{FOTO}/{e['id']}{m[3] or ''}.jpg"
            return s.file(f, 'image/jpeg') if os.path.exists(f) else s.manda(404, {'errore': 'foto non disponibile'})
        sp = int(q.get('sposta', 0))
        if sp % 30 or abs(sp) > 600: raise ValueError('sposta deve essere un multiplo di 30, massimo 600')
        f = clip(e, sp)
        return s.file(f, 'video/mp4', 'no-store') if f else s.manda(404, {'errore': 'video non disponibile'})
    def do_POST(s):
        try: s.scrivi()
        except (BrokenPipeError, ConnectionResetError, TimeoutError): s.close_connection = True
        except (ValueError, KeyError) as x: s.manda(400, {'errore': str(x)})
        except Exception as x: log('POST', type(x).__name__, x); s.manda(500, {'errore': 'errore interno'})
    def scrivi(s):
        n = int(s.headers.get('Content-Length') or 0)
        if n > 10000: s.close_connection = True; return s.manda(413, {'errore': 'troppo grande'})
        corpo = s.rfile.read(n); P = urlsplit(s.path).path
        if not s.permesso({}): return s.manda(403, {'errore': 'accesso riservato'})
        if 'application/json' not in s.headers.get('Content-Type', ''): return s.manda(415, {'errore': 'serve JSON'})
        d = json.loads(corpo or b'{}')
        if P == '/api/innesco':
            if not s.locale(): return s.manda(403, {'errore': 'solo da questo computer'})
            cam = d['camera']
            if cam not in C['telecamere']: raise ValueError('telecamera sconosciuta')
            t0 = istante(d['quando']) if d.get('quando') else time.time()
            i, nuovo, attesa = innesco(cam, str(d.get('tipo', 'movimento'))[:20], t0)
            scaduta = False
            if d.get('attendi') and attesa:
                scaduta = not attesa.fine.wait(ATTESA); nuovo = scaduta or bool(attesa.id); i = attesa.id or i
            e = s.evento(i) if i else None
            # notifica: solo eventi nuovi con persona, oppure se il controllo non e' riuscito o dura troppo
            zitta = cam in silenzi()
            return s.manda(200, {'id': i, 'nuovo': nuovo, 'silenziata': zitta, 'esito': e['esito'] if e else None, 'sicurezza': e['sicurezza'] if e else None,
                                 'notifica': not zitta and bool(scaduta or nuovo and e and e['esito'] in ('persona', 'non_analizzato', 'non_verificato'))})
        if P == '/api/silenzia':
            cam, ore = d.get('camera'), d.get('ore')
            if cam not in C['telecamere']: raise ValueError('telecamera sconosciuta')
            if type(ore) not in (int, float) or not 0 <= ore <= 720: raise ValueError('durata tra 0 (riattiva) e 720 ore')
            if ore: sql('INSERT OR REPLACE INTO silenzi VALUES(?,?)', (cam, time.time() + ore * 3600))
            else: sql('DELETE FROM silenzi WHERE camera=?', (cam,))
            log(cam, f'silenziata per {ore:g} ore' if ore else 'riattivata')
            return s.manda(200, {c: iso(t) for c, t in silenzi().items()})
        m = re.match(r'/api/eventi/([a-z]+-\d{8}-\d{6})/(conserva|giudizio)$', P); e = s.evento(m[1]) if m else None
        if not e: return s.manda(404, {'errore': 'non trovato'})
        if m[2] == 'giudizio':
            v = d.get('valore')
            if v not in ('giusto', 'sbagliato', None): raise ValueError('valore non valido')
            sql('UPDATE eventi SET giudizio=? WHERE id=?', (v, e['id']))
        else:
            if time.time() < e['inizio'] + C['video_dopo'] + 3: return s.manda(409, {'errore': 'video ancora in corso, riprova tra poco'})
            f = clip(e)
            if not f: return s.manda(404, {'errore': 'video non piu disponibile'})
            fisso = f"{SALVATI}/{e['id']}.mp4"
            if f != fisso: shutil.copyfile(f, fisso + '.tmp'); os.replace(fisso + '.tmp', fisso)
            sql('UPDATE eventi SET conservato=1 WHERE id=?', (e['id'],))
        s.manda(200, descrivi(s.evento(e['id'])))

class Server(ThreadingHTTPServer):
    daemon_threads = True
    def handle_error(s, richiesta, chi):     # il browser che chiude un video a meta' e' normale
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)): super().handle_error(richiesta, chi)

if __name__ == '__main__':
    if _det: _det(np.zeros((H, W, 3), np.uint8))       # primo giro a vuoto: carica tutto subito
    threading.Thread(target=pulizia, daemon=True).start()
    w = Server((C['ascolto'], C['porta']), Web)
    log(f"pronto su {C['ascolto']}:{C['porta']}, dati in {DATI}, riconoscimento: {', '.join(sorted(RICONOSCE)) or 'spento'}"); w.serve_forever()
