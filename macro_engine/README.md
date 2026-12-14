# Android Tools macro engine

Standalone integration copied on December 11, 2026 from
`C:\Users\admin\job\auto`. The source project is not modified or needed at
runtime. `simulator/UPSTREAM.md` retains the original simulator provenance and
the source project's version-3 changes.

## Runtime

- Python/Tkinter provides the Macros tab through `../macro_tools.py`.
- Node.js 22.12+ runs `worker.mjs`; no external Node dependencies or npm install.
- Worker stdin/stdout carries newline-delimited JSON. Commands have string `id`
  and `action` fields; results repeat the ID. State, library, and log events are
  separate. Text overrides stay in stdin and are not logged or put in worker
  command-line arguments. Commands are limited to 1 MB; only changed text inputs
  need to be sent. The engine's ADB text bridge uses the existing bounded,
  base64-encoded device command protocol, not encryption.
- The worker resolves assets and library paths relative to this installation,
  not the current directory. Python passes an absolute ADB path and explicit
  device serial for each device-bound command.
- `../macros/` holds UUID-named library JSON, previous-keyboard metadata,
  `session.json` recovery marker, and an exclusive worker lock. Library files
  contain name/model metadata plus an unmodified source recording. Export
  writes only the recording. Writes use temporary files and atomic replacement.

Library commands: `list`, `rename`, `delete`, `import`, `export`.
Session commands: `begin`, `save`, `play`, `stop`, `reset`, `shutdown`.
Keyboard commands: `repair_keyboard`, `restore_keyboard`.
Setup command: `setup` checks physical-input readiness, starts/closes the replay
helper without injecting input, reinstalls/enables the bundled keyboard, verifies
its protocol, and restores keyboard settings. It is repeatable after phone backup
restoration and never caches setup success. Interrupted setup uses the same owned
helper recovery marker; Stop, Reset, and window close cancel safely. Setup failure
attempts cleanup automatically and retains the marker if cleanup cannot finish.
Device-bound commands take `adb` and `serial`; play additionally takes `macroId`
and optional `data` overrides. Import/export take an absolute `filename`; save,
import, and rename take `name`. No network server or HTTP API is started.

## Bundled Assets

Distribute the entire `../tools/macros/` directory with this integration:

- `recorder-keyboard.apk`: built from this integration's `native/keyboard/`,
  package `local.androidtools.recorder`, separate from upstream keyboards.
- `touch-framework.jar`: built from `native/framework/TouchReplay.java`; runs
  under ADB shell through `app_process` when raw touchscreen writes are denied.
- `touch/<ABI>/touch-stream` and `touch-replay`: source
  `native/touch/build/<ABI>/`, for arm64-v8a, armeabi-v7a, x86, and x86_64.

`assets.json` records their SHA-256 hashes. These assets are intentionally
included by the root Git ignore rules; unrelated tools remain ignored. Assets
are already built, so Android SDK, Zig, Java, and the source project are not
required to run macros. Do not substitute a differently signed keyboard APK:
Android can reject an update due to signature mismatch. The installer never
uninstalls an existing helper or bypasses that check automatically.

Integration changes preserve the capture/replay protocol and add explicit phone
selection, ABI-based helper deployment, strict same-model compatibility checks,
session-specific remote filenames/PID files, persisted playback tokens, keyboard
restoration, and restart cleanup. The raw recorder's idle hint refers to phones
instead of LDPlayer; copied test import paths point at the vendored modules.

Input preflight requires read permission only. Replay chooses native writes
when permitted and Android framework injection otherwise. Both backends use the
same bounded stdin protocol and device-side timeline. Framework cancellation
releases active input on stdin EOF; recovery checks its session-specific process
name before terminating it. Existing root settings, input permissions, and
SELinux policy are never changed. Framework events preserve single-finger
coordinates/timing, not device-specific pressure or tool metadata. Unsupported
Linux key mappings are rejected before replaying a batch.

## Rebuild Helpers

Runtime needs no SDK or compiler. To rebuild, set `JAVA_HOME` to a JDK and
`ANDROID_HOME` to an Android SDK with platforms and build-tools, then run:

```powershell
node macro_engine/native/build.mjs --verifier
```

Keep `native/build/android-tools.keystore` for future updates; deleting or
replacing that key changes the signing identity. Prebuilt assets are included;
normal users should not rebuild them. The build updates asset hashes and never
installs or selects anything on a phone. Source is self-contained; the sibling
upstream project is not required. Native touch binaries remain copied upstream
assets, unchanged.

## Connected-Phone Acceptance

The opt-in acceptance runner installs a dedicated offline verifier and the
production keyboard. It uses an isolated temporary macro library and preserves
the original keyboard settings. Close other recorders before running it. It
sends real phone input, but only to the verifier, not accounts or online apps.
The verifier locks its own activity to portrait; phone-wide rotation settings
are not changed. Setup checks include a temporarily disabled production helper,
reinstallation/re-enabling, repeated setup, and exact keyboard restoration.
This simulates lost setup state; it does not execute a Michanger backup restore.

For repeatable raw capture without manual tapping, build the optional transient
kernel-input fixture using `ZIG` pointing to a Zig executable:

```powershell
node macro_engine/native/build.mjs --verifier --fixture
node macro_engine/tests/live-phone.mjs --serial PHONE_SERIAL
python tests/live_macro_ui.py --serial PHONE_SERIAL
```

The fixture needs existing ADB shell access to `/dev/uinput`. It creates its own
temporary test touchscreen, never changes physical input-device permissions,
and disappears on close. Tests verify physical-touchscreen recording readiness
separately; automated full raw-capture/text/save/import/replay tests use the
controlled kernel touchscreen on the same phone. Reports and exported test
recordings are saved in the printed Windows Temp directory. The verifier stays
installed for inspection; the production keyboard stays available for macros.

The Python runner additionally exercises actual desktop buttons, library
dialogs, tool locking, Stop/Reset, and close during capture/replay against a
real isolated Node worker. Only dialog answers are automated. The authenticated
keyboard bridge exposes read-only `layout` diagnostics so tests can locate
keyboard buttons without reading editor contents; Android's UI dump can omit
IME windows on some phones.

## Checks

From the Android Tools directory:

```powershell
node --test macro_engine/tests/*.test.js macro_engine/tests/simulator/*.test.js
python -m unittest discover -s tests -v
python -m py_compile android_tools.py macro_tools.py
```

Tests use temporary libraries, fake ADB, hidden Tk roots, and isolated worker
processes. They do not install apps, send touches, change keyboards, or modify
connected phones. The source simulator tests cover raw input, editable text,
timing, Unicode, and cancellation. Integration tests cover storage, worker
protocol/locking, compatible-phone binding, keyboard restoration, recovery,
asset integrity, and UI control states. Live Android acceptance still requires
an authorized phone and explicit permission to run actions on a harmless screen.
