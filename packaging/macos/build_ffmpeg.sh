#!/usr/bin/env bash
# Builds a static LGPL ffmpeg + ffprobe (with libmp3lame) into $CACHE/prefix.
set -euo pipefail
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

STAMP_FILE=$DEPS_PREFIX/.ffmpeg-stamp
STAMP=$(stamp_of "$MAC_DIR/build_ffmpeg.sh" "$MAC_DIR/versions.env")
if [ -x "$DEPS_PREFIX/bin/ffmpeg" ] && [ "$(cat "$STAMP_FILE" 2>/dev/null)" = "$STAMP" ]; then
  echo "ffmpeg up to date"; exit 0
fi

SRC=$CACHE/src
BUILD=$CACHE/build-ffmpeg
rm -rf "$BUILD" "$DEPS_PREFIX"
mkdir -p "$SRC" "$BUILD" "$DEPS_PREFIX"

fetch_verified "https://downloads.sourceforge.net/project/lame/lame/$LAME_VERSION/lame-$LAME_VERSION.tar.gz" \
  "$LAME_SHA256" "$SRC/lame-$LAME_VERSION.tar.gz"
fetch_verified "https://ffmpeg.org/releases/ffmpeg-$FFMPEG_VERSION.tar.xz" \
  "$FFMPEG_SHA256" "$SRC/ffmpeg-$FFMPEG_VERSION.tar.xz"

tar -xzf "$SRC/lame-$LAME_VERSION.tar.gz" -C "$BUILD"
tar -xJf "$SRC/ffmpeg-$FFMPEG_VERSION.tar.xz" -C "$BUILD"

ARCH_FLAGS="-arch arm64 -mmacosx-version-min=$MACOS_MIN_VERSION"

cd "$BUILD/lame-$LAME_VERSION"
# The stale export list names a symbol the macOS linker cannot export.
sed '/lame_init_old/d' include/libmp3lame.sym > include/libmp3lame.sym.new
mv include/libmp3lame.sym.new include/libmp3lame.sym
./configure --prefix="$DEPS_PREFIX" --host=aarch64-apple-darwin --build=aarch64-apple-darwin \
  --disable-shared --enable-static --disable-frontend --disable-decoder --disable-gtktest --with-pic \
  CFLAGS="-O2 $ARCH_FLAGS" LDFLAGS="$ARCH_FLAGS"
make -j"$(ncpu)"
make install

cd "$BUILD/ffmpeg-$FFMPEG_VERSION"
./configure --prefix="$DEPS_PREFIX" --arch=arm64 --cc=clang \
  --disable-autodetect --disable-gpl --disable-nonfree \
  --disable-shared --enable-static --enable-pic \
  --disable-doc --disable-debug --disable-ffplay --disable-avdevice \
  --enable-libmp3lame --enable-securetransport --enable-zlib --enable-bzlib --disable-iconv \
  --extra-cflags="-I$DEPS_PREFIX/include $ARCH_FLAGS" \
  --extra-ldflags="-L$DEPS_PREFIX/lib $ARCH_FLAGS"
make -j"$(ncpu)"
make install

FF=$DEPS_PREFIX/bin/ffmpeg
VERSION_OUT=$("$FF" -hide_banner -version)
if grep -Eq -- '--enable-(gpl|nonfree|version3)' <<<"$VERSION_OUT"; then
  die "ffmpeg was configured with a GPL, version3 or nonfree flag"
fi
"$FF" -hide_banner -L
FILTERS=$("$FF" -hide_banner -filters)
ENCODERS=$("$FF" -hide_banner -encoders)
MUXERS=$("$FF" -hide_banner -muxers)
for filt in afade acrossfade concat apad aresample aformat loudnorm dynaudnorm ebur128 silencedetect \
            volumedetect volume pan atrim asetpts asplit highpass lowpass; do
  grep -Eq " $filt " <<<"$FILTERS" || die "ffmpeg lacks filter $filt"
done
for enc in libmp3lame flac pcm_s16le pcm_s32le; do
  grep -Eq " $enc " <<<"$ENCODERS" || die "ffmpeg lacks encoder $enc"
done
for mux in mp3 wav flac s16le s32le null image2 ffmetadata; do
  grep -Eq " $mux " <<<"$MUXERS" || die "ffmpeg lacks muxer $mux"
done
for bin in ffmpeg ffprobe; do
  if otool -L "$DEPS_PREFIX/bin/$bin" | tail -n +2 | grep -Ev '^\s+(/usr/lib/|/System/Library/)'; then
    die "$bin links a non-system library"
  fi
done

echo "$STAMP" > "$STAMP_FILE"
