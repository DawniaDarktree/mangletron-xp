#!/usr/bin/python3
"""write packaging/licences/THIRD-PARTY-LIBRARIES.txt from the dylibs actually inside a built app.

    /usr/bin/python3 scripts/third_party_libs.py "/path/Mangletron XP.app"

Lists every bundled .dylib that is not one of our five cores, with its licence, upstream source and (when a Homebrew
copy of the same library is installed) the licence text verbatim. Libraries we cannot match are listed as unmatched so
nothing is silently skipped. Licence names are the upstream projects' own; check anything marked (verify)."""
import glob, json, os, re, sys
from pathlib import Path

# soname prefix -> (project, SPDX-ish licence, upstream source, Homebrew formula for the text or None)
LIBS = [
    ("libavcodec", "FFmpeg", "GPL-3.0-or-later (this GPL build)", "https://ffmpeg.org/releases/ffmpeg-9.0.2.tar.xz", None),
    ("libavdevice", "FFmpeg", "GPL-3.0-or-later (this GPL build)", "https://ffmpeg.org/releases/ffmpeg-9.0.2.tar.xz", None),
    ("libavfilter", "FFmpeg", "GPL-3.0-or-later (this GPL build)", "https://ffmpeg.org/releases/ffmpeg-9.0.2.tar.xz", None),
    ("libavformat", "FFmpeg", "GPL-3.0-or-later (this GPL build)", "https://ffmpeg.org/releases/ffmpeg-9.0.2.tar.xz", None),
    ("libavutil", "FFmpeg", "GPL-3.0-or-later (this GPL build)", "https://ffmpeg.org/releases/ffmpeg-9.0.2.tar.xz", None),
    ("libswresample", "FFmpeg", "GPL-3.0-or-later (this GPL build)", "https://ffmpeg.org/releases/ffmpeg-9.0.2.tar.xz", None),
    ("libswscale", "FFmpeg", "GPL-3.0-or-later (this GPL build)", "https://ffmpeg.org/releases/ffmpeg-9.0.2.tar.xz", None),
    ("libx264", "x264", "GPL-2.0-or-later", "https://code.videolan.org/videolan/x264", None),
    ("libx265", "x265", "GPL-2.0-or-later", "https://github.com/Multicorewareinc/x265/releases/download/4.3/x265_4.3.tar.gz", None),
    ("libmp3lame", "LAME", "LGPL-2.0-or-later", "https://sourceforge.net/projects/lame/files/lame/", "lame"),
    ("libmpg123", "mpg123", "LGPL-2.1", "https://www.mpg123.de/download.shtml", "mpg123"),
    ("libsndfile", "libsndfile", "LGPL-2.1-or-later", "https://github.com/libsndfile/libsndfile/releases", None),
    ("libfluidsynth", "FluidSynth", "LGPL-2.1-or-later", "https://github.com/FluidSynth/fluidsynth/releases", None),
    ("libglib", "GLib", "LGPL-2.1-or-later", "https://download.gnome.org/sources/glib/", "glib"),
    ("libgthread", "GLib", "LGPL-2.1-or-later", "https://download.gnome.org/sources/glib/", "glib"),
    ("libintl", "GNU gettext (libintl)", "LGPL-2.1-or-later", "https://ftp.gnu.org/pub/gnu/gettext/", "gettext"),
    ("libvpx", "libvpx", "BSD-3-Clause", "https://chromium.googlesource.com/webm/libvpx", "libvpx"),
    ("libdav1d", "dav1d", "BSD-2-Clause", "https://code.videolan.org/videolan/dav1d", "dav1d"),
    ("libSvtAv1Enc", "SVT-AV1", "BSD-3-Clause-Clear + AOM patent licence", "https://gitlab.com/AOMediaCodec/SVT-AV1", "svt-av1"),
    ("libvmaf", "libvmaf", "BSD-2-Clause-Patent", "https://github.com/Netflix/vmaf", "libvmaf"),
    ("libopusfile", "opusfile", "BSD-3-Clause", "https://github.com/xiph/opusfile", None),
    ("libopus", "Opus", "BSD-3-Clause", "https://opus-codec.org/downloads/", "opus"),
    ("libvorbis", "libvorbis", "BSD-3-Clause", "https://github.com/xiph/vorbis", None),
    ("libogg", "libogg", "BSD-3-Clause", "https://github.com/xiph/ogg", None),
    ("libFLAC", "FLAC", "BSD-3-Clause (libFLAC)", "https://github.com/xiph/flac", None),
    ("libmodplug", "libmodplug", "public domain", "https://github.com/Konstanty/libmodplug", None),
    ("libwebp", "libwebp", "BSD-3-Clause", "https://chromium.googlesource.com/webm/libwebp", "webp"),
    ("libsharpyuv", "libwebp (sharpyuv)", "BSD-3-Clause", "https://chromium.googlesource.com/webm/libwebp", "webp"),
    ("libavif", "libavif", "BSD-2-Clause", "https://github.com/AOMediaCodec/libavif", None),
    ("libpng", "libpng", "libpng-2.0", "https://github.com/pnggroup/libpng", "libpng"),
    ("libjpeg", "libjpeg-turbo", "IJG + BSD-3-Clause + Zlib", "https://github.com/libjpeg-turbo/libjpeg-turbo", None),
    ("libtiff", "libtiff", "libtiff (BSD-style)", "https://gitlab.com/libtiff/libtiff", "libtiff"),
    ("libopenjp2", "OpenJPEG", "BSD-2-Clause", "https://github.com/uclouvain/openjpeg", None),
    ("liblcms2", "Little CMS", "MIT", "https://github.com/mm2/Little-CMS", "little-cms2"),
    ("libfreetype", "FreeType", "FTL or GPL-2.0", "https://download.savannah.gnu.org/releases/freetype/", "freetype"),
    ("libharfbuzz", "HarfBuzz", "MIT", "https://github.com/harfbuzz/harfbuzz", "harfbuzz"),
    ("libbrotli", "Brotli", "MIT", "https://github.com/google/brotli", None),
    ("liblzma", "XZ Utils (liblzma)", "0BSD / public domain", "https://tukaani.org/xz/", "xz"),
    ("libz", "zlib-ng", "Zlib", "https://github.com/zlib-ng/zlib-ng", None),
    ("libssl", "OpenSSL", "Apache-2.0", "https://github.com/openssl/openssl", "openssl@4"),
    ("libcrypto", "OpenSSL", "Apache-2.0", "https://github.com/openssl/openssl", "openssl@4"),
    ("libxcb", "libxcb", "MIT", "https://xcb.freedesktop.org/dist/", "libxcb"),
    ("libXau", "libXau", "MIT", "https://xorg.freedesktop.org/releases/individual/lib/", "libxau"),
    ("libSDL2_image", "SDL2_image", "Zlib", "https://github.com/libsdl-org/SDL_image", None),
    ("libSDL2_mixer", "SDL2_mixer", "Zlib", "https://github.com/libsdl-org/SDL_mixer", None),
    ("libSDL2_ttf", "SDL2_ttf", "Zlib", "https://github.com/libsdl-org/SDL_ttf", None),
    ("libSDL2", "SDL2", "Zlib", "https://github.com/libsdl-org/SDL", None),
]
TEXT_NAMES = ("COPYING", "LICENSE", "LICENSE.txt", "LICENSE.md", "LICENSE.TXT", "COPYING.LGPLv2.1", "LGPL-2.1-or-later.txt")


def main():
    app = Path(sys.argv[1])
    fw = app / "Contents" / "Frameworks"
    found = sorted({p.name for p in fw.rglob("*.dylib")} - {p.name for p in (fw / "cores").glob("*.dylib")})
    rows, unmatched, seen_text = [], [], set()
    for f in found:
        hit = next((L for L in LIBS if f.startswith(L[0])), None)
        (rows if hit else unmatched).append((f, hit) if hit else f)
    w = []
    w.append("THIRD-PARTY LIBRARIES inside this app (%d dylib files besides the five emulator cores)" % len(found))
    w.append("Generated by scripts/third_party_libs.py from the built bundle. Cores and the main programs are in SOURCES.txt.")
    w.append("Libraries marked LGPL are ordinary replaceable .dylib files in Contents/Frameworks (including the")
    w.append("pygame/.dylibs and PIL/.dylibs folders): you may swap in your own build of the same library. Source for each")
    w.append("is at the upstream address given. Licence texts follow where a verbatim copy was available at build time;")
    w.append("the Pillow and pygame licence files beside this one cover the other libraries those wheels vendor.\n")
    for f, L in rows:
        w.append("  %-34s %-22s %s\n      source  %s" % (f, L[1], L[2], L[3]))
    if unmatched:
        w.append("\nNOT MATCHED (needs a human): " + ", ".join(unmatched))
    for f, L in rows:
        formula = L[4]
        if not formula or formula in seen_text:
            continue
        seen_text.add(formula)
        for d in sorted(glob.glob("/opt/homebrew/Cellar/%s/*/" % formula))[-1:]:
            for tn in TEXT_NAMES:
                p = Path(d) / tn
                if p.is_file():
                    w.append("\n" + "=" * 78 + "\n%s (%s) -- %s\n" % (L[1], L[2], tn) + "=" * 78)
                    w.append(p.read_text(errors="replace"))
    out = Path(__file__).resolve().parent.parent / "packaging" / "licences" / "THIRD-PARTY-LIBRARIES.txt"
    out.write_text("\n".join(w) + "\n")
    print("wrote", out, "| libraries:", len(rows), "| unmatched:", unmatched, "| texts:", len(seen_text))


main()
