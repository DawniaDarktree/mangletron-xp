#!/bin/bash
# Build "Mangletron XP.app" (Apple Silicon) reproducibly from this checkout.
#
#   scripts/build_app.sh                      # unsigned (ad-hoc) .app + zip under $MXP_BUILD_ROOT
#   scripts/build_app.sh --sign               # also sign with your "Developer ID Application" identity, if present
#   scripts/build_app.sh --sign --notarize P  # ...and notarize + staple with stored notarytool profile P, if it exists
#
# Environment (all optional):
#   MXP_BUILD_ROOT  scratch root for venv, build, dist and zip (default /tmp/mangletron-xp-build)
#   MXP_CORES       folder with the *_libretro.dylib cores (default ~/.romrot/cores)
#   MXP_FFMPEG      ffmpeg to bundle (default: Homebrew's; its libraries are collected and relinked)
#   MXP_PYTHON      Python used for the build venv (default /usr/bin/python3, the one the tests use)
# Nothing here asks for or stores passwords. Notarizing needs a profile you made yourself with
# `xcrun notarytool store-credentials`. Without --sign the app keeps PyInstaller's ad-hoc signature only.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
ROOT="${MXP_BUILD_ROOT:-/tmp/mangletron-xp-build}"
CORES="${MXP_CORES:-$HOME/.romrot/cores}"
PY="${MXP_PYTHON:-/usr/bin/python3}"
VERSION="2.0.05"
SIGN=0
PROFILE=""
while [ $# -gt 0 ]; do
  case "$1" in
    --sign) SIGN=1 ;;
    --notarize) PROFILE="${2:?--notarize needs a keychain profile name}"; shift ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac
  shift
done

say() { printf '\n== %s\n' "$*"; }
die() { printf 'build_app: %s\n' "$*" >&2; exit 1; }

[ "$(uname -m)" = arm64 ] || die "build on an Apple Silicon Mac"
mkdir -p "$ROOT"

say "preflight"
for c in fceumm sameboy mgba pcsx_rearmed blastem; do
  [ -f "$CORES/${c}_libretro.dylib" ] || die "missing core $CORES/${c}_libretro.dylib (run romrot once from source to fetch it)"
done
FF="${MXP_FFMPEG:-}"
if [ -z "$FF" ]; then
  FF="$(/usr/bin/which ffmpeg 2>/dev/null || true)"
  [ -n "$FF" ] || FF=/opt/homebrew/bin/ffmpeg
fi
[ -x "$FF" ] || die "no ffmpeg found; set MXP_FFMPEG (MAKE ROM from video, REC and HARVEST clips need it)"
FF="$("$PY" -c 'import os,sys;print(os.path.realpath(sys.argv[1]))' "$FF")"
for d in roms/players/gba roms/players/gbc roms/players/nes roms/starters; do
  [ -f "$REPO/$d/manifest.json" ] || die "missing $d/manifest.json"
done
# The cores about to be bundled must be the exact revisions the source offer names (packaging/sources.json).
"$PY" "$REPO/scripts/pin_sources.py" --cores "$CORES" --ffmpeg-version "$("$FF" -hide_banner -version | head -1)" ||
  die "cores/ffmpeg differ from packaging/sources.json; re-pin with scripts/pin_sources.py --write, re-resolve any commit it flags, update docs/APP-LICENCES.md"

say "build environment ($ROOT/venv)"
if [ ! -x "$ROOT/venv/bin/python" ]; then
  "$PY" -m venv "$ROOT/venv"
fi
"$ROOT/venv/bin/python" -m pip -q install --disable-pip-version-check -r "$REPO/packaging/requirements-app.txt"

say "pyinstaller"
rm -rf "$ROOT/build" "$ROOT/dist"
export PYTHONDONTWRITEBYTECODE=1
MXP_REPO="$REPO" MXP_CORES="$CORES" MXP_FFMPEG="$FF" MXP_VERSION="$VERSION" \
  "$ROOT/venv/bin/python" -m PyInstaller --noconfirm --clean \
  --distpath "$ROOT/dist" --workpath "$ROOT/build" "$REPO/packaging/mangletron.spec"
APP="$ROOT/dist/Mangletron XP.app"
[ -d "$APP" ] || die "PyInstaller made no app"
rm -rf "$ROOT/dist/Mangletron XP"   # the onedir folder BUNDLE was made from

say "self-containment check"
BAD=0
while IFS= read -r -d '' f; do
  if file -b "$f" | grep -q 'Mach-O'; then
    deps="$(otool -L "$f" | tail -n +2 | awk '{print $1}' | grep -E '^/(opt|usr/local|Users|Applications|Library/Frameworks|Volumes|private)' || true)"
    if [ -n "$deps" ]; then
      echo "external library in ${f#$APP/}:"; echo "$deps"; BAD=1
    fi
  fi
done < <(find "$APP/Contents" -type f -print0)
[ "$BAD" = 0 ] || die "the app still links outside itself"
for c in fceumm sameboy mgba pcsx_rearmed blastem; do
  [ -f "$APP/Contents/Frameworks/cores/${c}_libretro.dylib" ] || die "core $c not in the bundle"
done
[ -x "$APP/Contents/Frameworks/bin/ffmpeg" ] || die "ffmpeg not in the bundle"
"$APP/Contents/Frameworks/bin/ffmpeg" -hide_banner -version >/dev/null || die "bundled ffmpeg does not run"
# Every licence text and the source offer must be in the bundle (PyInstaller puts datas in Frameworks and links Resources).
for f in "$REPO"/packaging/licences/*; do
  [ -f "$APP/Contents/Resources/licences/$(basename "$f")" ] || die "licence file $(basename "$f") not in the bundle"
done
grep -q "GNU GENERAL PUBLIC LICENSE" "$APP/Contents/Resources/licences/SOURCES.txt" "$APP/Contents/Resources/licences/GPL-2.0.txt" ||
  die "bundled licence texts unreadable"

if [ "$SIGN" = 1 ]; then
  say "Developer ID signing"
  ID="$(security find-identity -v -p codesigning | sed -n 's/.*"\(Developer ID Application:[^"]*\)".*/\1/p' | head -1)"
  if [ -z "$ID" ]; then
    echo "No 'Developer ID Application' identity in your keychain; keeping the ad-hoc app."
    SIGN=0
  else
    ENT="$ROOT/entitlements.plist"
    # Cores are signed into the bundle; library validation stays off so the hardened runtime loads them via ctypes.
    cat > "$ENT" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>com.apple.security.cs.disable-library-validation</key><true/>
  <key>com.apple.security.cs.allow-unsigned-executable-memory</key><true/>
</dict></plist>
PLIST
    find "$APP/Contents" -type f \( -name '*.dylib' -o -name '*.so' -o -perm -u+x \) -print0 |
      while IFS= read -r -d '' f; do
        file -b "$f" | grep -q 'Mach-O' && codesign --force --timestamp --options runtime --entitlements "$ENT" -s "$ID" "$f"
      done
    codesign --force --timestamp --options runtime --entitlements "$ENT" -s "$ID" "$APP"
    codesign --verify --strict --deep "$APP"
  fi
fi

ZIP="$ROOT/Mangletron-XP-$VERSION-mac-arm64.zip"
rm -f "$ZIP"
/usr/bin/ditto -c -k --norsrc --noextattr --noqtn --keepParent "$APP" "$ZIP"

if [ -n "$PROFILE" ]; then
  if [ "$SIGN" != 1 ]; then
    echo "Skipping notarization: the app is not Developer ID signed."
  elif ! xcrun notarytool history --keychain-profile "$PROFILE" >/dev/null 2>&1; then
    echo "Skipping notarization: no notarytool profile named '$PROFILE' (make one with: xcrun notarytool store-credentials)."
  else
    say "notarize"
    xcrun notarytool submit "$ZIP" --keychain-profile "$PROFILE" --wait
    xcrun stapler staple "$APP"
    rm -f "$ZIP"; /usr/bin/ditto -c -k --norsrc --noextattr --noqtn --keepParent "$APP" "$ZIP"
  fi
fi

say "done"
du -sh "$APP" "$ZIP"
echo "app: $APP"
echo "zip: $ZIP"
