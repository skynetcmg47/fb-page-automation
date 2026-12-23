# MP4 Metadata Cleaner

macOS: run `./setup-macos.command` from the repo root, then open
`Open Video Cleaner.command`. CLI: `.venv/bin/python -m video_processor --help`.
The same verification and non-overwrite guarantees apply on both platforms.

Bundled Android Tools module. Run commands below from the Android Tools repo
root, not this package directory. No separate `video-processor` checkout is needed.

Windows/macOS-compatible Python 3.11+ CLI for removing identifying MP4 tags and
positively matched H.264 encoder user-data SEI. No cropping, filters, video/audio
re-encoding, or visual edits. Originals are never overwritten.

**This is not a universal watermark remover.** Visible marks stay unchanged.
Proprietary invisible pixel/audio watermarks are **not detected or removed**.
Unknown SEI and user-data are preserved and may still contain identifiers.
FFprobe does not expose every proprietary MP4 box; this tool does not promise
forensic anonymity or removal of every possible hidden identifier.

## Dependencies

- Python 3.11 or newer. Tested on Windows with Python 3.11.9 and macOS with Python 3.13.
- Local FFmpeg and FFprobe with MP4 demuxing/muxing and decoders for input codecs.
  Tested with FFmpeg 8.1.1 and 9.1. No encoder is needed for cleaning. Synthetic integration
  tests use `libx264`, AAC, and `lavfi`.
- PyAV 16.0.1 for H.264 SEI inspection and selective packet remuxing. Python 3.11
  Windows x64 wheel is available. PyAV uses its bundled FFmpeg libraries, while
  probing, final metadata remuxing, packet audit, and decode verification use the
  explicitly resolved local executables.
- Tags-only cleaning and verification work without PyAV. SEI status then reads
  **UNCHECKED**, not absent.

PowerShell installation from repo root:

```powershell
winget install --id Gyan.FFmpeg.Essentials --exact
python -m pip install -e ".[sei]"
```

Alternatively, run from repo root without installing this package:

```powershell
python -m pip install "av==16.0.1"
python -m video_processor --help
```

For tags-only use, Python plus local FFmpeg/FFprobe suffice. Installation without
the SEI extra is `python -m pip install -e .`.

## Desktop UI

On macOS, use **`Open Video Cleaner.command`** after running `setup-macos.command`.
The launcher uses `.venv/bin/python`; Finder opens output folders. On Windows:

Double-click **`Open Video Cleaner.cmd`** in repo root. No command prompt steps
needed after dependency installation. Launcher prefers repo `.venv`, then Python
Launcher (`py -3.11`), then Python on PATH. Python must include Tcl/Tk support;
Tkinter ships with the standard Windows Python installer. GUI uses a windowed
interpreter, and FFmpeg/FFprobe run without extra console windows. Startup errors
show installation instructions and keep the launcher console open.

1. **Browse** for input video.
2. **Browse** for output folder. Valid folder selections are remembered across
   restarts; manually entered folders are saved when focus leaves the field or
   cleaning starts.
3. Accept generated `cleaned_YYYYMMDD_HHMMSS.mp4` filename, or edit it. Generated
   names avoid existing files with `_2`, `_3`, etc.; source filename identifiers
   are not copied. Selecting another input generates a fresh name. Changing the
   output folder preserves manually edited names. Omitted extension becomes `.mp4`.
4. Choose **Tags + encoder SEI** (default) or **Tags only**, then **Clean Video**.
   Existing output requires explicit confirmation before replacement. Originals
   and same-file aliases cannot be replaced.
5. Wait for cleanup and verification. Result details include verification and
   remaining metadata. **Open Output Folder** becomes available after success.

GUI stays responsive while processing. Closing is blocked until processing
finishes; this version has no cancel button. Files remain local; no web server,
uploads, cropping, visual edits, or re-encoding. Proprietary invisible pixel/audio
watermarks are not detected or removed.

Settings store only output folder in
`%LOCALAPPDATA%\VideoProcessor\settings.json` (fallback:
`~\.video-processor\settings.json`). Input filenames and reports are not persisted.
Missing/corrupt settings or unavailable saved folders are ignored. Settings-write
failures show a nonfatal warning, without preventing cleanup.

Manual launch or startup check:

```powershell
python -m video_processor.gui
& ".\Open Video Cleaner.cmd" --check
```

## Commands

```powershell
python -m video_processor inspect "C:\Videos\input file.mp4"
python -m video_processor inspect "C:\Videos\input file.mp4" --json

python -m video_processor clean "C:\Videos\input file.mp4" --output "C:\Videos\clean file.mp4" --dry-run
python -m video_processor clean "C:\Videos\input file.mp4" --output "C:\Videos\clean file.mp4"
python -m video_processor verify "C:\Videos\clean file.mp4" --json

python -m video_processor clean "C:\Videos\input file.mp4" --output "C:\Videos\tags only.mp4" --metadata-only
python -m video_processor verify "C:\Videos\tags only.mp4" --metadata-only
```

Installed entry point `video-processor` accepts the same arguments. Common options
`--json`, `--ffmpeg PATH`, and `--ffprobe PATH` work before or after subcommand.
Executable discovery checks explicit paths first, then PATH, then Windows WinGet
`Links` and `Packages` under `%LOCALAPPDATA%\Microsoft\WinGet` and
`%ProgramFiles%\WinGet` / `%ProgramW6432%\WinGet`.

Explicit executables, including paths containing spaces:

```powershell
python -m video_processor inspect ".\input.mp4" --ffmpeg "C:\Tools\FFmpeg\bin\ffmpeg.exe" --ffprobe "C:\Tools\FFmpeg\bin\ffprobe.exe"
```

`--overwrite` permits replacement of an existing output **only after verification
passes**. Source path and same-file aliases are always refused; output symlinks
are refused. Destination directory must exist. Without `--overwrite`, finalization
uses an atomic no-clobber hard link; destination filesystem must support hard
links (NTFS does). Temporary output resides in a unique directory beside output
and is discarded after failure or normal interruption. Forced process termination
or power loss may leave a `.video-processor-*` directory; it is not a verified
final output.

`--dry-run` probes input and inventories SEI where possible; it writes nothing,
shows operations and FFmpeg argument list, and does not claim output verification.
Paths containing spaces and shell metacharacters are passed as literal subprocess
arguments, never shell command strings.

Exit codes: `0` success within selected scope; `1` processing or verification
failure; `2` invalid arguments, paths, or unsupported input. JSON mode writes one
result/error object to stdout. Missing executables and decoder failures produce
useful nonzero failures. `--help` prints normal argparse help, even with `--json`.

## What Changes

### Container and stream metadata

Both cleaning modes remove inherited format/stream tags and chapters. This covers
FFprobe-visible tags such as `AIGC` (including `ProduceID`, `ContentProducer`,
`Label`, and `ReservedCode1`), `comment`, `information`, timestamps, titles,
language metadata, creator-specific handler names, and original encoder tags.
Recognized QuickTime chapter carrier streams are removed with chapters; arbitrary
data, subtitle, attachment, and attached-cover-picture streams are rejected rather
than silently dropped. All remaining audio/video streams retain source order.

FFmpeg may regenerate technical tags: `major_brand`, `minor_version`,
`compatible_brands`, `encoder=Lavf...`, `language=und`, and default `handler_name`
values. These are listed separately, not described as absent. Unknown tag keys or
nonstandard handler/encoder values count as potentially identifying. Technical
tags may reveal output tooling; this tool does not promise a tag-free MP4.

`--metadata-only` uses FFmpeg `-c copy` for every retained audio/video stream.
Encoded packet payloads must match source hashes exactly. No SEI is removed.

### Selective H.264 encoder user-data

Default cleaning additionally requires PyAV and H.264 AVC length-prefixed video.
It parses each SEI message and removes only payload type 5
(`user_data_unregistered`) matching **both** UUID
`dc45e9bd-e6d9-48b7-962c-d820d923eeef` and one of these signatures:

- Exact observed reference payload text: `bvc0ot v2.2.1.3-20250220 ` followed by
  a NUL byte. This identifies observed encoder/version text, not proof of a
  proprietary invisible watermark.
- x264 text beginning `x264 - core <number> ` and containing both
  ` - H.264/MPEG-4 AVC codec - ` and ` - options: ` signature markers.

A UUID alone is insufficient. Other versions/text under the same UUID remain
untouched. Unknown user-data, registered user-data, timing, captions, HDR data,
and unrelated SEI messages remain. Mixed-message SEI NAL units are rebuilt only
when a matching message is removed; unchanged NAL units remain byte-identical.
Malformed/unsupported AVC structures fail safely instead of guessing. No blanket
`filter_units=remove_types=6` operation is used.

Selective cleaning changes only targeted encoded metadata bytes and MP4 container
structure. PyAV remuxes packets without decoding/re-encoding, followed by local
FFmpeg stream-copy metadata cleanup. Unrecognized video codecs can use
`--metadata-only`; no automatic transcoding occurs.

## Verification And Limits

Standalone `verify` reports remaining tags and chapters, codecs, dimensions,
duration, stream count, SEI findings, and full audio/video decode errors. Default
verification fails if matched encoder SEI remains or H.264 inspection is
unavailable; `--metadata-only` excludes SEI from pass/fail criteria. Unknown
user-data is reported, not removed and not certified safe. Success means the
selected cleanup checks passed, **not** that a file is anonymous or watermark-free.

Before finalizing, `clean` additionally compares source and output:

- Stream count/order, codecs, profile, dimensions, audio properties, color/SAR,
  rotation, dispositions, and codec-extradata hashes.
- Every expected encoded packet payload: unchanged in tags-only mode, or exactly
  the selective SEI transformation in default mode. Audio packets are unchanged.
- Packet timestamps/durations within one stream time-base tick plus rounding;
  stream start/duration within 100 ms or one frame, whichever is larger.
- Container duration within 100 ms, no identifying/unrecognized tags or chapters,
  required SEI checks, and full decode without errors.
- Original file SHA-256 unchanged during processing.

Standalone verification has no source comparison, so it cannot independently
prove previous processing preserved content. Full packet inventories are held in
memory; very long/high-packet-count files need proportionate RAM. Existing damaged
media or remuxes that change supported invariants fail rather than being repaired.
Reports include source tags/paths and may contain identifying information: handle
reports accordingly.

## Reference Video

Run from repo root. Outputs are separate files; existing outputs are refused unless
`--overwrite` is explicitly added. No crop or visual modification occurs.

```powershell
python -m video_processor inspect "C:\Users\admin\Downloads\SaveTik.io_7710149683155372459_hd.mp4" --json

python -m video_processor clean "C:\Users\admin\Downloads\SaveTik.io_7710149683155372459_hd.mp4" --output ".\reference.cleaned.mp4" --dry-run

python -m video_processor clean "C:\Users\admin\Downloads\SaveTik.io_7710149683155372459_hd.mp4" --output ".\reference.cleaned.mp4"

python -m video_processor verify ".\reference.cleaned.mp4" --json
```

Tags-only alternative:

```powershell
python -m video_processor clean "C:\Users\admin\Downloads\SaveTik.io_7710149683155372459_hd.mp4" --output ".\reference.tags-only.mp4" --metadata-only
python -m video_processor verify ".\reference.tags-only.mp4" --metadata-only --json
```

## Tests

No third-party test runner required. Integration tests generate small temporary
fixtures; FFmpeg/FFprobe are needed, with PyAV needed for selective tests. Tests
requiring unavailable dependencies skip with a reason.

```powershell
python -m unittest discover -s tests -p "test_video_processor_*.py" -v
```

Opt-in reference validation copies input into temporary storage and compares
original SHA-256 before/after. Both modes undergo packet/timing audits, full decode,
and decoded-video frame-hash comparison. Reference file itself is never edited.

```powershell
$env:VIDEO_PROCESSOR_REFERENCE = 'C:\Users\admin\Downloads\SaveTik.io_7710149683155372459_hd.mp4'
python -m unittest discover -s tests -p "test_video_processor_*.py" -v
Remove-Item Env:\VIDEO_PROCESSOR_REFERENCE
```
