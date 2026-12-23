import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from video_processor import launcher


@unittest.skipUnless(os.name == "nt", "Windows launcher")
class LauncherTests(unittest.TestCase):
    def invoke(self, arguments):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", ["launcher", *arguments]), \
             contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = launcher.main()
        return code, stdout.getvalue(), stderr.getvalue()

    def test_preflight_check_does_not_launch(self):
        with patch("video_processor.launcher.subprocess.Popen") as process:
            code, stdout, stderr = self.invoke(["--check"])
        self.assertEqual(0, code, stderr)
        self.assertIn("Startup check passed", stdout)
        process.assert_not_called()

    def test_windowed_launch_uses_argument_list(self):
        with patch("video_processor.launcher.subprocess.Popen") as process:
            code, _, stderr = self.invoke([])
        self.assertEqual(0, code, stderr)
        arguments = process.call_args.args[0]
        self.assertEqual(str(Path(sys.executable).with_name("pythonw.exe")), arguments[0])
        self.assertEqual(["-m", "video_processor.gui"], arguments[1:])
        self.assertEqual(subprocess.CREATE_NO_WINDOW, process.call_args.kwargs["creationflags"])
        self.assertNotIn("shell", process.call_args.kwargs)

    def test_startup_failure_has_instructions(self):
        with patch.object(sys, "version_info", (3, 10, 0)):
            code, _, stderr = self.invoke(["--check"])
        self.assertEqual(1, code)
        self.assertIn("Python 3.11", stderr)
        self.assertIn("pip install", stderr)

    def test_batch_launcher_from_other_directory_and_path_with_spaces(self):
        repo = Path(__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory(prefix="video cleaner launcher ") as directory:
            root = Path(directory)
            copied = root / "repo with spaces and symbols"
            copied.mkdir()
            shutil.copytree(repo / "video_processor", copied / "video_processor", ignore=shutil.ignore_patterns("__pycache__"))
            script = copied / "Open Video Cleaner.cmd"
            shutil.copy2(repo / script.name, script)
            cwd = root / "unrelated cwd"
            cwd.mkdir()
            result = subprocess.run(
                ["cmd.exe", "/d", "/c", str(script), "--check"], cwd=cwd,
                stdin=subprocess.DEVNULL, capture_output=True, text=True, shell=False,
                timeout=30, creationflags=subprocess.CREATE_NO_WINDOW,
            )
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            self.assertIn("Startup check passed", result.stdout)


if __name__ == "__main__":
    unittest.main()
