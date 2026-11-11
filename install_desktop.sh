#!/usr/bin/env bash
# Installs the NodeHop launcher into the desktop application menu for the current user.
set -e
DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
TARGET="$HOME/.local/share/applications/nodehop.desktop"
mkdir -p "$(dirname "$TARGET")"
sed "s|@NODEHOP_DIR@|$DIR|g" "$DIR/nodehop.desktop" > "$TARGET"
chmod +x "$DIR/run.sh"
command -v update-desktop-database >/dev/null && update-desktop-database "$(dirname "$TARGET")" || true
echo "Installed launcher: $TARGET"
