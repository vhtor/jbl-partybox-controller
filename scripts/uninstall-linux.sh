#!/usr/bin/env bash
set -euo pipefail

EXT_UUID="jbl-partybox-controller@vhtor.github.io"

if command -v gnome-extensions >/dev/null 2>&1; then
    gnome-extensions disable "$EXT_UUID" 2>/dev/null || true
fi
rm -rf "$HOME/.local/share/gnome-shell/extensions/$EXT_UUID"

systemctl --user disable --now partybox-daemon.service 2>/dev/null || true
rm -f "$HOME/.config/systemd/user/partybox-daemon.service"
systemctl --user daemon-reload

echo "JBL PartyBox Controller removido."
