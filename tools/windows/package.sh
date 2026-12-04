#!/bin/sh
# Build the portable Windows data builder (RECVX-Data-Builder-win64.zip) on a
# Linux host. Nothing here needs Windows.
#
# Inputs (all unpacked directories):
#   LLVM_MINGW  llvm-mingw toolchain    github.com/mstorsjo/llvm-mingw (ucrt-ubuntu-*-x86_64)
#   PYTHON_WIN  Windows CPython         github.com/astral-sh/python-build-standalone
#                                       (x86_64-pc-windows-msvc-install_only_stripped), the "python" folder
#   FFMPEG_WIN  FFmpeg win64 GPL build  github.com/BtbN/FFmpeg-Builds (ffmpeg-*-win64-gpl), the top folder
#
# Usage: LLVM_MINGW=... PYTHON_WIN=... FFMPEG_WIN=... tools/windows/package.sh [output-dir]
set -eu

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
OUT=${1:-"$ROOT/build/windows"}
: "${LLVM_MINGW:?set LLVM_MINGW}" "${PYTHON_WIN:?set PYTHON_WIN}" "${FFMPEG_WIN:?set FFMPEG_WIN}"
CC="$LLVM_MINGW/bin/x86_64-w64-mingw32-clang"
WINDRES="$LLVM_MINGW/bin/x86_64-w64-mingw32-windres"
NAME=RECVX-Data-Builder
STAGE="$OUT/$NAME"
APP="$STAGE/app"

for required in "$CC" "$PYTHON_WIN/pythonw.exe" "$PYTHON_WIN/Lib/tkinter/__init__.py" "$FFMPEG_WIN/bin/ffmpeg.exe"; do
    [ -e "$required" ] || { echo "missing: $required" >&2; exit 1; }
done

rm -rf "$STAGE" "$OUT/$NAME-win64.zip"
mkdir -p "$APP/host-bin" "$APP/tools" "$APP/src/ps2/veronica/prog" "$STAGE/licenses"
cd "$ROOT"

# Host helpers: the same sources and flags the Makefile uses for host builds.
STUB=$(mktemp -d)
mkdir "$STUB/lib" && : > "$STUB/lib/build.mak"
SOURCES=$(make -n -B PSPSDK="$STUB" build/host/librecvx-test.so | sed -n 's/.* -shared \(.*\) -lm -o .*/\1/p')
rm -rf "$STUB"
[ -n "$SOURCES" ] || { echo "could not read host library sources from the Makefile" >&2; exit 1; }
# shellcheck disable=SC2086
"$CC" -std=c11 -O2 -Wall -Wextra -Werror -Iinclude -Iinclude/ps2/veronica/prog -shared -static \
    $SOURCES -Wl,--export-all-symbols -o "$APP/host-bin/librecvx-test.dll"
"$CC" -std=c11 -O2 -Wall -Wextra -Werror -Iinclude -shared -static src/psp/expand.c src/psp/room.c \
    -Wl,--export-all-symbols -o "$APP/host-bin/libroom-assets.dll"
# The room step cross-checks every room against the original C translation
# of the decoder (kept verbatim in a comment in expand.c); ship it prebuilt.
python3 -c 'import sys; sys.path[:0] = [".", "tools"]
from tools.prepare_psp_assets import reference_source
sys.stdout.write(reference_source())' > "$OUT/expand-reference.c"
"$CC" -std=c11 -O2 -shared -static "$OUT/expand-reference.c" -Wl,--export-all-symbols \
    -o "$APP/host-bin/libexpand-reference.dll"
rm -f "$OUT/expand-reference.c"
"$CC" -std=c11 -O3 -static tools/convert_psp_audio.c -o "$APP/host-bin/convert-psp-audio.exe"
cp "$FFMPEG_WIN/bin/ffmpeg.exe" "$APP/host-bin/"

# Launcher with icon and version information.
"$WINDRES" tools/windows/launcher.rc -I tools/windows -O coff -o "$OUT/launcher.res"
"$CC" -O2 -Wall -Wextra -Werror -municode -mwindows -static tools/windows/launcher.c "$OUT/launcher.res" \
    -o "$STAGE/RECVX Data Builder.exe"
rm -f "$OUT/launcher.res"

# Tool, asset scripts, and the two original sources they parse at runtime.
cp data_builder.py mkiso.py tools/windows/icon.ico "$APP/"
cp tools/prepare_psp_movies.py tools/prepare_psp_boot_assets.py tools/prepare_psp_assets.py \
   tools/prepare_psp_rooms.py tools/prepare_psp_audio.py tools/psp_afs.py tools/psp_movie_mux.py \
   tools/scene_api.py "$APP/tools/"
cp src/ps2/veronica/prog/ps2_dvd_image.c src/ps2/veronica/prog/sdfunc.c "$APP/src/ps2/veronica/prog/"
ROOMS=$(sed -n 's/^ROOMS[[:space:]]*?=[[:space:]]*\([^[:space:]]*\).*/\1/p' Makefile | head -n 1)
VERSION=$(git describe --always --dirty 2>/dev/null || echo unknown)
printf '{"version": "%s", "rooms": "%s", "built": "%s"}\n' "$VERSION" "$ROOMS" "$(date -u +%Y-%m-%d)" > "$APP/bundle.json"

# Python runtime without development and test files.
cp -r "$PYTHON_WIN" "$STAGE/runtime"
rm -rf "$STAGE/runtime/include" "$STAGE/runtime/libs" "$STAGE/runtime/Scripts" \
       "$STAGE/runtime/Lib/test" "$STAGE/runtime/Lib/idlelib" "$STAGE/runtime/Lib/ensurepip" \
       "$STAGE/runtime/Lib/turtledemo" "$STAGE/runtime/Lib/site-packages/pip" \
       "$STAGE/runtime/Lib/site-packages"/pip-*.dist-info
find "$STAGE/runtime" -name __pycache__ -type d -prune -exec rm -rf {} +
find "$STAGE/runtime/tcl" -maxdepth 2 -type d -name demos -prune -exec rm -rf {} +

# Licenses and notices.
cp LICENSE "$STAGE/licenses/RECVX-PSP-LICENSE.txt"
cp "$PYTHON_WIN/LICENSE.txt" "$STAGE/licenses/Python-LICENSE.txt"
cp "$FFMPEG_WIN/LICENSE.txt" "$STAGE/licenses/FFmpeg-LICENSE.txt"
FFMPEG_VERSION=$(strings -n 8 "$FFMPEG_WIN/bin/ffmpeg.exe" | grep -m 1 -E '^N-[0-9]+-g[0-9a-f]+' || echo unknown)
cat > "$STAGE/licenses/FFmpeg-SOURCE.txt" <<EOF
app/host-bin/ffmpeg.exe is an unmodified FFmpeg build ($FFMPEG_VERSION) from
https://github.com/BtbN/FFmpeg-Builds, licensed under the GNU GPL version 3
(see FFmpeg-LICENSE.txt). Source code: https://github.com/FFmpeg/FFmpeg and
the build scripts at https://github.com/BtbN/FFmpeg-Builds.
EOF
sed 's/$/\r/' tools/windows/README.txt > "$STAGE/README.txt"

(cd "$OUT" && zip -q -r -9 -X "$NAME-win64.zip" "$NAME")
echo "Built $OUT/$NAME-win64.zip ($(du -h "$OUT/$NAME-win64.zip" | cut -f1))"
