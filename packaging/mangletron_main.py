"""Frozen-app entry point for Mangletron XP (PyInstaller runs this file, not romrot/app.py).

romrot/app.py uses package-relative imports, so it cannot be the script itself. This wrapper imports it as a
package module and exits the same way `python -m romrot.app` does.
"""
import os
import sys

from romrot.app import main

if __name__ == "__main__":
    code = main()
    if sys.stdout is not None:
        sys.stdout.flush()
    if sys.stderr is not None:
        sys.stderr.flush()
    # Like the source module: skip interpreter teardown (ctypes core callbacks) once main() has cleaned up.
    os._exit(code or 0)
