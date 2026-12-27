# Nonna alla finestra

*Guarda fuori tutto il giorno, si ricorda chi è passato e non confonde le persone con i gatti.*

Filtra gli avvisi di movimento delle telecamere e tiene uno storico consultabile, su hardware
piccolo e senza cloud. Provato su un Odroid HC4 (4 core Cortex-A55, 4 GB di RAM).

    telecamera ──movimento──▶ Home Assistant ──innesco──▶ eventi.py ──▶ storico (SQLite, foto)
         └───────RTSP───────▶ MediaMTX ──registrazione──────┘   └──▶ pagina web e API JSON

- **Filtro persone** con YOLOX-S int8: circa 0,6 s a immagine con 2 thread sull'Odroid HC4.
- **Lavora sulle registrazioni**, non sul live: può guardare indietro e se c'è coda non perde nulla.
- **Si può spegnere** per singola telecamera: l'evento resta nello storico, senza analisi.
- **Video dal vivo** aperto solo al movimento, per avvisare in pochi secondi.
- **Zone**: una persona conta solo se ha i piedi nell'area disegnata.
- **Debounce** per telecamera, con pausa crescente quando i movimenti sono solo rumore.
- **Un'analisi alla volta**, a bassa priorità. A riposo non usa CPU.
- **Registrazioni continue** in una scheda a parte, con linea del tempo ed eventi segnati.
- **Video su richiesta**: niente clip salvate, si estraggono da MediaMTX quando apri l'evento.

## Requisiti
Linux con systemd, Python 3.12 o successivo, ffmpeg, MediaMTX con `playback: true` e
registrazione attiva, Home Assistant.

## Installazione
**Guida completa, telecamere e Home Assistant compresi: [docs/INSTALLAZIONE.md](docs/INSTALLAZIONE.md).**

In breve, se hai già MediaMTX e Home Assistant: copia i file `.esempio` togliendo "esempio" dal nome, adattali e lancia
`sudo bash installa.sh`.

**Zone:** `strumenti/crea_zone.py zone.html ingresso=foto.jpg` crea una pagina su cui disegnarle.
Una telecamera senza zone usa tutta l'immagine.

**Riconoscimento:** si spegne per telecamera in `config.json`, poi si rilancia `installa.sh`:

    "riconoscimento": {"giardino": true, "ingresso": false}

Con `false` l'evento entra nello storico con foto e video, e ogni avviso della telecamera è considerato
buono. È utile se la telecamera distingue già bene le persone, o se la CPU è debole. Se è spento
ovunque, il modello non viene nemmeno caricato.

**Modello:** non è nel repo. `installa.sh` scarica quello ufficiale (9 MB) e ne controlla l'impronta.
Per usarne un altro scrivi in `installa.env` il percorso o l'indirizzo https:

    MODELLO="/percorso/mio_modello.onnx"
    MODELLO_SHA256="impronta del file"

Deve essere un YOLOX esportato in ONNX con l'uscita grezza e le classi numerate come COCO (0 = persona):
se il formato non va, l'installazione si ferma e resta in uso quello di prima. I modelli del progetto YOLOX
originale vogliono `"modello_colori": "bgr"` in `config.json`. Con un altro modello la `soglia_persona` va
riprovata.

**Video dal vivo (facoltativo):** senza, la notifica filtrata arriva dopo circa 8 s, perché bisogna aspettare la
registrazione. Per scendere a pochi secondi crea `segreti.json` (non va in git) con il flusso *secondario*, a bassa
risoluzione, delle telecamere che vuoi:

    {"diretta": {"ingresso": "rtsp://UTENTE:PASSWORD@INDIRIZZO:554/percorso"}}

Il video si apre al movimento e resta aperto 20 s dopo l'ultimo scatto, o 3 minuti dopo una persona. Poi si chiude.

**Notifiche filtrate:** nell'automazione di Home Assistant, `filtra` elenca le telecamere che avvisano solo
quando il servizio vede una persona. L'avviso arriva appena vede la persona. Se il servizio
non risponde o non riesce a controllare, l'avviso arriva lo stesso. Le altre telecamere avvisano subito.

**Silenzia:** il tasto nella pagina degli eventi, o in un singolo evento, ferma le notifiche di una telecamera per ore
o giorni (30 al massimo). Poi tornano da sole. Gli eventi restano nello storico.

## API
Servono la chiave (file `chiave` nella cartella dati) come `Authorization: Bearer …`, tranne che
dallo stesso computer. Con `ascolto: 127.0.0.1` il servizio non è raggiungibile dalla rete.

| Metodo | Percorso | |
|---|---|---|
| GET | `/api/eventi?camera=&esito=&da=&a=&limite=` | elenco, date ISO 8601 |
| GET | `/api/eventi/ID` | un evento |
| GET | `/api/riepilogo?giorno=AAAA-MM-GG` | totali del giorno |
| GET | `/api/registrazioni?camera=&giorno=` | intervalli registrati nel giorno |
| GET | `/registrazione/CAMERA-INIZIO-DURATA.mp4` | registrazione continua: inizio in secondi Unix, massimo 30 s |
| GET | `/foto/ID.jpg`, `/video/ID.mp4?sposta=30` | foto e video |
| POST | `/api/eventi/ID/giudizio` | `{"valore": "giusto"}` o `"sbagliato"` |
| POST | `/api/eventi/ID/conserva` | salva il video per sempre |
| GET | `/api/silenzi` | telecamere silenziate e fino a quando |
| POST | `/api/silenzia` | `{"camera": "ingresso", "ore": 4}`, da 0 (riattiva) a 720 |
| POST | `/api/innesco` | solo dallo stesso computer: `{"camera", "tipo", "quando", "attendi"}`; con `attendi` risponde a fine analisi e `notifica` dice se avvisare |

Esiti: `persona`, `gatto`, `cane`, `uccello`, `nessuno`, `non_analizzato` (riconoscimento spento),
`non_verificato` (controllo non riuscito:
va trattato come un possibile allarme).

## Accesso con Tailscale
Con `TAILSCALE_PORTA=8443` in `installa.env` lo storico è raggiungibile in HTTPS, solo dai tuoi
dispositivi Tailscale e senza chiave. Non viene esposto su Internet. L'indirizzo si può aggiungere a
Home Assistant come dashboard di tipo "Pagina web".

## Limiti
- Il modello sbaglia, soprattutto con persone lontane o coperte: non è un sistema di allarme.
- La chiave viaggia in HTTP: fuori dalla rete di casa usa una VPN o un proxy HTTPS.
- Riprendere altre persone o aree pubbliche può essere soggetto a regole sulla privacy.

## Privacy
Le build ufficiali di onnxruntime inviano dati d'uso a Microsoft per impostazione predefinita. Qui la
telemetria è disattivata con `ORT_DISABLE_TELEMETRY=1`, nel codice e nel servizio.

## Struttura
| Percorso | |
|---|---|
| `eventi.py` | servizio: debounce, analisi, storico, API, video |
| `rilevatore.py` | riconoscimento |
| `pagina.html` | dashboard (eventi, registrazioni, scheda evento) |
| `homeassistant/` | inneschi e notifiche |
| `mediamtx/` | registrazione continua |
| `strumenti/crea_zone.py` | disegno delle zone |
| `prove/` | test automatici |
| `docs/ARCHITETTURA.md` | come funziona, soglie, manutenzione |

## Licenza
Codice con licenza MIT, vedi `LICENSE`.

## Licenze di terzi
Il modello predefinito, scaricato da `installa.sh`, è YOLOX-S (Copyright 2021-2022 Megvii Inc.) nella
versione int8 di [OpenCV Zoo](https://github.com/opencv/opencv_zoo), con licenza Apache 2.0: vedi `licenze/YOLOX-Apache-2.0.txt`. SHA-256
`01a3b0f400b30bc1e45230e991b2e499ab42622485a330021947333fbaf03935`.

---

*A Nonna Anna, che dalla finestra non si perdeva nessuno e con tutti scambiava due parole.*
