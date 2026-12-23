import hashlib
import os
import tempfile
from pathlib import Path

from .metadata import LIMITATIONS, media_report, metadata_report
from .packets import expected_payloads, remux_selective, require_av, safe_inventory
from .tools import InputError, ToolError, Tools, run
from .verification import compare_packets, compare_structure, verify_file


def input_path(value: str) -> Path:
    path = Path(value).expanduser().resolve(strict=True)
    if not path.is_file():
        raise InputError(f"Input must be a regular file: {path}")
    return path


def output_path(source: Path, value: str, overwrite: bool) -> Path:
    requested = Path(value).expanduser().absolute()
    if requested.is_symlink():
        raise InputError("Output symlinks are not allowed.")
    path = requested.resolve()
    if path == source or (path.exists() and os.path.samefile(source, path)):
        raise InputError("Output must be a separate file, never the input or a same-file alias.")
    if path.suffix.lower() != ".mp4":
        raise InputError("Output must have an .mp4 extension.")
    if not path.parent.is_dir():
        raise InputError(f"Output directory does not exist: {path.parent}")
    if path.exists() and (not path.is_file() or not overwrite):
        raise InputError(f"Output exists; use --overwrite to replace a regular file: {path}")
    return path


def selected_streams(probe: dict, metadata_only: bool) -> tuple[list[int], list[int]]:
    if "mp4" not in probe.get("format", {}).get("format_name", "").split(","):
        raise InputError("Input must be an MP4-family container.")
    selected = []
    removed = []
    for stream in probe.get("streams", []):
        if stream["codec_type"] in {"video", "audio"}:
            if stream.get("disposition", {}).get("attached_pic"):
                raise InputError("Attached cover pictures are unsupported; refusing silent content changes.")
            if not metadata_only and stream["codec_type"] == "video" and stream["codec_name"] != "h264":
                raise InputError("Selective cleanup supports H.264 video only; use --metadata-only.")
            selected.append(stream["index"])
        elif (
            probe.get("chapters") and stream.get("codec_name") == "bin_data"
            and stream.get("codec_tag_string") == "text"
            and stream.get("tags", {}).get("handler_name") == "SubtitleHandler"
        ):
            removed.append(stream["index"])
        else:
            raise InputError(f"Unsupported stream {stream['index']}: {stream['codec_type']}; no streams silently dropped.")
    if not selected:
        raise InputError("No supported audio/video streams found.")
    return selected, removed


def digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def inspect_file(path: Path, tools: Tools) -> dict:
    probe = tools.probe(path)
    return {
        "command": "inspect", "path": str(path), "ok": True,
        "media": media_report(probe), "metadata": metadata_report(probe),
        "sei": safe_inventory(path), "limitations": LIMITATIONS,
    }


def finalize(temporary: Path, destination: Path, source: Path, overwrite: bool) -> None:
    if destination.is_symlink():
        raise InputError("Output became a symlink during processing; refusing finalization.")
    if destination.exists() and os.path.samefile(source, destination):
        raise InputError("Output became an input alias during processing; refusing finalization.")
    if overwrite:
        os.replace(temporary, destination)
    else:
        try:
            os.link(temporary, destination)
        except FileExistsError as error:
            raise InputError(f"Output appeared during processing; not overwritten: {destination}") from error
        except OSError as error:
            raise ToolError(f"Cannot finalize without overwriting (filesystem must support hard links): {error}") from error


def clean_file(source: Path, destination: Path, tools: Tools, metadata_only: bool,
               overwrite: bool, dry_run: bool) -> dict:
    before = tools.probe(source)
    indexes, chapter_streams = selected_streams(before, metadata_only)
    streams = {stream['index']: stream for stream in before['streams']}
    stream_mapping = [(1, index) if streams[index]['codec_type'] == 'audio' else (0, output_index)
                      for output_index, index in enumerate(indexes)]
    if not metadata_only:
        require_av()
    sei = safe_inventory(source)
    if not metadata_only and not sei["checked"]:
        raise ToolError(f"Cannot safely inspect source SEI: {sei['error']}")
    report = {
        "command": "clean", "path": str(source), "output": str(destination),
        "ok": True, "metadata_only": metadata_only, "dry_run": dry_run,
        "source_media": media_report(before), "source_metadata": metadata_report(before),
        "source_sei": sei, "removed_chapter_streams": chapter_streams,
        "limitations": LIMITATIONS,
    }
    if dry_run:
        report["operations"] = [
            "Inspect and hash original; stage output beside destination.",
            "Stream-copy tags only." if metadata_only else "PyAV packet remux: remove matched encoder SEI only.",
            "FFmpeg stream-copy: remove format/stream tags and chapters.",
            "Verify metadata, expected packet hashes, timing, properties, and full decode before finalization.",
        ]
        report["ffmpeg_arguments"] = tools.clean_command(
            source if metadata_only else destination.parent / "<temporary>" / "sei.mp4",
            destination.parent / "<temporary>" / "verified.mp4", indexes if metadata_only else None,
            audio_source=None if metadata_only else source,
            stream_mapping=None if metadata_only else stream_mapping,
        )
        report["verification"] = {"checked": False, "reason": "Dry run; no output written."}
        return report
    original_hash = digest(source)
    expected = tools.packets(source)
    if not metadata_only:
        transformed = expected_payloads(source, selective=True)
        expected = {
            index: [
                {**expected[index][item["source_packet_index"]], "data_hash": item["data_hash"]}
                for item in transformed.get(index, [])
            ] for index in indexes
        }
    with tempfile.TemporaryDirectory(prefix=".video-processor-", dir=destination.parent) as directory:
        staging = Path(directory)
        remuxed = staging / "sei.mp4"
        temporary = staging / "verified.mp4"
        if metadata_only:
            command = tools.clean_command(source, temporary, indexes)
            removed = []
        else:
            removed = remux_selective(source, remuxed, indexes)
            command = tools.clean_command(remuxed, temporary, audio_source=source, stream_mapping=stream_mapping)
        run(command)
        verification = verify_file(temporary, tools, metadata_only)
        after = tools.probe(temporary)
        structure_failures = compare_structure(before, after, indexes)
        packet_audit = compare_packets(expected, tools.packets(temporary), before, after, indexes)
        verification["failures"].extend(structure_failures + packet_audit["failures"])
        verification["ok"] = not verification["failures"]
        unchanged = digest(source) == original_hash
        if not unchanged:
            verification["failures"].append("Original changed during processing; refusing finalization.")
            verification["ok"] = False
        report.update({
            "ok": verification["ok"], "verification": verification, "packet_audit": packet_audit,
            "removed_encoder_messages": removed, "original_sha256": original_hash,
            "original_unchanged": unchanged, "ffmpeg_arguments": command,
        })
        if verification["ok"]:
            finalize(temporary, destination, source, overwrite)
            verification["path"] = str(destination)
        else:
            verification["path"] = "Discarded temporary output (verification failed)."
    return report
