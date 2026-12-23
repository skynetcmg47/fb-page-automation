import json
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .core import clean_file
from .tools import InputError, Tools


def settings_path() -> Path:
    local = os.environ.get("LOCALAPPDATA")
    return (Path(local) / "VideoProcessor" if local else Path.home() / ".video-processor") / "settings.json"


class SettingsStore:
    def __init__(self, path: Path | None = None):
        self.path = path if path is not None else settings_path()

    def load_folder(self) -> Path | None:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(value, dict) or not isinstance(value.get("output_folder"), str) or not value["output_folder"].strip():
                return None
            folder = Path(value["output_folder"]).expanduser()
            return folder.resolve() if folder.is_dir() else None
        except (OSError, ValueError):
            return None

    def save_folder(self, folder: Path) -> None:
        folder = folder.resolve(strict=True)
        if not folder.is_dir():
            raise InputError("Output folder must be an existing directory.")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent,
                                             prefix=".settings-", suffix=".tmp", delete=False) as handle:
                temporary = Path(handle.name)
                json.dump({"version": 1, "output_folder": str(folder)}, handle, indent=2)
            os.replace(temporary, self.path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def generated_filename(folder: Path | None, now: datetime | None = None) -> str:
    stamp = (now or datetime.now()).strftime("%Y%m%d_%H%M%S")
    stem = f"cleaned_{stamp}"
    name = f"{stem}.mp4"
    suffix = 2
    while folder is not None and os.path.lexists(folder / name):
        name = f"{stem}_{suffix}.mp4"
        suffix += 1
    return name


def validate_filename(value: str) -> str:
    if not value or not value.strip() or value.lower() == ".mp4":
        raise InputError("Enter an output filename.")
    if any(ord(character) < 32 or character in '<>:"/\\|?*' for character in value):
        raise InputError("Enter a filename only, without folders or Windows-invalid characters.")
    if value.endswith((" ", ".")):
        raise InputError("Filename cannot end with a space or dot.")
    reserved = value.split(".")[0].rstrip(" ").upper()
    if reserved in {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} or re.fullmatch(r"(?:COM|LPT)[1-9\u00b9\u00b2\u00b3]", reserved):
        raise InputError("That filename is reserved by Windows. Choose another name.")
    suffix = Path(value).suffix
    if suffix and suffix.lower() != ".mp4":
        raise InputError("Output filename must use .mp4, or omit the extension.")
    if not suffix:
        value += ".mp4"
    if value.lower() == ".mp4" or len(value.encode("utf-16-le")) // 2 > 255:
        raise InputError("Output filename needs a name before .mp4 and must fit Windows filename limits.")
    return value


def existing_folder(value: str) -> Path:
    if not value.strip():
        raise InputError("Choose an output folder.")
    folder = Path(value).expanduser().resolve(strict=True)
    if not folder.is_dir():
        raise InputError("Output folder must be an existing directory.")
    return folder


@dataclass(frozen=True)
class CleanJob:
    source: Path
    destination: Path
    metadata_only: bool = False
    overwrite: bool = False


def execute_job(job: CleanJob) -> dict:
    tools = Tools.resolve(None, None)
    return clean_file(job.source, job.destination, tools, job.metadata_only, job.overwrite, False)
