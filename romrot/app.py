"""Mac app entry point, also runnable with python -m romrot.app during development.

scripts/build_app.sh freezes it into Mangletron XP.app through packaging/mangletron_main.py (docs/APP-BUILD.md).
"""
import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import uuid

from .runtime import frozen, movies_dir, resource_root, support_dir


def install_starters(destination):
    """Copy our immutable starter carts to stable, versioned user paths.

    Recipes keep these paths when the app is moved or upgraded. Never overwrite
    a user's edited cart. The source manifest is checked before any copying.
    """
    source = resource_root() / "roms" / "starters"
    entries = json.loads((source / "manifest.json").read_text())["roms"]
    payloads = []
    for entry in entries:
        name = entry["file"]
        if Path(name).name != name:
            raise ValueError("invalid starter filename")
        data = (source / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != entry["sha256"]:
            raise ValueError("damaged starter cart: " + name)
        map_data = (source / (name + ".map.json")).read_bytes()
        if hashlib.sha256(map_data).hexdigest() != entry["map_sha256"]:
            raise ValueError("damaged starter map: " + name)
        payloads.append((entry, data, map_data))
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    result = {}
    for entry, data, map_data in payloads:
        path = destination / (entry["sha256"][:12] + "-" + entry["file"])
        for target, payload in ((path, data), (Path(str(path) + ".map.json"), map_data)):
            try:
                with target.open("xb") as handle:
                    handle.write(payload)
            except FileExistsError:
                if target.read_bytes() != payload:
                    if target.name.endswith(".map.json"):
                        target.write_bytes(payload)  # generated sidecar (regions list), refreshed when a release rewrites it
                    else:
                        raise ValueError("Starter file was edited; move it aside before relaunching: %s" % target)
        result[entry["console"]] = path
    return result


@contextlib.contextmanager
def app_environment(scratch):
    """Scope writable core scratch and bundled helper lookup to this launch."""
    names = ("ROMROT_SYSTEM", "PATH")
    previous = {name: os.environ.get(name) for name in names}
    os.environ["ROMROT_SYSTEM"] = str(scratch)
    if frozen():
        os.environ["PATH"] = str(resource_root() / "bin") + ":/usr/bin:/bin:/usr/sbin:/sbin"
    try:
        yield
    finally:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def parser():
    ap = argparse.ArgumentParser(prog="Mangletron XP")
    ap.add_argument("rom", nargs="?", type=Path, help="open your own ROM instead of a starter")
    ap.add_argument("--demo", choices=("nes", "gbc", "gba"), default="nes")
    ap.add_argument("--skin", choices=("chrome", "hypercandy"), default="chrome")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--script", default="", help="existing Workbench synthetic input script")
    ap.add_argument("--max-frames", type=int)
    ap.add_argument("--record-gui", type=Path)
    ap.add_argument("--credits", action="store_true", help="print the current credits and packaging status")
    ap.add_argument("--licences", action="store_true",
                    help="print the bundled parts, where their source is, and every licence text")
    # Test hook: SHA-256 over every emulated frame, so a frozen app can be compared with a source run.
    ap.add_argument("--frame-hash", type=Path, help=argparse.SUPPRESS)
    return ap


@contextlib.contextmanager
def frame_hash(path):
    if path is None:
        yield
        return
    from .bench import Bench
    digest, count, original = hashlib.sha256(), [0], Bench.frame

    def observe(self):
        frame = original(self)
        digest.update(frame.tobytes())
        count[0] += 1
        return frame
    Bench.frame = observe
    try:
        yield
    finally:
        Bench.frame = original
        Path(path).write_text(json.dumps({"frames": count[0], "sha256": digest.hexdigest()}))


def run(args):
    support, movies = support_dir(), movies_dir()
    starters = install_starters(support / "Starter ROMs")
    logs, runtime = support / "Logs", support / "Runtime"
    for directory in (logs, runtime, movies):
        directory.mkdir(parents=True, exist_ok=True)
    session = "session-" + uuid.uuid4().hex
    # Each launch owns its core's temporary files, including on errors.
    with tempfile.TemporaryDirectory(prefix="launch-", dir=runtime) as scratch:
        with app_environment(scratch), frame_hash(args.frame_hash):
            from .bench import run_bench
            return run_bench(str(args.rom.resolve() if args.rom else starters[args.demo]),
                             skin=args.skin, seed=args.seed, script=args.script,
                             max_frames=args.max_frames, record_gui=args.record_gui,
                             stash_dir=support / "Stockpile", rec_dir=movies / "Recordings",
                             harvest_dir=movies / "Harvest", session=session,
                             log_path=logs / (session + ".json"))


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["--romrot-worker"]:
        # HARVEST's clean-cart render must not recursively open another window.
        if argv[1:2] == ["_spawnd"]:
            from .spawn import serve
            return serve()
        if argv[1:2] == ["_statecheck"]:  # test-load an edited savestate in this disposable process
            from .statemap import worker_main
            return worker_main(argv[2:])
        if len(argv) < 2 or argv[1] != "_mashgrab":
            raise ValueError("unsupported app worker")
        from .cli import main as cli_main
        return cli_main(argv[1:])
    args = parser().parse_args(argv)
    # Frozen: collected to <resources>/licences (packaging/mangletron.spec); source: packaging/licences in the checkout.
    licences = resource_root() / ("licences" if frozen() else "packaging/licences")
    if args.credits:
        print((resource_root() / "docs" / "APP-CREDITS.txt").read_text())
        print("Licence texts and source list: %s (or run with --licences)" % licences)
        return 0
    if args.licences:
        print((licences / "SOURCES.txt").read_text())
        for path in sorted(p for p in licences.iterdir() if p.name != "SOURCES.txt"):
            print("\n%s\n%s\n%s\n" % ("=" * 78, path.name, "=" * 78))
            print(path.read_text(errors="replace"))
        return 0
    run(args)
    return 0


if __name__ == "__main__":
    # Like the existing bench CLI, avoid ctypes callbacks during interpreter
    # teardown. main() has already closed the window, encoders and scratch dir.
    code = main()
    if sys.stdout is not None:
        sys.stdout.flush()
    if sys.stderr is not None:
        sys.stderr.flush()
    os._exit(code or 0)
