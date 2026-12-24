# Android media, proxy, and macro tools

## Simple desktop UI

### macOS

Run `./setup-macos.command` once (Homebrew required), then double-click
`android-tools.command`. This creates a Python 3.13 environment with Tcl/Tk,
Pillow, PyAV, and macOS Keychain support; installs FFmpeg, scrcpy, and Tesseract;
and uses your Android SDK's ADB or downloads Google's macOS platform-tools.
Node.js 22.12+ is required for macros. Existing nvm installations are supported,
including when launching from Finder. USB debugging must be enabled and authorized.

Android may ask for a Play Protect security scan when installing a helper/APK.
Complete that prompt on the phone; do not disable Play Protect. If installation
times out on the Mac, wait for the phone's pending installation to finish before
starting recording or replay, since a late update can restart the keyboard.

Open the standalone cleaner with `Open Video Cleaner.command`. Launchers work
from other working directories and paths containing spaces. CLI commands use
`.venv/bin/python`, for example `.venv/bin/python copy_media.py --help`.

Proxy credentials use macOS Keychain, not plaintext files. Windows DPAPI credentials
cannot be reused on Mac: enter them again with **Change Credentials**. Windows
launchers and credential storage are unchanged. Review-image safety checks use
Pillow; animated Reel previews use English Tesseract OCR with the same strict
toolbar-layout checks. Ambiguous or unsupported screens still abort without tapping.

Local app APKs are not tracked. Copy your authorized APKs/split bundles into
`tools/apps/` as described in **Install apps**; installing tools does not download
Facebook/Gmail APKs or copy your Windows media and saved macros.

Validation: `.venv/bin/python -m unittest discover -s tests -v` and
`npm --prefix macro_engine test`. Device acceptance requires an explicit serial;
use only the dedicated offline verifier, not a live publishing workflow.
Mac device smoke tests: `.venv/bin/python tests/live_macos.py --serial SERIAL`.
This imports generated media into unique test albums and deletes only its own
test files, verifies mirroring and Keychain, and checks a temporary USB relay.
It does not publish, comment, or alter production proxy/VPN settings.
See `MACOS_TEST_REPORT.md` for verified coverage and remaining production checks.

### Windows

**Double-click `android-tools.cmd`.** One plain Windows window covers proxy
setup, photo/video imports, local APK installation, macros, and scrcpy screen mirroring/control. Python 3.9+
with Tcl/Tk is required. Random photo downloads additionally require Pillow;
other tools need no pip packages. The launcher opens windowless Python, with no
console prompts during normal use. Existing command-line launchers still work.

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
- **Remove Imported Media** permanently deletes photos/videos in the selected
  phone's `Pictures/Imports`, `Movies/Imports`, and app-created `AndroidToolsReel_*`
  video albums, including random photos and imported Reel/Douyin videos. Confirmation
  is required (default: No). Matching media placed manually in these import folders
  is also removed. Gallery/library entries are deleted and remaining files/entries
  are checked. Camera photos, other albums, and PC originals are kept. Symlinked
  paths are never deleted. Progress reports partial failures; deletion cannot be undone.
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

### Douyin Reels

The **Douyin Reels** tab accepts a long list of Douyin links or pasted share text,
downloads through Savetik, and cleans each file with the bundled `video_processor`
module. Each video publishes to **one** selected Facebook Page, rotating through
checked Pages in loaded list order. More links can be added while running.
Use videos you have permission to download and publish.

Setup:

- The cleaner lives in this repo under `video_processor/`; no sibling project is
  required. From this repo root, install its SEI dependencies with
  `python -m pip install -e ".[sei]"`.
- Cleaning requires Python 3.11+, PyAV, FFmpeg and FFprobe. The worker prefers the
  repo's `.venv/Scripts/python.exe` when present, otherwise its own
  Python interpreter. Existing tools keep their previous Python requirements.
- Standalone cleaner CLI: `python -m video_processor --help`. Its desktop UI is
  available through `Open Video Cleaner.cmd`; details are in
  `video_processor/README.md`. Cleaner tests run with
  `python -m unittest discover -s tests -p "test_video_processor_*.py" -v`.
- Keep selected phone unlocked with Business Suite in English, signed in with
  access to selected Pages. Close existing composers or comment screens first.
- For **Auto Link** comments, configure `WORKERLINKS_SECRET` in the environment or
  the local `.shortlink-credentials.json` file described below. The bundled Python
  client needs no Node/npm or sibling `shortlink` checkout.
- Unicode Page names first use an unchanged ASCII segment when available (for
  example, `Damir Toma` for the reported Page name). Results must still match
  the full original Page name and business/account exactly. Search text is not
  treated as Page identity, and no accents are removed from identity checks.
- When starting a session with Unicode Page names, an optional consent prompt
  allows Recorder keyboard fallback if ASCII search cannot uniquely identify
  the Page or no useful ASCII segment exists. Without consent, no keyboard is
  installed or selected automatically. With consent, the bundled helper may be
  installed/enabled and selected temporarily; previous keyboard/subtype is
  restored after each Unicode input, unless you change keyboards manually.
  Macro Setup is not required to leave Recorder keyboard selected.

1. Select device, open **Douyin Reels**, then **Load Pages**. Check individual
   Pages, **Select All Pages**, or **Select All Visible** after filtering. Hidden
   selections stay checked; duplicate names within one group are blocked.
   Successful loads save Pages per phone and restore automatically when selecting
   that phone, including after restarting Android Tools. Selections and publishing
   results are not saved. The button becomes **Reload Pages** to scan again;
   failed reloads retain the previous list. Saved lists do not expire, so reload
   after changing the Business Suite account or its available Pages. Lists and
   timestamps live in `%LOCALAPPDATA%\AndroidTools\douyin-pages.json` (under the
   home directory when `LOCALAPPDATA` is unavailable).
2. Paste one video per line: `https://v.douyin.com/.../`,
   `https://www.douyin.com/video/...`, or share text containing one video link.
   Invalid lines are reported independently. Profiles, collections and photo
   carousels remain unsupported. Repeated normalized links/video IDs are skipped
   within the session, including later additions. Identical downloaded files are
   also blocked before cleaning/publication; different short-link aliases with
   different encodings cannot always be recognized as the same source video.
3. Enter required **Reel title / caption**. Choose comment mode **None**, **Manual**,
   or **Auto Link**. Caption and manual comment accept printable ASCII only;
   caption is the existing Reel caption, not a separate Facebook title field.
   Empty manual comment also skips commenting.
4. Click **Start Douyin Queue** and confirm immediate publication. Selected Pages,
   caption and comment mode stay fixed during the session. Every accepted video
   keeps its assigned Page even if download, cleaning or publication fails.
5. Paste more lines and click **Add to Queue** while running (up to 1 MiB per
   addition; split larger lists). Input clears after acknowledgment unless errors
   need correction. Empty queue waits for more links without touching the phone.
   **Stop Session** prevents new jobs and safely resolves any current submission.
6. Check the per-video queue's **Reel** and **Comment** columns; double-click for
   details. Completed video results remain separate even when Pages repeat.
   **Open Job Folder** opens retained artifacts.
7. If a session stops, inspect the last failed/Unknown job and return Meta Business
   Suite to Home. **Continue Remaining Jobs** becomes available after the worker
   exits and continues only jobs that never entered the publication pipeline.
   Original video/Page assignments, caption, comment mode and keyboard permission
   remain fixed. Published, Failed and Unknown jobs are never retried. Home must
   be verified before continuation; if it cannot be verified, remaining jobs stay
   available for another manual continuation attempt.
8. After restarting the app, use **Load Stopped Session** to select `session.json`
   in the retained session folder, with the original Android device selected.
   Loading does not publish anything; click **Continue Remaining Jobs** and confirm
   when ready. Sessions created before safe-continuation metadata was added cannot
   be resumed automatically. Sessions never auto-resume or retry uncertain posts.

Page discovery can enumerate the full list once when loading/refreshing Pages.
Each publication then uses Business Suite's **Search for accounts and profiles**
box, not scrolling to locate a Page. Exact Page name and business/account must
match, and Home identity must verify. Missing search or ambiguous/unverifiable
results fail safely with no scrolling fallback.
Page search/selection is preflighted before downloading the assigned video.
Keyboard restoration failure stops the session; it is not silently ignored.

**Auto Link** calls `https://short.dudutools.store/api/links` through the bundled
`shortlink_client.py` after each Reel is verified Published. It requests one fresh
link to `https://readmore24.online/nbwt4d`, validates the returned HTTPS URL, and
posts that URL as the Page's comment. HTTP timeout is 15 seconds; the client process
has a 30-second deadline and is terminated on Stop. Redirects and automatic retries
are disabled. Generation or comment failure leaves the
Reel published and continues when Home recovery is safe. Unknown comments or
publications are never automatically resubmitted; inspect the Page manually.
Failed or Unknown publication jobs do not stop the queue: it returns to a verified
Business Suite Home, then continues with the next assigned video/Page without
retrying or reassigning the failed/Unknown job. If Home cannot be recovered safely,
remaining jobs stop for manual inspection.
Both **Reel insights** and **Post insights** layouts are supported when reading
Reel timestamps and returning Home. Recovery retries transient UI-read failures
without blind navigation; persistent failures include the underlying reason in
Progress. Existing unowned composers/drafts are not discarded.

Auto Link reads nonempty `WORKERLINKS_SECRET` from the environment first, otherwise
the repo-local `.shortlink-credentials.json` (resolved relative to the client, not
the working directory). Its format is:

```json
{"WORKERLINKS_SECRET": "replace-with-worker-secret"}
```

This file contains a plaintext secret and must never be committed or shared.
It is Git-ignored. Existing credentials were copied once during this integration;
runtime never reads another checkout. On another machine, configure the secret
locally. After rotating the Worker's secret, update this file or the environment
and restart Android Tools so it inherits environment changes. Missing or malformed
configuration reports setup instructions; HTTP 401/403 means check the secret
and Cloudflare access rules, not necessarily an invalid credential. The client
identifies itself as `AndroidTools/1.0` because Cloudflare can block Python's
default User-Agent with HTTP 403 (error 1010) before Worker authorization runs.
HTTP 429 means rate limited, and timeout/network errors require checking connectivity.
Failures never log the secret or raw server response. Manual and None comment
modes do not require credentials. Standalone client usage (creates a real link):
`python shortlink_client.py "https://readmore24.online/nbwt4d"`.

Cleaning removes identifying MP4 tags and positively matched H.264 encoder SEI,
without cropping, visual edits or re-encoding. **It does not detect or remove
proprietary invisible pixel/audio watermarks.** Unknown SEI may remain. Missing
dependencies, unsupported inspection, cleaner failure or incomplete verification
stop publication; the original file is never used as an uncleaned fallback.

Jobs live under `%LOCALAPPDATA%/AndroidTools/douyin-jobs/<job-id>/` (fallback:
`~/AndroidTools/douyin-jobs/`). After each verified publication and optional comment
attempt, Douyin Reels removes that job's imported phone video, gallery entry and
empty import album, plus PC `original.mp4` and `cleaned.mp4`. JSON cleaning reports
and results remain. Comment failure does not prevent cleanup of a verified Reel.
Failed or uncertain publications retain media for inspection; their PC copies
expire with the session. Unverified phone uploads are not automatically removed.
Phone or PC media cleanup failure preserves **Published**, logs a warning with
remaining files, and continues to the next queued video. Cleanup warnings appear
in the session summary and do not count as publication failures. Other phone media
and standard Reels are unchanged.
Savetik/CDN access challenges,
rate limits and unsupported responses stop safely; no challenge bypass or automatic
download retries are attempted. Downloads have a 1 GiB / 20-minute limit.

Each session also keeps `<session-id>/session.json` plus per-video status JSON
files. Assignments are written before publication; per-video status files update
during processing, and the session summary includes all accepted jobs at exit.
Only the 3 most recently created sessions are kept across all devices. Older
inactive sessions and their owned job folders are deleted, including stopped
sessions that could otherwise continue. Resuming does not make a session newer.
Retention runs before downloads and at session exit. Active sessions are protected
and may temporarily exceed the limit. Legacy job folders with no identifiable
session are kept with a warning rather than deleted by guesswork.

Comments target the exact newly verified Reel and selected Page, not an arbitrary
first Reel. Submission happens once, followed by matching-text/Page verification.
Failed or uncertain commenting never changes a verified Reel's **Published**
status. An uncertain comment is **Unknown** and is never automatically retried;
inspect before rerunning, since rerunning republishes the Reel too. Remaining
Pages continue only after recovery to verified Home. Overall success requires
all requested Reels and comments to be verified.

**Stop After Current Page** cancels download between chunks, waits for an active
cleaner to finish safely without uploading, or prevents further submissions.
Already submitted Reels/comments are verified before stopping. Existing draft
comments are preserved and never overwritten.

### Facebook Reels

The **Facebook Reels** tab publishes one Windows video with one shared title/caption
to multiple selected Facebook Pages through the logged-in Meta Business Suite app.
No Meta API token, root, keyboard installation, or additional Python packages are
required. Keep Business Suite in English, the phone unlocked, and do not touch the
phone or use scrcpy controls while loading Pages or publishing.

1. Select an authorized phone, open **Facebook Reels**, and click **Load Pages**.
   Pages are grouped by the business/account labels shown in Business Suite.
   Login, permission prompts, and existing drafts must be handled manually first.
2. Filter by business/account or search; Ctrl/Shift selects multiple rows.
   **Select All Visible** adds visible Pages to selection; hidden selections remain
   selected. **Clear Selection** clears every selection. Duplicate Page names within
   the same group are marked **Ambiguous** and cannot be selected for publication.
3. Click **Choose Video** and select one nonempty video from the PC. Enter required
   **Reel title / caption**. This is the Reel's caption, not a separate title field.
   Only printable ASCII is supported; Unicode, emoji, newlines, and control
   characters are rejected before the batch starts. Punctuation is safely quoted.
4. Click **Publish Reels** and review the confirmation listing the device, video,
   caption, and all selected Pages. Confirm once to publish immediately to Facebook.
   Scheduling, Instagram cross-posting, boosting, and music editing are not included.

The video is copied once into a unique `Movies/AndroidToolsReel_<batch>` album.
Copy size and Android media-library indexing are verified before composition.
Only that album's single video is selected; the script never assumes the first
video in Gallery is the right one. Windows originals and phone imports are kept.
The phone must support the video's format; this tool does not transcode it.

New Pages showing **No reels to show yet** are treated as empty; their **Create reel**
button is never opened by the pre-publish content check.

Each Page is switched and verified before publishing. **Published** requires a
new entry in Published Reels with the matching caption and a recent device-local
timestamp, distinguishable from content seen before submission. Verification
polls for up to 180 seconds. Animated previews can block Android's UI hierarchy;
the editor's **Next** button alone can fall back to built-in Windows English OCR.
This requires the known editor activity and all six toolbar labels in their
expected order. Screenshots stay local and temporary files are removed. If English
OCR is unavailable or the layout cannot be verified, the batch stops safely;
coordinates are never guessed, and OCR never taps Share. Other unreadable or
unsupported composer screens also stop safely. Long captions that are truncated in Reel
insights may not be verifiable; use short captions when testing.

Safe failures before Share may continue to the next Page only after recovery to
Home. A failure after Share is **Unknown**, stops the batch, and is never retried
automatically: inspect that Page before another attempt to avoid duplicate posts.
**Stop After Current Page** prevents starting another Page and completes current
submission verification; if Share has not been attempted, it can stop earlier.
Remaining Pages become **Skipped**. Double-click a Page row for result details.
Results remain visible for the current app session; reloading Pages or closing
the app clears them. Changing the device clears the loaded list and selection.

Reels work shares the Tools/Macros operation lock and Progress log. Tab switching
and screen mirroring remain available, but manual phone input can invalidate the
automation. No proxy/VPN settings or account access are changed. No live posts
are needed to run the mocked Python tests:

```powershell
python -m unittest discover -s tests -v
```

### Facebook Posts

Use **Facebook Posts** to publish the same text to one or more Facebook Pages
through the selected phone's Meta Business Suite app. No video file is required.

1. Select an authorized phone, keep it unlocked, and use Business Suite in English.
2. Open **Facebook Posts > Load Pages**. Filter by business/account or search,
   then select Pages with Ctrl/Shift or **Select All Visible**. Hidden selections
   remain selected; ambiguous names cannot be published.
3. Enter **Post text**, for example:
   `Check this video out: https://www.facebook.com/share/r/199duzEVFV/`
   Text and URL punctuation are preserved. Printable ASCII only; blank text,
   Unicode, emoji, newlines, and control characters are rejected.
4. Click **Publish Posts**, review the full text, device, and target Pages, and
   confirm immediate publication. Each selected Page receives identical text.

Links are entered as text; Business Suite controls any link preview. The tool does
not download or upload linked videos, invoke Reel sharing, schedule posts, create
ads, or share to Instagram. Facebook-only destination and exact composer text are
verified before submission. Existing drafts are never overwritten or discarded;
safe recovery discards only the composer opened by this batch.

Publication uses Business Suite's **Published > Posts > List** view. A new entry
must match the complete text and a recent device-local timestamp, distinct from
the pre-submit snapshot. Verification polls for up to 180 seconds. Truncated text,
unsupported list layouts, or uncertain results cannot prove success. **Unknown**
stops the batch without automatic retry; inspect the Page before trying again.
Safe failures before submission can continue only after recovery to Home.

On Windows, built-in image support verifies **Publish now** selected and **Boost
post** unchecked using indicators located from the UI hierarchy. The supported
review screen uses the light theme. Unsupported indicators or unreadable states
stop safely; publication coordinates are never guessed. Screenshots stay local
and temporary files are removed. No extra image library or keyboard is installed.

**Stop After Current Page** prevents further submissions and finishes verification
of any post already submitted. Each Page shows **Pending**, **Publishing**,
**Published**, **Failed**, **Unknown**, or **Skipped**; double-click for details.
Posts and Reels keep independent text, selections, and results while sharing the
global device-operation/Macros lock. Reloading Pages or changing devices clears
the loaded Posts selection; results are session-only. Keep the phone untouched
during automation. Tests use mocks and never publish live posts.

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

Local downloads obtained on December 23, 2026 are available in this checkout:

| App | Version | Android minimum | ARM build | Local installer input |
| --- | --- | --- | --- | --- |
| Facebook | 591.1.0.61.56 | 8.0 (API 26) | armeabi-v7a | `tools/apps/facebook.apk` |
| Facebook Lite | 543.0.0.6.108 | 8.0 (API 26) | arm64-v8a | `tools/apps/facebook-lite.apk` |
| Gmail | 2026.12.07.1044564123.Release | 7.0 (API 24) | arm64-v8a | `tools/apps/gmail/` |
| Meta Business Suite | 583.0.0.66.102 | 7.0 (API 24) | armeabi-v7a | `tools/apps/meta-business-suite.apk` |

Gmail is extracted as a complete split set, including its ABI, density, and
language splits. **Install Gmail** uses the extracted files, not the archive:

```text
tools/apps/gmail/base.apk
tools/apps/gmail/config.arm64_v8a.apk
tools/apps/gmail/config.xxhdpi.apk
tools/apps/gmail/config.*.apk
```

Downloads came from APKPure. Every APK passed signature verification, with
trust anchored in official Facebook or Google assetlinks signing identities.
Rotated keys were checked through Android SDK-verified certificate lineages;
Gmail's newer key is not listed directly in Google's assetlinks file.
Meta Business Suite matches the official Facebook signing keys;
the assetlinks reference is Facebook, not a package-specific Business Suite
entry. ZIP integrity, package IDs, and split version consistency were checked.
Source URLs, SHA-256 hashes, and per-APK verification output are recorded in
`tools/apps/downloads.json`; official certificate references are retained in
`tools/apps/publisher-assetlinks/`. Gmail's original archive is retained as
`tools/apps/gmail.xapk`.

The phone was disconnected during these downloads. These builds have not been
installed or runtime-tested on it. Confirm its actual SDK and supported ABIs
before installation: Facebook and Business Suite need 32-bit ARM support;
Lite and Gmail need 64-bit ARM support. An ARM64 device is not necessarily
32-bit-compatible. These files remain ignored by Git and must be copied
separately to another checkout.

Place your predownloaded, trusted standalone APKs at these fixed paths relative
to this project folder (rename the files as shown):

```text
tools/apps/facebook.apk
tools/apps/facebook-lite.apk
tools/apps/gmail.apk
tools/apps/meta-business-suite.apk
```

For a split APK release, use a matching folder instead of the standalone file.
For example, a Meta Business Suite ARM64 split set would use:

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
set **Random photos** to 1-50 (default: 1), choose a photo type, and click
**Download Random Photos**:

- **People / avatars** (default): face-focused sample portraits from Pravatar.
- **Mixed: people + scenery**: alternates Pravatar portraits and Picsum photos,
  starting with a portrait. Select at least two photos to include both sources.
- **Scenery**: random Picsum photos, without a people/face filter.

Each action downloads square JPEGs on the PC, automatically edits them, then
imports them into the selected phone's `Pictures/Imports` gallery folder. Square images avoid the
old tall crop when choosing a profile picture; circular crops can still trim
corners. Local files chosen with **Choose Files** remain unchanged.
These are third-party sample images; use images you have permission to use for
public profiles.
No API key is needed. Install Pillow for this feature using the same Python
interpreter as Android Tools:

```powershell
py -3 -m pip install Pillow
```

If Pillow is missing, Progress gives an installation command for the worker's
exact interpreter before any downloads begin. Other tools still work without it.
PC internet is required; phone internet is not. Downloads use the PC network,
not the phone's VPN.

Each photo receives a randomized 1-3% center crop from each edge, brightness
and contrast factors of 0.96-1.04, and a saturation factor of 0.94-1.06. EXIF
orientation is applied first. Photos are resized to 1000 x 1000 and exported
as fresh RGB JPEGs at quality 92, without source EXIF (including GPS), IPTC,
XMP, comments, or color profiles. Exported photos are decoded for verification
and must differ from downloaded bytes before import. Processing failures never
fall back to importing the original.

These edits do not remove visible logos or guarantee invisible-watermark
removal, duplicate-detector evasion, or globally unique content.

The window stays responsive. Progress shows downloads, editing, imports,
errors, and the final count of photos copied and indexed. Existing local-file selection
is unchanged. Conflicting tools and device changes are locked during import.
Random selection can repeat photos; unique content is not guaranteed.

Downloads have a 30-second network timeout and a 20 MB limit per image.
Empty, non-JPEG, oversized, or incomplete responses are rejected before copy.
Decoded images above 20 megapixels and decompression-bomb warnings are rejected.
Failed images are reported while remaining images continue; no automatic retry
occurs. Downloaded and edited temporary PC files are removed after each attempt,
and the temporary directory is cleaned when the operation exits normally, including handled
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
