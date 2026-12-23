import os
import shutil
import tempfile
import unittest
from pathlib import Path

from video_processor.core import clean_file, digest
from video_processor.packets import require_av
from video_processor.tools import Tools, run


@unittest.skipUnless(os.environ.get("VIDEO_PROCESSOR_REFERENCE"), "Set VIDEO_PROCESSOR_REFERENCE for opt-in reference validation")
class ReferenceTests(unittest.TestCase):
    def test_reference_copies_only(self):
        reference = Path(os.environ["VIDEO_PROCESSOR_REFERENCE"]).resolve(strict=True)
        tools = Tools.resolve(None, None)
        require_av()
        original_hash = digest(reference)
        try:
            with tempfile.TemporaryDirectory(prefix="video processor reference ") as directory:
                root = Path(directory)
                source = root / "reference copy.mp4"
                shutil.copy2(reference, source)
                original_probe = tools.probe(source)
                original_frames = run([
                    tools.ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-i", str(source),
                    "-map", "0:v", "-f", "framemd5", "-",
                ])
                for metadata_only in (True, False):
                    with self.subTest(metadata_only=metadata_only):
                        destination = root / f"reference clean {metadata_only}.mp4"
                        report = clean_file(source, destination, tools, metadata_only, False, False)
                        self.assertTrue(report["ok"], report["verification"]["failures"])
                        self.assertEqual([], report["verification"]["metadata"]["identifying_or_unknown_tags"])
                        self.assertTrue(report["verification"]["decode"]["ok"])
                        self.assertTrue(report["packet_audit"]["ok"])
                        self.assertEqual(original_hash, digest(source))
                        if metadata_only:
                            self.assertEqual(tools.packets(source), tools.packets(destination))
                        else:
                            self.assertGreater(len(report["removed_encoder_messages"]), 0)
                            self.assertEqual(0, report["verification"]["sei"]["encoder_message_count"])
                        target_probe = tools.probe(destination)
                        for original, target in zip(original_probe["streams"], target_probe["streams"]):
                            self.assertEqual(original.get("width"), target.get("width"))
                            self.assertEqual(original.get("height"), target.get("height"))
                        result_frames = run([
                            tools.ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-i", str(destination),
                            "-map", "0:v", "-f", "framemd5", "-",
                        ])
                        self.assertEqual(original_frames, result_frames)
        finally:
            self.assertEqual(original_hash, digest(reference), "Reference file changed")


if __name__ == "__main__":
    unittest.main()
