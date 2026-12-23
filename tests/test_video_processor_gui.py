import tempfile
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from video_processor.gui import CleanerApp, MODES
from video_processor.gui_support import SettingsStore
from video_processor.tools import ToolError


class GuiTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix="video cleaner UI ")
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name).resolve()
        self.source = self.path / "source with spaces.mp4"
        self.source.write_bytes(b"source")
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(str(error))
        self.root.withdraw()
        self.store = SettingsStore(self.path / "settings" / "settings.json")
        self.runner = Mock(side_effect=self.success)
        self.app = CleanerApp(self.root, self.store, self.runner)

    def tearDown(self):
        if hasattr(self, "app"):
            if self.app.worker is not None and self.app.worker.is_alive():
                self.app.worker.join(timeout=3)
            if self.app.poll_id is not None:
                self.root.after_cancel(self.app.poll_id)
            self.root.update_idletasks()
            self.root.destroy()

    def success(self, job):
        job.destination.write_bytes(b"output")
        return {"ok": True, "original_unchanged": True, "removed_encoder_messages": [],
                "verification": {"media": {"duration": "1.0", "stream_count": 2}}}

    def prepare(self):
        self.app.input_var.set(str(self.source))
        self.app.filename_var.set("my cleaned video.mp4")

    def finish(self):
        deadline = time.monotonic() + 4
        while self.app.busy and time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.01)
        self.assertFalse(self.app.busy, "Worker did not finish")

    def test_window_constructs_with_safe_defaults(self):
        self.root.update_idletasks()
        self.assertEqual("MP4 Cleaner", self.root.title())
        self.assertFalse(self.app.busy)
        self.assertEqual(MODES[0], self.app.mode_var.get())
        self.assertEqual("disabled", str(self.app.open_button.cget("state")))
        self.assertFalse(self.store.path.exists())

    def test_generated_name_and_manual_name_preserved_on_folder_change(self):
        self.app.input_var.set(str(self.source))
        self.assertTrue(self.app.filename_var.get().startswith("cleaned_"))
        self.assertNotIn(self.source.stem, self.app.filename_var.get())
        self.assertEqual(str(self.path), self.app.folder_var.get())
        other = self.path / "other output"
        other.mkdir()
        self.app.filename_var.set("custom.mp4")
        self.app.folder_var.set(str(other))
        self.assertEqual("custom.mp4", self.app.filename_var.get())
        source = self.path / "next.mp4"
        source.touch()
        self.app.input_var.set(str(source))
        self.assertTrue(self.app.filename_var.get().startswith("cleaned_"))

    def test_folder_picker_persists_selection(self):
        with patch("video_processor.gui.filedialog.askdirectory", return_value=str(self.path)):
            self.app.browse_folder()
        self.assertEqual(self.path, self.store.load_folder())
        self.assertEqual(str(self.path), self.app.folder_var.get())

    def test_input_picker_and_remembered_folder(self):
        remembered = self.path / "remembered"
        remembered.mkdir()
        self.store.save_folder(remembered)
        other_root = tk.Toplevel(self.root)
        other_root.withdraw()
        other_app = CleanerApp(other_root, self.store, self.runner)
        try:
            with patch("video_processor.gui.filedialog.askopenfilename", return_value=str(self.source)):
                other_app.browse_input()
            self.assertEqual(str(remembered), other_app.folder_var.get())
            self.assertEqual(str(self.source), other_app.input_var.get())
        finally:
            self.root.update_idletasks()
            other_root.destroy()

    def test_background_cleanup_and_result_on_main_thread(self):
        self.prepare()
        main_thread = threading.get_ident()
        worker_threads = []
        def runner(job):
            worker_threads.append(threading.get_ident())
            return self.success(job)
        self.app.runner = runner
        self.app.start()
        self.assertTrue(self.app.busy)
        self.assertEqual("disabled", str(self.app.input_entry.cget("state")))
        self.finish()
        self.assertNotEqual([main_thread], worker_threads)
        self.assertTrue(self.app.last_output.is_file())
        self.assertIn("Output verified", self.app.status_var.get())
        self.assertEqual("normal", str(self.app.open_button.cget("state")))
        self.assertEqual("readonly", str(self.app.mode_combo.cget("state")))
        self.assertEqual(b"source", self.source.read_bytes())

    def test_tags_only_mode_and_extension_appended(self):
        self.prepare()
        self.app.filename_var.set("without extension")
        self.app.mode_var.set(MODES[1])
        self.app.start()
        self.finish()
        job = self.runner.call_args.args[0]
        self.assertTrue(job.metadata_only)
        self.assertFalse(job.overwrite)
        self.assertEqual("without extension.mp4", job.destination.name)

    def test_invalid_name_or_input_never_starts_worker(self):
        for name in ("../bad.mp4", "CON.mp4", self.source.name):
            self.prepare()
            self.app.filename_var.set(name)
            with patch("video_processor.gui.messagebox.showerror") as dialog:
                self.app.start()
            dialog.assert_called_once()
            self.assertFalse(self.app.busy)
        self.runner.assert_not_called()

    def test_overwrite_requires_confirmation(self):
        self.prepare()
        destination = self.path / self.app.filename_var.get()
        destination.write_bytes(b"keep")
        with patch("video_processor.gui.messagebox.askyesno", return_value=False):
            self.app.start()
        self.runner.assert_not_called()
        self.assertEqual(b"keep", destination.read_bytes())
        with patch("video_processor.gui.messagebox.askyesno", return_value=True):
            self.app.start()
        self.finish()
        self.assertTrue(self.runner.call_args.args[0].overwrite)

    def test_failed_verification_and_worker_error(self):
        self.prepare()
        self.app.runner = Mock(return_value={"ok": False, "verification": {"failures": ["Decode failed"]}})
        self.app.start()
        self.finish()
        self.assertIn("Verification failed", self.app.status_var.get())
        self.assertIn("Decode failed", self.app.details.get("1.0", "end"))
        self.assertIsNone(self.app.last_output)
        self.app.runner = Mock(side_effect=ToolError("Install missing dependency"))
        self.app.start()
        self.finish()
        self.assertIn("Cleaning failed", self.app.status_var.get())
        self.assertIn("Install missing dependency", self.app.details.get("1.0", "end"))
        self.assertEqual("disabled", str(self.app.open_button.cget("state")))

    def test_settings_failure_nonfatal(self):
        self.prepare()
        with patch.object(self.store, "save_folder", side_effect=PermissionError("denied")):
            self.app.start()
        self.finish()
        self.assertIn("could not be remembered", self.app.warning_var.get())
        self.assertIsNotNone(self.app.last_output)

    def test_close_and_duplicate_start_blocked_while_busy(self):
        self.prepare()
        release = threading.Event()
        def runner(job):
            release.wait(timeout=3)
            return self.success(job)
        self.app.runner = Mock(side_effect=runner)
        self.app.start()
        try:
            with patch("video_processor.gui.messagebox.showinfo") as dialog:
                self.app.close()
                dialog.assert_called_once()
            self.app.start()
            self.assertTrue(self.app.busy)
            self.assertTrue(self.root.winfo_exists())
        finally:
            release.set()
            self.finish()
        self.app.runner.assert_called_once()

    @unittest.skipUnless(hasattr(__import__("os"), "startfile"), "Windows-only folder opening")
    def test_open_folder_only_after_success(self):
        with patch("video_processor.gui.os.startfile") as launch:
            self.app.open_folder()
            launch.assert_not_called()
            self.prepare()
            self.app.start()
            self.finish()
            self.app.open_folder()
            launch.assert_called_once_with(str(self.path))


if __name__ == "__main__":
    unittest.main()
