import hashlib
import re
from uuid import UUID

from .tools import ToolError


ENCODER_UUID = bytes.fromhex("dc45e9bde6d948b7962cd820d923eeef")
REFERENCE_ENCODER = b"bvc0ot v2.2.1.3-20250220 \x00"


class BitstreamError(ToolError):
    pass


def encoder_match(payload: bytes) -> str | None:
    if len(payload) < 16 or payload[:16] != ENCODER_UUID:
        return None
    text = payload[16:]
    if text == REFERENCE_ENCODER:
        return "bvc0ot v2.2.1.3-20250220 (exact observed signature)"
    if (
        re.match(rb"x264 - core [0-9]+(?: |\x00)", text)
        and b" - H.264/MPEG-4 AVC codec - " in text
        and b" - options: " in text
    ):
        return "x264 encoder build/options signature"
    return None


def avcc_length_size(data: bytes) -> int:
    if len(data) < 7 or data[0] != 1:
        raise BitstreamError("Selective SEI cleanup requires AVC length-prefixed H.264 (avcC).")
    length_size = (data[4] & 3) + 1
    if length_size == 3:
        raise BitstreamError("Reserved three-byte AVC NAL length size is unsupported.")
    offset = 6

    def consume(count: int, expected_type: int) -> None:
        nonlocal offset
        for _ in range(count):
            if offset + 2 > len(data):
                raise BitstreamError("Truncated avcC parameter-set length.")
            size = int.from_bytes(data[offset:offset + 2], "big")
            offset += 2
            if not size or offset + size > len(data):
                raise BitstreamError("Truncated avcC parameter set.")
            if data[offset] & 31 != expected_type:
                raise BitstreamError("Unexpected NAL type in avcC; refusing unexamined extradata.")
            offset += size

    consume(data[5] & 31, 7)
    if offset >= len(data):
        raise BitstreamError("Missing avcC PPS count.")
    count = data[offset]
    offset += 1
    consume(count, 8)
    if offset < len(data):
        if data[1] not in {100, 110, 122, 144, 44, 83, 86, 118, 128, 138, 139, 134, 135}:
            raise BitstreamError("Unsupported avcC extension.")
        if offset + 4 > len(data):
            raise BitstreamError("Truncated avcC extension.")
        count = data[offset + 3]
        offset += 4
        consume(count, 13)
    if offset != len(data):
        raise BitstreamError("Unrecognized avcC trailing data.")
    return length_size


def unescape(data: bytes) -> bytes:
    result = bytearray()
    zeros = 0
    offset = 0
    while offset < len(data):
        value = data[offset]
        if zeros >= 2 and value == 3:
            if offset + 1 >= len(data) or data[offset + 1] > 3:
                raise BitstreamError("Invalid H.264 emulation-prevention sequence.")
            zeros = 0
            offset += 1
            continue
        result.append(value)
        zeros = zeros + 1 if value == 0 else 0
        offset += 1
    return bytes(result)


def escape(data: bytes) -> bytes:
    result = bytearray()
    zeros = 0
    for value in data:
        if zeros >= 2 and value <= 3:
            result.append(3)
            zeros = 0
        result.append(value)
        zeros = zeros + 1 if value == 0 else 0
    return bytes(result)


def extended(value: int) -> bytes:
    return b"\xff" * (value // 255) + bytes([value % 255])


def parse_sei(nal: bytes) -> list[tuple[int, bytes]]:
    if not nal or nal[0] & 31 != 6:
        raise BitstreamError("Not an H.264 SEI NAL unit.")
    data = unescape(nal[1:])
    offset = 0
    messages = []

    def number() -> int:
        nonlocal offset
        value = 0
        while offset < len(data):
            part = data[offset]
            offset += 1
            value += part
            if part != 255:
                return value
        raise BitstreamError("Truncated SEI type or size.")

    while offset < len(data):
        if data[offset] == 128 and not any(data[offset + 1:]):
            return messages
        kind = number()
        size = number()
        if offset + size > len(data):
            raise BitstreamError("SEI payload exceeds NAL boundary.")
        payload = data[offset:offset + size]
        if kind == 5 and len(payload) < 16:
            raise BitstreamError("Unregistered user-data SEI lacks a complete UUID.")
        messages.append((kind, payload))
        offset += size
    raise BitstreamError("Missing SEI rbsp_trailing_bits.")


def build_sei(messages: list[tuple[int, bytes]], header: int = 6) -> bytes:
    rbsp = b"".join(extended(kind) + extended(len(payload)) + payload for kind, payload in messages)
    return bytes([header]) + escape(rbsp + b"\x80")


def nals(data: bytes, length_size: int):
    offset = 0
    while offset < len(data):
        if offset + length_size > len(data):
            raise BitstreamError("Truncated AVC NAL length prefix.")
        size = int.from_bytes(data[offset:offset + length_size], "big")
        offset += length_size
        if not size or offset + size > len(data):
            raise BitstreamError("Invalid AVC NAL length.")
        nal = data[offset:offset + size]
        if nal[0] & 128 or nal[0] & 31 == 0:
            raise BitstreamError("Invalid H.264 NAL header.")
        yield nal
        offset += size


def transform_packet(data: bytes, length_size: int) -> tuple[bytes, list[dict]]:
    result = bytearray()
    removed = []
    for nal in nals(data, length_size):
        if nal[0] & 31 == 6:
            messages = parse_sei(nal)
            kept = []
            for kind, payload in messages:
                signature = encoder_match(payload) if kind == 5 else None
                if signature:
                    removed.append({"signature": signature, "sha256": hashlib.sha256(payload).hexdigest()})
                else:
                    kept.append((kind, payload))
            if len(kept) != len(messages):
                nal = build_sei(kept, nal[0]) if kept else b""
        if nal:
            result.extend(len(nal).to_bytes(length_size, "big"))
            result.extend(nal)
    return bytes(result), removed


def user_data_item(payload: bytes) -> dict:
    return {
        "uuid": str(UUID(bytes=payload[:16])),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "payload_bytes": len(payload),
        "text_preview": payload[16:272].decode("utf-8", errors="replace"),
        "encoder_signature": encoder_match(payload),
    }
