# Connected-phone macro acceptance: December 11, 2026

Result: PASS for the supported single-finger, fixed-orientation macro flows on
connected Samsung SM-G955N, serial `23ab99681e057ece`. Both original blockers
are fixed in the application; phone security was not relaxed.

## Fixes

- Recording/import preflight requires touchscreen read access, not write access.
- Replay keeps native raw writes on writable devices. Read-only devices use the
  bundled Android input-framework helper, running as the existing ADB shell.
  It uses the same input timeline, supports scheduled text, cancels held input
  on EOF, and has session-specific PID/name checks for interrupted recovery.
- Keyboard now uses independent package `local.androidtools.recorder` and a
  rebuilt, consistently signed APK. Existing `local.touchrecorder` remains
  installed. Future signing conflicts produce an actionable error; no installer
  path uninstalls an existing app or deletes its data.
- Reset now remembers whether its keyboard was selected before force-stop.
  Android can switch IMEs during force-stop; previously that race skipped
  restoration of enabled methods/subtype. Regression tests and live cancellation
  checks verify exact restoration while preserving manual keyboard changes.
- Bundled asset hashes, source, build instructions, and repeatable live runners
  are included. Normal macro use still needs no Android SDK, Java, or Zig.

## Post-Restore Setup

The Macros tab now includes **Setup Macro Feature**. After selecting an
authorized phone and accepting the keyboard warning, it:

- Checks physical touchscreen read access and released-input state.
- Deploys the matching recorder and native/framework replay helpers; verifies
  helper startup without sending gestures or text.
- Reinstalls and enables `local.androidtools.recorder` from the bundled APK,
  temporarily selects it, and verifies editable-text/timed-replay capabilities.
- Restores the previous keyboard, enabled-method list, and subtype. A missing
  subtype is restored as missing, not replaced with a permanent `-1` setting.
- Cleans up temporary helpers. Failed/interrupted setup attempts cleanup and
  preserves a recovery marker if the original phone is unavailable.

Setup is repeatable and never trusts a cached success flag. Every normal macro
session redeploys its helpers and configures its text keyboard automatically.
No verifier app, SDK, compiler, root change, permission grant, or manual phone
patch is required for production setup. Other apps and proxy/VPN stay untouched.
USB debugging must already be enabled and authorized after backup restoration.

Real-phone tests temporarily disabled the production keyboard, then verified
reinstallation/re-enabling and repeated setup. Actual UI tests also deleted the
subtype setting, verified successful setup restored its absence, and restored
the pre-test setting afterward. Both paths preserved the original keyboard
configuration and injected no input. An actual Michanger restore was not run;
these tests simulate lost/partial setup state without overwriting phone data.

## Final Results

| Verification | Result |
| --- | --- |
| Node automated suite, including asset integrity | 106/106 PASS |
| Python/Tk automated suite | 18/18 PASS |
| Python compilation and Node syntax checks | PASS |
| Full connected-phone acceptance, including live owned-process recovery | 21/21 PASS |
| Actual desktop UI with real Node worker and ADB | 9/9 PASS |

Phone: 1440 x 2960, rotation 0, ARM64, SDK 32. Physical touchscreen:
`/dev/input/event0`, `sec_touchscreen`, X/Y range 0-4095. Host: Node.js v22.23.0,
Python 3.11.9, bundled ADB. Only dedicated offline verifier screens received
input during the final acceptance run.

An earlier regression run encountered a transient landscape context and failed
two fixed-orientation Unicode checks. The verifier now locks only its own
activity to portrait; phone-wide rotation settings are unchanged. The complete
rerun passes. Production orientation guards remain enabled.

## Verified On Phone

- Physical-touchscreen capture readiness, with and without editable text;
  discard, empty/incomplete-save rejection, and Reset.
- Actual kernel-input capture, Stop & Save, rename, exact JSON export, compatible
  import, replay of captured actions, reload, and delete in isolated libraries.
- Version 1 and version 3 tap, long hold, double tap, curved paths, and scrolling.
  Hold event timing and curved-path coordinates checked against app traces.
- Version 2/3 scheduled Unicode/punctuation input, original edit/delete timing,
  per-run replacements, empty replacement, and unchanged saved defaults.
- Actual helper-keyboard button capture, removal of keyboard touch gestures,
  replay of captured edits, Hide, and replacement text.
- Hardware key down/up with Shift modifier, wheel input, and unsupported-key
  rejection before injecting any gesture in that batch.
- Stop during scheduled text and during a held touch; ACTION_CANCEL delivery;
  no delayed text after cancellation; exact keyboard/settings restoration.
- Worker termination during active scheduled replay, restart detection, recovery
  against original phone, and no deferred text after recovery.
- Termination of an actually running owned framework process, with checked
  process identity and removal of its remote helper files.
- Manual keyboard choice preservation and successful explicit Restore Previous
  Keyboard, including enabled-method and subtype restoration.
- Real desktop Record/Discard, tool locking, Rename/Export/Import/Run/Delete/
  Reload buttons, Stop/Reset, and close during recording and active replay.
  Only dialog answers were automated; worker, ADB, and phone were real.

## Scope

Automated full raw capture uses a transient kernel-backed test touchscreen on
this same phone. That fixture supplies repeatable input to the actual recorder
and actual Android app; it is not a fake ADB stream. Physical touchscreen
recording readiness is verified separately. No manual human-finger fidelity
claim is made. Fixture disappears on close and never changes physical-device
permissions. Final test paths avoid Android's edge-back gesture region.

Framework replay injects Android MotionEvent/KeyEvent events, not identical
kernel packets. Device-specific pressure/tool metadata is not reproduced;
unsupported Linux keys fail explicitly. Exact native raw-packet replay remains
available when writes are permitted. Multitouch remains unsupported. No physical
USB cable pull, exhaustive hardware-key/ABI matrix, or rotation change during
capture is claimed; actual worker-crash and owned-process recovery are verified.

## Cleanup And Evidence

Final audit at 22:33 local time (Asia/Bangkok): original default keyboard,
enabled keyboard list, and selected subtype match pre-test values exactly.
ADB remains UID 2000 (shell), SELinux remains Enforcing, and physical touchscreen
write access remains denied. Thus success does not depend on root or weakened
permissions. Legacy keyboard remains versionCode 1. Existing macro library is
unchanged and empty; no active macro worker, production session marker, lock,
owned remote helper, or test touchscreen remains. Phone left on Settings.
Production keyboard and offline verifier stay installed for normal use/retests.

Final evidence under Windows Temp:

- `android-macro-setup-node-tests.log`, `android-macro-setup-python-tests.log`.
- `android-macro-setup-full-live.log`, `android-macro-setup-ui-live.log`.
- `android-macro-acceptance-aGXQn0/results.json` and `final-audit.json`:
  full 21-check run, exported recordings, trace evidence, and device cleanup.
- `android-macro-ui-live-ll7u6zop/results.json`: nine real UI checks, including
  setup, repeated setup, and absent-subtype restoration.

Rerun/build commands are in `macro_engine/README.md`. Earlier blocked/failed
runs are superseded by these final passing results.
