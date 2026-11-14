#!/usr/bin/env bash
# Installs the NodeHop launcher into the desktop application menu for the current user.
set -e
HERE="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
ROOT="$( cd "$HERE/../.." >/dev/null 2>&1 && pwd )"
TARGET="$HOME/.local/share/applications/nodehop.desktop"
mkdir -p "$(dirname "$TARGET")"
sed "s|@NODEHOP_RUN@|$HERE/run.sh|g" "$HERE/nodehop.desktop" > "$TARGET"
chmod +x "$HERE/run.sh"
# Icons go into the hicolor theme so the desktop picks the right size
# (text-free icon for the taskbar, "NodeHop" icon for the app grid).
for png in "$ROOT"/assets/icons/nodehop-*.png; do
  size="$(basename "$png" .png)"; size="${size#nodehop-}"
  mkdir -p "$HOME/.local/share/icons/hicolor/${size}x${size}/apps"
  cp "$png" "$HOME/.local/share/icons/hicolor/${size}x${size}/apps/nodehop.png"
done
mkdir -p "$HOME/.local/share/icons/hicolor/scalable/apps"
cp "$ROOT/assets/brand/icon.svg" "$HOME/.local/share/icons/hicolor/scalable/apps/nodehop.svg"
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q -t "$HOME/.local/share/icons/hicolor" || true
command -v update-desktop-database >/dev/null && update-desktop-database "$(dirname "$TARGET")" || true
echo "Installed launcher: $TARGET"
