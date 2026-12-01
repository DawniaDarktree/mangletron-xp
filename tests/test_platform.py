"""romrot.platform: both platform branches, with sys.platform mocked."""
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from romrot import platform as P  # noqa: E402


class PlatformTests(unittest.TestCase):
    def test_mac_values(self):
        with mock.patch.object(sys, "platform", "darwin"):
            self.assertTrue(P.is_mac() and not P.is_windows())
            self.assertEqual(P.core_filename("fceumm"), "fceumm_libretro.dylib")
            self.assertEqual(P.user_data_dir(), Path.home() / "Library" / "Application Support" / "Mangletron XP")
            self.assertEqual(P.user_video_dir(), Path.home() / "Movies" / "Mangletron XP")
            self.assertEqual(P.ffmpeg_missing_message(), "ffmpeg not found (brew install ffmpeg)")

    def test_windows_values(self):
        with mock.patch.object(sys, "platform", "win32"), mock.patch.dict("os.environ", {"APPDATA": "C:/Roaming"}):
            self.assertTrue(P.is_windows() and not P.is_mac())
            self.assertEqual(P.core_filename("fceumm"), "fceumm_libretro.dll")
            self.assertEqual(P.user_data_dir(), Path("C:/Roaming") / "Mangletron XP")
            self.assertEqual(P.user_video_dir(), Path.home() / "Videos" / "Mangletron XP")
            self.assertNotIn("brew", P.ffmpeg_missing_message())

    def test_pick_file_mac_uses_osascript(self):
        done = subprocess.CompletedProcess([], 0, stdout="/a/b.nes\n")
        with mock.patch.object(sys, "platform", "darwin"), mock.patch("subprocess.run", return_value=done) as run:
            self.assertEqual(P.pick_file("x"), "/a/b.nes")
            self.assertEqual(run.call_args[0][0][0], "osascript")

    def test_reveal_branches(self):
        with mock.patch("subprocess.Popen") as pop:
            with mock.patch.object(sys, "platform", "darwin"):
                P.reveal(__file__, "/rec")
                self.assertEqual(pop.call_args[0][0], ["open", "-R", __file__])
                P.reveal("/missing/x.mp4", "/rec")
                self.assertEqual(pop.call_args[0][0], ["open", "/rec"])
            with mock.patch.object(sys, "platform", "win32"):
                P.reveal(__file__, "/rec")
                self.assertEqual(pop.call_args[0][0], ["explorer", "/select,%s" % __file__])
                P.reveal("/missing/x.mp4", "/rec")
                self.assertEqual(pop.call_args[0][0], ["explorer", "/rec"])

    def test_notify_mac_only_calls_osascript(self):
        with mock.patch("subprocess.run") as run:
            with mock.patch.object(sys, "platform", "win32"):
                P.notify("hi")
                run.assert_not_called()
            with mock.patch.object(sys, "platform", "darwin"):
                P.notify('say "hi"')
                self.assertIn("say 'hi'", run.call_args[0][0][2])

    def test_pick_file_windows_runs_tk_in_a_child_process(self):
        done = subprocess.CompletedProcess([], 0, stdout="C:\\art\\a.png\n")
        with mock.patch.object(sys, "platform", "win32"), mock.patch("subprocess.run", return_value=done) as run:
            self.assertEqual(P.pick_file("x"), "C:\\art\\a.png")
            self.assertEqual(run.call_args[0][0][0], sys.executable)
            self.assertIn("askopenfilename", run.call_args[0][0][2])

    def test_pick_file_windows_cancel_and_frozen(self):
        done = subprocess.CompletedProcess([], 0, stdout="\n")
        with mock.patch.object(sys, "platform", "win32"), mock.patch("subprocess.run", return_value=done), \
                mock.patch.object(P, "_pick_file_windows", return_value=None):
            self.assertIsNone(P.pick_file("x"))
        with mock.patch.object(sys, "platform", "linux"), mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch("subprocess.run") as run:
            self.assertIsNone(P.pick_file("x"))
            run.assert_not_called()

    def test_pick_file_windows_falls_back_when_child_fails(self):
        with mock.patch.object(sys, "platform", "win32"), mock.patch.object(P, "_pick_file_tk", return_value=None):
            self.assertIsNone(P.pick_file("x"))  # no ctypes.windll here: ends as None, not a crash

    def test_notify_windows_prints_a_console_line(self):
        with mock.patch.object(sys, "platform", "win32"), mock.patch("builtins.print") as pr:
            P.notify("hi")
            self.assertIn("hi", pr.call_args[0][0])

    def test_find_ffmpeg_prefers_path(self):
        with mock.patch("shutil.which", return_value=__file__):
            self.assertEqual(P.find_ffmpeg(), __file__)


if __name__ == "__main__":
    unittest.main()
