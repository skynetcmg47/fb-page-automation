import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


class ToolError(RuntimeError):
    pass


class InputError(ValueError):
    pass


def process_options() -> dict:
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def run(arguments: list[str]) -> str:
    try:
        result = subprocess.run(
            arguments, shell=False, capture_output=True, encoding="utf-8",
            errors="replace", check=False, **process_options(),
        )
    except OSError as error:
        raise ToolError(f"Cannot execute {arguments[0]}: {error}") from error
    if result.returncode:
        detail = result.stderr.strip()[-8000:] or result.stdout.strip()[-8000:]
        raise ToolError(f"{Path(arguments[0]).name} exited {result.returncode}: {detail}")
    return result.stdout


def winget_roots() -> list[Path]:
    bases = [os.environ.get(name) for name in ("LOCALAPPDATA", "ProgramFiles", "ProgramW6432")]
    return [
        Path(base) / "Microsoft" / "WinGet" / suffix
        if index == 0 else Path(base) / "WinGet" / suffix
        for index, base in enumerate(bases) if base
        for suffix in ("Links", "Packages")
    ]


def discover(name: str, explicit: str | None = None) -> str:
    if explicit:
        path = Path(explicit).expanduser().absolute()
        if not path.is_file():
            raise InputError(f"Explicit {name} executable not found: {path}")
        candidates = iter([str(path)])
    else:
        def search():
            found = shutil.which(name)
            if found:
                yield found
            for root in winget_roots():
                if root.is_dir():
                    yield from (str(path) for path in sorted(root.rglob(f"{name}.exe")))
        candidates = search()
    errors = []
    seen = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        try:
            version = run([candidate, "-version"])
            if not version.startswith(f"{name} version"):
                raise ToolError(f"Not an {name} executable: {candidate}")
            return str(Path(candidate).absolute())
        except ToolError as error:
            errors.append(str(error))
    detail = "; ".join(errors)
    raise ToolError(
        f"Cannot find usable {name}. Install FFmpeg or pass --{name} PATH. {detail}".strip()
    )


@dataclass(frozen=True)
class Tools:
    ffmpeg: str
    ffprobe: str

    @classmethod
    def resolve(cls, ffmpeg: str | None, ffprobe: str | None) -> "Tools":
        return cls(discover("ffmpeg", ffmpeg), discover("ffprobe", ffprobe))

    def probe(self, path: Path) -> dict:
        return json.loads(run([
            self.ffprobe, "-v", "error", "-show_format", "-show_streams",
            "-show_chapters", "-show_data_hash", "sha256", "-of", "json", str(path),
        ]))

    def packets(self, path: Path) -> dict[int, list[dict]]:
        result = json.loads(run([
            self.ffprobe, "-v", "error", "-show_packets", "-show_data_hash", "sha256",
            "-show_entries",
            "packet=stream_index,pts_time,dts_time,duration_time,size,data_hash",
            "-of", "json", str(path),
        ]))
        streams = {}
        for packet in result.get("packets", []):
            streams.setdefault(packet["stream_index"], []).append(packet)
        return streams

    def decode(self, path: Path) -> dict:
        arguments = [
            self.ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-xerror",
            "-err_detect", "explode", "-i", str(path), "-map", "0:v?",
            "-map", "0:a?", "-f", "null", "-",
        ]
        try:
            result = subprocess.run(
                arguments, shell=False, capture_output=True, encoding="utf-8",
                errors="replace", check=False, **process_options(),
            )
        except OSError as error:
            raise ToolError(f"Cannot decode: {error}") from error
        errors = result.stderr.strip()
        return {
            "checked": True, "ok": result.returncode == 0 and not errors,
            "exit_code": result.returncode, "errors": errors[-8000:],
        }

    def clean_command(self, source: Path, output: Path, indexes: list[int] | None = None,
                      audio_source: Path | None = None, stream_mapping: list[tuple[int, int]] | None = None) -> list[str]:
        mapping = ["-map", "0"] if indexes is None else [
            argument for index in indexes for argument in ("-map", f"0:{index}")
        ]
        if stream_mapping is not None:
            mapping = [argument for input_index, stream_index in stream_mapping
                       for argument in ('-map', f'{input_index}:{stream_index}')]
        extra_input = ['-i', str(audio_source)] if audio_source is not None else []
        return [
            self.ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-n",
            "-copyts", "-i", str(source), *extra_input, *mapping, "-c", "copy",
            "-map_metadata", "-1", "-map_metadata:s", "-1", "-map_chapters", "-1",
            "-metadata", "encoder=", "-metadata:s", "encoder=",
            "-metadata:s", "handler_name=", "-metadata:s", "language=und",
            "-avoid_negative_ts", "disabled", "-movflags", "+faststart",
            "-f", "mp4", str(output),
        ]
