#!/bin/bash
# Installs (or updates) the event history as a service. Usage: sudo bash install.sh
# To stop it: sudo systemctl disable --now nonna   (the data is kept)
set -Eeuo pipefail
SRC=$(cd "$(dirname "$0")" && pwd); UNIT=/etc/systemd/system/nonna.service
die() { echo "ERROR: $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die "run it with sudo"
[ -f "$SRC/install.env" ] || die "copia install.env.example in install.env e adattalo"
. "$SRC/install.env"
id "$RUN_USER" >/dev/null 2>&1 || die "user $RUN_USER does not exist"
for m in $MOUNTS; do mountpoint -q "$m" || die "$m is not mounted"; done
for f in nonna.py detector.py recordings.py page.html config.json zones.json requirements.txt; do [ -f "$SRC/$f" ] || die "$f is missing"; done
command -v ffmpeg >/dev/null || die "ffmpeg is missing"
command -v curl >/dev/null || die "curl is missing"
# official model: YOLOX-S int8 from OpenCV Zoo, pinned version and known checksum
OFFICIAL=https://github.com/opencv/opencv_zoo/raw/0b263e423d012606b83d1f81238d11c177da2b9c/models/object_detection_yolox/object_detection_yolox_2022nov_int8.onnx
CHECKSUM=01a3b0f400b30bc1e45230e991b2e499ab42622485a330021947333fbaf03935
GROUP=$(id -gn "$RUN_USER")

echo "1/3 Copying the program to $APP..."
install -d -o root -g "$GROUP" -m 755 "$APP"
install -d -o "$RUN_USER" -g "$GROUP" -m 700 "$DATA"
install -d -o "$RUN_USER" -g "$GROUP" -m 755 "$APP/venv"
if [ ! -x "$APP/venv/bin/pip" ]; then runuser -u "$RUN_USER" -- python3 -m venv "$APP/venv"; fi
install -o root -g "$GROUP" -m 644 "$SRC/requirements.txt" "$APP/requirements.txt"
echo "    Python libraries (this can take a few minutes)..."
runuser -u "$RUN_USER" -- env HOME="$(getent passwd "$RUN_USER" | cut -d: -f6)" nice -n 15 "$APP/venv/bin/pip" install -q --disable-pip-version-check --only-binary :all: -r "$APP/requirements.txt"
chown -R root:"$GROUP" "$APP/venv"

# the model is prepared separately: if something is wrong, the running service is left untouched
MODEL=${MODEL:-}; EXPECTED=${MODEL_SHA256:-}; EXPECTED=${EXPECTED,,}
[ -n "$MODEL" ] || { MODEL=$OFFICIAL; EXPECTED=$CHECKSUM; }
same() { [ -n "$EXPECTED" ] && [ -f "$1" ] && [ "$(sha256sum "$1" | cut -d' ' -f1)" = "$EXPECTED" ]; }
M=$(runuser -u "$RUN_USER" -- mktemp -d); trap 'rm -rf "$M"' EXIT
if same "$APP/model.onnx"; then echo "    model already installed"; cp "$APP/model.onnx" "$M/m.onnx"
elif same "$SRC/yolox_s_int8.onnx"; then echo "    using the model already downloaded"; cp "$SRC/yolox_s_int8.onnx" "$M/m.onnx"
else
  case "$MODEL" in
    https://*) echo "    downloading the model..."
      runuser -u "$RUN_USER" -- curl -fsSL --proto '=https' --retry 2 --connect-timeout 15 -m 600 -o "$M/m.onnx" "$MODEL" || die "could not download the model from $MODEL" ;;
    *://*) die "MODEL: only https addresses or files are allowed" ;;
    *) F=$MODEL; [ "${F:0:1}" = / ] || F="$SRC/$F"; [ -f "$F" ] || die "model $F does not exist"; cp "$F" "$M/m.onnx" ;;
  esac
  [ -z "$EXPECTED" ] || same "$M/m.onnx" || die "the SHA-256 checksum of the model does not match: not installing it"
  [ -n "$EXPECTED" ] || echo "    WARNING: custom model without MODEL_SHA256, origin not verified"
fi
chmod 644 "$M/m.onnx"; cp "$SRC/detector.py" "$M/"; chmod 644 "$M/detector.py"
runuser -u "$RUN_USER" -- env ORT_DISABLE_TELEMETRY=1 PYTHONDONTWRITEBYTECODE=1 "$APP/venv/bin/python" -c "
import sys;sys.path.insert(0,sys.argv[1])
from detector import Det
try: Det(sys.argv[1]+'/m.onnx',2).check()
except Exception as x: sys.exit(f'    {x}')" "$M" || die "model check failed: a YOLOX exported to ONNX is required"
install -o root -g "$GROUP" -m 644 "$M/m.onnx" "$APP/model.onnx"

TS=""
if [ -n "${TAILSCALE_PORT:-}" ]; then
  command -v tailscale >/dev/null || die "TAILSCALE_PORT is set but tailscale is missing"
  # owner of this computer and its name in the Tailscale network
  TS=$(tailscale status --json | python3 -c "import json,sys;d=json.load(sys.stdin);s=d['Self'];print(d['User'][str(s['UserID'])]['LoginName'],s['DNSName'].rstrip('.'))") || die "tailscale is not connected"
fi
for f in nonna.py detector.py recordings.py page.html config.json zones.json; do install -o root -g "$GROUP" -m 644 "$SRC/$f" "$APP/$f"; done

# live video addresses with passwords: only the service can read them
if [ -f "$SRC/secrets.json" ]; then install -o root -g "$GROUP" -m 640 "$SRC/secrets.json" "$APP/secrets.json"; else rm -f "$APP/secrets.json"; fi

if [ -n "$TS" ]; then
  python3 - "$APP/config.json" "${TS% *}" <<'P'
import json,sys
c=json.load(open(sys.argv[1]));c['tailscale_users']=[sys.argv[2]];json.dump(c,open(sys.argv[1],'w'),indent=2,ensure_ascii=False)
P
  chmod 640 "$APP/config.json"
fi

# previews and prepared videos can stay on another disk
BULK=$(python3 -c "import json,os,sys;c=json.load(open(sys.argv[1]));print(os.path.abspath(c.get('bulk_data',sys.argv[2])))" "$APP/config.json" "$DATA")
if [ "$BULK" != "$DATA" ]; then
  BULKRW=" -$BULK"          # "-": if it is missing, Nonna itself reports the error
  [ -d "$(dirname "$BULK")" ] || die "bulk_data: $(dirname "$BULK") does not exist"
  p=$BULK; while [ "$p" != / ]; do   # a disk listed in fstab but not mounted: it would fill the system disk
    if findmnt -s "$p" >/dev/null && ! mountpoint -q "$p"; then die "bulk_data: $p is not mounted"; fi; p=$(dirname "$p")
  done
  install -d -o "$RUN_USER" -g "$GROUP" -m 700 "$BULK"
  if [ -d "$DATA/previews" ] || [ -d "$DATA/cache" ]; then
    echo "    moving previews and prepared videos to $BULK..."
    systemctl stop nonna 2>/dev/null || true
    for d in previews cache; do
      [ -d "$DATA/$d" ] || continue
      cp -a --update=none "$DATA/$d" "$BULK/" || { systemctl start nonna 2>/dev/null || true; die "could not copy $d to $BULK: the originals are still in $DATA"; }
      rm -rf "${DATA:?}/$d"
    done
  fi
fi

echo "2/3 Creating the service..."
{
cat <<U
[Unit]
Description=Nonna alla finestra, camera event history
Wants=network-online.target
After=network-online.target mediamtx.service
${MOUNTS:+RequiresMountsFor=$MOUNTS}

[Service]
User=$RUN_USER
Group=$GROUP
WorkingDirectory=$APP
Environment=PYTHONDONTWRITEBYTECODE=1
Environment=ORT_DISABLE_TELEMETRY=1
ExecStart=$APP/venv/bin/python $APP/nonna.py $APP/config.json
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
ReadWritePaths=$DATA${BULKRW:-}

[Install]
WantedBy=multi-user.target
U
} > "$UNIT"
systemctl daemon-reload; systemctl enable -q nonna; systemctl restart nonna
PORT=$(python3 -c "import json;print(json.load(open('$APP/config.json'))['port'])")
ok=0; for _ in $(seq 30); do curl -fs -m 2 "http://127.0.0.1:$PORT/health" >/dev/null && { ok=1; break; }; sleep 1; done
[ "$ok" = 1 ] || { journalctl -u nonna -n 20 --no-pager; die "the service does not answer"; }

if [ -n "${HA_CONFIG:-}" ] && cmp -s "$SRC/homeassistant/nonna.yaml" "$HA_CONFIG/packages/nonna.yaml" && grep -qE '^  packages:' "$HA_CONFIG/configuration.yaml"; then
  echo "3/3 Home Assistant is already connected: no restart needed."
elif [ -n "${HA_CONFIG:-}" ] && [ -f "$SRC/homeassistant/nonna.yaml" ]; then
  echo "3/3 Connecting Home Assistant..."
  Y="$HA_CONFIG/configuration.yaml"; P="$HA_CONFIG/packages"; B="$Y.before-nonna"; [ -e "$B" ] || cp -p "$Y" "$B"
  T=$(mktemp); cp "$Y" "$T"; V=""; [ ! -f "$P/nonna.yaml" ] || { V=$(mktemp); cp "$P/nonna.yaml" "$V"; }
  undo() { cat "$T" > "$Y"; if [ -n "$V" ]; then cat "$V" > "$P/nonna.yaml"; else rm -f "$P/nonna.yaml"; fi; }
  install -d -o "$RUN_USER" -g "$GROUP" "$P"; install -o "$RUN_USER" -g "$GROUP" -m 644 "$SRC/homeassistant/nonna.yaml" "$P/"
  if ! grep -qE '^  packages:' "$Y"; then
    if grep -qE '^homeassistant:[[:space:]]*$' "$Y"; then sed -i '/^homeassistant:[[:space:]]*$/a\  packages: !include_dir_named packages' "$Y"
    elif ! grep -q '^homeassistant:' "$Y"; then printf '\nhomeassistant:\n  packages: !include_dir_named packages\n' >> "$Y"
    else undo; die "edit the homeassistant: section of configuration.yaml by hand"; fi
  fi
  if [ -n "${HA_CONTAINER:-}" ]; then
    echo "    checking the configuration (about a minute)..."
    O=$(docker exec "$HA_CONTAINER" python3 -m homeassistant --script check_config -c /config 2>&1) || { undo; echo "$O" | tail -15; die "invalid configuration: the previous one was restored"; }
    if echo "$O" | grep -qiE 'failed config|invalid config|general errors'; then undo; echo "$O" | tail -15; die "invalid configuration: the previous one was restored"; fi
  fi
  if [ -n "$V" ]; then echo "    Now in Home Assistant: Settings > Tools > YAML > All YAML configuration."
  else echo "    Now restart Home Assistant from its interface."; fi
  rm -f "$T" ${V:+"$V"}
else echo "3/3 Home Assistant: to be connected by hand (see README)."; fi
if [ -n "$TS" ]; then
  # Tailscale network only (serve), never the Internet (funnel); other configured addresses are kept
  CURRENT=$(tailscale serve status --json | python3 -c "
import json,sys
d=json.load(sys.stdin) or {}
for h,v in (d.get('Web') or {}).items():
    if h.endswith(':$TAILSCALE_PORT'): print(','.join(x.get('Proxy','other') for x in v.get('Handlers',{}).values()))")
  case "$CURRENT" in ""|"http://127.0.0.1:$PORT") ;; *) die "Tailscale port $TAILSCALE_PORT is already used for $CURRENT" ;; esac
  timeout 40 tailscale serve --bg --https="$TAILSCALE_PORT" "http://127.0.0.1:$PORT" >/dev/null || die "tailscale serve failed"
  echo; echo "Tailscale address (no key, only for your devices):"; echo "  https://${TS#* }:$TAILSCALE_PORT/"
fi
echo; echo "DONE. History page (the link contains the access key, do not share it):"
HOST=$(hostname -I | awk '{print $1}')
if python3 -c "import json,sys;sys.exit(not json.load(open('$APP/config.json')).get('listen','127.0.0.1').startswith('127.'))"; then
  HOST=127.0.0.1; echo '  (only from this computer: for the home network set "listen": "0.0.0.0" in config.json)'
fi
echo "  http://$HOST:$PORT/?k=$(cat "$DATA/key")"
