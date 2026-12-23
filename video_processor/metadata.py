import re


LIMITATIONS = [
    "Only container/stream metadata and positively matched H.264 encoder user-data are targeted.",
    "Unknown user-data and other SEI are preserved and may contain identifying information.",
    "Visible marks are unchanged; no cropping, filters, or re-encoding are performed.",
    "Proprietary invisible pixel/audio watermarks are not detected or removed.",
    "FFprobe does not expose every proprietary MP4 box; this is not a forensic anonymity guarantee.",
]


def is_technical(key: str, value: str, scope: str) -> bool:
    if scope == "format":
        if key in {"major_brand", "minor_version", "compatible_brands"}:
            return True
        if key == "encoder":
            return bool(re.fullmatch(r"Lavf\d+\.\d+\.\d+", value))
    if scope == "stream":
        return (key, value) in {
            ("language", "und"), ("handler_name", "VideoHandler"),
            ("handler_name", "SoundHandler"), ("vendor_id", "[0][0][0][0]"),
        }
    return False


def metadata_report(probe: dict) -> dict:
    identifying = []
    technical = []
    scopes = [("format", None, probe.get("format", {}).get("tags", {}))]
    scopes.extend(("stream", stream["index"], stream.get("tags", {})) for stream in probe["streams"])
    for scope, index, tags in scopes:
        for key, value in tags.items():
            item = {"scope": scope, "stream_index": index, "key": key, "value": value}
            target = technical if is_technical(key, str(value), scope) else identifying
            target.append(item)
    return {
        "identifying_or_unknown_tags": identifying,
        "technical_tags": technical,
        "chapters": probe.get("chapters", []),
    }


def media_report(probe: dict) -> dict:
    fields = (
        "index", "codec_type", "codec_name", "profile", "width", "height",
        "pix_fmt", "sample_aspect_ratio", "duration", "time_base", "sample_rate", "channels",
    )
    return {
        "format": probe.get("format", {}).get("format_name"),
        "duration": probe.get("format", {}).get("duration"),
        "stream_count": len(probe.get("streams", [])),
        "streams": [{key: stream[key] for key in fields if key in stream} for stream in probe["streams"]],
    }
