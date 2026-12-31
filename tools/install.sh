#!/bin/sh
# Установка мода c3_garrison в локальную копию Cossacks 3 с модлоадером.
# Использование: tools/install.sh "/path/to/Cossacks 3"
set -eu

GAME_DIR="${1:?usage: tools/install.sh <path-to-Cossacks3>}"
MOD_SRC="$(dirname "$0")/../mod/c3_garrison"
MOD_DST="$GAME_DIR/modloader/mods/c3_garrison"

if [ ! -d "$GAME_DIR/modloader/mods" ]; then
    echo "error: $GAME_DIR/modloader/mods not found — is the modloader installed?" >&2
    exit 1
fi

mkdir -p "$MOD_DST"
cp -R "$MOD_SRC"/. "$MOD_DST"/

echo "installed: $MOD_DST"
echo "enable 'c3_garrison' in the Modloader menu (Insert) and restart the game"
