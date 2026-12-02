#!/bin/sh
# Build Rekordbox to Serato.app. Run this on a Mac. Windows cannot cross-compile it.
set -eu
cd "$(dirname "$0")"

icon_arg=""
if command -v sips >/dev/null 2>&1 && command -v iconutil >/dev/null 2>&1; then
    work="$(mktemp -d)"
    seticon="$work/beasty.iconset"
    mkdir -p "$seticon"
    for size in 16 32 128 256 512; do
        sips -z "$size" "$size" assets/beasty.png --out "$seticon/icon_${size}x${size}.png" >/dev/null
        double=$((size * 2))
        sips -z "$double" "$double" assets/beasty.png --out "$seticon/icon_${size}x${size}@2x.png" >/dev/null
    done
    iconutil -c icns "$seticon" -o "$work/beasty.icns"
    icon_arg="--icon $work/beasty.icns"
fi

# shellcheck disable=SC2086
python3 -m PyInstaller \
    --noconfirm \
    --clean \
    --windowed \
    --name "Rekordbox to Serato" \
    --add-data "assets/beasty.png:." \
    --hidden-import sqlcipher3 \
    --hidden-import sqlcipher3.dbapi2 \
    --hidden-import sqlalchemy.dialects.sqlite.pysqlcipher \
    --collect-all pyrekordbox \
    --collect-all pyserato \
    --collect-all sqlcipher3 \
    --collect-submodules mutagen \
    $icon_arg \
    app.py

echo "App: dist/Rekordbox to Serato.app"
