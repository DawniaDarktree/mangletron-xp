#!/usr/bin/env python3
"""Clean-user smoke test for a built Mangletron XP.app, compared frame-for-frame with a source run.

    /usr/bin/python3 packaging/smoke_app.py "/path/to/Mangletron XP.app" [--keep DIR]
    python packaging\\smoke_app.py "dist\\Mangletron XP" [--keep DIR]      (Windows onedir folder; set MXP_DEPS to the
                                                                       folder with the *_libretro.dll cores)

Copies the app into an Applications-like folder, then runs it with a scrubbed environment (fresh HOME, PATH of
Apple's system folders only, no PYTHONPATH, no ~/.romrot cores) through a scripted session: BLAST, REWIND, next
preset, DICE, REC, a screenshot, HARVEST, a picture drop for NES, Mega Drive and PlayStation, a video drop, and a
user drop-in engine. The same session runs from source; both SHA-256s over every emulated frame must match.
Everything lives in one TemporaryDirectory (or --keep DIR, which you delete yourself).
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import site
import subprocess
import sys
import tempfile

REPO = Path(__file__).resolve().parent.parent
WIN = sys.platform.startswith("win")
ENGINE = '''NAME = "zipper"
ABOUT = "neighbouring bytes trade places"
def blast(buf, lo, hi, rng, p):
    a = rng.randrange(lo, max(lo + 1, hi - p["length"]))
    run = bytearray(buf[a:a + p["length"]])
    for k in range(0, len(run) - 1, 2):
        run[k], run[k + 1] = run[k + 1], run[k]
    return [(a, bytes(run))]
'''


def script(root):
    # make_console+ cycles NES -> GBC -> GBA -> MD -> PSX (bench._made_for).
    return ",".join([
        "20:click:blast", "40:hold:rewind:8", "55:click:next", "65:click:dice",
        "85:click:rec", "100:shot:%s" % (root / "screen.png"), "110:click:rec", "120:click:harvest",
        "140:drop:%s" % (root / "drop.png"), "160:click:blast", "180:click:harvest",
        "190:drop:%s" % (root / "clip.mp4"), "220:click:blast", "222:drop:%s" % (root / "sound.wav"), "226:click:blast", # a sound drop
        "230:click:make_console+", "233:click:make_console+", "236:click:make_console+",
        "240:drop:%s" % (root / "drop.png"), "270:click:blast", "272:click:rec", "274:click:harvest", "278:click:rec", # REC + HARVEST on the Mega Drive cart
        "280:click:make_console+", "290:drop:%s" % (root / "drop.png"), "330:click:blast", "332:click:rec", "334:click:harvest", "338:click:rec",  # ...and on the PlayStation cart
        # Leave the PlayStation, then drop a video (that used to freeze the process; spawn.py fixes it).
        "340:click:make_console+", "350:drop:%s" % (root / "drop.png"), "355:drop:%s" % (root / "clip.mp4"), "360:click:blast"]
        # Walk the whole ENGINE list while blasting, which includes the user's drop-in "zipper" engine.
        + ["%d:click:engine-" % (370 + 3 * k) for k in range(16)] + ["440:quit"])


def media(root, ffmpeg):
    import math, struct, wave
    import numpy as np
    from PIL import Image
    root.mkdir(parents=True, exist_ok=True)
    Image.fromarray(np.random.default_rng(5).integers(0, 256, (60, 80, 3), dtype=np.uint8)).save(root / "drop.png")
    with wave.open(str(root / "sound.wav"), "wb") as wv:
        wv.setnchannels(1), wv.setsampwidth(2), wv.setframerate(22050)
        wv.writeframes(b"".join(struct.pack("<h", int(8000 * math.sin(i * 0.05 * (1 + i / 40000)))) for i in range(44100)))
    subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=15",
                    "-t", "2", "-pix_fmt", "yuv420p", str(root / "clip.mp4")], check=True)


def support_dir(home):
    if WIN:
        return home / "AppData" / "Roaming" / "Mangletron XP"
    return home / "Library" / "Application Support" / "Mangletron XP"


def scrubbed_env(home, tmp):
    """A clean user: fresh home, system folders only on PATH, nothing inherited from the build shell."""
    if WIN:
        sysroot = os.environ.get("SystemRoot", r"C:\Windows")
        return dict(USERPROFILE=str(home), HOME=str(home), APPDATA=str(home / "AppData" / "Roaming"),
                    LOCALAPPDATA=str(home / "AppData" / "Local"), TEMP=str(tmp), TMP=str(tmp),
                    SystemRoot=sysroot, PATH=sysroot + r"\System32;" + sysroot)
    return dict(HOME=str(home), PATH="/usr/bin:/bin:/usr/sbin:/sbin", TMPDIR=str(tmp), LANG="en_US.UTF-8")


def session(root, cmd, extra_env, cwd):
    home = root / "Home"
    support = support_dir(home)
    engines = support / "Engines"
    engines.mkdir(parents=True)
    (engines / "zipper.py").write_text(ENGINE)
    env = scrubbed_env(home, root)
    env.update(SDL_VIDEODRIVER="dummy", SDL_AUDIODRIVER="dummy")
    env.update(extra_env)
    hashfile = root / "hash.json"
    p = subprocess.run(cmd + ["--seed", "3", "--script", script(root.parent / "media"), "--frame-hash", str(hashfile)],
                       cwd=str(cwd), env=env, capture_output=True, universal_newlines=True, timeout=int(os.environ.get("SMOKE_TIMEOUT", "300")))
    if p.returncode != 0:
        raise SystemExit("%s failed (%d):\n%s\n%s" % (cmd[0], p.returncode, p.stdout[-2000:], p.stderr[-3000:]))
    movies = home / ("Videos" if WIN else "Movies") / "Mangletron XP"
    log = json.loads(next((support / "Logs").glob("*.json")).read_text())
    pieces = sorted((movies / "Harvest").glob("session-*/piece-*"))
    out = json.loads(hashfile.read_text())
    out.update(
        pieces=len(pieces),
        piece_files=sorted({f.name for pc in pieces for f in pc.iterdir() if f.stat().st_size > 100}),
        recordings=len(list((movies / "Recordings").glob("*.mp4"))),
        sessions=[Path(s["rom"]).suffix for s in log["sessions"]],
        events=sorted({e["name"] for s in log["sessions"] for e in s["log"]}),
        engines=sorted({e["value"] for s in log["sessions"] for e in s["log"] if e["name"] == "engine"}),
        runtime_left=len(list((support / "Runtime").iterdir())),
        screenshot=(root.parent / "media" / "screen.png").exists(),
        stray_romrot=(home / ".romrot").exists(),
    )
    (root.parent / "media" / "screen.png").unlink(missing_ok=True)  # the next session must make its own
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("app", type=Path)
    ap.add_argument("--keep", type=Path, help="work here and keep the results (default: a deleted temp folder)")
    a = ap.parse_args()
    ctx = tempfile.TemporaryDirectory(prefix="mxp-smoke-") if a.keep is None else None
    base = Path(ctx.name if ctx else a.keep)
    try:
        apps = base / "Applications"
        apps.mkdir(parents=True)
        app = apps / a.app.name
        if WIN:
            shutil.copytree(str(a.app), str(app))
            ffmpeg = app / "_internal" / "bin" / "ffmpeg.exe"
            exe = str(app / "Mangletron XP.exe")
        else:
            subprocess.run(["/usr/bin/ditto", str(a.app), str(app)], check=True)
            ffmpeg = app / "Contents" / "Frameworks" / "bin" / "ffmpeg"
            exe = str(app / "Contents" / "MacOS" / "Mangletron XP")
        media(base / "media", str(ffmpeg))
        frozen = session(base / "app", [exe], {}, apps)
        # The licence texts and the GPL source offer must print from the frozen app in the same scrubbed environment.
        lic = subprocess.run([exe, "--licences"], cwd=str(apps), capture_output=True, universal_newlines=True, timeout=120,
                             env=scrubbed_env(base / "app" / "Home", base / "app"))
        frozen["licences_ok"] = (lic.returncode == 0 and "GNU GENERAL PUBLIC LICENSE" in lic.stdout
                                 and "FCEUmm" in lic.stdout and "Mozilla Public License" in lic.stdout
                                 and lic.stdout.count("=" * 78) >= 2 * 18)
        src_env = dict(PYTHONPATH=os.pathsep.join([str(REPO), site.getusersitepackages()]), PYTHONDONTWRITEBYTECODE="1",
                       ROMROT_SYSTEM=str(base / "source" / "system"),
                       ROMROT_CORES=os.environ.get("MXP_DEPS", "") if WIN else str(Path.home() / ".romrot" / "cores"))
        src_env["PATH"] = str(ffmpeg.parent) + os.pathsep + scrubbed_env(base / "source" / "Home", base / "source")["PATH"]
        if WIN:  # the source run needs the interpreter's own folders too
            src_env["PATH"] += os.pathsep + os.pathsep.join(sorted({str(Path(sys.executable).parent), str(Path(sys.executable).parent / "Scripts")}))
        (base / "source").mkdir()
        source = session(base / "source", [sys.executable, "-m", "romrot.app"], src_env, base / "source")
        report = {"app": frozen, "source": source, "match": frozen["sha256"] == source["sha256"]}
        print(json.dumps(report, indent=1))
        problems = []
        if not report["match"] or frozen["frames"] != source["frames"]:
            problems.append("frame hash differs")
        if frozen["pieces"] != 4 or frozen["recordings"] != 3:
            problems.append("harvest/rec output missing")
        if frozen["runtime_left"] or frozen["stray_romrot"] or not frozen["screenshot"]:
            problems.append("runtime left files, used ~/.romrot or made no screenshot")
        if frozen["sessions"] != source["sessions"] or len(frozen["sessions"]) < 6:
            problems.append("drops did not open the expected carts: %s" % frozen["sessions"])
        if "zipper" not in frozen["engines"]:
            problems.append("drop-in engine did not load")
        if not frozen["licences_ok"]:
            problems.append("--licences did not print the source offer and all licence texts")
        if problems:
            raise SystemExit("SMOKE FAILED: " + "; ".join(problems))
        print("SMOKE OK")
    finally:
        if ctx:
            ctx.cleanup()


if __name__ == "__main__":
    main()
