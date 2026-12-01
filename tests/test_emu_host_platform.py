"""Emulator-host seams (core loading, C stdio flush, signal masking, child kill, helper process) with the OS mocked."""
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from romrot import platform as P  # noqa: E402
from romrot import spawn  # noqa: E402


class HostSeamTests(unittest.TestCase):
    def test_buildbot_url_per_os(self):
        for plat, frag in (("win32", "windows/x86_64"), ("darwin", "apple/osx/arm64"), ("linux", "linux/x86_64")):
            with mock.patch.object(sys, "platform", plat):
                self.assertIn(frag, P.buildbot_url())

    def test_windows_flush_uses_msvcrt(self):
        fake = mock.Mock()
        with mock.patch.object(sys, "platform", "win32"), mock.patch("ctypes.cdll", create=True) as cdll:
            cdll.msvcrt = fake
            P.flush_c_stdio()
        fake._flushall.assert_called_once_with()

    def test_mac_flush_uses_process_libc(self):
        with mock.patch.object(sys, "platform", "darwin"), mock.patch("ctypes.CDLL") as cdll:
            P.flush_c_stdio()
        cdll.assert_called_once_with(None)
        cdll.return_value.fflush.assert_called_once_with(None)

    def test_windows_load_adds_dll_directory(self):
        with mock.patch.object(sys, "platform", "win32"), mock.patch.object(os, "add_dll_directory", create=True) as add, \
                mock.patch("ctypes.CDLL") as cdll:
            P.load_library("C:/cores/x_libretro.dll")
        add.assert_called_once()
        cdll.assert_called_once()

    def test_mac_load_skips_dll_directory(self):
        with mock.patch.object(sys, "platform", "darwin"), mock.patch.object(os, "add_dll_directory", create=True) as add, \
                mock.patch("ctypes.CDLL"):
            P.load_library("/x/y_libretro.dylib")
        add.assert_not_called()

    def test_windows_does_not_touch_signal_mask(self):
        with mock.patch.object(sys, "platform", "win32"), mock.patch("signal.pthread_sigmask", create=True) as m:
            P.block_child_exit_signal()
        m.assert_not_called()

    def test_windows_kill_is_plain_kill_without_ptrace(self):
        p = mock.Mock(pid=5)
        p.poll.return_value = 1
        with mock.patch.object(sys, "platform", "win32"), mock.patch("ctypes.CDLL") as cdll:
            P.kill_process(p)
        p.kill.assert_called_once_with()
        cdll.assert_not_called()

    def test_poll_child_windows_uses_popen_poll(self):
        p = mock.Mock()
        p.poll.return_value = None
        with mock.patch.object(sys, "platform", "win32"):
            self.assertEqual(P.poll_child(p), (False, False, 0))
            p.poll.return_value = 3
            self.assertEqual(P.poll_child(p), (True, False, 3))

    def test_poll_child_real_exit_on_this_machine(self):
        if P.is_windows():
            self.skipTest("posix path")
        p = subprocess.Popen([sys.executable, "-c", "import sys; sys.exit(3)"])
        import time
        for _ in range(300):
            r = P.poll_child(p)
            if r[0]:
                break
            time.sleep(0.02)
        self.assertEqual(r, (True, False, 3))

    def test_spawn_helper_is_not_started_on_windows(self):
        with mock.patch.object(sys, "platform", "win32"), mock.patch.object(subprocess, "Popen") as popen:
            spawn.start()
        popen.assert_not_called()
        self.assertIsNone(spawn._srv)

    def test_capture_without_helper_is_plain_subprocess(self):
        out = spawn.capture([sys.executable, "-c", "print('hi')"])
        self.assertEqual(out.strip(), b"hi")


if __name__ == "__main__":
    unittest.main()
