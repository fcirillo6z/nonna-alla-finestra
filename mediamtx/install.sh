#!/bin/bash
# Installs MediaMTX as a service. Usage: sudo bash mediamtx/install.sh
# Before: download "mediamtx" for your CPU from https://github.com/bluenviron/mediamtx/releases
# into this folder, then copy mediamtx.example.yml to mediamtx.yml and adapt it.
# To undo: sudo systemctl disable --now mediamtx   (the videos are kept)
set -Eeuo pipefail
SRC=$(cd "$(dirname "$0")" && pwd); UNIT=/etc/systemd/system/mediamtx.service
die() { echo "ERROR: $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die "run it with sudo"
[ -f "$SRC/../install.env" ] || die "install.env is missing (see install.env.example)"
. "$SRC/../install.env"
DST=${MEDIAMTX_APP:?missing in install.env}; VIDEO=${MEDIAMTX_VIDEO:?missing in install.env}
id "$RUN_USER" >/dev/null 2>&1 || die "user $RUN_USER does not exist"; GROUP=$(id -gn "$RUN_USER")
[ -d "$VIDEO" ] || die "$VIDEO does not exist"
DISK=""
if mountpoint -q "$VIDEO"; then DISK="AssertPathIsMountPoint=$VIDEO"; fi   # it does not start without the video disk
[ -x "$SRC/mediamtx" ] && [ -f "$SRC/mediamtx.yml" ] || die "missing files in $SRC"
[ ! -e "$DST" ] && [ ! -e "$UNIT" ] || die "MediaMTX is already installed"

install -d -o root -g "$GROUP" -m 750 "$DST"
install -o root -g root -m 755 "$SRC/mediamtx" "$DST/mediamtx"
install -o root -g "$GROUP" -m 640 "$SRC/mediamtx.yml" "$DST/mediamtx.yml"
cat > "$UNIT" <<U
[Unit]
Description=MediaMTX - camera recording
Wants=network-online.target
After=network-online.target
RequiresMountsFor=$DST $VIDEO
$DISK

[Service]
User=$RUN_USER
Group=$GROUP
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
systemctl is-active --quiet mediamtx || { journalctl -u mediamtx -n 20 --no-pager | sed -E 's#(://[^:/@ ]+):[^@ ]+@#\1:***@#g'; die "the service did not start"; }
curl -s -m 5 http://127.0.0.1:9997/v3/paths/list | python3 -c "
import json,sys
for p in json.load(sys.stdin)['items']: print(' ', p['name'], 'RECORDING' if p.get('ready') else 'NOT CONNECTED')"
echo "DONE: MediaMTX is running."
