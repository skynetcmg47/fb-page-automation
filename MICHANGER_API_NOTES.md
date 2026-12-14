# MiChanger API findings

Recorded: 2026-12-11 (Asia/Bangkok).
Purpose: reference for later integration with this workspace's Android tools.

## Installed app and active API

- Product and version: MiChangerPlus 5.4.0, verified from the running executable.
- Executable: `C:\Users\admin\Downloads\michange\michange\michange\Michanger\app-5.4.0\MiChangerPlus.exe`
- Observed process ID: 13232 (session-specific; do not hard-code).
- Active HTTP prefix: `http://localhost:9999/`.
- Windows HTTP service state associates this prefix with the MiChanger process.
- Embedded symbols include `HttpListener`, API configuration, and API docs.
- Port is configurable; 9999 is the observed value, not a verified default.

Checking TCP listeners owned by the app process alone did not reveal the API.
Windows HTTP.sys handles the listener. Inspect registered URLs and app processes:

```powershell
netsh http show servicestate view=requestq verbose=yes
```

## Verified read-only requests

### Health check

`GET http://localhost:9999/test` returned HTTP 200, `application/json`:

```json
{
  "Name": "TEST",
  "Success": true,
  "Message": "Test API",
  "ProcessTime": "0 (ms)"
}
```

### List backups

`GET http://localhost:9999/getlist?type=all` returned HTTP 200 and a root JSON
array containing 5 backups at inspection time. Each item exposes these fields:

`FileName`, `Email`, `Note`, `CreatedAt`, `LastRestore`, `FileSize`, `CustomPackages`.

Field value types, date formats, size units, and nullability were not recorded.
Backup names, account emails, and record values are intentionally omitted.
Count is a snapshot, not a fixed limit.

Built-in docs also list `/getlist?type=[PHONE_TYPE]`, with `SamsungS9` as an
example. Phone-type filtering was not tested.

```powershell
$baseUrl = 'http://localhost:9999'
$backups = Invoke-RestMethod "$baseUrl/getlist?type=all" -TimeoutSec 20
$backups | Select-Object FileName, CreatedAt, LastRestore, FileSize
```

## Restore contract: documented, not executed

Embedded docs list these request forms:

```http
GET /restore?serial=[PHONE_SERIAL]
GET /restore?serial=[PHONE_SERIAL]&filename=[FILENAME]&lat=[LAT]&long=[LONG]
GET /restore?serial=[PHONE_SERIAL]&gmail=[GMAIL]&lat=[LAT]&long=[LONG]
```

- `serial` selects the target Android phone.
- `filename` selects a backup by file name. Preserve the returned `FileName`
  and URL-encode query values.
- `gmail` is another documented backup-selection parameter.
- Docs show `lat` and `long`; omission/default behavior is unverified.
- Intended selected-file request is `/restore?serial=...&filename=...`.
  Acceptance of this exact parameter combination remains untested.
- Serial-only selection behavior, device compatibility, restore response schema,
  completion behavior, and errors are unknown.

Restoring can overwrite phone data. Require explicit confirmation of both the
target phone and selected backup before sending a restore request.
No restore, backup, proxy, SIM, location, or device-info mutations were invoked.

## Other endpoints found in embedded documentation

These endpoints were not executed:

| Endpoint | Documented purpose / parameters |
| --- | --- |
| `/change` | Change device info; `serial`, brand/model/OS/country/carrier filters, custom carrier, location, `factory_reset` |
| `/backup` | Backup and change device info; `serial`, `note`, `filename`, `factory_reset`, `full` |
| `/backuponly` | Backup only; `serial`, `note`, `filename`, `full` |
| `/changelocationonly` | Change location; `serial`, `lat`, `long`, `wipe` |
| `/changesimonly` | Change SIM info; `serial`, country/carrier filters, custom carrier, `wipe` |
| `/getcarrier` | Carrier lookup; `country`, for example `us` or `vn` |
| `/setproxy` | HTTP proxy; `serial`, `proxy=HOST:PORT` |
| `/clearproxy` | Clear HTTP proxy; `serial` |
| `/setsocks` | SOCKS; `serial`, `socks=HOST:PORT`, with credential/IP variants |
| `/clearsocks` | Clear SOCKS; `serial` |

Option values/defaults for `wipe`, `full`, and `factory_reset` are unverified.

## Integration checklist

1. Make base URL configurable and health-check `/test` before enabling actions.
2. Both verified calls succeeded without an explicit API key or authentication
   header. Authentication/licensing requirements for other actions are unknown.
3. Populate a backup picker from `/getlist?type=all`; handle empty lists, missing
   fields, malformed responses, and API errors.
4. Select an authorized ADB device; verify its serial matches the MiChanger
   target. Cross-checking device visibility remains untested.
5. Confirm backup and target phone before restore. Check phone-type compatibility
   and required parameters before the first live restore.
6. Encode query strings with Python `urllib.parse.urlencode` or equivalent.
7. Run HTTP calls outside the desktop UI thread; enforce request timeouts.
   A client timeout does not prove a restore stopped or failed.
8. Never automatically retry mutating GET requests, especially restore. Verify
   operation state first to avoid duplicate actions.
9. Keep API access local. No security audit was performed. Do not expose it
   publicly or log request URLs containing credentials/account data.

## Remaining validation

- Port persistence and behavior when MiChanger is closed, busy, or unlicensed.
- Backup field types, filename semantics, and phone-type compatibility rules.
- Restore acceptance with only `serial` and `filename`.
- Restore success/error schema and synchronous versus background execution.
- Progress/status availability and recovery after a client timeout.
- Effects on apps, account data, device identity, proxy/VPN settings, and reboots.

Evidence: local process/file inspection, embedded API documentation, Windows
HTTP service state, and the two read-only API requests above. No integration
code has been added yet.
