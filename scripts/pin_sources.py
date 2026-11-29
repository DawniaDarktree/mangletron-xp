#!/usr/bin/env python3
"""Pin the parts bundled in Mangletron XP.app to exact source revisions (, GPL source offer).

    scripts/pin_sources.py                 # check: cores in ~/.romrot/cores (or --cores DIR) match packaging/sources.json
                                           #        and packaging/licences/SOURCES.txt is up to date; exit 1 otherwise
    scripts/pin_sources.py --write         # refresh each core's sha256/version from the binary, re-render SOURCES.txt

Each libretro core reports its version through retro_get_system_info(); four of the five include the git short
hash they were built from, which must prefix the recorded full commit. The commits themselves are resolved by a
human (GitHub API: /repos/<owner>/<repo>/commits/<short>) and typed into sources.json. This script refuses to pin
a core whose version hash contradicts the recorded commit, so a re-downloaded core cannot silently ship with a
stale source pointer. SOURCES.txt ships inside the app beside the licence texts and is the written source offer.
Standard library only; the cores are loaded with ctypes exactly as the app loads them.
"""
import argparse
import ctypes
import hashlib
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCES = ROOT / "packaging" / "sources.json"
LICENCES = ROOT / "packaging" / "licences"
RENDERED = LICENCES / "SOURCES.txt"


class _SystemInfo(ctypes.Structure):
    _fields_ = [("library_name", ctypes.c_char_p), ("library_version", ctypes.c_char_p),
                ("valid_extensions", ctypes.c_char_p), ("need_fullpath", ctypes.c_bool),
                ("block_extract", ctypes.c_bool)]


def core_identity(path):
    """(library name, version string, sha256) of a libretro core on disk."""
    lib = ctypes.CDLL(str(path))
    info = _SystemInfo()
    lib.retro_get_system_info(ctypes.byref(info))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return info.library_name.decode(), info.library_version.decode(), digest


def version_hash(version):
    """The git short hash a core's version string carries, or None (BlastEm reports only '1.0.1-pre')."""
    m = re.search(r"\b([0-9a-f]{7,12})\b", version)
    return m.group(1) if m else None


def load():
    return json.loads(SOURCES.read_text())


def check(data, cores_dir, ffmpeg_version=None):
    """Problems (strings) with the cores on disk vs. the pins, the licence files and the rendered offer."""
    problems = []
    for name, pin in data["cores"].items():
        path = Path(cores_dir) / ("%s_libretro.dylib" % name)
        if not path.is_file():
            problems.append("%s: core missing at %s" % (name, path))
            continue
        library, version, digest = core_identity(path)
        if pin["sha256"] != digest:
            problems.append("%s: sha256 on disk %s… but pinned %s… (version on disk %r, pinned %r)"
                            % (name, digest[:12], (pin["sha256"] or "none")[:12], version, pin["version"]))
        if pin["version"] != version:
            problems.append("%s: version on disk %r but pinned %r" % (name, version, pin["version"]))
        short = version_hash(version)
        if short and not pin["commit"].startswith(short):
            problems.append("%s: version hash %s is not a prefix of the pinned commit %s; re-resolve the commit"
                            % (name, short, pin["commit"]))
        if pin["library"] != library:
            problems.append("%s: library reports %r, pinned %r" % (name, library, pin["library"]))
    for part in all_parts(data):
        for f in [part["licence_file"]] + list(part.get("also", [])):
            if not (LICENCES / f).is_file():
                problems.append("%s: licence file packaging/licences/%s missing" % (part["library"], f))
    if ffmpeg_version is not None and data["programs"]["ffmpeg"]["version"] not in ffmpeg_version:
        problems.append("ffmpeg on disk reports %r, pinned %s" % (ffmpeg_version.strip(), data["programs"]["ffmpeg"]["version"]))
    if not RENDERED.is_file() or RENDERED.read_text() != render(data):
        problems.append("packaging/licences/SOURCES.txt is out of date (run scripts/pin_sources.py --write)")
    return problems


def all_parts(data):
    parts = []
    for section in ("cores", "programs", "runtime"):
        for key, part in data[section].items():
            part = dict(part)
            part.setdefault("library", key)
            parts.append(part)
    return parts


def write(data, cores_dir):
    """Refresh sha256/version from the binaries. Returns the names whose commit must be re-resolved by hand."""
    stale = []
    for name, pin in data["cores"].items():
        path = Path(cores_dir) / ("%s_libretro.dylib" % name)
        if not path.is_file():
            raise SystemExit("cannot pin %s: no core at %s" % (name, path))
        pin["library"], pin["version"], pin["sha256"] = core_identity(path)
        short = version_hash(pin["version"])
        if short and not pin["commit"].startswith(short):
            pin["commit"] = "UNRESOLVED " + short
            stale.append(name)
    SOURCES.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    RENDERED.write_text(render(data))
    return stale


def _url(repo, commit):
    return "%s/tree/%s" % (repo, commit), "%s/archive/%s.zip" % (repo, commit)


def render(data):
    o = []
    w = o.append
    w("%s %s: bundled third-party parts, their licences and where to get the source" % (data["app"], data["version"]))
    w("Generated by scripts/pin_sources.py from packaging/sources.json (pinned %s). Do not edit by hand." % data["pinned"])
    w("")
    w("This application contains programs covered by the GNU General Public License: FCEUmm, PCSX-ReARMed and")
    w("x264/x265 (GPL-2.0), BlastEm (GPL-3.0) and this build of FFmpeg (GPL-3.0-or-later). You may obtain the")
    w("complete corresponding source code of each from the URLs below, at the exact revision that was built.")
    w("The full licence texts are the files beside this one; they also print with:")
    w("    \"Mangletron XP.app/Contents/MacOS/Mangletron XP\" --licences")
    w("")
    w("The other 57 libraries inside the app (audio/video codecs, image libraries, glib, OpenSSL and so on), with")
    w("their licences and upstream source addresses, are listed in THIRD-PARTY-LIBRARIES.txt beside this file.")
    w("")
    w("EMULATION CORES (libretro builds from %s)" % data["buildbot"])
    for name, pin in data["cores"].items():
        w("")
        w("  %-14s %-26s %-14s %s" % (pin["library"], pin["system"], pin["licence"], pin["licence_file"]))
        w("    version     %s    (downloaded %s)" % (pin["version"], pin["downloaded"]))
        w("    sha256      %s" % (pin["sha256"] or "(not yet pinned)"))
        tree, archive = _url(pin["repo"], pin["commit"])
        w("    source      %s" % tree)
        w("    archive     %s" % archive)
        w("    commit      %s (%s)" % (pin["commit"], pin["commit_date"]))
        if pin.get("commit_note"):
            w("    note        %s" % pin["commit_note"])
    w("")
    w("PROGRAMS AND LIBRARIES RUN ALONGSIDE THE APP")
    for key, p in data["programs"].items():
        w("")
        w("  %-14s %-10s %-26s %s" % (key, p["version"], p["licence"], p["licence_file"]))
        w("    package     %s" % p["package"])
        w("    source      %s" % p["source"])
        if p.get("commit"):
            w("    commit      %s (%s)" % (p["commit"], p["repo"]))
        if p.get("also"):
            w("    texts       %s" % ", ".join(p["also"]))
    w("")
    w("PYTHON RUNTIME")
    for key, p in data["runtime"].items():
        w("")
        w("  %-14s %-10s %-26s %s" % (key, p["version"], p["licence"], p["licence_file"]))
        w("    package     %s" % p["package"])
        w("    source      %s" % p["source"])
        if p.get("also"):
            w("    texts       %s" % ", ".join(p["also"]))
    w("")
    w("Not bundled: genesis_plus_gx (non-commercial licence), cc65, RGBDS, ARM GCC/binutils (build tools only).")
    w("The app's own code is GPL-2.0-or-later, (C) Dawnia Darkstone; the starter art, icon and name are not covered. See Mangletron-LICENSE.txt.")
    return "\n".join(o) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cores", default=os.environ.get("MXP_CORES") or os.environ.get("ROMROT_CORES")
                    or str(Path.home() / ".romrot" / "cores"))
    ap.add_argument("--ffmpeg-version", help="first line of `ffmpeg -version` of the binary about to be bundled")
    ap.add_argument("--write", action="store_true", help="refresh hashes/versions from the cores and re-render SOURCES.txt")
    a = ap.parse_args(argv)
    data = load()
    if a.write:
        stale = write(data, a.cores)
        print("wrote %s and %s" % (SOURCES.relative_to(ROOT), RENDERED.relative_to(ROOT)))
        if stale:
            print("RE-RESOLVE these commits by hand (GitHub API /commits/<short>) and run again: %s" % ", ".join(stale))
            return 1
        data = load()
    problems = check(data, a.cores, a.ffmpeg_version)
    for p in problems:
        print("pin_sources: " + p)
    if problems:
        return 1
    print("pin_sources: %d cores match packaging/sources.json; licence texts and SOURCES.txt present" % len(data["cores"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
