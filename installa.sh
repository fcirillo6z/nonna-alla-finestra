#!/bin/bash
# Installa (o aggiorna) lo storico eventi come servizio. Uso: sudo bash installa.sh
# Per fermarlo: sudo systemctl disable --now eventi-telecamere   (i dati restano)
set -Eeuo pipefail
SRC=$(cd "$(dirname "$0")" && pwd); UNIT=/etc/systemd/system/eventi-telecamere.service
die() { echo "ERRORE: $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die "va lanciato con sudo"
[ -f "$SRC/installa.env" ] || die "copia installa.env.esempio in installa.env e adattalo"
. "$SRC/installa.env"
id "$UTENTE" >/dev/null 2>&1 || die "utente $UTENTE inesistente"
for m in $MONTAGGI; do mountpoint -q "$m" || die "$m non e' montato"; done
for f in eventi.py rilevatore.py pagina.html config.json zone.json requirements.txt; do [ -f "$SRC/$f" ] || die "manca $f"; done
command -v ffmpeg >/dev/null || die "manca ffmpeg"
command -v curl >/dev/null || die "manca curl"
# modello ufficiale: YOLOX-S int8 di OpenCV Zoo, versione fissata e impronta nota
UFFICIALE=https://github.com/opencv/opencv_zoo/raw/0b263e423d012606b83d1f81238d11c177da2b9c/models/object_detection_yolox/object_detection_yolox_2022nov_int8.onnx
IMPRONTA=01a3b0f400b30bc1e45230e991b2e499ab42622485a330021947333fbaf03935
GRUPPO=$(id -gn "$UTENTE")

echo "1/3 Copio il programma in $APP..."
install -d -o root -g "$GRUPPO" -m 755 "$APP"
install -d -o "$UTENTE" -g "$GRUPPO" -m 700 "$DATI"
install -d -o "$UTENTE" -g "$GRUPPO" -m 755 "$APP/venv"
if [ ! -x "$APP/venv/bin/pip" ]; then runuser -u "$UTENTE" -- python3 -m venv "$APP/venv"; fi
install -o root -g "$GRUPPO" -m 644 "$SRC/requirements.txt" "$APP/requirements.txt"
echo "    librerie Python (puo' richiedere qualche minuto)..."
runuser -u "$UTENTE" -- env HOME="$(getent passwd "$UTENTE" | cut -d: -f6)" nice -n 15 "$APP/venv/bin/pip" install -q --disable-pip-version-check --only-binary :all: -r "$APP/requirements.txt"
chown -R root:"$GRUPPO" "$APP/venv"

# il modello si prepara a parte: se qualcosa non va, il servizio in uso resta com'e'
MODELLO=${MODELLO:-}; ATTESA=${MODELLO_SHA256:-}; ATTESA=${ATTESA,,}
[ -n "$MODELLO" ] || { MODELLO=$UFFICIALE; ATTESA=$IMPRONTA; }
uguale() { [ -n "$ATTESA" ] && [ -f "$1" ] && [ "$(sha256sum "$1" | cut -d' ' -f1)" = "$ATTESA" ]; }
M=$(runuser -u "$UTENTE" -- mktemp -d); trap 'rm -rf "$M"' EXIT
if uguale "$APP/modello.onnx"; then echo "    modello gia' presente"; cp "$APP/modello.onnx" "$M/m.onnx"
elif uguale "$SRC/yolox_s_int8.onnx"; then echo "    uso il modello gia' scaricato"; cp "$SRC/yolox_s_int8.onnx" "$M/m.onnx"
else
  case "$MODELLO" in
    https://*) echo "    scarico il modello..."
      runuser -u "$UTENTE" -- curl -fsSL --proto '=https' --retry 2 --connect-timeout 15 -m 600 -o "$M/m.onnx" "$MODELLO" || die "modello non scaricato da $MODELLO" ;;
    *://*) die "MODELLO: sono ammessi solo indirizzi https o file" ;;
    *) F=$MODELLO; [ "${F:0:1}" = / ] || F="$SRC/$F"; [ -f "$F" ] || die "modello $F inesistente"; cp "$F" "$M/m.onnx" ;;
  esac
  [ -z "$ATTESA" ] || uguale "$M/m.onnx" || die "l'impronta SHA-256 del modello non corrisponde: non lo installo"
  [ -n "$ATTESA" ] || echo "    ATTENZIONE: modello personalizzato senza MODELLO_SHA256, provenienza non verificata"
fi
chmod 644 "$M/m.onnx"; cp "$SRC/rilevatore.py" "$M/"; chmod 644 "$M/rilevatore.py"
runuser -u "$UTENTE" -- env ORT_DISABLE_TELEMETRY=1 PYTHONDONTWRITEBYTECODE=1 "$APP/venv/bin/python" -c "
import sys;sys.path.insert(0,sys.argv[1])
from rilevatore import Det
try: Det(sys.argv[1]+'/m.onnx',2).controlla()
except Exception as x: sys.exit(f'    {x}')" "$M" || die "controllo del modello non riuscito: serve un YOLOX esportato in ONNX"
install -o root -g "$GRUPPO" -m 644 "$M/m.onnx" "$APP/modello.onnx"

TS=""
if [ -n "${TAILSCALE_PORTA:-}" ]; then
  command -v tailscale >/dev/null || die "TAILSCALE_PORTA e' impostata ma tailscale non c'e'"
  # utente proprietario di questo computer e suo nome nella rete Tailscale
  TS=$(tailscale status --json | python3 -c "import json,sys;d=json.load(sys.stdin);s=d['Self'];print(d['User'][str(s['UserID'])]['LoginName'],s['DNSName'].rstrip('.'))") || die "tailscale non e' collegato"
fi
for f in eventi.py rilevatore.py pagina.html config.json zone.json; do install -o root -g "$GRUPPO" -m 644 "$SRC/$f" "$APP/$f"; done

# indirizzi con password del video dal vivo: li legge solo il servizio
if [ -f "$SRC/segreti.json" ]; then install -o root -g "$GRUPPO" -m 640 "$SRC/segreti.json" "$APP/segreti.json"; else rm -f "$APP/segreti.json"; fi

if [ -n "$TS" ]; then
  python3 - "$APP/config.json" "${TS% *}" <<'P'
import json,sys
c=json.load(open(sys.argv[1]));c['utenti_tailscale']=[sys.argv[2]];json.dump(c,open(sys.argv[1],'w'),indent=2,ensure_ascii=False)
P
  chmod 640 "$APP/config.json"
fi

echo "2/3 Creo il servizio..."
{
cat <<U
[Unit]
Description=Storico eventi telecamere
Wants=network-online.target
After=network-online.target mediamtx.service
${MONTAGGI:+RequiresMountsFor=$MONTAGGI}

[Service]
User=$UTENTE
Group=$GRUPPO
WorkingDirectory=$APP
Environment=PYTHONDONTWRITEBYTECODE=1
Environment=ORT_DISABLE_TELEMETRY=1
ExecStart=$APP/venv/bin/python $APP/eventi.py $APP/config.json
Restart=always
RestartSec=10
Nice=10
CPUWeight=30
MemoryHigh=450M
MemoryMax=600M
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ReadWritePaths=$DATI

[Install]
WantedBy=multi-user.target
U
} > "$UNIT"
systemctl daemon-reload; systemctl enable -q eventi-telecamere; systemctl restart eventi-telecamere
PORTA=$(python3 -c "import json;print(json.load(open('$APP/config.json'))['porta'])")
ok=0; for _ in $(seq 30); do curl -fs -m 2 "http://127.0.0.1:$PORTA/salute" >/dev/null && { ok=1; break; }; sleep 1; done
[ "$ok" = 1 ] || { journalctl -u eventi-telecamere -n 20 --no-pager; die "il servizio non risponde"; }

if [ -n "${HA_CONFIG:-}" ] && cmp -s "$SRC/homeassistant/eventi_telecamere.yaml" "$HA_CONFIG/packages/eventi_telecamere.yaml" && grep -qE '^  packages:' "$HA_CONFIG/configuration.yaml"; then
  echo "3/3 Home Assistant e' gia' collegato: non serve riavviarlo."
elif [ -n "${HA_CONFIG:-}" ] && [ -f "$SRC/homeassistant/eventi_telecamere.yaml" ]; then
  echo "3/3 Collego Home Assistant..."
  Y="$HA_CONFIG/configuration.yaml"; P="$HA_CONFIG/packages"; B="$Y.prima-di-eventi"; [ -e "$B" ] || cp -p "$Y" "$B"
  T=$(mktemp); cp "$Y" "$T"; V=""; [ ! -f "$P/eventi_telecamere.yaml" ] || { V=$(mktemp); cp "$P/eventi_telecamere.yaml" "$V"; }
  annulla() { cat "$T" > "$Y"; if [ -n "$V" ]; then cat "$V" > "$P/eventi_telecamere.yaml"; else rm -f "$P/eventi_telecamere.yaml"; fi; }
  install -d -o "$UTENTE" -g "$GRUPPO" "$P"; install -o "$UTENTE" -g "$GRUPPO" -m 644 "$SRC/homeassistant/eventi_telecamere.yaml" "$P/"
  if ! grep -qE '^  packages:' "$Y"; then
    if grep -qE '^homeassistant:[[:space:]]*$' "$Y"; then sed -i '/^homeassistant:[[:space:]]*$/a\  packages: !include_dir_named packages' "$Y"
    elif ! grep -q '^homeassistant:' "$Y"; then printf '\nhomeassistant:\n  packages: !include_dir_named packages\n' >> "$Y"
    else annulla; die "sezione homeassistant: di configuration.yaml da modificare a mano"; fi
  fi
  if [ -n "${HA_CONTAINER:-}" ]; then
    echo "    verifico la configurazione (circa un minuto)..."
    O=$(docker exec "$HA_CONTAINER" python3 -m homeassistant --script check_config -c /config 2>&1) || { annulla; echo "$O" | tail -15; die "configurazione non valida: ripristinata quella di prima"; }
    if echo "$O" | grep -qiE 'failed config|invalid config|general errors'; then annulla; echo "$O" | tail -15; die "configurazione non valida: ripristinata quella di prima"; fi
  fi
  if [ -n "$V" ]; then echo "    Ora in Home Assistant: Impostazioni > Strumenti > YAML > Tutta la configurazione YAML."
  else echo "    Ora riavvia Home Assistant dalla sua interfaccia."; fi
  rm -f "$T" ${V:+"$V"}
else echo "3/3 Home Assistant: collegamento da fare a mano (vedi README)."; fi
if [ -n "$TS" ]; then
  # solo rete Tailscale (serve), mai Internet (funnel); gli altri indirizzi gia' configurati restano
  ORA=$(tailscale serve status --json | python3 -c "
import json,sys
d=json.load(sys.stdin) or {}
for h,v in (d.get('Web') or {}).items():
    if h.endswith(':$TAILSCALE_PORTA'): print(','.join(x.get('Proxy','altro') for x in v.get('Handlers',{}).values()))")
  case "$ORA" in ""|"http://127.0.0.1:$PORTA") ;; *) die "la porta Tailscale $TAILSCALE_PORTA e' gia' usata per $ORA" ;; esac
  timeout 40 tailscale serve --bg --https="$TAILSCALE_PORTA" "http://127.0.0.1:$PORTA" >/dev/null || die "tailscale serve non riuscito"
  echo; echo "Indirizzo Tailscale (senza chiave, solo per i tuoi dispositivi):"; echo "  https://${TS#* }:$TAILSCALE_PORTA/"
fi
echo; echo "FATTO. Pagina dello storico (il link contiene la chiave di accesso, non condividerlo):"
CASA=$(hostname -I | awk '{print $1}')
if python3 -c "import json,sys;sys.exit(not json.load(open('$APP/config.json')).get('ascolto','127.0.0.1').startswith('127.'))"; then
  CASA=127.0.0.1; echo '  (solo da questo computer: per la rete di casa metti "ascolto": "0.0.0.0" in config.json)'
fi
echo "  http://$CASA:$PORTA/?k=$(cat "$DATI/chiave")"
