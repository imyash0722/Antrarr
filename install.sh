#!/usr/bin/env bash
set -euo pipefail

INSTALL_DIR="/opt/antrarr"
CONFIG_DIR="/etc/antrarr"
STATE_DIR="/var/lib/antrarr"
BIN_LINK="/usr/local/bin/antrarr"

if [[ $EUID -ne 0 ]]; then
  echo "Run as root: sudo ./install.sh"
  exit 1
fi

if command -v pacman >/dev/null 2>&1; then
  pacman -Sy --noconfirm --needed python python-aiohttp python-requests python-websockets ffmpeg flac sqlite
elif command -v apt-get >/dev/null 2>&1; then
  apt-get update -qq && apt-get install -y python3 python3-pip ffmpeg flac sqlite3
fi

mkdir -p "$INSTALL_DIR" "$CONFIG_DIR" "$STATE_DIR"
cp -r antrarr pyproject.toml requirements.txt "$INSTALL_DIR/"

cat << 'EOF' > "$BIN_LINK"
#!/usr/bin/env bash
PYTHONPATH=/opt/antrarr exec /usr/bin/python3 -m antrarr.cli "$@"
EOF
chmod 0755 "$BIN_LINK"

if [[ ! -f "$CONFIG_DIR/config.json" ]]; then
  cp config.example.json "$CONFIG_DIR/config.json"
  chmod 0600 "$CONFIG_DIR/config.json"
  echo "[!] Edit $CONFIG_DIR/config.json with your Antra credentials before starting antrarr.service."
fi

if [[ -d /etc/systemd/system ]]; then
  cp systemd/antrarr.service /etc/systemd/system/antrarr.service
  systemctl daemon-reload
fi

echo "[✓] Antrarr installed. Enable with: sudo systemctl enable --now antrarr.service"
