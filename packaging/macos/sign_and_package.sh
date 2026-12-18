#!/usr/bin/env bash
# Signs dist/MinusPod.app inside-out, builds the DMG, and notarizes when credentials are set.
set -euo pipefail
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

[ -d "$APP" ] || die "run build_app.sh first"

IDENTITY=${MACOS_SIGN_IDENTITY:-}
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

if [ -n "$IDENTITY" ]; then
  SIGN=(codesign --force --timestamp --options runtime --sign "$IDENTITY")
else
  echo "MACOS_SIGN_IDENTITY unset: ad-hoc signing, notarization skipped"
  SIGN=(codesign --force --timestamp=none --options runtime --sign -)
fi

macho_files "$APP" | tr '\0' '\n' > "$TMP/all.txt"
# V8 needs JIT memory; nothing else in the bundle does.
grep -vx "$RES/bin/deno" "$TMP/all.txt" | grep -vx "$APP/Contents/MacOS/MinusPod" > "$TMP/regular.txt" || true

# Mach-O files first, then the app bundle last.
tr '\n' '\0' < "$TMP/regular.txt" | xargs -0 -n 50 "${SIGN[@]}" --entitlements "$MAC_DIR/entitlements.plist"
"${SIGN[@]}" --entitlements "$MAC_DIR/entitlements-deno.plist" "$RES/bin/deno"
"${SIGN[@]}" --entitlements "$MAC_DIR/entitlements.plist" "$APP/Contents/MacOS/MinusPod"
"${SIGN[@]}" --entitlements "$MAC_DIR/entitlements.plist" "$APP"
codesign --verify --deep --strict --verbose=2 "$APP"

notarize() {
  local file=$1 out
  out=$(xcrun notarytool submit "$file" --key "$TMP/notary.p8" --key-id "$MACOS_NOTARY_KEY_ID" \
    --issuer "$MACOS_NOTARY_ISSUER_ID" --wait)
  echo "$out"
  grep -q 'status: Accepted' <<<"$out" || die "notarization of $file was not accepted"
}

NOTARIZE=0
if [ -n "$IDENTITY" ] && [ -n "${MACOS_NOTARY_KEY_ID:-}" ] && [ -n "${MACOS_NOTARY_ISSUER_ID:-}" ] \
   && [ -n "${MACOS_NOTARY_KEY_P8_BASE64:-}" ]; then
  NOTARIZE=1
  printf '%s' "$MACOS_NOTARY_KEY_P8_BASE64" | base64 --decode > "$TMP/notary.p8"
  ditto -c -k --keepParent "$APP" "$TMP/MinusPod.zip"
  notarize "$TMP/MinusPod.zip"
  xcrun stapler staple "$APP"
fi

DMG=$ROOT/dist/MinusPod-$APP_VERSION-arm64.dmg
STAGE=$TMP/stage
mkdir -p "$STAGE"
ditto "$APP" "$STAGE/MinusPod.app"
ln -s /Applications "$STAGE/Applications"
rm -f "$DMG"
hdiutil create -volname MinusPod -srcfolder "$STAGE" -fs HFS+ -format UDZO -ov "$DMG"
if [ -n "$IDENTITY" ]; then
  codesign --force --timestamp --sign "$IDENTITY" "$DMG"
fi

if [ "$NOTARIZE" = 1 ]; then
  notarize "$DMG"
  xcrun stapler staple "$DMG"
fi

echo "wrote $DMG"
