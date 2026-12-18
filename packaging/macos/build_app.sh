#!/usr/bin/env bash
# Assembles an unsigned dist/MinusPod.app from the bundle layout the launcher expects.
set -euo pipefail
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

[ "$(uname -s)-$(uname -m)" = "Darwin-arm64" ] || die "build on an Apple silicon Mac"
[ -n "$APP_VERSION" ] || die "could not read the version from version.py"
[ -x "$DEPS_PREFIX/bin/ffmpeg" ] || die "run build_ffmpeg.sh first"
[ -x "$CACHE/chromaprint/bin/fpcalc" ] || die "run build_chromaprint.sh first"

DL=$CACHE/downloads
mkdir -p "$DL"
export PIP_CACHE_DIR=$CACHE/pip
export PIP_DISABLE_PIP_VERSION_CHECK=1

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$RES/bin" "$RES/lib" "$RES/app"

# Python runtime
PBS_FILE=cpython-$PBS_PYTHON_VERSION+$PBS_TAG-aarch64-apple-darwin-install_only.tar.gz
fetch_verified "https://github.com/astral-sh/python-build-standalone/releases/download/$PBS_TAG/${PBS_FILE//+/%2B}" \
  "$PBS_SHA256" "$DL/$PBS_FILE"
tar -xzf "$DL/$PBS_FILE" -C "$RES"
PY=$RES/python/bin/python3.12
[ -x "$PY" ] || die "python3.12 missing from the python-build-standalone archive"

"$PY" -m pip install --upgrade "pip==$PIP_VERSION" "setuptools==$SETUPTOOLS_VERSION"
"$PY" -m pip install --require-hashes -r "$ROOT/requirements.txt"
"$PY" -m pip install --require-hashes --no-deps -r "$MAC_DIR/requirements-macos.txt"
# mlx-whisper declares torch, which only its unused torch_whisper module imports.
problems=$("$PY" -m pip check 2>&1 | grep -v 'requires torch, which is not installed' | grep -v '^No broken requirements' || true)
[ -z "$problems" ] || die "pip check: $problems"
"$PY" -m pip uninstall -y pip

# Application files, mirroring the COPY lines in Dockerfile.cpu
rsync -a --exclude __pycache__ --exclude '*.pyc' "$ROOT/src/" "$RES/app/src/"
cp "$ROOT/version.py" "$ROOT/CHANGELOG.md" "$ROOT/openapi.yaml" "$ROOT/gunicorn.conf.py" "$RES/app/"
rsync -a "$ROOT/assets/" "$RES/app/assets/"
rsync -a "$ROOT/assets/" "$RES/app/assets_builtin/"
(cd "$ROOT/frontend" && npm ci && npm run build)
rsync -a "$ROOT/static/ui/" "$RES/app/static/ui/"

# Helper binaries
cp "$DEPS_PREFIX/bin/ffmpeg" "$DEPS_PREFIX/bin/ffprobe" "$CACHE/chromaprint/bin/fpcalc" "$RES/bin/"
cp -a "$CACHE"/chromaprint/lib/libchromaprint*.dylib "$RES/lib/"
strip -x "$RES/bin/ffmpeg" "$RES/bin/ffprobe" "$RES/bin/fpcalc"

YTDLP_VERSION=$(tr -d '[:space:]' < "$ROOT/ytdlp-version.txt")
YTDLP_BASE=https://github.com/yt-dlp/yt-dlp/releases/download/$YTDLP_VERSION
fetch_plain "$YTDLP_BASE/SHA2-256SUMS" "$DL/yt-dlp-$YTDLP_VERSION.sums"
YTDLP_SHA=$(awk '$2 == "yt-dlp_macos" {print $1}' "$DL/yt-dlp-$YTDLP_VERSION.sums")
[ -n "$YTDLP_SHA" ] || die "no yt-dlp_macos entry in SHA2-256SUMS"
fetch_verified "$YTDLP_BASE/yt-dlp_macos" "$YTDLP_SHA" "$DL/yt-dlp_macos-$YTDLP_VERSION"
install -m 0755 "$DL/yt-dlp_macos-$YTDLP_VERSION" "$RES/bin/yt-dlp"

DENO_VERSION=$(sed -n 's/^ARG DENO_VERSION=\(.*\)$/\1/p' "$ROOT/Dockerfile.cpu")
[ -n "$DENO_VERSION" ] || die "DENO_VERSION not found in Dockerfile.cpu"
DENO_URL=https://github.com/denoland/deno/releases/download/$DENO_VERSION/deno-aarch64-apple-darwin.zip
fetch_plain "$DENO_URL.sha256sum" "$DL/deno-$DENO_VERSION.sha256sum"
DENO_SHA=$(awk '{print $1; exit}' "$DL/deno-$DENO_VERSION.sha256sum")
fetch_verified "$DENO_URL" "$DENO_SHA" "$DL/deno-$DENO_VERSION.zip"
DENO_TMP=$(mktemp -d)
unzip -q "$DL/deno-$DENO_VERSION.zip" -d "$DENO_TMP"
install -m 0755 "$DENO_TMP/deno" "$RES/bin/deno"
rm -rf "$DENO_TMP"

# Trim dead weight from the python runtime
SITE=$RES/python/lib/python3.12
rm -rf "$RES/python/include" "$RES/python/share" "$SITE/test" "$SITE/idlelib" "$SITE/turtledemo" \
       "$SITE"/config-3.12-darwin
find "$RES/python/bin" -mindepth 1 -maxdepth 1 ! -name 'python3' ! -name 'python3.12' -exec rm -rf {} +

# Backend sanity check: both helper backends must import from the bundle
for backend in parakeet mlx-whisper; do
  (cd "$RES/app/src" && PYTHONDONTWRITEBYTECODE=1 WHISPER_BACKEND=$backend "$PY" -m transcribe_helper --check)
done

# Bytecode is written now so the signed bundle is never modified at runtime
find "$RES/python" "$RES/app" -type d -name __pycache__ -prune -exec rm -rf {} +
"$PY" -m compileall -q -j 0 --invalidation-mode unchecked-hash "$SITE" "$RES/app/src" || echo "warning: some files did not compile"

# Launcher and bundle metadata
(cd "$MAC_DIR/launcher" && swift build -c release --arch arm64)
LAUNCHER=$(cd "$MAC_DIR/launcher" && swift build -c release --arch arm64 --show-bin-path)/MinusPod
[ -x "$LAUNCHER" ] || die "launcher binary not found at $LAUNCHER"
install -m 0755 "$LAUNCHER" "$APP/Contents/MacOS/MinusPod"

ICONSET=$(mktemp -d)/AppIcon.iconset
mkdir -p "$ICONSET"
SRC_ICON=$ROOT/frontend/public/icon-512.png
for size in 16 32 128 256 512; do
  sips -z $size $size "$SRC_ICON" --out "$ICONSET/icon_${size}x${size}.png" >/dev/null
done
for size in 16 32 128 256; do
  sips -z $((size * 2)) $((size * 2)) "$SRC_ICON" --out "$ICONSET/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$RES/AppIcon.icns"

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleIdentifier</key><string>com.minuspod.app</string>
  <key>CFBundleName</key><string>MinusPod</string>
  <key>CFBundleDisplayName</key><string>MinusPod</string>
  <key>CFBundleExecutable</key><string>MinusPod</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$APP_VERSION</string>
  <key>CFBundleVersion</key><string>$APP_VERSION</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>LSUIElement</key><true/>
  <key>LSMinimumSystemVersion</key><string>$MACOS_MIN_VERSION</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSLocalNetworkUsageDescription</key><string>MinusPod serves your podcast feeds to other devices on your network.</string>
</dict>
</plist>
PLIST
plutil -lint "$APP/Contents/Info.plist"

# Every Mach-O must run on the minimum supported macOS
too_new=0
while IFS= read -r -d '' f; do
  minos=$(otool -arch arm64 -l "$f" 2>/dev/null | awk '
    /LC_BUILD_VERSION/ {b=1} b && $1 == "minos" {print $2; b=0}
    /LC_VERSION_MIN_MACOSX/ {m=1} m && $1 == "version" {print $2; m=0}' | sort -V | tail -n 1)
  if [ -n "$minos" ] && [ "$(printf '%s\n%s\n' "$minos" "$MACOS_MIN_VERSION" | sort -V | tail -n 1)" != "$MACOS_MIN_VERSION" ]; then
    echo "requires macOS $minos: ${f#"$APP"/}" >&2
    too_new=1
  fi
done < <(macho_files "$APP")
if [ "$too_new" = 1 ] && [ "${MINUSPOD_ALLOW_NEWER_MINOS:-0}" != 1 ]; then
  die "bundle contains binaries newer than macOS $MACOS_MIN_VERSION (set MINUSPOD_ALLOW_NEWER_MINOS=1 to continue)"
fi

echo "built $APP ($APP_VERSION)"
