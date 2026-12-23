from fractions import Fraction
from pathlib import Path

from .metadata import LIMITATIONS, media_report, metadata_report
from .packets import safe_inventory
from .tools import Tools


def verify_file(path: Path, tools: Tools, metadata_only: bool) -> dict:
    probe = tools.probe(path)
    metadata = metadata_report(probe)
    sei = safe_inventory(path)
    decode = tools.decode(path)
    failures = []
    if metadata["identifying_or_unknown_tags"]:
        failures.append("Identifying or unrecognized metadata tags remain.")
    if metadata["chapters"]:
        failures.append("Chapters remain.")
    if not decode["ok"]:
        failures.append("Full audio/video decode failed.")
    if not metadata_only:
        if not sei["checked"]:
            failures.append("H.264 SEI inspection could not complete.")
        elif sei["unsupported_video_streams"]:
            failures.append("Some video streams are outside H.264 SEI inspection scope.")
        elif sei["encoder_message_count"]:
            failures.append("Recognized encoder user-data SEI remains.")
    return {
        "command": "verify", "path": str(path), "ok": not failures,
        "metadata_only": metadata_only, "media": media_report(probe),
        "metadata": metadata, "sei": sei, "decode": decode,
        "failures": failures, "limitations": LIMITATIONS,
    }


def compare_structure(before: dict, after: dict, indexes: list[int]) -> list[str]:
    failures = []
    source = [stream for stream in before["streams"] if stream["index"] in indexes]
    target = after["streams"]
    if len(source) != len(target):
        return [f"Stream count changed: expected {len(source)}, found {len(target)}."]
    fields = (
        "codec_type", "codec_name", "profile", "width", "height", "pix_fmt",
        "sample_rate", "channels", "channel_layout", "sample_aspect_ratio",
        "color_range", "color_space", "color_transfer", "color_primaries", "field_order",
        "extradata_hash", "disposition",
    )
    for original, result in zip(source, target):
        index = original["index"]
        for field in fields:
            if original.get(field) != result.get(field):
                failures.append(f"Stream {index}: {field} changed ({original.get(field)} to {result.get(field)}).")
        rotations = lambda stream: [
            item.get("rotation") for item in stream.get("side_data_list", []) if "rotation" in item
        ]
        if rotations(original) != rotations(result):
            failures.append(f"Stream {index}: display rotation changed.")
        rate_text = original.get("avg_frame_rate", "0/1")
        rate = Fraction(rate_text) if rate_text != "0/0" else Fraction(0)
        tolerance = max(0.1, float(1 / rate) if rate > 0 else 0)
        for field in ("duration", "start_time"):
            if field in original and field in result:
                if abs(float(original[field]) - float(result[field])) > tolerance:
                    failures.append(f"Stream {index}: {field} changed beyond {tolerance:.6f} seconds.")
    if "duration" in before["format"] and "duration" in after["format"]:
        if abs(float(before["format"]["duration"]) - float(after["format"]["duration"])) > 0.1:
            failures.append("Container duration changed beyond 100 ms.")
    return failures


def compare_packets(expected: dict, actual: dict, before: dict, after: dict, indexes: list[int]) -> dict:
    failures = []
    checked = 0
    if len(after["streams"]) != len(indexes):
        return {"ok": False, "checked_packets": 0, "failures": ["Cannot audit packets: output stream count mismatch."]}
    source_streams = {stream["index"]: stream for stream in before["streams"]}
    for output_index, source_index in enumerate(indexes):
        original = expected.get(source_index, [])
        result = actual.get(output_index, [])
        if len(original) != len(result):
            failures.append(f"Stream {source_index}: packet count changed ({len(original)} to {len(result)}).")
            continue
        tolerance = max(
            float(Fraction(source_streams[source_index]["time_base"])),
            float(Fraction(after["streams"][output_index]["time_base"])),
        ) + 0.000002
        for ordinal, (wanted, found) in enumerate(zip(original, result)):
            checked += 1
            if wanted.get("data_hash") != found.get("data_hash"):
                failures.append(f"Stream {source_index}, packet {ordinal}: unexpected encoded payload change.")
                break
            if source_streams[source_index]['codec_type'] == 'audio':
                trim = lambda packet: [item for item in packet.get('side_data_list', [])
                                       if item.get('side_data_type') == 'Skip Samples']
                if trim(wanted) != trim(found):
                    failures.append(f'Stream {source_index}, packet {ordinal}: audio sample trimming changed.')
                    break
            for field in ("pts_time", "dts_time", "duration_time"):
                if (field in wanted) != (field in found):
                    failures.append(f"Stream {source_index}, packet {ordinal}: {field} availability changed.")
                    break
                if field in wanted and abs(float(wanted[field]) - float(found[field])) > tolerance:
                    failures.append(f"Stream {source_index}, packet {ordinal}: {field} changed.")
                    break
            if failures:
                break
    return {"ok": not failures, "checked_packets": checked, "failures": failures}
