#!/usr/bin/env python3
"""Fetch the Windows x64 parts a Windows build needs: libretro cores and an LGPL ffmpeg.exe.

    scripts/fetch_windows_deps.py --dry-run          # print resolved URLs and HEAD-check each one
    scripts/fetch_windows_deps.py [--dest DIR]       # download, verify SHA-256, unpack (default: ./windows-deps)
    scripts/fetch_windows_deps.py --write            # re-download and re-pin the SHA-256 values in sources.json

URLs, hashes and licences live in the "windows" section of packaging/sources.json. Nothing downloaded is
committed. genesis_plus_gx is never fetched (non-commercial licence). Standard library only.
"""
import argparse
import hashlib
import io
import json
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCES = ROOT / "packaging" / "sources.json"
FORBIDDEN = {"genesis_plus_gx"}
UA = {"User-Agent": "rom-workshop-dependency-fetch"}


def items(win):
    """[(name, url, sha256, licence, kind)] for every download in the windows section."""
    out = []
    for name, c in win["cores"].items():
        if name in FORBIDDEN:
            raise SystemExit("refusing to fetch %s (non-commercial licence)" % name)
        out.append((name, win["buildbot"] + c["file"], c["sha256"], c["licence"], "core"))
    f = win["ffmpeg"]
    out.append(("ffmpeg", f["url"], f["sha256"], f["licence"], "ffmpeg"))
    return out


def head(url):
    req = urllib.request.Request(url, method="HEAD", headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.status, r.headers.get("Content-Length", "?")


def download(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=300) as r:
        return r.read()


def safe_extract(blob, member_suffix, dest, rename=None):
    """Extract the one member ending in member_suffix, flattened into dest. Returns the written path."""
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        hits = [n for n in z.namelist() if n.endswith(member_suffix)]
        if len(hits) != 1:
            raise SystemExit("expected one %s in the archive, found %d" % (member_suffix, len(hits)))
        target = dest / (rename or Path(hits[0]).name)
        target.write_bytes(z.read(hits[0]))
        return target


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="print URLs and HEAD-check them; download nothing")
    ap.add_argument("--write", action="store_true", help="download and update the pinned SHA-256 values")
    ap.add_argument("--dest", default=str(ROOT / "windows-deps"), help="where to unpack (default: windows-deps/)")
    a = ap.parse_args(argv)
    data = json.loads(SOURCES.read_text(encoding="utf-8"))
    win = data["windows"]
    todo = items(win)
    bad = 0
    if a.dry_run:
        for name, url, sha, lic, _ in todo:
            try:
                status, size = head(url)
                state = "HTTP %s, %s bytes" % (status, size)
            except Exception as e:  # noqa: BLE001 - report and carry on
                state, bad = "FAILED: %s" % e, bad + 1
            print("%-13s %s\n    %s  sha256 %s...  licence %s" % (name, url, state, sha[:12], lic))
        return 1 if bad else 0
    dest = Path(a.dest)
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory():  # nothing is written outside dest; the archives are held in memory
        for name, url, sha, lic, kind in todo:
            blob = download(url)
            digest = hashlib.sha256(blob).hexdigest()
            if a.write:
                (win["ffmpeg"] if kind == "ffmpeg" else win["cores"][name])["sha256"] = digest
            elif digest != sha:
                print("%s: SHA-256 mismatch (got %s, pinned %s); re-pin with --write after checking" % (name, digest, sha))
                bad += 1
                continue
            if kind == "ffmpeg":
                p = safe_extract(blob, win["ffmpeg"]["member"], dest, "ffmpeg.exe")
            else:
                p = safe_extract(blob, "_libretro.dll", dest)
            print("%-13s ok -> %s" % (name, p))
    if a.write and not bad:
        SOURCES.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        print("sources.json re-pinned")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
