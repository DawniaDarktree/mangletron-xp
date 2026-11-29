"""Set the macOS Dock icon to the Mangletron XP cartridge while the Workbench runs.

Launched through a Python applet or `python -m romrot bench` the Dock would show the Python interpreter's icon; the
bundled .app already has its own. Uses the Objective-C runtime through ctypes (no pyobjc). Never raises.
"""
import ctypes
import ctypes.util
import sys
from pathlib import Path

ICON = Path(__file__).resolve().parent / "assets" / "app-icon.png"


def set_dock_icon(path=None):
    """Return True if NSApplication accepted the icon."""
    if sys.platform != "darwin":
        return False
    path = Path(path) if path else ICON
    if not path.is_file():
        return False
    try:
        objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
        ctypes.cdll.LoadLibrary(ctypes.util.find_library("AppKit"))
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]
        send = objc.objc_msgSend

        def msg(obj, sel, *args, restype=ctypes.c_void_p, argtypes=()):
            send.restype = restype
            send.argtypes = [ctypes.c_void_p, ctypes.c_void_p] + list(argtypes)
            return send(obj, objc.sel_registerName(sel.encode()), *args)

        cls = lambda n: objc.objc_getClass(n.encode())
        ns_path = msg(cls("NSString"), "stringWithUTF8String:", str(path).encode(), argtypes=[ctypes.c_char_p])
        img = msg(msg(cls("NSImage"), "alloc"), "initWithContentsOfFile:", ns_path, argtypes=[ctypes.c_void_p])
        if not img:
            return False
        app = msg(cls("NSApplication"), "sharedApplication")
        msg(app, "setApplicationIconImage:", img, argtypes=[ctypes.c_void_p])
        return True
    except Exception:
        return False
