#!/bin/bash
# Installa MediaMTX come servizio. Uso: sudo bash installa.sh
# Prima: scarica "mediamtx" per la tua CPU da https://github.com/bluenviron/mediamtx/releases
# in questa cartella, e copia mediamtx.esempio.yml in mediamtx.yml adattandolo.
# Per annullare: sudo systemctl disable --now mediamtx   (i video restano)
set -Eeuo pipefail
SRC=$(cd "$(dirname "$0")" && pwd); UNIT=/etc/systemd/system/mediamtx.service
die() { echo "ERRORE: $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die "va lanciato con sudo"
[ -f "$SRC/../installa.env" ] || die "manca installa.env (vedi installa.env.esempio)"
. "$SRC/../installa.env"
DST=${MEDIAMTX_APP:?manca in installa.env}; VIDEO=${MEDIAMTX_VIDEO:?manca in installa.env}
id "$UTENTE" >/dev/null 2>&1 || die "utente $UTENTE inesistente"; GRUPPO=$(id -gn "$UTENTE")
[ -d "$VIDEO" ] || die "$VIDEO non esiste"
DISCO=""
if mountpoint -q "$VIDEO"; then DISCO="AssertPathIsMountPoint=$VIDEO"; fi   # senza il disco dei video non parte
[ -x "$SRC/mediamtx" ] && [ -f "$SRC/mediamtx.yml" ] || die "file mancanti in $SRC"
[ ! -e "$DST" ] && [ ! -e "$UNIT" ] || die "MediaMTX risulta gia' installato"

install -d -o root -g "$GRUPPO" -m 750 "$DST"
install -o root -g root -m 755 "$SRC/mediamtx" "$DST/mediamtx"
install -o root -g "$GRUPPO" -m 640 "$SRC/mediamtx.yml" "$DST/mediamtx.yml"
cat > "$UNIT" <<U
[Unit]
Description=MediaMTX - registrazione telecamere
Wants=network-online.target
After=network-online.target
RequiresMountsFor=$DST $VIDEO
$DISCO

[Service]
User=$UTENTE
Group=$GRUPPO
ExecStart=$DST/mediamtx $DST/mediamtx.yml
Restart=always
RestartSec=10
MemoryHigh=300M
MemoryMax=400M
Nice=5
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ReadWritePaths=$VIDEO

[Install]
WantedBy=multi-user.target
U
systemctl daemon-reload
systemctl enable --now mediamtx
sleep 12
systemctl is-active --quiet mediamtx || { journalctl -u mediamtx -n 20 --no-pager | sed -E 's#(://[^:/@ ]+):[^@ ]+@#\1:***@#g'; die "il servizio non e' partito"; }
curl -s -m 5 http://127.0.0.1:9997/v3/paths/list | python3 -c "
import json,sys
for p in json.load(sys.stdin)['items']: print(' ', p['name'], 'REGISTRA' if p.get('ready') else 'NON COLLEGATA')"
echo "FATTO: MediaMTX e' attivo."
