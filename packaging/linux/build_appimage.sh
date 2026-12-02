#!/usr/bin/env bash
# Packs dist/NodeHop (built with nodehop.spec) into an AppImage.  build_appimage.sh <version>
set -e
VERSION="$1"
ROOT="$( cd "$( dirname "${BASH_SOURCE[0]}" )/../.." && pwd )"
cd "$ROOT"
TOOL_URL="https://github.com/AppImage/appimagetool/releases/download/1.9.1/appimagetool-x86_64.AppImage"
TOOL_SHA="ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0"
mkdir -p build
curl -sfL "$TOOL_URL" -o build/appimagetool
echo "$TOOL_SHA  build/appimagetool" | sha256sum -c -
chmod +x build/appimagetool

APPDIR=build/NodeHop.AppDir
rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr"
cp -r dist/NodeHop "$APPDIR/usr/nodehop"
cp assets/icons/nodehop-256.png "$APPDIR/nodehop.png"
sed 's|@NODEHOP_RUN@|NodeHop|' platforms/linux/nodehop.desktop > "$APPDIR/nodehop.desktop"
cat > "$APPDIR/AppRun" <<'RUN'
#!/bin/sh
exec "$(dirname "$(readlink -f "$0")")/usr/nodehop/NodeHop" "$@"
RUN
chmod +x "$APPDIR/AppRun"
ARCH=x86_64 build/appimagetool --appimage-extract-and-run --no-appstream "$APPDIR" \
    "dist/NodeHop-$VERSION-linux-x86_64.AppImage"
