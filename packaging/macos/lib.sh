# Shared helpers, sourced by the other scripts in this directory.
MAC_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
ROOT=$(cd "$MAC_DIR/../.." && pwd)
# shellcheck source=versions.env
. "$MAC_DIR/versions.env"
CACHE=${MINUSPOD_MAC_CACHE:-$ROOT/dist/macos-cache}
DEPS_PREFIX=$CACHE/prefix
APP_VERSION=$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$ROOT/version.py")
APP=$ROOT/dist/MinusPod.app
RES=$APP/Contents/Resources

export MACOSX_DEPLOYMENT_TARGET=$MACOS_MIN_VERSION

die() { echo "error: $*" >&2; exit 1; }

sha256_of() { shasum -a 256 "$1" | cut -d' ' -f1; }

# fetch_verified URL SHA256 DEST: cached download that must match the checksum.
fetch_verified() {
  local url=$1 sum=$2 dest=$3
  mkdir -p "$(dirname "$dest")"
  if [ -f "$dest" ] && [ "$(sha256_of "$dest")" = "$sum" ]; then return 0; fi
  curl -fsSL --retry 5 --retry-all-errors --retry-delay 5 -o "$dest.part" "$url"
  if [ "$(sha256_of "$dest.part")" != "$sum" ]; then
    rm -f "$dest.part"
    die "checksum mismatch for $url"
  fi
  mv "$dest.part" "$dest"
}

# fetch_plain URL DEST: uncached-checksum download used for small checksum files.
fetch_plain() {
  curl -fsSL --retry 5 --retry-all-errors --retry-delay 5 -o "$2" "$1"
}

# stamp_of FILE...: hash of the build inputs, used to skip an up-to-date build.
stamp_of() { cat "$@" | shasum -a 256 | cut -d' ' -f1; }

# stamp_is_current STAMP_FILE STAMP: true when the file holds exactly STAMP.
stamp_is_current() { [ "$(cat "$1" 2>/dev/null)" = "$2" ]; }

write_stamp() { echo "$2" > "$1"; }

# assert_system_libs_only FILE [EXTRA_ALLOWED_REGEX]: dies if FILE links anything outside the OS.
assert_system_libs_only() {
  local allowed='/usr/lib/|/System/Library/'
  [ -z "${2:-}" ] || allowed="$allowed|$2"
  if otool -L "$1" | tail -n +2 | grep -Ev "^\s+($allowed)"; then
    die "$1 links a non-system library"
  fi
}

# macho_files DIR: NUL-separated list of Mach-O regular files under DIR.
macho_files() {
  find "$1" -type f -print0 | while IFS= read -r -d '' f; do
    case "$(file -b "$f")" in *Mach-O*) printf '%s\0' "$f" ;; esac
  done
}

# macho_list [DIR]: macho_files, cached for the app bundle until its Info.plist is newer.
MACHO_CACHE=$ROOT/dist/.macho-files
macho_list() {
  local dir=${1:-$APP}
  if [ "$dir" != "$APP" ]; then macho_files "$dir"; return; fi
  if [ ! -f "$MACHO_CACHE" ] || [ "$APP/Contents/Info.plist" -nt "$MACHO_CACHE" ]; then
    mkdir -p "$ROOT/dist"
    macho_files "$APP" > "$MACHO_CACHE"
  fi
  cat "$MACHO_CACHE"
}

ncpu() { sysctl -n hw.ncpu; }
