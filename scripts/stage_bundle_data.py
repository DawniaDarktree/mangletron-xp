#!/usr/bin/env python3
"""Copy presets/ and roms/starters/ into a staging dir for the app bundle with machine-specific paths removed.

The repo copies record where a cart was built (`/Users/<name>/...`, scratch dirs). Those are useful in the repo and
wrong in something that is published: a downloaded app must not carry the author's home folder or internal notes.
Absolute paths in JSON/TXT become bare file names; internal notes (presets/CURATION.md) are left out.
"""
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path

SKIP = {"CURATION.md"}
ABS = re.compile(r'(?<=")(?:/Users/[^"/]+|/tmp|/private/tmp|/var/folders)/[^"]*/([^/"]+)(?=")')


def scrub(text):
    import re
    text = ABS.sub(r"\1", text)
    text = re.sub(r"(?:RW|MX)-\d+/", "", text)
    text = re.sub(r"\bher-", "sample-", text)
    return re.sub(r"\s*\((?:RW|MX)-\d+[a-z]?\)|(?:RW|MX)-\d+[a-z]?:\s*", "", text)


def stage(repo, out):
    repo, out = Path(repo), Path(out)
    for rel in ("presets", "roms/starters"):
        src, dst = repo / rel, out / rel
        for f in sorted(src.rglob("*")):
            if f.is_dir() or f.name in SKIP or f.name == ".DS_Store":
                continue
            t = dst / f.relative_to(src)
            t.parent.mkdir(parents=True, exist_ok=True)
            if f.suffix in (".json", ".txt", ".md"):
                t.write_text(scrub(f.read_text()))
            else:
                shutil.copy2(f, t)
    # The app verifies each starter's map sidecar against manifest.json: keep the manifest honest after scrubbing.
    mf = out / "roms" / "starters" / "manifest.json"
    if mf.is_file():
        m = json.loads(mf.read_text())
        for e in m["roms"]:
            e["map_sha256"] = hashlib.sha256((mf.parent / (e["file"] + ".map.json")).read_bytes()).hexdigest()
        mf.write_text(json.dumps(m, indent=2) + "\n")
    return out


if __name__ == "__main__":
    stage(sys.argv[1], sys.argv[2])
