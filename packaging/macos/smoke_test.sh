#!/usr/bin/env bash
# Starts the bundled server the way the launcher does and checks the bundled tools; usage: smoke_test.sh [app]
set -euo pipefail
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

APP_PATH=${1:-$APP}
R=$APP_PATH/Contents/Resources
[ -x "$R/python/bin/python3.12" ] || die "no bundle at $APP_PATH"

PORT=${SMOKE_PORT:-18000}
TMP=$(mktemp -d)
SERVER_PID=
cleanup() {
  if [ -n "$SERVER_PID" ] && kill -0 "$SERVER_PID" 2>/dev/null; then
    kill "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
  fi
  rm -rf "$TMP"
}
trap cleanup EXIT

export PATH=$R/bin:/usr/bin:/bin:/usr/sbin:/sbin
export DYLD_FALLBACK_LIBRARY_PATH=$R/lib
# ServerEnvironment.make() is the launcher's side of this list.
set -a; . "$R/server.env"; set +a
export HOME=$TMP/home
mkdir -p "$HOME"

echo "== bundled tools"
"$R/bin/ffmpeg" -hide_banner -version | sed -n 1p
"$R/bin/ffprobe" -hide_banner -version | sed -n 1p
"$R/bin/fpcalc" -version
"$R/bin/yt-dlp" --version
"$R/bin/deno" --version

echo "== encode, probe and fingerprint a generated tone"
"$R/python/bin/python3.12" -I - "$TMP/tone.wav" <<'PY'
import math, struct, sys, wave
with wave.open(sys.argv[1], "wb") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(44100)
    w.writeframes(b"".join(struct.pack("<h", int(12000 * math.sin(2 * math.pi * 440 * i / 44100))) for i in range(44100 * 12)))
PY
"$R/bin/ffmpeg" -hide_banner -loglevel error -nostdin -y -i "$TMP/tone.wav" -c:a libmp3lame -q:a 4 "$TMP/tone.mp3"
"$R/bin/ffprobe" -hide_banner -loglevel error -show_entries format=duration -of csv=p=0 "$TMP/tone.mp3"
FP=$("$R/bin/fpcalc" -json "$TMP/tone.mp3")
grep -q '"fingerprint"' <<<"$FP" || die "fpcalc produced no fingerprint"

echo "== libchromaprint through pyacoustid"
(cd "$R/app/src" && "$R/python/bin/python3.12" -c \
  "import acoustid, sys; sys.exit(0 if getattr(acoustid, 'chromaprint', None) else 1)") \
  || die "pyacoustid could not load libchromaprint via DYLD_FALLBACK_LIBRARY_PATH"

echo "== websockets and the certifi bundle (Culvert's TLS path)"
"$R/python/bin/python3.12" -I - <<'PY' || die "the bundled Python could not verify a public certificate with certifi"
import socket, ssl
import certifi
import websockets  # noqa: F401  (the Culvert client imports it)
ctx = ssl.create_default_context(cafile=certifi.where())
with socket.create_connection(("github.com", 443), timeout=15) as raw:
    with ctx.wrap_socket(raw, server_hostname="github.com") as tls:
        print("tls", tls.version())
PY

echo "== load commands"
bad=0
while IFS= read -r -d '' f; do
  # Lines ending in ":" are per-architecture file headers, not load commands.
  if otool -L "$f" 2>/dev/null | grep -v ':$' | grep -E '/opt/homebrew|/usr/local|/Users/'; then
    echo "  in ${f#"$APP_PATH"/}" >&2
    bad=1
  fi
done < <(macho_list "$APP_PATH")
[ "$bad" = 0 ] || die "bundled binaries reference paths outside the bundle and the system"

echo "== server start on 127.0.0.1:$PORT"
(
  cd "$R/app/src"
  exec env \
    DATA_DIR="$TMP/data" \
    GUNICORN_BIND="127.0.0.1:$PORT" \
    MINUSPOD_APP_BASE_URL="http://localhost:$PORT" \
    MINUSPOD_YTDLP_PATH="$R/bin/yt-dlp" \
    MINUSPOD_LOG_FILE="$TMP/minuspod.log" \
    "$R/python/bin/python3.12" -m gunicorn -c ../gunicorn.conf.py main_app:app
) > "$TMP/server.out" 2>&1 &
SERVER_PID=$!

deadline=$((SECONDS + 120))
until curl -fsS -o /dev/null "http://127.0.0.1:$PORT/api/v1/health"; do
  if ! kill -0 "$SERVER_PID" 2>/dev/null; then
    tail -n 40 "$TMP/server.out" >&2
    die "server exited before it became healthy"
  fi
  if [ "$SECONDS" -ge "$deadline" ]; then
    tail -n 40 "$TMP/server.out" >&2
    die "server not healthy within 120 s"
  fi
  sleep 2
done
echo "health ok"

if find "$APP_PATH" -name __pycache__ -newer "$TMP/tone.wav" | grep -q .; then
  die "the server wrote bytecode into the bundle"
fi
echo "smoke test passed"
