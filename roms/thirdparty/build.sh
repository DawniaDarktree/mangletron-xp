#!/bin/sh
# Rebuild the third-party test-ROM shelf from pinned source commits.
# Needs: brew install cc65 rgbds ; network for the first clone. Sources are cached in
# $ROMROT_SRC (default ~/.cache/romrot/src); built ROMs land next to this script.
set -e
HERE=$(cd "$(dirname "$0")" && pwd)
SRC=${ROMROT_SRC:-$HOME/.cache/romrot/src}
mkdir -p "$SRC"

fetch() { # name url commit
  [ -d "$SRC/$1/.git" ] || git clone -q "$2" "$SRC/$1"
  git -C "$SRC/$1" checkout -q "$3"
}

fetch mgblib https://github.com/mattcurrie/mgblib 5d829bf2ffa1447dcfd63c5dab2c44488632617e
fetch dmg-acid2 https://github.com/mattcurrie/dmg-acid2 8a98ce731f96dde032ffb22ec36dc985d78fdb18
fetch cgb-acid2 https://github.com/mattcurrie/cgb-acid2 04c6ca40cf75b6a93513fe596de4ab797efaff97
fetch rgbds-0.4.2 https://github.com/gbdev/rgbds ede982b50a68a6253ffbab17dc4184710b08032f
fetch nrom-template https://github.com/pinobatch/nrom-template d5ce5d898a32b8ef8b20b2d417f1f32b0530faa8

# the acid2 sources use pre-1.0 syntax, so build rgbds v0.4.2 (MIT) locally; needs brew pkgconf libpng
[ -x "$SRC/rgbds-0.4.2/rgbasm" ] || make -C "$SRC/rgbds-0.4.2" >/dev/null
export PATH="$SRC/rgbds-0.4.2:$PATH"

# the acid2 repos use mgblib as a submodule; copy the pinned checkout in
for g in dmg-acid2 cgb-acid2; do
  mkdir -p "$SRC/$g/mgblib"
  cp -R "$SRC/mgblib/src" "$SRC/$g/mgblib/" 2>/dev/null || true
  make -C "$SRC/$g" >/dev/null
done
cp "$SRC/dmg-acid2/build/dmg-acid2.gb" "$HERE/dmg-acid2.gb"
cp "$SRC/cgb-acid2/build/cgb-acid2.gbc" "$HERE/cgb-acid2.gbc"

make -C "$SRC/nrom-template" nrom-template.nes >/dev/null
cp "$SRC/nrom-template/nrom-template.nes" "$HERE/nrom-template.nes"

cd "$HERE" && shasum -a 1 dmg-acid2.gb cgb-acid2.gbc nrom-template.nes | tee SHA1SUMS
