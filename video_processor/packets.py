import hashlib
from pathlib import Path

from .h264 import avcc_length_size, nals, parse_sei, transform_packet, user_data_item
from .tools import InputError, ToolError


def require_av():
    try:
        import av
    except ImportError as error:
        raise ToolError(
            'SEI inspection/cleanup requires PyAV. Install: python -m pip install "av==16.0.1"; '
            "or use --metadata-only for tags-only cleaning."
        ) from error
    return av


def inventory(path: Path) -> dict:
    av = require_av()
    findings = {}
    other_types = {}
    unsupported = []
    try:
        with av.open(str(path)) as container:
            sizes = {}
            for stream in container.streams.video:
                if stream.codec_context.name != "h264":
                    unsupported.append({"stream_index": stream.index, "codec": stream.codec_context.name})
                else:
                    sizes[stream.index] = avcc_length_size(stream.codec_context.extradata or b"")
            for packet in container.demux():
                if not packet.size or packet.stream.index not in sizes:
                    continue
                index = packet.stream.index
                for nal in nals(bytes(packet), sizes[index]):
                    if nal[0] & 31 != 6:
                        continue
                    for kind, payload in parse_sei(nal):
                        if kind == 5:
                            item = user_data_item(payload)
                            key = (index, item["sha256"])
                            if key not in findings:
                                findings[key] = {"stream_index": index, **item, "count": 0}
                            findings[key]["count"] += 1
                        else:
                            key = f"stream {index}: payload type {kind}"
                            other_types[key] = other_types.get(key, 0) + 1
    except av.error.FFmpegError as error:
        raise ToolError(f"Cannot inspect encoded packets: {error}") from error
    values = list(findings.values())
    return {
        "checked": True,
        "scope": "H.264 unregistered user-data SEI only; not an invisible-watermark detector",
        "encoder_message_count": sum(item["count"] for item in values if item["encoder_signature"]),
        "unknown_message_count": sum(item["count"] for item in values if not item["encoder_signature"]),
        "user_data": values, "other_sei_message_counts": other_types,
        "unsupported_video_streams": unsupported,
    }


def safe_inventory(path: Path) -> dict:
    try:
        return inventory(path)
    except ToolError as error:
        return {"checked": False, "error": str(error)}


def expected_payloads(path: Path, selective: bool) -> dict[int, list[dict]]:
    av = require_av()
    result = {}
    try:
        with av.open(str(path)) as container:
            sizes = {
                stream.index: avcc_length_size(stream.codec_context.extradata or b"")
                for stream in container.streams.video if selective
            }
            counters = {}
            for packet in container.demux():
                if not packet.size:
                    continue
                index = packet.stream.index
                ordinal = counters.get(index, 0)
                counters[index] = ordinal + 1
                data = bytes(packet)
                if packet.stream.index in sizes:
                    data, _ = transform_packet(data, sizes[packet.stream.index])
                if data:
                    result.setdefault(index, []).append({
                        "source_packet_index": ordinal,
                        "data_hash": "SHA256:" + hashlib.sha256(data).hexdigest(),
                    })
    except av.error.FFmpegError as error:
        raise ToolError(f"Cannot audit encoded packets: {error}") from error
    return result


def remux_selective(source: Path, output: Path, indexes: list[int]) -> list[dict]:
    av = require_av()
    removed = []
    try:
        with av.open(str(source)) as incoming:
            with av.open(str(output), mode="w", format="mp4", options={"avoid_negative_ts": "disabled"}) as outgoing:
                mapping = {}
                sizes = {}
                for stream in incoming.streams:
                    if stream.index not in indexes:
                        continue
                    if stream.type not in {"video", "audio"}:
                        raise InputError(f"Unsupported stream type: {stream.type}")
                    if stream.type == "video":
                        if stream.codec_context.name != "h264":
                            raise InputError("Selective cleanup supports H.264 video only; use --metadata-only.")
                        sizes[stream.index] = avcc_length_size(stream.codec_context.extradata or b"")
                    target = outgoing.add_stream_from_template(stream)
                    target.metadata.clear()
                    target.time_base = stream.time_base
                    mapping[stream.index] = target
                for packet in incoming.demux():
                    if not packet.size or packet.stream.index not in mapping:
                        continue
                    index = packet.stream.index
                    if index in sizes:
                        data, matches = transform_packet(bytes(packet), sizes[index])
                        removed.extend({"stream_index": index, **item} for item in matches)
                        if not data:
                            continue
                        if matches:
                            if packet.is_discard or packet.is_disposable:
                                raise ToolError("Cannot safely preserve discard/disposable flags on an edited packet.")
                            replacement = av.Packet(data)
                            replacement.pts = packet.pts
                            replacement.dts = packet.dts
                            replacement.duration = packet.duration
                            replacement.time_base = packet.time_base
                            replacement.is_keyframe = packet.is_keyframe
                            replacement.is_corrupt = packet.is_corrupt
                            for side_data in packet.iter_sidedata():
                                replacement.set_sidedata(side_data)
                            packet = replacement
                    packet.stream = mapping[index]
                    outgoing.mux(packet)
    except av.error.FFmpegError as error:
        raise ToolError(f"Selective packet remux failed: {error}") from error
    return removed
