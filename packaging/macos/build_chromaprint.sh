#!/usr/bin/env bash
# Builds libchromaprint.dylib (vDSP FFT) and a static-ffmpeg fpcalc; run build_ffmpeg.sh first.
set -euo pipefail
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

[ -f "$DEPS_PREFIX/lib/libavformat.a" ] || die "run build_ffmpeg.sh first"

OUT=$CACHE/chromaprint
STAMP_FILE=$OUT/.stamp
STAMP=$(stamp_of "$MAC_DIR/build_chromaprint.sh" "$MAC_DIR/versions.env" "$DEPS_PREFIX/.ffmpeg-stamp")
if [ -x "$OUT/bin/fpcalc" ] && [ "$(cat "$STAMP_FILE" 2>/dev/null)" = "$STAMP" ]; then
  echo "chromaprint up to date"; exit 0
fi

SRC=$CACHE/src
BUILD=$CACHE/build-chromaprint
rm -rf "$BUILD" "$OUT"
mkdir -p "$SRC" "$BUILD" "$OUT"

fetch_verified "https://github.com/acoustid/chromaprint/releases/download/v$CHROMAPRINT_VERSION/chromaprint-$CHROMAPRINT_VERSION.tar.gz" \
  "$CHROMAPRINT_SHA256" "$SRC/chromaprint-$CHROMAPRINT_VERSION.tar.gz"
tar -xzf "$SRC/chromaprint-$CHROMAPRINT_VERSION.tar.gz" -C "$BUILD"

# The static ffmpeg libs pull in lame and the system TLS/compression libraries.
FF_LINK="-L$DEPS_PREFIX/lib -lmp3lame -lz -lbz2 -liconv -framework Security -framework CoreFoundation"

cmake -S "$BUILD/chromaprint-$CHROMAPRINT_VERSION" -B "$BUILD/out" \
  -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_OSX_ARCHITECTURES=arm64 \
  -DCMAKE_OSX_DEPLOYMENT_TARGET="$MACOS_MIN_VERSION" \
  -DCMAKE_POLICY_VERSION_MINIMUM=3.5 \
  -DCMAKE_INSTALL_PREFIX="$OUT" \
  -DCMAKE_INSTALL_NAME_DIR=@rpath \
  -DCMAKE_INSTALL_RPATH=@executable_path/../lib \
  -DCMAKE_BUILD_WITH_INSTALL_RPATH=ON \
  -DBUILD_SHARED_LIBS=ON -DBUILD_TOOLS=ON -DBUILD_TESTS=OFF \
  -DFFT_LIB=vdsp -DAUDIO_PROCESSOR_LIB=swresample \
  -DFFMPEG_ROOT="$DEPS_PREFIX" \
  -DCMAKE_EXE_LINKER_FLAGS="$FF_LINK" \
  -DCMAKE_SHARED_LINKER_FLAGS="$FF_LINK"
cmake --build "$BUILD/out" -j"$(ncpu)"
cmake --install "$BUILD/out"

DYLIB=$OUT/lib/libchromaprint.dylib
[ -f "$DYLIB" ] || die "libchromaprint.dylib was not installed"
for bin in "$OUT/bin/fpcalc" "$DYLIB"; do
  if otool -L "$bin" | tail -n +2 | grep -Ev '^\s+(/usr/lib/|/System/Library/|@rpath/libchromaprint)'; then
    die "$bin links a non-system library"
  fi
done
DYLD_FALLBACK_LIBRARY_PATH=$OUT/lib "$OUT/bin/fpcalc" -version

echo "$STAMP" > "$STAMP_FILE"
