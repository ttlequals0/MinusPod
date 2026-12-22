# macOS app packaging

Builds a self-contained Apple silicon app (arm64, macOS 14 or later) and DMG. `MinusPod.app` starts the bundled Python server on port 8000 and appears in the Dock and menu bar. The server binds all interfaces unless "Allow Other Devices on My Network" is off, when it binds `127.0.0.1`.

The web UI opens in the app. Clicking the Dock icon reopens it; closing the window leaves the server running. Quitting stops it. "Open in Browser" uses the default browser. With network access off and Culvert on, "Add to My Phone" opens the web UI; open Feeds for remote-address QR buttons.

"Keep Mac Awake for Culvert" is on by default. While Culvert is on, it prevents idle system sleep, but allows display sleep. It does not prevent forced sleep or serve feeds while the Mac is off. The launcher polls Culvert every 30 s and requests reconnect on wake or network changes. See [Culvert](../../docs/culvert.md) for setup, privacy, address rotation, backups and troubleshooting.

## Scripts

| Script | What it does |
|---|---|
| `versions.env` | Pinned component versions and checksums; Deno and yt-dlp checksums come from their releases |
| `build_ffmpeg.sh` | Builds static `ffmpeg` and `ffprobe` (LGPL) and a static libmp3lame into `dist/macos-cache/prefix` |
| `build_chromaprint.sh` | Builds `libchromaprint.dylib` (vDSP FFT) and `fpcalc` linked against the static ffmpeg libraries |
| `build_app.sh` | Assembles `dist/MinusPod.app`: Python runtime, dependencies, app files, frontend, tools, launcher, icon (built from `AppIcon.png`), `Info.plist` |
| `sign_and_package.sh` | Signs every Mach-O inside-out with the hardened runtime, builds `dist/MinusPod-<version>-arm64.dmg`, notarizes when credentials are set |
| `smoke_test.sh` | Starts the bundled server, waits for `/api/v1/health`, runs each bundled tool, checks a TLS handshake with the bundled `certifi` certificates (needs network), and rejects load commands that point at Homebrew or `/usr/local` |
| `server.env` | Static server settings (`KEY=VALUE` lines) copied into the app bundle, read by the launcher and by `smoke_test.sh` |
| `requirements-macos.txt` | Hash-pinned MLX Whisper and its runtime dependencies, installed after `requirements.txt` |

## Build locally

Needs an Apple silicon Mac, Xcode command line tools (Swift), CMake and Node 22.

```
packaging/macos/build_ffmpeg.sh
packaging/macos/build_chromaprint.sh
packaging/macos/build_app.sh
packaging/macos/sign_and_package.sh
packaging/macos/smoke_test.sh
```

Downloads and native builds are cached in `dist/macos-cache`; set `MINUSPOD_MAC_CACHE` to move it. Without `MACOS_SIGN_IDENTITY` the bundle is ad-hoc signed and not notarized, which is enough to run it on the build machine. A Gatekeeper-clean build needs:

| Variable | Meaning |
|---|---|
| `MACOS_SIGN_IDENTITY` | Developer ID Application identity name or SHA-1 hash |
| `MACOS_NOTARY_KEY_ID` | App Store Connect API key id |
| `MACOS_NOTARY_ISSUER_ID` | App Store Connect issuer id |
| `MACOS_NOTARY_KEY_P8_BASE64` | Base64 of the API key `.p8` file |

`build_app.sh` fails when a bundled binary needs a newer macOS than 14.0. Set `MINUSPOD_ALLOW_NEWER_MINOS=1` to continue anyway.

## Entitlements

| Entitlement | Applied to | Why |
|---|---|---|
| `allow-dyld-environment-variables` | all binaries | The launcher passes `DYLD_FALLBACK_LIBRARY_PATH` so Python finds `libchromaprint.dylib` |
| `disable-library-validation` | all binaries | Python extension modules, wheel-vendored dylibs and the PyInstaller-based `yt-dlp` load libraries that do not share one signing team |
| `allow-jit`, `allow-unsigned-executable-memory` | `deno` and `python3.12` | V8 generates machine code at runtime, and so does numba, which mlx-whisper uses for word timing |

## ffmpeg features the app uses

Every `ffmpeg` and `ffprobe` call in `src/` stays inside the LGPL core, so the build uses no `--enable-gpl` and no `--enable-nonfree`.

| Area | Used |
|---|---|
| Encoders | `libmp3lame`, `flac`, `pcm_s16le`, `pcm_s32le`, stream copy |
| Muxers and formats | `mp3`, `wav`, `flac`, `s16le`, `s32le`, `null`, `image2`, `ffmetadata` |
| Filters | `afade`, `acrossfade`, `concat`, `apad`, `aresample`, `aformat`, `loudnorm`, `dynaudnorm`, `ebur128`, `silencedetect`, `volumedetect`, `volume`, `pan`, `atrim`, `asetpts`, `asplit`, `highpass`, `lowpass` |
| Probing | `-show_packets`, `-show_chapters`, `-show_entries`, JSON output |
| Protocols | `file` and `pipe` only; every call passes `-protocol_whitelist file,pipe` |

`build_ffmpeg.sh` checks that these exist in the finished build. It also enables Secure Transport (TLS) so yt-dlp can use ffmpeg for network downloads if it ever needs to. Decoders are ffmpeg's native ones.

## Bundled software and licenses

| Component | License | Source |
|---|---|---|
| ffmpeg and ffprobe | LGPL 2.1 or later, configured without `--enable-gpl`, `--enable-nonfree` or `--enable-version3`, linked statically | https://ffmpeg.org/releases/ |
| LAME (libmp3lame) | LGPL 2 or later, linked statically into ffmpeg | https://lame.sourceforge.io/ |
| Chromaprint (`libchromaprint`, `fpcalc`) | LGPL 2.1 or later, `fpcalc` links the static ffmpeg libraries | https://github.com/acoustid/chromaprint |
| yt-dlp | Unlicense | https://github.com/yt-dlp/yt-dlp/releases |
| Deno | MIT | https://github.com/denoland/deno/releases |
| CPython (python-build-standalone) | Python Software Foundation License | https://github.com/astral-sh/python-build-standalone/releases |
| MLX, MLX Whisper | MIT | https://pypi.org/project/mlx/ |

Python dependencies keep their own licenses; they are listed in `requirements.txt`. To replace the static ffmpeg with a different build, relink or substitute `Contents/Resources/bin/ffmpeg` and `ffprobe` and re-sign the app.
