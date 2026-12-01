"""The no-emulator path (converters, corruption, recipes, presets, provenance) must not depend on POSIX-only things.
These tests pretend to be Windows: ffmpeg lookup, bundled bin/, fonts, path-separator handling, UTF-8 text files."""
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from romrot import corrupt, platform, sanitize  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
STATIC = ("corrupt presets prov fromart factory gbvideo gbavideo gbatiles gbctiles nesart mdart synesthesia "
          "batch sanitize onebyte mash graffiti becoming anyfile ps1mesh generations hunt frames formats gallery label").split()


class WindowsFfmpegLookup(unittest.TestCase):
    def test_bundled_exe_found_when_not_on_path(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "bin").mkdir()
            exe = Path(td) / "bin" / "ffmpeg.exe"
            exe.write_bytes(b"x")
            with mock.patch.object(sys, "platform", "win32"), mock.patch.object(sys, "_MEIPASS", td, create=True), \
                    mock.patch("shutil.which", return_value=None):
                self.assertEqual(platform.ffmpeg_name(), "ffmpeg.exe")
                self.assertEqual(platform.which_ffmpeg(), str(exe))
                self.assertEqual(platform.find_ffmpeg(), str(exe))

    def test_path_copy_wins_over_bundled(self):
        with mock.patch.object(sys, "platform", "win32"), mock.patch("shutil.which", return_value="C:/tools/ffmpeg.exe"):
            self.assertEqual(platform.which_ffmpeg(), "C:/tools/ffmpeg.exe")

    def test_program_files_spot_searched(self):
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / "ffmpeg" / "bin" / "ffmpeg.exe"
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"x")
            with mock.patch.object(sys, "platform", "win32"), mock.patch.dict(os.environ, {"ProgramFiles": td}), \
                    mock.patch("shutil.which", return_value=None), mock.patch.object(platform, "bundled_ffmpeg", return_value=None):
                self.assertEqual(platform.find_ffmpeg(), str(exe))

    def test_mac_name_unchanged(self):
        with mock.patch.object(sys, "platform", "darwin"):
            self.assertEqual(platform.ffmpeg_name(), "ffmpeg")

    def test_label_fonts_per_platform(self):
        with mock.patch.object(sys, "platform", "win32"), mock.patch.dict(os.environ, {"WINDIR": "D:/Win"}):
            fonts = platform.mono_fonts()
        self.assertTrue(fonts[0].replace("\\", "/").endswith("Fonts/consola.ttf"))
        with mock.patch.object(sys, "platform", "darwin"):
            self.assertIn("/System/Library/Fonts/Menlo.ttc", platform.mono_fonts())


class PathSeparators(unittest.TestCase):
    def test_stash_name_rejects_both_separators(self):
        for bad in ("a\\b", "a/b", ".hidden", ""):
            with self.assertRaises(ValueError):
                sanitize._entry_dir("root", bad)


class Utf8TextFiles(unittest.TestCase):
    def test_recipe_text_is_utf8_even_when_the_locale_default_is_not(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "r.json"
            rec = {"note": "glitch \u2603 \u30c6\u30b9\u30c8", "seed": 1}
            real = Path.write_text

            def strict(self, data, encoding=None, errors=None):
                return real(self, data, encoding=encoding or "cp1252", errors=errors)
            with mock.patch.object(Path, "write_text", strict):
                corrupt.save_recipe(p, rec)
            self.assertEqual(json.loads(p.read_bytes().decode("utf-8"))["note"], rec["note"])


class StaticPathHasNoPosixOnlyCalls(unittest.TestCase):
    BAD = re.compile(r"os\.(fork|getuid|chmod|chown|killpg|setsid|mkfifo|symlink)\b|\bfcntl\b|\bosascript\b|\"open\", \"-R\"|"
                     r"/opt/homebrew|/Users/|~/Library|ctypes\.CDLL\(None\)|tempfile\.mktemp\(|\.dylib")

    def test_no_posix_only_calls_in_static_modules(self):
        hits = []
        for name in STATIC:
            src = (ROOT / "romrot" / (name + ".py")).read_text(encoding="utf-8")
            for n, line in enumerate(src.splitlines(), 1):
                if not line.lstrip().startswith("#") and self.BAD.search(line):
                    hits.append("%s.py:%d: %s" % (name, n, line.strip()))
        self.assertEqual(hits, [])

    def test_text_file_reads_and_writes_name_their_encoding(self):
        hits = []
        for name in STATIC:
            src = (ROOT / "romrot" / (name + ".py")).read_text(encoding="utf-8")
            for m in re.finditer(r"\.(read_text|write_text)\(", src):
                depth, i = 1, m.end()
                while depth and i < len(src):
                    depth += {"(": 1, ")": -1}.get(src[i], 0)
                    i += 1
                if "encoding" not in src[m.start():i]:
                    hits.append("%s.py:%d" % (name, src.count("\n", 0, m.start()) + 1))
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()
