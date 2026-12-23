# macOS Validation - December 23, 2026

## Environment

- macOS 27.2, Apple Silicon (arm64).
- Repo-local `.venv`: Homebrew Python 3.13.18, Tcl/Tk 9.1.0.
- PyAV 16.0.1, Pillow 13.0.0, keyring 25.7.0.
- Node.js 22.22.3, FFmpeg/FFprobe 9.1, native Homebrew scrcpy 5.2, Tesseract.
- Authorized USB Android phone reporting model SM-A730F, display 1440x2960.

## Changes

- Added executable Finder/Terminal launchers and repeatable Mac setup. Finder's
  minimal PATH discovers Homebrew, Android SDK ADB, and existing nvm Node.js.
  Setup skips installed formulae rather than requesting unnecessary upgrades.
- ADB discovery/download selects native platform tools, never Windows `.exe`
  files on Mac. Extracted ADB receives executable permissions.
- Native scrcpy replaces the Windows DLL bundle on Mac. Windows retains its
  existing portable bundle and hidden-process behavior.
- Proxy credentials use the native macOS Keychain backend, with a non-secret
  0600 marker. Locked Keychain errors are actionable; no plaintext fallback.
  Windows DPAPI storage remains separate and unchanged.
- POSIX relay ownership checks recognize macOS framework Python re-execution,
  including paths containing spaces, while rejecting unrelated processes.
- Reel toolbar OCR uses Tesseract on Mac with unchanged strict anchor checks.
  Post review checks use Pillow and retain the selected-publish/no-boost rules.
- Cleaner launch, Finder folder opening, and virtualenv interpreter selection
  work on Mac. Windows behavior remains conditional on the platform.
- Fixed a real audio regression exposed by local FFmpeg 9.1 versus PyAV's bundled
  FFmpeg: final selective cleanup copies audio from the original, preserving
  AAC sample trimming. Packet auditing now rejects changed audio trim data;
  integration tests compare decoded audio hashes as well as video frame hashes.
- Removed Windows-only paths/flags and the old hardcoded phone model from live
  test harnesses. Added verifier-only builds without rewriting shipped helpers.

## Automated Tests

- Python: **456 tests, 449 passed, 7 Windows-only tests skipped, zero failures**.
  Both opt-in reference tests ran using a generated H.264/AAC fixture, not a
  private user video. Tests include actual Tk UI and FFmpeg/PyAV integration.
- Node.js: **106 passed, zero failures or skips** from `npm --prefix macro_engine test`.
- `pip check`, shell syntax checks, Node syntax checks, and `git diff --check`: pass.
- Cleaner launcher tested from an unrelated directory and a repo path with spaces
  and symbols. Android worker tested with Finder-like minimal environment.
- All five desktop tabs checked at initial window size: no clipped mapped buttons.
- Actual local authenticated CONNECT relay test passes binary tunnel traffic;
  unrelated-process rejection and real owned-relay restart also pass.

## Connected Phone Tests

- Mac smoke acceptance: **7/7**. Real ADB and JSON worker discovery; real desktop
  discovery/close; image editing and video cleaning; image/video push; gallery
  indexing and SHA-256 byte identity; actual screenshot/UI hierarchy; strict OCR
  rejection of a non-editor; native scrcpy and decoded screen recording; native
  Keychain roundtrip/removal; real local relay reached through temporary USB reverse.
- Macro engine: **all 21 distinct scenarios passed across runs**. Full run passed
  18/21; the three affected scenarios passed the targeted rerun after installation
  settled. Coverage includes physical raw recording, virtual touchscreen fixture,
  tap/hold/drag/scroll replay, Unicode and edited text, keyboard restoration,
  Stop/Reset, scheduled text cancellation, and worker-crash recovery.
- Real desktop macro acceptance: **9 passing checks**, including library actions,
  setup, recording controls, held-touch cancellation, and closing while recording
  or replaying. Session metadata and worker locks are removed on clean close.
- Real Facebook Business Suite Page loading: **59 Pages loaded**, returned to Home.
  Page names and the phone's public IP are not included in this report.
- Phone public-IP validation through its existing connection: pass. No production
  VPN/proxy settings changed.
- Real scenery photo download and JPEG editing on Mac: pass. Phone import tests
  use generated photos/video, not existing phone media.

## Caveats And Scope

- Play Protect prompts interrupted earlier helper reinstalls; timed-out Android
  installs can finish later and restart the keyboard, invalidating active replay.
  The affected cases passed reruns, and later desktop setup/replay checks passed.
  Complete security-scan prompts on the phone; do not disable Play Protect. This
  is not a claim of one uninterrupted clean 21/21 macro run.
- The native scrcpy mirror needed forced cleanup after SIGINT timeout during
  acceptance. Mirroring and independently captured/decoded video pass; automatic
  signal-based shutdown is not reliably graceful with this installed build.
  Android Tools intentionally does not close mirrors when its own window closes.
- No live Facebook publication or comments were sent. These require an explicitly
  approved test Page and content before production end-to-end sign-off.
- Real authenticated upstream proxy setup was not exercised without user-supplied
  credentials. Keychain, local relay authentication, USB transport, ownership
  restart, and existing phone connectivity were tested separately.
- Downloaded Facebook, Facebook Lite, Gmail, and Meta Business Suite from
  APKPure into the ignored `tools/apps/` directory. All APK signatures and
  rotated-key lineages verify against official publisher identities; ZIP integrity, package IDs, split
  completeness/version consistency, and SHA-256 checks pass. Source URLs,
  certificates, hashes, and verification output are in `tools/apps/downloads.json`.
  Facebook/Business Suite use 32-bit ARM builds; Lite/Gmail use 64-bit ARM.
  Their minimum SDKs are API 26, 24, 26, and 24 respectively (Facebook,
  Business Suite, Lite, Gmail). The phone is no longer connected to ADB, so
  these downloaded builds are not installed or runtime-tested. Confirm actual
  device SDK, both required ABIs, and installed app versions before installing.
  Bundled recorder/helper installation was exercised earlier on the phone.
- Generated phone files and their empty MediaStore album rows are removed; test
  reverse forwarding and host mirror processes are cleaned up. The offline
  verifier remains installed for repeatable acceptance tests.

## Reproduction

```bash
./setup-macos.command
.venv/bin/python -m unittest discover -s tests -v
npm --prefix macro_engine test
.venv/bin/python tests/live_macos.py --serial SERIAL
.venv/bin/python tests/live_macro_ui.py --serial SERIAL
node macro_engine/tests/live-phone.mjs --serial SERIAL --adb "$(command -v adb)"
```

Device tests require the dedicated offline verifier. Build it without modifying
the bundled runtime helpers using `node macro_engine/native/build.mjs --verifier-only`
with `ANDROID_HOME` and `JAVA_HOME` set, then install
`macro_engine/native/build/verifier/verifier.apk` on the selected device.
The native fixture additionally requires `--fixture` and `ZIG` set to Zig's path.
For reference CLI/UI checks, set `VIDEO_PROCESSOR_REFERENCE` to an authorized
H.264/AAC fixture; otherwise those two opt-in tests are skipped.

Host logs from this session are retained under `/tmp/fb-*.log`; detailed generated
artifacts and JSON reports are in `/tmp`'s platform-specific temporary directories.
