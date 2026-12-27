# Installazione da zero

Dalle telecamere alla notifica sul telefono. Servono un computer Linux con systemd (Ubuntu o Debian, Python 3.12
o successivo), un disco per i video e l'app di Home Assistant sul telefono. MediaMTX, Home Assistant e il servizio
stanno **sullo stesso computer**: gli inneschi sono accettati solo da lì.

I nomi delle telecamere, per esempio `ingresso`, sono solo lettere minuscole e **uguali in tutti i file**.

## 1. Telecamere
- Indirizzo IP fisso e un utente dedicato, non l'amministratore.
- Flusso principale in H.264, per registrare. Flusso secondario acceso, se vuoi il video dal vivo.
- Rilevamento di movimento acceso, con la sua area. Tieni bassa la durata minima dell'allarme (sulle Dahua
  "Anti-Dither", circa 10 s): finché l'allarme resta acceso, un nuovo movimento non si nota.
- Orologio sincronizzato.

## 2. Home Assistant
In Docker con la rete del computer (Home Assistant OS non è supportato):

    docker run -d --name homeassistant --privileged --restart=unless-stopped --network=host \
      -e TZ=Europe/Rome -v /percorso/homeassistant:/config ghcr.io/home-assistant/home-assistant:stable

1. Apri `http://INDIRIZZO:8123` e crea il tuo utente.
2. Aggiungi le telecamere in **Impostazioni → Dispositivi e servizi**, con l'integrazione ONVIF o quella della marca.
3. Passa davanti a ognuna e controlla che il suo sensore di movimento si accenda e poi si spenga.
4. Accedi con l'app sul telefono e consenti le notifiche.

## 3. File da preparare

    sudo apt install -y git ffmpeg curl python3-venv
    git clone https://github.com/fcirillo6z/nonna-alla-finestra.git
    cd nonna-alla-finestra
    cp installa.env.esempio installa.env
    cp config.esempio.json config.json
    cp zone.esempio.json zone.json
    cp mediamtx/mediamtx.esempio.yml mediamtx/mediamtx.yml
    cp homeassistant/eventi_telecamere.esempio.yaml homeassistant/eventi_telecamere.yaml
    chmod 600 mediamtx/mediamtx.yml

| File | Cosa scriverci |
|---|---|
| `installa.env` | cartelle, utente, cartella e container di Home Assistant, porta Tailscale |
| `mediamtx/mediamtx.yml` | per ogni telecamera: nome, indirizzo RTSP del flusso principale, cartella dei video |
| `config.json` | nomi delle telecamere; `dati` uguale a `DATI` di `installa.env` |
| `zone.json` | aree valide; `{}` per usare tutta l'immagine |

- **Dalla rete di casa:** la pagina si apre dagli altri dispositivi solo con `"ascolto": "0.0.0.0"` in `config.json`.
- **Spazio:** indicativamente 20 GB al giorno per telecamera. `recordDeleteAfter` decide quanto tenere.
- **Zone:** `strumenti/crea_zone.py`, vedi README. Si possono aggiungere anche dopo.

### Lo YAML di Home Assistant
Si modifica **qui, in `homeassistant/eventi_telecamere.yaml`**: lo copia `installa.sh`. I nomi delle entità sono in
**Impostazioni → Dispositivi e servizi → Entità**.

| Cosa cambiare | Nell'esempio |
|---|---|
| Sensore di movimento, un blocco per telecamera sotto `triggers` | `binary_sensor.ingresso_motion_alarm` |
| `id` del blocco: il nome della telecamera | `ingresso` |
| Nome da leggere nella notifica, in `nome` | `'ingresso': 'Ingresso'` |
| Telecamere che avvisano solo per le persone, in `filtra` | `['ingresso']` |
| Telefono | `notify.mobile_app_telefono` |
| Indirizzo Tailscale, in `image` e in `clickAction` | `https://NOME.RETE.ts.net:8443/` |
| Immagine dal vivo, in `image`, se la tua entità non si chiama `camera.NOME_main` | `camera.ingresso_main` |
| Sensore sorvegliato se resta acceso, in due punti dell'ultima automazione | `binary_sensor.ingresso_motion_alarm` |

Se il nome del sensore contiene `human` l'avviso è considerato già "persona".

### Video dal vivo (facoltativo)
Per avvisi in pochi secondi crea `segreti.json`, con permessi 600, usando il flusso **secondario**:

    {"diretta": {"ingresso": "rtsp://UTENTE:PASSWORD@INDIRIZZO:554/cam/realmonitor?channel=1&subtype=1"}}

Questo percorso è quello delle Dahua: per altre marche cambia.

## 4. MediaMTX
1. Scarica il pacchetto per la tua CPU dalle [versioni ufficiali](https://github.com/bluenviron/mediamtx/releases)
   (`linux_arm64` o `linux_amd64`) ed estrai il file `mediamtx` nella cartella `mediamtx/`.
2. Crea la cartella dei video indicata in `MEDIAMTX_VIDEO`, scrivibile da `UTENTE`.
3. Installa e controlla che compaiano dei file nella cartella dei video:

       sudo bash mediamtx/installa.sh
       journalctl -u mediamtx -n 20

Se dice `NON COLLEGATA`, controlla indirizzo, utente e password di quella telecamera in `mediamtx.yml`.

## 5. Tailscale (facoltativo)
Serve per aprire eventi e foto dalle notifiche, anche fuori casa, senza esporre nulla su Internet. Installa Tailscale sul
computer e sul telefono con lo stesso account, poi scrivi `TAILSCALE_PORTA="8443"` in `installa.env`. Il nome da
mettere nello YAML lo mostra `tailscale status --peers=false --json | grep DNSName`.

## 6. Il servizio

    sudo bash installa.sh

Scarica il modello, crea il servizio, copia lo YAML in `packages/` di Home Assistant e ne controlla la validità. Aggiunge
anche questa riga a `configuration.yaml`, dopo averne salvato una copia:

    homeassistant:
      packages: !include_dir_named packages

Se `HA_CONFIG` è vuoto queste due cose vanno fatte a mano. Alla fine mostra l'indirizzo della pagina.

- **La prima volta riavvia Home Assistant.**
- **Dopo ogni modifica** rilancia `installa.sh`; se hai cambiato lo YAML, poi premi
  **Impostazioni → Strumenti → YAML → Tutta la configurazione YAML**.

## 7. Prova
1. Passa davanti a una telecamera: deve arrivare la notifica.
2. Toccala: deve aprirsi l'evento, con foto e video.
3. Se vuoi la pagina dentro Home Assistant, aggiungi una dashboard di tipo "Pagina web".

| Se non funziona | Guarda |
|---|---|
| Nessun evento nella pagina | il sensore in Home Assistant si accende? l'automazione è scattata? |
| Evento "non verificato" | MediaMTX sta registrando? il nome della telecamera è lo stesso ovunque? |
| Evento presente ma nessuna notifica | l'esito è "persona"? la telecamera è silenziata? |
| La notifica non mostra la foto o non apre l'evento | Tailscale è acceso sul telefono? |
| Altro | `journalctl -u eventi-telecamere -n 50` |

Tutto riparte da solo dopo un riavvio del computer. Per fermare il servizio:
`sudo systemctl disable --now eventi-telecamere`. I dati restano.
