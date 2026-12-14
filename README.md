# Android media, proxy, and macro tools

## Simple desktop UI

**Double-click `android-tools.cmd`.** One plain Windows window covers proxy
setup, photo/video imports, local APK installation, macros, and scrcpy screen mirroring/control. Python 3.9+
with Tcl/Tk is required; no pip
packages are needed. The launcher opens windowless Python, with no console
prompts during normal use. Existing command-line launchers still work.

**Tools** contains existing proxy, media, and APK actions. **Macros** contains
recording and replay. Device selection, scrcpy, and Progress are shared between
tabs. Macros additionally require Node.js 22.12+ on PATH; no npm install is needed.
Missing Node.js does not prevent ordinary tools from running, unless an
interrupted macro session still needs recovery.

Select an authorized phone from **Device**, or click **Refresh** after connecting
USB and approving debugging on the phone. A single authorized device is selected
automatically. Offline/unauthorized devices are shown but cannot run operations.

- **Open scrcpy** opens a separate mirror/control window for the selected phone.
  Video, audio, and controls use scrcpy defaults. Close that window when finished.
  One mirror per device can be opened within the current Android Tools session.
- **Set Up Proxy** reuses encrypted credentials, asking inside the UI if missing
  or rejected. Keep the phone unlocked and approve first-time VPN permission.
- **Change Credentials** opens masked credential input during setup, saves with
  Windows DPAPI, and reruns setup on the selected phone. Enter separate fields
  or paste `host:port:username:password`; a pasted line takes precedence.
- **Disconnect Proxy** asks for confirmation, disables sing-box Always-on VPN
  and connection lockdown, stops sing-box, and removes this phone's USB proxy
  forwarding. Direct internet is then allowed and your real public IP may be
  exposed. Keep the phone unlocked. Another Always-on VPN is never changed;
  the PC relay, other phones, profiles, and saved credentials are kept.
- **Check IP** displays the selected phone's current public IP in the status
  and Progress log, using the phone's connection rather than the PC's. It does
  not change proxy/VPN settings or bypass VPN lockdown; without a working
  connection it reports an error. Use **Set Up Proxy** to reconnect after disconnecting.
- **Choose Files** adds one or multiple photos/videos. **Clear** empties the
  selection; **Copy to Phone** imports them and verifies gallery indexing.
- **Install Facebook**, **Install Facebook Lite**, **Install Gmail**, and **Install Meta Business Suite**
  install the corresponding local APK on the selected phone. See **Install apps** below.
- **Progress** shows worker output, file counts, completion, and errors. One
  operation runs at a time; the window stays responsive. A failed media file
  does not prevent remaining selected files from being attempted.

Closing during an operation offers to keep working or close when finished;
it never forcibly interrupts setup. Closing the window does not stop the relay,
close scrcpy, disable VPN lockdown, or restore direct internet. Keep PC and USB connected.
An unreadable saved credential file is reported, not deleted automatically;
use **Change Credentials** to explicitly replace it. Secrets are not placed in
worker command lines or progress logs. Phone/cloud backup settings are unchanged.

### Macros

Macro capture/replay is copied from the simulator engine in the sibling `auto`
project, without its web server, database, LDPlayer profile management, or
workflows. The copied engine and helpers are self-contained here; running Android
Tools does not read files from `auto`.

After Michanger backup/restore, select the authorized phone and click
**Macros > Setup Macro Feature**. Accept the keyboard warning, keep the phone
unlocked, and release all touches/keys. Setup reinstalls and enables the bundled
recorder keyboard, verifies physical input recording and replay-helper startup,
then restores previous keyboard settings. The result appears in Macros and
Progress. Setup sends no gestures or text, needs no verifier/test app, and does
not change root, touchscreen permissions, SELinux, other apps, or proxy/VPN.
Run it again whenever phone setup is lost; no manual device patch is required.
USB debugging must already be enabled and authorized after restore. If Android
denies touchscreen reads, setup reports that limit rather than weakening security.
Helpers are redeployed and text keyboard configured automatically per session;
setup does not rely on persistent phone files or a remembered success flag.

1. Connect and select an authorized phone. Open **Macros**. Use **Open scrcpy**
   for viewing/control if useful, but perform recorded gestures directly on the
   phone: this recorder reads the physical touchscreen's raw input stream, not
   Windows mouse events or a scrcpy recording file.
2. Leave **Capture editable text** checked to record text using Android Tools Recorder
   Keyboard. Accept its installation/selection prompt. Captured text, including
   passwords, is stored in plain text inside macros and exported JSON. Do not
   record secrets unless you intend to keep them in those files. Uncheck it to
   capture touches without changing the current keyboard.
3. Select **Record**, lift all fingers/release keys, and wait for **Recording
   ready**. Perform the actions with fixed orientation, using one finger at a
   time. Tap, hold, swipe, curved paths, raw frame timing, and events exposed by
   the selected input device are preserved. Multitouch is unsupported.
4. Lift your finger, select **Stop & Save**, and enter a name. **Stop / Discard**
   instead discards an active recording. Incomplete recordings are not saved.
5. Restore the original starting screen with empty fields. Select a macro and
   **Run**. Select text entries to change their values for this run, then confirm
   the starting screen. Empty replacements insert nothing; saved defaults are
   not modified. Existing field contents are not cleared. Actions can submit
   forms, and Stop cannot undo Android actions already sent.

Use **Rename**, **Delete**, **Import JSON**, **Export JSON**, and **Reload** to
manage the library. Import/export uses the source simulator JSON format
(versions 1-3), with a 16 MB recording limit. Native LDPlayer `.record` files are
unsupported. Imports are validated against the selected phone. Same-model phones
can reuse recordings only when resolution, rotation, touchscreen name, and axis
ranges match exactly; coordinates are never scaled. Emulator recordings with a
different input device are rejected. Import only trusted files.

Editable capture requires empty fields and stable cursor placement. Moving the
cursor or deleting text that existed before recording is unsupported. Clipboard
paste is not a portable text value; use the helper keyboard. Saved default text
retains original edit/delete timing; replacements replace the typing burst.

The previous keyboard is saved per phone and restored after a session when the
recorder keyboard remains selected. Manual keyboard changes are never
overwritten. **Repair Keyboard** reinstalls and verifies the bundled helper,
then restores the previous keyboard. **Restore Previous Keyboard** is available
for a known saved selection; otherwise use Android keyboard settings.

Android Tools uses its own `local.androidtools.recorder` keyboard package. An
existing `local.touchrecorder` keyboard is kept, including its data and signing
identity. No keyboard is automatically uninstalled to work around a signature
conflict.

Recording requires read access to the touchscreen, not write access. Replay uses
the original native raw-input backend when writes are allowed. On read-only
phones it automatically uses a bundled Android input-framework helper under
the authorized ADB shell, without root or permission changes. This backend
preserves single-finger coordinates and event timing, and supports tap, hold,
swipe, curved paths, mapped hardware keys, and scrolling. It injects Android
events rather than identical kernel packets; device-specific pressure/tool
fields are not reproduced, and unsupported Linux keys fail explicitly. The
Progress log identifies framework replay.

Only one macro session runs per app library. Device changes and conflicting
tools are blocked while it runs; tab switching, logs, and scrcpy remain available.
Do not run `auto` or another recorder against the same phone at the same time.
After cancellation, disconnection, or interrupted replay, inspect the phone,
reconnect the original device, and select **Reset Recorder**. Reset verifies
owned helper shutdown and may force-stop Android Tools Recorder Keyboard to
cancel pending text before restoring the previous keyboard. It never
force-stops your target app, enables root, or changes input-device permissions.

Closing during capture offers save/discard/cancel; closing during replay waits
for cancellation and cleanup. If the phone is unavailable, an explicit warning
allows closing with a recovery marker for the next launch. Closing still leaves
existing scrcpy, relay, and VPN sessions running.

Macro library and recovery data live in `macros/`, which is excluded from Git.
Keep this directory and exported recordings private. Deleting the library also
deletes keyboard restoration/recovery metadata; use normal Delete for individual
macros. Assets in `tools/macros/` must accompany the app. Unsupported raw-input
permissions, display formats, or ABIs fail with an error instead of guessing.
Node/engine setup, repeatable connected-phone tests, and helper build commands
are in `macro_engine/README.md`.

### Install apps

Facebook 590.1.0.55.111 is predownloaded from APKPure as an ARM64 split set
for Android 11 or newer. **Install Facebook** uses these files directly;
no separate `facebook.apk` is needed:

```text
tools/apps/facebook/base.apk
tools/apps/facebook/config.xxhdpi.apk
```

Both APK signatures were checked and match the bundled Facebook Lite signer.
The original archive is kept at `tools/apps/facebook.xapk`; provenance,
SHA-256 hashes, and verification details are in `tools/apps/downloads.json`.

Place your predownloaded, trusted standalone APKs at these fixed paths relative
to this project folder (rename the files as shown):

```text
tools/apps/facebook.apk
tools/apps/facebook-lite.apk
tools/apps/gmail.apk
tools/apps/meta-business-suite.apk
```

For a split APK release, use a matching folder instead of the standalone file.
The predownloaded Meta Business Suite ARM64 set uses:

```text
tools/apps/meta-business-suite/base.apk
tools/apps/meta-business-suite/config.arm64_v8a.apk
```

Keep the base and every required split from the same release, signed by the
same publisher. The installer uses all `.apk` files in that folder with
`adb install-multiple -r`. A standalone file takes priority if both exist.
Download provenance and file hashes are recorded in `tools/apps/downloads.json`.

Select an authorized phone, then click **Install Facebook**, **Install Facebook
Lite**, **Install Gmail**, or **Install Meta Business Suite** in **Apps**. One operation runs at a
time; the window stays responsive.
Progress shows the selected serial, APK path, package verification, and result.
Only the selected phone is targeted. Installation uses `adb install -r` for
standalone APKs or `adb install-multiple -r` for split sets, keeping
existing app data and the original PC APKs. No app APK is downloaded, no app is
launched, and proxy/VPN settings are not changed.

Use APKs compatible with the phone's Android version and CPU architecture.
Extract required APKs from `.apkm` or `.xapk` bundles into the matching folder;
the installer does not read these archives directly. Gmail service
dependencies (such as Google Play services) are not installed by this feature.
The expected package names are `com.facebook.katana` (Facebook),
`com.facebook.lite`, `com.google.android.gm`, and `com.facebook.pages.app`
(Meta Business Suite). For Facebook split APKs, use `tools/apps/facebook/`
with `base.apk` and all required configuration APKs.

Missing files report the full expected path. Android installation errors
(including signature conflicts, incompatible APKs, and blocked downgrades)
appear in Progress and an error dialog; the tool never uninstalls an app or
forces a downgrade to work around these errors. Keep the phone unlocked and
approve any installation prompt it displays. Installation times out after
180 seconds; check the phone before retrying because installation may still
finish. If package verification fails, inspect the phone and supplied APK;
the tool does not roll back an installation. The `tools` folder is ignored by
Git, so include these APKs when copying this project to another PC.

### Bundled scrcpy

The complete scrcpy 3.3.4 Windows portable distribution is stored in
`tools/scrcpy` (about 17 MB), including its server, DLLs, and ADB. The original
Downloads folder is no longer required. `tools` remains ignored by Git; include
this folder when copying the tools to another PC. Existing ADB overrides and
discovery fallbacks still work; bundled ADB is recognized before Downloads.

scrcpy uses the selected device serial and the same ADB executable as the UI.
It runs without a console, logging to a unique file in `tools/scrcpy/logs`.
Startup failures/nonzero exits appear in Progress and an error dialog. Missing
bundle files are reported; restore the complete folder instead of only the EXE.
No updates or downloads are performed by **Open scrcpy**.

Mirrors run independently of Android Tools and remain open after it closes.
Existing mirrors do not block proxy setup or media copying, but do not manually
interact with the phone while proxy setup automates its settings. Mirrors opened
outside the current app session are not tracked or closed by Android Tools.

## Download random photos to the phone

In **Android Tools**, select an authorized phone, then use **Photos / Videos**:
set **Random photos** to 1-50 (default: 1) and click **Download Random Photos**.
Each action downloads random 1080 x 1920 portrait JPEGs from Picsum on the PC,
then imports them into the selected phone's `Pictures/Imports` gallery folder.
No API key or extra Python packages are needed. PC internet is required;
phone internet is not. Downloads use the PC network, not the phone's VPN.

The window stays responsive. Progress shows downloads, imports, errors, and
the final count of photos copied and indexed. Existing local-file selection
is unchanged. Conflicting tools and device changes are locked during import.
Random selection can repeat photos; unique content is not guaranteed.

Downloads have a 30-second network timeout and a 20 MB limit per image.
Empty, non-JPEG, oversized, or incomplete responses are rejected before copy.
Failed images are reported while remaining images continue; no automatic retry
occurs. Temporary PC files are removed after each attempt, and the temporary
directory is cleaned when the operation exits normally, including handled
failures. No persistent PC download folder is kept. Force-killing the worker
or a PC crash can leave temporary files in the OS temporary folder.

Phone import uses the same byte-count and media-library verification as local
copying. If copying or indexing fails, the phone file may remain; Progress shows
its destination for inspection. Existing gallery backup settings still apply.
The standalone copy launcher and CLI remain unchanged.

## Copy photos and videos to the phone

**Double-click `copy-to-photo-library.cmd`.** Select one or more images/videos
in the file picker (Ctrl-click or Shift-click), then click Open. Keep the phone
connected by USB with USB debugging enabled and approve its authorization
prompt. If several authorized devices are connected, choose a device number
in the console. Closing the picker without selecting files cancels the import.

You can also drag files onto the launcher, or run:

```powershell
.\copy-to-photo-library.cmd "C:\Photos\portrait.jpg" "C:\Videos\clip.mp4"
py -3 .\copy_media.py --serial SERIAL "C:\Photos\portrait.jpg"
```

Photos go into `Pictures/Imports`; videos go into `Movies/Imports` on the phone.
Each copy gets a unique filename, leaving existing phone files and PC originals
untouched. The script checks the copied byte count, requests a media scan, and
verifies each file in the image/video library. Open the gallery's Imports album
or device folders; embedded capture dates may place older media earlier in the
timeline. Cloud upload/backup is not enabled or configured by this tool; your
existing gallery backup settings still apply.

Python 3.9+ with Tkinter is required for the picker. No pip packages are needed.
The script reuses ADB discovery/device selection from `start_proxy.py` without
starting or changing the proxy/VPN. If ADB is missing, it downloads Google's
platform-tools to `tools`. Use `--adb PATH` to select an existing executable,
`--wait SECONDS` to change the device wait, or `--scan-timeout SECONDS` to allow
longer indexing (default: 30 seconds per file). All options work with the launcher.

The picker includes common image/video extensions, including JPG, PNG, HEIC,
WebP, MP4, MOV, MKV, and WebM. Actual indexing/playback depends on phone format
and codec support. Failed files are reported while remaining files continue;
the command exits nonzero if any file fails. If indexing fails after a copy,
the copied file remains on the phone, and its path is shown for inspection.

## Android proxy through PC

**Run `set-android-proxy.cmd`.** No separate phone profile setup is needed.
The launcher detects the connected device, installs the bundled sing-box APK
if missing, imports `phone-vpn.json` as `PC Proxy` if missing, selects the
profile, disables per-app filtering and VPN bypass, starts the relay and VPN,
enables Always-on VPN and connection lockdown through Android settings, and
verifies that the phone exit IP matches the upstream proxy.
If multiple authorized devices are connected, choose one in the launcher.
Rerun after PC restart, phone restart, or USB reconnection.
Each run refreshes a running sing-box VPN after restoring USB forwarding,
with VPN lockdown enabled first so the refresh cannot fall back to direct internet.

Keep the phone unlocked. USB debugging must be enabled; Android requires you
to approve USB debugging authorization and first-time VPN permission on the
phone. The launcher waits for these approvals rather than bypassing them.
Enter proxy credentials once if no saved credentials exist.

Credentials are encrypted with Windows DPAPI in `.proxy-credentials.dat`,
readable under the same Windows account on the same PC. No credentials are
passed on relay command lines or stored in the phone VPN profile. To change:

```powershell
.\set-android-proxy.cmd --update-credentials
```

At the proxy prompt, paste one line in `host:port:username:password` format.
Input is hidden because it includes the password. Press Enter without pasting
to enter the four fields separately. Passwords may contain colons; use brackets
around IPv6 hosts, such as `[::1]:8080:username:password`.

If saved credentials are rejected with HTTP 407, the interactive launcher asks
for current credentials. After credentials change, it restarts only its own
relay, checking both `relay.pid` and the exact process command line. It refuses
to kill an unrecognized process using port 18080.

The PC relay listens only on `127.0.0.1:18080`. ADB USB forwarding connects it
to sing-box for Android (`io.nekohasekai.sfa`). Keep PC and USB connected.
Python 3.9+ is required on PC. The launcher detects ADB in PATH, the project
tools folder, the standard SDK folder, or scrcpy Downloads folders. If missing,
it downloads Windows platform-tools over HTTPS directly from Google.
Use `set-android-proxy.cmd --adb PATH` or `--serial SERIAL` if needed;
`--wait SECONDS` controls how long to wait for an authorized device.

The upstream HTTP proxy uses Basic authentication without an encrypted proxy
transport. HTTPS contents remain end-to-end encrypted; plain HTTP does not.

## Automatic phone setup

The bundled APK under `tools/sing-box` supports arm64 Android devices.
Setup uses the English sing-box and Android settings UI; other languages or
vendor-specific settings layouts may need manual intervention. The phone
must provide `curl` for the exit-IP checks. Another app's Always-on VPN is
never overwritten.

New profiles are imported over a temporary loopback-only HTTP server and ADB
USB forwarding. Only the VPN JSON is served; credentials are not included.
The downloaded profile is stored by sing-box with auto-update disabled, so
the temporary server and import forwarding are removed after import. Existing
`PC Proxy` profiles are reused, not overwritten. VPN mode is detected by
sing-box from the profile's TUN inbound.

All captured TCP uses the authenticated upstream proxy. DNS uses HTTPS through
the same relay. Other UDP, including QUIC, is blocked because this HTTP proxy
does not provide UDP transport; apps that require UDP may not work. This is
not a claim that an HTTP proxy can carry every IP protocol.

Verification: with VPN active and global HTTP proxy disabled, open
`https://api.ipify.org` in Chrome. Device `curl https://api.ipify.org` without
`--proxy` also checks VPN routing. Confirm the upstream exit IP. Android's
VPN lockdown prevents direct connections if the VPN stops; disconnecting USB
also makes the proxy path unavailable.

To return to direct internet intentionally, use **Disconnect Proxy** in the
desktop UI, or disable VPN lockdown/Always-on VPN in Android settings and stop
sing-box. Do not disable lockdown merely to hide a relay failure.
