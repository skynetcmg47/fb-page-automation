import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from video_processor.cli import main
from video_processor.core import clean_file, digest, selected_streams
from video_processor.h264 import build_sei, nals, parse_sei
from video_processor.packets import inventory, require_av
from video_processor.tools import InputError, ToolError, Tools, run
from video_processor.verification import verify_file


class IntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.tools = Tools.resolve(None, None)
        except ToolError as error:
            raise unittest.SkipTest(str(error)) from error
        cls.folder = tempfile.TemporaryDirectory(prefix="video processor fixtures ")
        cls.root = Path(cls.folder.name)
        cls.source = cls.root / "tagged source & spaces.mp4"
        run([
            cls.tools.ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-n",
            "-f", "lavfi", "-i", "testsrc2=size=96x64:rate=12:duration=1",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=1",
            "-map", "0:v", "-map", "1:a", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-metadata", 'AIGC={"ProduceID":"fixture-id"}',
            "-metadata", "comment=fixture-video-id", "-metadata", 'information={"com.bytedance.info":"{}"}',
            "-metadata:s:v", "handler_name=Creator handler", "-metadata:s:a", "language=eng",
            "-movflags", "+faststart+use_metadata_tags", str(cls.source),
        ])

    @classmethod
    def tearDownClass(cls):
        cls.folder.cleanup()

    def workspace(self):
        return tempfile.TemporaryDirectory(prefix="video processor test ")

    def invoke(self, arguments):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(arguments)
        self.assertFalse(stderr.getvalue())
        return code, json.loads(stdout.getvalue())

    def test_metadata_only_packets_unchanged(self):
        with self.workspace() as directory:
            destination = Path(directory) / "tags clean.mp4"
            before = digest(self.source)
            report = clean_file(self.source, destination, self.tools, True, False, False)
            self.assertTrue(report["ok"], report["verification"]["failures"])
            self.assertTrue(report["packet_audit"]["ok"])
            self.assertEqual([], report["verification"]["metadata"]["identifying_or_unknown_tags"])
            self.assertEqual(before, digest(self.source))
            self.assertEqual(self.tools.packets(self.source), self.tools.packets(destination))
            self.assertTrue(report["verification"]["decode"]["ok"])

    def test_tags_only_without_pyav(self):
        with self.workspace() as directory, patch("video_processor.packets.require_av", side_effect=ToolError("PyAV unavailable")):
            destination = Path(directory) / "no pyav.mp4"
            report = clean_file(self.source, destination, self.tools, True, False, False)
            self.assertTrue(report["ok"], report["verification"]["failures"])
            self.assertFalse(report["verification"]["sei"]["checked"])

    def test_selective_cleanup_and_decoded_picture_identity(self):
        try:
            require_av()
        except ToolError as error:
            self.skipTest(str(error))
        with self.workspace() as directory:
            destination = Path(directory) / "sei clean.mp4"
            self.assertGreater(inventory(self.source)["encoder_message_count"], 0)
            report = clean_file(self.source, destination, self.tools, False, False, False)
            self.assertTrue(report["ok"], report["verification"]["failures"])
            self.assertGreater(len(report["removed_encoder_messages"]), 0)
            self.assertEqual(0, inventory(destination)["encoder_message_count"])
            hashes = []
            for path in (self.source, destination):
                hashes.append(run([
                    self.tools.ffmpeg, "-hide_banner", "-nostdin", "-v", "error",
                    "-i", str(path), "-map", "0:v", "-f", "framemd5", "-",
                ]))
            self.assertEqual(hashes[0], hashes[1])
            self.assertEqual(self.tools.packets(self.source)[1], self.tools.packets(destination)[1])
            audio = [run([self.tools.ffmpeg, '-v', 'error', '-i', str(path),
                          '-map', '0:a', '-f', 'hash', '-hash', 'sha256', '-'])
                     for path in (self.source, destination)]
            self.assertEqual(audio[0], audio[1])

    def test_unknown_and_other_sei_survive(self):
        try:
            av = require_av()
        except ToolError as error:
            self.skipTest(str(error))
        with self.workspace() as directory:
            root = Path(directory)
            injected = root / "unknown user data.mp4"
            unknown = bytes(range(16)) + b"unknown-identifier\x00\x00\x01"
            extra = build_sei([(5, unknown), (4, b"\xb5\x00\x31GA94\x03\x40\xff")])
            with av.open(str(self.source)) as incoming, av.open(str(injected), "w", format="mp4") as outgoing:
                mapping = {stream.index: outgoing.add_stream_from_template(stream) for stream in incoming.streams}
                done = False
                for packet in incoming.demux():
                    if not packet.size:
                        continue
                    index = packet.stream.index
                    if packet.stream.type == "video" and not done:
                        data = bytes(packet)
                        units = list(nals(data, 4))
                        position = next(ordinal for ordinal, nal in enumerate(units) if nal[0] & 31 == 6)
                        mixed = build_sei(parse_sei(units[position]) + parse_sei(extra))
                        units[position] = mixed
                        replacement = av.Packet(b"".join(len(nal).to_bytes(4, "big") + nal for nal in units))
                        replacement.pts, replacement.dts = packet.pts, packet.dts
                        replacement.duration, replacement.time_base = packet.duration, packet.time_base
                        replacement.is_keyframe = packet.is_keyframe
                        packet = replacement
                        done = True
                    packet.stream = mapping[index]
                    outgoing.mux(packet)
            original_inventory = inventory(injected)
            destination = root / "unknown preserved.mp4"
            report = clean_file(injected, destination, self.tools, False, False, False)
            self.assertTrue(report["ok"], report["verification"]["failures"])
            result = inventory(destination)
            self.assertEqual(1, result["unknown_message_count"])
            self.assertEqual(original_inventory["other_sei_message_counts"], result["other_sei_message_counts"])
            expected = [item["sha256"] for item in original_inventory["user_data"] if not item["encoder_signature"]]
            self.assertEqual(expected, [item["sha256"] for item in result["user_data"]])

    def test_chapters_removed(self):
        with self.workspace() as directory:
            root = Path(directory)
            chapters = root / "chapters.txt"
            chapters.write_text(";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=1000\ntitle=Private source title\n", encoding="ascii")
            source = root / "chapter source.mp4"
            run([
                self.tools.ffmpeg, "-v", "error", "-nostdin", "-n", "-i", str(self.source),
                "-i", str(chapters), "-map", "0", "-map_metadata", "0", "-map_chapters", "1",
                "-c", "copy", "-movflags", "use_metadata_tags", str(source),
            ])
            self.assertTrue(self.tools.probe(source)["chapters"])
            for metadata_only in (True, False):
                if not metadata_only:
                    try:
                        require_av()
                    except ToolError:
                        continue
                destination = root / f"chapter clean {metadata_only}.mp4"
                report = clean_file(source, destination, self.tools, metadata_only, False, False)
                self.assertTrue(report["ok"], report["verification"]["failures"])
                self.assertEqual([], self.tools.probe(destination)["chapters"])
                self.assertEqual(2, len(self.tools.probe(destination)["streams"]))

    def test_dry_run_json_writes_nothing(self):
        with self.workspace() as directory:
            destination = Path(directory) / "dry output.mp4"
            code, report = self.invoke([
                "clean", str(self.source), "--output", str(destination), "--metadata-only", "--dry-run", "--json",
            ])
            self.assertEqual(0, code)
            self.assertFalse(report["verification"]["checked"])
            self.assertEqual([], list(Path(directory).iterdir()))
            self.assertIn("copy", report["ffmpeg_arguments"])

    def test_verify_original_fails_and_reports_decode(self):
        code, report = self.invoke(["verify", str(self.source), "--json"])
        self.assertEqual(1, code)
        self.assertFalse(report["ok"])
        self.assertTrue(report["decode"]["checked"])
        self.assertTrue(report["metadata"]["identifying_or_unknown_tags"])

    def test_existing_output_and_explicit_tools(self):
        with self.workspace() as directory:
            destination = Path(directory) / "existing.mp4"
            destination.write_bytes(b"keep")
            arguments = ["clean", str(self.source), "--output", str(destination), "--metadata-only", "--json",
                         "--ffmpeg", self.tools.ffmpeg, "--ffprobe", self.tools.ffprobe]
            code, _ = self.invoke(arguments)
            self.assertEqual(2, code)
            self.assertEqual(b"keep", destination.read_bytes())
            code, report = self.invoke([*arguments, "--overwrite"])
            self.assertEqual(0, code, report)
            self.assertNotEqual(b"keep", destination.read_bytes())

    def test_failed_verification_keeps_existing_output_and_cleans_temporary(self):
        with self.workspace() as directory:
            destination = Path(directory) / "existing.mp4"
            destination.write_bytes(b"keep")
            fake = {"ok": False, "failures": ["Injected decode failure"], "decode": {"ok": False}}
            with patch("video_processor.core.verify_file", return_value=fake):
                report = clean_file(self.source, destination, self.tools, True, True, False)
            self.assertFalse(report["ok"])
            self.assertEqual(b"keep", destination.read_bytes())
            self.assertEqual([destination], list(Path(directory).iterdir()))

    def test_decode_error_reports_nonzero(self):
        with self.workspace() as directory:
            corrupt = Path(directory) / "corrupt.mp4"
            corrupt.write_bytes(b"not an MP4")
            decode = self.tools.decode(corrupt)
            self.assertFalse(decode["ok"])
            self.assertTrue(decode["errors"])
            code, report = self.invoke(["verify", str(corrupt), "--json"])
            self.assertEqual(1, code)
            self.assertIn("error", report)

    def test_damaged_video_keeps_media_report(self):
        with self.workspace() as directory:
            root = Path(directory)
            source = root / "valid metadata.mp4"
            report = clean_file(self.source, source, self.tools, True, False, False)
            self.assertTrue(report["ok"], report["verification"]["failures"])
            positions = json.loads(run([
                self.tools.ffprobe, "-v", "error", "-select_streams", "v:0", "-show_packets",
                "-show_entries", "packet=pos,size", "-of", "json", str(source),
            ]))["packets"]
            damaged = root / "damaged video.mp4"
            data = bytearray(source.read_bytes())
            packet = positions[0]
            start = int(packet["pos"])
            end = start + int(packet["size"])
            data[start:end] = b"\x00" * (end - start)
            damaged.write_bytes(data)
            result = verify_file(damaged, self.tools, True)
            self.assertFalse(result["ok"])
            self.assertFalse(result["decode"]["ok"])
            self.assertTrue(result["decode"]["errors"])
            self.assertEqual(2, result["media"]["stream_count"])

    def test_subprocess_failure_keeps_output_and_cleans_temporary(self):
        with self.workspace() as directory:
            destination = Path(directory) / "existing.mp4"
            destination.write_bytes(b"keep")
            with patch("video_processor.core.run", side_effect=ToolError("Injected FFmpeg failure")):
                with self.assertRaises(ToolError):
                    clean_file(self.source, destination, self.tools, True, True, False)
            self.assertEqual(b"keep", destination.read_bytes())
            self.assertEqual([destination], list(Path(directory).iterdir()))

    def test_original_change_prevents_finalization(self):
        with self.workspace() as directory:
            destination = Path(directory) / "must not exist.mp4"
            with patch("video_processor.core.digest", side_effect=["before", "after"]):
                report = clean_file(self.source, destination, self.tools, True, False, False)
            self.assertFalse(report["ok"])
            self.assertFalse(report["original_unchanged"])
            self.assertFalse(destination.exists())
            self.assertEqual([], list(Path(directory).iterdir()))

    def test_unsupported_streams_are_not_silently_dropped(self):
        probe = {"format": {"format_name": "mov,mp4"}, "streams": [
            {"index": 0, "codec_type": "subtitle", "codec_name": "mov_text"},
        ]}
        with self.assertRaises(InputError):
            selected_streams(probe, True)


if __name__ == "__main__":
    unittest.main()
