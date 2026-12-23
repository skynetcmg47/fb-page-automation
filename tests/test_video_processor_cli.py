import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from video_processor.cli import main
from video_processor.core import finalize, output_path
from video_processor.metadata import is_technical, metadata_report
from video_processor.tools import InputError, ToolError, discover, run, winget_roots


class CliTests(unittest.TestCase):
    def invoke(self, arguments):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(arguments)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_json_argument_errors(self):
        for arguments in (["clean", "--json"], ["--json", "verify", "missing.mp4"],
                          ["clean", "in.mp4", "--output", "out.mp4", "--crop-bottom", "40", "--json"]):
            code, stdout, stderr = self.invoke(arguments)
            self.assertEqual(2, code)
            self.assertEqual(2, json.loads(stdout)["exit_code"])
            self.assertFalse(stderr)

    def test_common_options_before_or_after_subcommand(self):
        for arguments in (["--json", "inspect", "absent.mp4"], ["inspect", "absent.mp4", "--json"]):
            code, stdout, _ = self.invoke(arguments)
            self.assertEqual(2, code)
            self.assertIn("error", json.loads(stdout))

    def test_output_safety(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.mp4"
            source.write_bytes(b"original")
            alias = Path(directory) / "alias.mp4"
            os.link(source, alias)
            for target in (source, alias):
                with self.assertRaises(InputError):
                    output_path(source.resolve(), str(target), True)
            existing = Path(directory) / "exists.mp4"
            existing.write_bytes(b"keep")
            with self.assertRaises(InputError):
                output_path(source.resolve(), str(existing), False)
            self.assertEqual(existing.resolve(), output_path(source.resolve(), str(existing), True))
            with self.assertRaises(InputError):
                output_path(source.resolve(), str(existing.with_suffix(".avi")), True)

    def test_finalize_no_clobber_race(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.mp4"
            temporary = root / "temporary.mp4"
            destination = root / "destination.mp4"
            source.write_bytes(b"source")
            temporary.write_bytes(b"new")
            destination.write_bytes(b"old")
            with self.assertRaises(InputError):
                finalize(temporary, destination, source, False)
            self.assertEqual(b"old", destination.read_bytes())
            finalize(temporary, destination, source, True)
            self.assertEqual(b"new", destination.read_bytes())

    def test_symlink_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.mp4"
            source.write_bytes(b"source")
            target = Path(directory) / "link.mp4"
            try:
                target.symlink_to(source)
            except OSError:
                self.skipTest("OS does not grant symlink creation permission")
            with self.assertRaises(InputError):
                output_path(source, str(target), True)

    def test_subprocess_argument_lists(self):
        with patch("video_processor.tools.subprocess.run") as command:
            command.return_value.returncode = 0
            command.return_value.stdout = "result"
            self.assertEqual("result", run(["ffmpeg", "path with spaces & symbols.mp4"]))
            self.assertEqual(["ffmpeg", "path with spaces & symbols.mp4"], command.call_args.args[0])
            self.assertFalse(command.call_args.kwargs["shell"])

    def test_explicit_discovery_and_missing_tools(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "custom ffmpeg.exe"
            executable.touch()
            with patch("video_processor.tools.run", return_value="ffmpeg version test"):
                self.assertEqual(str(executable), discover("ffmpeg", str(executable)))
            with self.assertRaises(InputError):
                discover("ffmpeg", str(executable.with_name("missing.exe")))
        with patch("video_processor.tools.shutil.which", return_value=None), patch("video_processor.tools.winget_roots", return_value=[]):
            with self.assertRaises(ToolError):
                discover("ffmpeg")

    def test_winget_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "Gyan.FFmpeg" / "bin" / "ffmpeg.exe"
            executable.parent.mkdir(parents=True)
            executable.touch()
            with patch("video_processor.tools.shutil.which", return_value=None), \
                 patch("video_processor.tools.winget_roots", return_value=[Path(directory)]), \
                 patch("video_processor.tools.run", return_value="ffmpeg version test"):
                self.assertEqual(str(executable), discover("ffmpeg"))

    def test_broken_path_executable_falls_back_to_winget(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "ffmpeg.exe"
            executable.touch()
            with patch("video_processor.tools.shutil.which", return_value="broken-ffmpeg"), \
                 patch("video_processor.tools.winget_roots", return_value=[Path(directory)]), \
                 patch("video_processor.tools.run", side_effect=[ToolError("not usable"), "ffmpeg version test"]):
                self.assertEqual(str(executable), discover("ffmpeg"))

    def test_winget_roots_without_localappdata(self):
        with patch.dict(os.environ, {"ProgramFiles": "C:/Program Files"}, clear=True):
            roots = winget_roots()
            self.assertEqual(Path("C:/Program Files/WinGet/Links"), roots[0])

    def test_tag_classification(self):
        self.assertTrue(is_technical("encoder", "Lavf62.12.101", "format"))
        self.assertFalse(is_technical("encoder", "MyCreatorVersion", "format"))
        self.assertFalse(is_technical("handler_name", "Creator ID", "stream"))
        report = metadata_report({"streams": [], "format": {"tags": {"AIGC": "id", "comment": "id"}}})
        self.assertEqual(2, len(report["identifying_or_unknown_tags"]))


if __name__ == "__main__":
    unittest.main()
