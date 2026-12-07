#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
EXT_UUID="jbl-partybox-controller@vhtor.github.io"
EXT_SRC="$PROJECT_DIR/gnome-extension/$EXT_UUID"
EXT_DST="$HOME/.local/share/gnome-shell/extensions/$EXT_UUID"
SERVICE_DIR="$HOME/.config/systemd/user"
SERVICE_FILE="$SERVICE_DIR/partybox-daemon.service"

echo "==> Instalando serviço systemd do usuário (partybox-daemon)..."
mkdir -p "$SERVICE_DIR"
cat > "$SERVICE_FILE" <<EOF
[Unit]
Description=JBL PartyBox Local Controller Daemon
After=bluetooth.target network.target

[Service]
Type=simple
WorkingDirectory=$PROJECT_DIR
ExecStart=$PROJECT_DIR/.venv/bin/partybox-daemon
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
EOF

systemctl --user daemon-reload
systemctl --user enable --now partybox-daemon.service

echo "==> Instalando GNOME Extension ($EXT_UUID)..."
mkdir -p "$(dirname "$EXT_DST")"
rm -rf "$EXT_DST"
cp -r "$EXT_SRC" "$EXT_DST"

if command -v gnome-extensions >/dev/null 2>&1; then
    gnome-extensions enable "$EXT_UUID" || true
fi

echo "==> Pronto!"
echo "    - Serviço: systemctl --user status partybox-daemon"
echo "    - Extensão: $EXT_UUID (no Wayland, faça logout/login se ela ainda não aparecer na barra)"
