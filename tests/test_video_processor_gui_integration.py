import os
import shutil
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path

from video_processor.core import digest
from video_processor.gui import CleanerApp, MODES
from video_processor.gui_support import SettingsStore, execute_job
from video_processor.packets import require_av
from video_processor.tools import ToolError, Tools, run


class GuiIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix="video cleaner UI integration ")
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name)
        try:
            self.tools = Tools.resolve(None, None)
            require_av()
        except ToolError as error:
            self.skipTest(str(error))
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(str(error))
        self.root.withdraw()
        self.reports = []
        def runner(job):
            report = execute_job(job)
            self.reports.append(report)
            return report
        self.app = CleanerApp(self.root, SettingsStore(self.path / "settings.json"), runner)

    def tearDown(self):
        if hasattr(self, "app"):
            if self.app.worker is not None and self.app.worker.is_alive():
                self.app.worker.join(timeout=60)
            if self.app.poll_id is not None:
                self.root.after_cancel(self.app.poll_id)
            self.root.update_idletasks()
            self.root.destroy()

    def clean_through_form(self, source, filename, mode):
        self.app.input_var.set(str(source))
        self.app.folder_var.set(str(self.path))
        self.app.filename_var.set(filename)
        self.app.mode_var.set(mode)
        self.app.start()
        deadline = time.monotonic() + 60
        while self.app.busy and time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.01)
        self.assertFalse(self.app.busy, "GUI cleanup timed out")
        self.assertIsNotNone(self.app.last_output, self.app.details.get("1.0", "end"))
        report = self.reports[-1]
        self.assertTrue(report["ok"], report["verification"]["failures"])
        self.assertTrue(report["verification"]["decode"]["ok"])
        self.assertTrue(report["packet_audit"]["ok"])
        return report

    def test_both_modes_with_temporary_fixture(self):
        source = self.path / "source video.mp4"
        run([
            self.tools.ffmpeg, "-v", "error", "-nostdin", "-n", "-f", "lavfi", "-i",
            "testsrc2=size=96x64:rate=12:duration=1", "-f", "lavfi", "-i",
            "sine=frequency=440:duration=1", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-metadata", "comment=private identifier", str(source),
        ])
        before = digest(source)
        for mode in MODES:
            with self.subTest(mode=mode):
                report = self.clean_through_form(source, f"clean {mode.replace('+', 'and')}.mp4", mode)
                self.assertEqual(before, digest(source))
                self.assertEqual([], report["verification"]["metadata"]["identifying_or_unknown_tags"])

    @unittest.skipUnless(os.environ.get("VIDEO_PROCESSOR_REFERENCE"), "Set VIDEO_PROCESSOR_REFERENCE for reference UI validation")
    def test_reference_copy_through_form(self):
        reference = Path(os.environ["VIDEO_PROCESSOR_REFERENCE"])
        original = digest(reference)
        try:
            source = self.path / "reference copy.mp4"
            shutil.copy2(reference, source)
            report = self.clean_through_form(source, "reference UI clean.mp4", MODES[0])
            self.assertGreater(len(report["removed_encoder_messages"]), 0)
            self.assertEqual(0, report["verification"]["sei"]["encoder_message_count"])
            self.assertEqual(original, digest(source))
        finally:
            self.assertEqual(original, digest(reference))


if __name__ == "__main__":
    unittest.main()
