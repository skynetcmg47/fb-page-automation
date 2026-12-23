import unittest

from video_processor.h264 import (
    BitstreamError, ENCODER_UUID, REFERENCE_ENCODER, avcc_length_size,
    build_sei, encoder_match, escape, nals, parse_sei, transform_packet, unescape,
)


def frame(nal: bytes, length_size: int = 4) -> bytes:
    return len(nal).to_bytes(length_size, "big") + nal


class H264Tests(unittest.TestCase):
    def setUp(self):
        self.encoder = ENCODER_UUID + REFERENCE_ENCODER
        self.unknown = bytes(range(16)) + b"unknown identifier"

    def test_encoder_requires_uuid_and_signature(self):
        self.assertIsNotNone(encoder_match(self.encoder))
        self.assertIsNone(encoder_match(b"x" * 16 + REFERENCE_ENCODER))
        self.assertIsNone(encoder_match(ENCODER_UUID + b"creator secret"))
        self.assertIsNone(encoder_match(ENCODER_UUID + b"x264 - core fake"))

    def test_mixed_messages_preserved(self):
        kept = [(1, b"\x00\x00\x01"), (5, self.unknown), (4, b"caption data")]
        source = build_sei([kept[0], (5, self.encoder), *kept[1:]])
        picture = b"\x65\x01\x02\x03"
        result, removed = transform_packet(frame(source) + frame(picture), 4)
        units = list(nals(result, 4))
        self.assertEqual(kept, parse_sei(units[0]))
        self.assertEqual(picture, units[1])
        self.assertEqual(1, len(removed))

    def test_unknown_nal_bytes_unchanged(self):
        source = frame(build_sei([(5, self.unknown), (137, b"HDR metadata")]))
        self.assertEqual((source, []), transform_packet(source, 4))

    def test_same_uuid_unknown_text_is_preserved(self):
        source = frame(build_sei([(5, ENCODER_UUID + b"unrecognized version")]))
        self.assertEqual((source, []), transform_packet(source, 4))

    def test_encoder_only_nal_removed_not_picture(self):
        picture = frame(b"\x65\x01\x02")
        source = frame(build_sei([(5, self.encoder)])) + picture
        result, removed = transform_packet(source, 4)
        self.assertEqual(picture, result)
        self.assertEqual(1, len(removed))

    def test_extended_sizes_and_types(self):
        messages = [(510, b"\x00\x00\x02" * 300), (5, self.encoder)]
        self.assertEqual(messages, parse_sei(build_sei(messages)))
        result, _ = transform_packet(frame(build_sei(messages)), 4)
        self.assertEqual(messages[:1], parse_sei(next(nals(result, 4))))

    def test_emulation_prevention_round_trip(self):
        data = b"\x00\x00\x00\x01\x00\x00\x02\x00\x00\x03\x00\x00\x03\x01"
        self.assertEqual(data, unescape(escape(data)))
        for malformed in (b"\x00\x00\x03", b"\x00\x00\x03\x04"):
            with self.assertRaises(BitstreamError):
                unescape(malformed)

    def test_malformed_inputs_fail(self):
        for malformed in (b"\x06", b"\x06\x05\xff", b"\x06\x05\x20short\x80", b"\x06\x05\x01a\x80"):
            with self.subTest(malformed=malformed), self.assertRaises(BitstreamError):
                parse_sei(malformed)
        for malformed in (b"\x00", b"\x00\x00\x00\x00", b"\x00\x00\x00\x08short"):
            with self.subTest(malformed=malformed), self.assertRaises(BitstreamError):
                list(nals(malformed, 4))

    def test_length_prefix_sizes(self):
        for size in (1, 2, 4):
            source = frame(build_sei([(5, self.encoder)]), size) + frame(b"\x65data", size)
            result, _ = transform_packet(source, size)
            self.assertEqual([b"\x65data"], list(nals(result, size)))

    def test_avcc_validation(self):
        data = bytes.fromhex("01640032ffe1001f67640032acd9804403cf9e7c05a808080a000003000200000300781e30633401000668e9794b22c0fdf8f800")
        self.assertEqual(4, avcc_length_size(data))
        for invalid in (b"", data[:-1], data + b"unknown", data[:4] + b"\xfe" + data[5:]):
            with self.subTest(invalid=invalid), self.assertRaises(BitstreamError):
                avcc_length_size(invalid)


if __name__ == "__main__":
    unittest.main()
