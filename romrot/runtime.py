"""Locations shared by source runs and the future frozen Mac application."""
import os
import sys
from pathlib import Path


def frozen():
    return bool(getattr(sys, "frozen", False))


def resource_root():
    # PyInstaller sets _MEIPASS to the collected resource directory, not cwd.
    return Path(sys._MEIPASS) if frozen() else Path(__file__).resolve().parent.parent


def support_dir():
    return Path.home() / "Library" / "Application Support" / "Mangletron XP"


def movies_dir():
    return Path.home() / "Movies" / "Mangletron XP"


def system_dir():
    override = os.environ.get("ROMROT_SYSTEM")
    if override:
        return Path(override)
    return support_dir() / "System" if frozen() else Path.home() / ".romrot" / "system"


def worker_command(*args):
    """A frozen executable is the app, not a Python interpreter accepting -m."""
    if frozen():
        return [sys.executable, "--romrot-worker", *map(str, args)]
    return [sys.executable, "-m", "romrot", *map(str, args)]
