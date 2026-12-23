import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from video_processor.gui_support import (
    CleanJob, SettingsStore, execute_job, existing_folder,
    generated_filename, settings_path, validate_filename,
)
from video_processor.tools import InputError, process_options, run


class GuiSupportTests(unittest.TestCase):
    def test_timestamp_filename_and_collisions(self):
        now = datetime(2026, 12, 20, 19, 30)
        self.assertEqual("cleaned_20261220_193000.mp4", generated_filename(None, now))
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "cleaned_20261220_193000.mp4").touch()
            (folder / "cleaned_20261220_193000_2.mp4").mkdir()
            self.assertEqual("cleaned_20261220_193000_3.mp4", generated_filename(folder, now))

    def test_filename_validation(self):
        self.assertEqual("My video.mp4", validate_filename("My video"))
        self.assertEqual("My video.MP4", validate_filename("My video.MP4"))
        for value in ("", " ", ".mp4", "..", "file.", "file ", "../file.mp4", "folder\\file.mp4",
                      "C:\\file.mp4", "file:stream.mp4", "file?.mp4", "file\n.mp4", "file.mov",
                      "CON.mp4", "nul.mp4", "LPT1.mp4", "com9", "CON .mp4", "a" * 256):
            with self.subTest(value=value), self.assertRaises(InputError):
                validate_filename(value)

    def test_settings_roundtrip_only_folder_persisted(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = SettingsStore(root / "settings" / "settings.json")
            self.assertIsNone(store.load_folder())
            store.save_folder(root)
            self.assertEqual(root.resolve(), store.load_folder())
            settings = json.loads(store.path.read_text(encoding="utf-8"))
            self.assertEqual({"version", "output_folder"}, set(settings))
            self.assertEqual([store.path], list(store.path.parent.iterdir()))

    def test_bad_or_unavailable_settings_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = SettingsStore(root / "settings.json")
            for value in ("not json", "[]", "null", '{"output_folder": 9}', '{"output_folder": ""}',
                          json.dumps({"output_folder": str(root / "missing")})):
                with self.subTest(value=value):
                    store.path.write_text(value, encoding="utf-8")
                    self.assertIsNone(store.load_folder())
            with patch.object(Path, "read_text", side_effect=PermissionError("denied")):
                self.assertIsNone(store.load_folder())

    def test_failed_atomic_save_keeps_previous_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = SettingsStore(root / "settings.json")
            store.save_folder(root)
            original = store.path.read_bytes()
            with patch("video_processor.gui_support.os.replace", side_effect=PermissionError("denied")):
                with self.assertRaises(PermissionError):
                    store.save_folder(root)
            self.assertEqual(original, store.path.read_bytes())
            self.assertEqual([store.path], list(root.iterdir()))

    def test_settings_location(self):
        with patch.dict(os.environ, {"LOCALAPPDATA": "C:/Local App Data"}, clear=True):
            self.assertEqual(Path("C:/Local App Data/VideoProcessor/settings.json"), settings_path())
        with patch.dict(os.environ, {}, clear=True), patch.object(Path, "home", return_value=Path("C:/Home")):
            self.assertEqual(Path("C:/Home/.video-processor/settings.json"), settings_path())

    def test_existing_folder(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(Path(directory).resolve(), existing_folder(directory))
            file = Path(directory) / "file.mp4"
            file.touch()
            for value in ("", str(file), str(file / "missing")):
                with self.subTest(value=value), self.assertRaises((OSError, ValueError)):
                    existing_folder(value)

    def test_job_reuses_cleanup_engine(self):
        job = CleanJob(Path("input.mp4"), Path("output.mp4"), True, True)
        with patch("video_processor.gui_support.Tools.resolve", return_value="tools"), \
             patch("video_processor.gui_support.clean_file", return_value={"ok": True}) as clean:
            self.assertEqual({"ok": True}, execute_job(job))
            clean.assert_called_once_with(job.source, job.destination, "tools", True, True, False)

    @unittest.skipUnless(os.name == "nt", "Windows-only process flags")
    def test_hidden_subprocesses(self):
        import subprocess
        self.assertEqual({"creationflags": subprocess.CREATE_NO_WINDOW}, process_options())
        with patch("video_processor.tools.subprocess.run") as process:
            process.return_value.returncode = 0
            process.return_value.stdout = "ok"
            self.assertEqual("ok", run(["ffmpeg", "-version"]))
            self.assertEqual(subprocess.CREATE_NO_WINDOW, process.call_args.kwargs["creationflags"])


if __name__ == "__main__":
    unittest.main()
