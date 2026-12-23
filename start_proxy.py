import argparse
import base64
import ctypes
from ctypes import wintypes
import getpass
import http.server
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ElementTree
import zipfile

ROOT = Path(__file__).resolve().parent
CREDENTIALS = ROOT / ('.proxy-credentials.macos' if sys.platform == 'darwin' else '.proxy-credentials.dat')
PACKAGE = 'io.nekohasekai.sfa'

def hidden_process_options():
    return {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}

def adb_run(adb, *arguments, timeout=45):
    result = subprocess.run([str(adb), *arguments], capture_output=True, text=True,
                            encoding='utf-8', errors='replace', timeout=timeout,
                            **hidden_process_options())
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip() or 'ADB command failed')
    return result.stdout.strip()

def find_adb(explicit=None):
    if explicit:
        if not Path(explicit).is_file():
            raise RuntimeError(f'ADB does not exist: {explicit}')
        return explicit
    executable = 'adb.exe' if os.name == 'nt' else 'adb'
    candidates = [shutil.which('adb'), ROOT / 'tools/platform-tools' / executable,
                  Path(os.environ.get('ANDROID_HOME') or os.environ.get('ANDROID_SDK_ROOT') or
                                      str(Path.home() / 'Library/Android/sdk')) / 'platform-tools' / executable,
                  ROOT / 'tools/scrcpy' / executable]
    if os.name == 'nt':
        candidates.append(Path.home() / 'AppData/Local/Android/Sdk/platform-tools/adb.exe')
    downloads = Path.home() / 'Downloads'
    candidates.extend(path for pattern in (f'scrcpy*/{executable}', f'scrcpy*/scrcpy*/{executable}')
                      for path in downloads.glob(pattern))
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return str(candidate)
    print('Downloading Android platform-tools from Google...', flush=True)
    tools = ROOT / 'tools'
    tools.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=tools) as temporary:
        archive = Path(temporary) / 'platform-tools.zip'
        platform = {'win32': 'windows', 'darwin': 'darwin', 'linux': 'linux'}.get(sys.platform)
        if platform is None:
            raise RuntimeError(f'Unsupported platform: {sys.platform}. Install ADB and add it to PATH.')
        with urllib.request.urlopen(f'https://dl.google.com/android/repository/platform-tools-latest-{platform}.zip',
                                    timeout=120) as response, archive.open('wb') as output:
            shutil.copyfileobj(response, output)
        with zipfile.ZipFile(archive) as bundle:
            for member in bundle.infolist():
                destination = (tools / member.filename).resolve()
                if not destination.is_relative_to((tools / 'platform-tools').resolve()):
                    raise RuntimeError('Unexpected path in platform-tools archive.')
            bundle.extractall(tools)
    adb = tools / 'platform-tools' / executable
    if not adb.is_file():
        raise RuntimeError(f'Downloaded platform-tools did not contain {executable}.')
    if os.name != 'nt':
        adb.chmod(adb.stat().st_mode | 0o111)
    return str(adb)

def select_device(adb, requested=None, timeout=120):
    adb_run(adb, 'start-server')
    deadline = time.monotonic() + timeout
    announced = False
    while True:
        entries = [line.split() for line in adb_run(adb, 'devices', '-l').splitlines()[1:]
                   if len(line.split()) >= 2]
        ready = [entry for entry in entries if entry[1] == 'device'
                 and (not requested or entry[0] == requested)]
        if ready:
            if len(ready) > 1:
                for index, entry in enumerate(ready, 1):
                    print(f"{index}. {' '.join(entry)}")
                if not sys.stdin.isatty():
                    raise RuntimeError('Multiple devices connected. Pass --serial SERIAL.')
                choice = input('Choose device number: ').strip()
                if not choice.isdigit() or not 1 <= int(choice) <= len(ready):
                    raise RuntimeError('Invalid device number.')
                ready = [ready[int(choice) - 1]]
            print(f"Connected: {' '.join(ready[0])}", flush=True)
            return ready[0][0]
        if not announced:
            print('Waiting for phone. Connect USB, enable USB debugging, and approve authorization on phone.', flush=True)
            announced = True
        if time.monotonic() >= deadline:
            states = ', '.join(f'{entry[0]} ({entry[1]})' for entry in entries) or 'none'
            raise RuntimeError(f'No authorized device ready. Detected: {states}')
        time.sleep(2)

class Phone:
    def __init__(self, adb, serial):
        self.adb = adb
        self.serial = serial

    def run(self, *arguments, timeout=45):
        return adb_run(self.adb, '-s', self.serial, *arguments, timeout=timeout)

    def shell(self, *arguments):
        return self.run('shell', shlex.join(arguments))

    def window(self):
        last_error = None
        for attempt in range(4):
            path = f'/data/local/tmp/proxy-launcher-{os.getpid()}-{secrets.token_hex(6)}.xml'
            try:
                output = self.shell('sh', '-c', f'uiautomator dump --compressed {shlex.quote(path)} 2>&1')
                if 'ERROR:' in output or 'Exception' in output:
                    raise RuntimeError(output)
                window = ElementTree.fromstring(self.shell('cat', path))
                if window.tag != 'hierarchy' or next(window.iter('node'), None) is None:
                    raise RuntimeError('Android returned an empty screen hierarchy.')
                return window
            except (RuntimeError, ElementTree.ParseError, subprocess.TimeoutExpired) as error:
                last_error = error
            finally:
                try:
                    self.shell('rm', '-f', path)
                except (RuntimeError, subprocess.TimeoutExpired):
                    pass
            if attempt < 3:
                time.sleep(0.5 * (attempt + 1))
        raise RuntimeError(f'Cannot read Android screen after 4 attempts. Keep phone unlocked and rerun. Last error: {last_error}') from last_error

    @staticmethod
    def find(window, label):
        return next((node for node in reversed(list(window.iter('node')))
                     if label in (node.get('text'), node.get('content-desc'))), None)

    def tap(self, node):
        if node.get('enabled') == 'false':
            raise RuntimeError('Android control is disabled. Check phone screen.')
        left, top, right, bottom = map(int, re.findall(r'\d+', node.get('bounds', '')))
        self.shell('input', 'tap', str((left + right) // 2), str((top + bottom) // 2))
        time.sleep(0.6)

    def click(self, label, required=True):
        deadline = time.monotonic() + 15
        while True:
            node = self.find(self.window(), label)
            if node is not None:
                self.tap(node)
                return True
            if not required:
                return False
            if time.monotonic() >= deadline:
                raise RuntimeError(f'Cannot find "{label}". Unlock phone; sing-box and Android settings must use English.')
            time.sleep(0.5)

    def back(self):
        self.shell('input', 'keyevent', 'KEYCODE_BACK')
        time.sleep(0.6)

    def wait_for(self, predicate, message, timeout=120):
        deadline = time.monotonic() + timeout
        while True:
            window = self.window()
            if predicate(window):
                return window
            if time.monotonic() >= deadline:
                raise RuntimeError(message)
            time.sleep(1)

    @staticmethod
    def related(window, label, predicate):
        node = Phone.find(window, label)
        parents = {child: parent for parent in window.iter() for child in parent}
        while node is not None:
            matches = [child for child in node.iter('node') if predicate(child)]
            if len(matches) == 1:
                return matches[0]
            if len(matches) > 1:
                break
            node = parents.get(node)
        raise RuntimeError(f'Cannot locate Android control for "{label}". Check phone screen.')

    def set_switch(self, label, enabled):
        for attempt in range(4):
            window = self.window()
            if self.find(window, label) is not None:
                break
            bounds = next(window.iter('node')).get('bounds')
            left, top, right, bottom = map(int, re.findall(r'\d+', bounds))
            self.shell('input', 'swipe', str((left + right) // 2), str(bottom * 3 // 4),
                       str((left + right) // 2), str(bottom // 3), '400')
        control = self.related(window, label, lambda node: node.get('checkable') == 'true')
        if (control.get('checked') == 'true') != enabled:
            self.tap(control)
            return True
        return False

    def dashboard(self):
        self.shell('am', 'start', '-n', f'{PACKAGE}/.compose.MainActivity')
        self.wait_for(lambda window: any(node.get('package') == PACKAGE for node in window.iter('node')),
                      'Unlock phone and allow sing-box to open.')
        for attempt in range(5):
            window = self.window()
            dismiss = self.find(window, 'No thanks')
            if dismiss is not None and dismiss.get('package') == PACKAGE:
                self.tap(dismiss)
                continue
            if self.find(window, 'Close sheet') is not None:
                self.back()
                continue
            dashboard = self.find(window, 'Dashboard')
            if dashboard is not None:
                self.tap(dashboard)
                return
            back = self.find(window, 'Back')
            if back is None:
                raise RuntimeError('Check sing-box screen for a pending permission or dialog.')
            self.back()
        raise RuntimeError('Could not return to sing-box dashboard.')

def install_app(phone):
    if f'package:{PACKAGE}' in phone.shell('pm', 'list', 'packages', PACKAGE).splitlines():
        return
    abi = phone.shell('getprop', 'ro.product.cpu.abi')
    apks = sorted((ROOT / 'tools/sing-box').glob(f'SFA-*-{abi}.apk'))
    if not apks:
        raise RuntimeError(f'No bundled sing-box APK for {abi}. Expected tools/sing-box/SFA-*-{abi}.apk.')
    print(f'Installing {apks[-1].name}...', flush=True)
    result = phone.run('install', '-r', str(apks[-1]), timeout=180)
    if 'Success' not in result:
        raise RuntimeError(f'sing-box installation failed: {result}')

def import_profile(phone, name='PC Proxy'):
    print(f'Importing {name} profile over USB...', flush=True)
    content = (ROOT / 'phone-vpn.json').read_bytes()
    route = '/' + secrets.token_urlsafe(24) + '.json'

    class ProfileHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != route:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, *arguments):
            pass

    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), ProfileHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = None
    try:
        port = int(phone.run('reverse', 'tcp:0', f'tcp:{server.server_port}'))
        url = f'http://127.0.0.1:{port}{route}'
        link = ('sing-box://import-remote-profile?url=' + urllib.parse.quote(url, safe='')
                + '#' + urllib.parse.quote(name, safe=''))
        phone.shell('am', 'start', '-a', 'android.intent.action.VIEW', '-d', link,
                    '-n', f'{PACKAGE}/.compose.MainActivity')
        phone.wait_for(lambda window: phone.find(window, 'OK') is not None,
                       'Profile import dialog did not appear.', timeout=30)
        phone.click('OK')
        phone.wait_for(lambda window: phone.find(window, 'Create') is not None,
                       'Profile creation screen did not appear.', timeout=30)
        phone.set_switch('Auto Update', False)
        phone.click('Create')
        phone.wait_for(lambda window: phone.find(window, 'Create') is None
                       and any(phone.find(window, label) is not None for label in ('Edit Profile', 'Dashboard')),
                       'Profile import failed. Check sing-box screen.', timeout=45)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
        if port is not None:
            phone.run('reverse', '--remove', f'tcp:{port}')

def configure_app(phone):
    phone.dashboard()
    phone.click('Expand', required=False)
    if phone.find(phone.window(), 'PC Proxy') is None:
        if phone.find(phone.window(), 'Close sheet') is not None:
            phone.back()
        import_profile(phone)
        phone.dashboard()
    elif phone.find(phone.window(), 'Close sheet') is not None:
        phone.click('PC Proxy')
    phone.click('Settings')
    phone.click('Service')
    phone.set_switch('Allow Bypass', False)
    phone.back()
    phone.click('Profile Override')
    phone.set_switch('Enabled', False)
    phone.back()
    phone.click('Dashboard')
    if phone.find(phone.window(), 'Stop') is not None:
        if (phone.shell('settings', 'get', 'secure', 'always_on_vpn_app') != PACKAGE
                or phone.shell('settings', 'get', 'secure', 'always_on_vpn_lockdown') != '1'):
            configure_lockdown(phone)
            phone.dashboard()
        print('Refreshing VPN connection after USB relay setup...', flush=True)
        phone.click('Stop')
        phone.wait_for(lambda window: phone.find(window, 'Start') is not None,
                       'sing-box did not stop to refresh the USB relay connection.', timeout=30)
    if phone.find(phone.window(), 'Start') is not None:
        print('Starting VPN. Approve Android VPN permission on phone if asked.', flush=True)
        phone.click('Start')
    phone.wait_for(lambda window: phone.find(window, 'Stop') is not None,
                   'VPN did not start. Approve Android VPN permission on phone and check sing-box.')

def configure_lockdown(phone, enabled=True):
    print('Checking Always-on VPN and connection lockdown...' if enabled
          else 'Disabling sing-box connection lockdown and Always-on VPN...', flush=True)
    phone.shell('am', 'start', '-a', 'android.settings.VPN_SETTINGS')
    window = phone.window()
    if phone.find(window, 'Always-on VPN') is not None and phone.find(window, 'sing-box') is None:
        phone.back()
        window = phone.window()
    if phone.find(window, 'Always-on VPN') is None:
        gear = phone.related(window, 'sing-box', lambda node: node.get('content-desc') == 'Settings')
        phone.tap(gear)
    if phone.find(phone.window(), 'sing-box') is None:
        raise RuntimeError('Cannot confirm sing-box VPN settings. Refusing to change another VPN.')
    if enabled:
        phone.set_switch('Always-on VPN', True)
    changed = phone.set_switch('Block connections without VPN', enabled)
    if changed and enabled:
        window = phone.window()
        for label in ('Turn on', 'OK'):
            confirm = phone.find(window, label)
            if confirm is not None:
                phone.tap(confirm)
                break
    if not enabled:
        phone.set_switch('Always-on VPN', False)
    vpn_app = phone.shell('settings', 'get', 'secure', 'always_on_vpn_app')
    lockdown = phone.shell('settings', 'get', 'secure', 'always_on_vpn_lockdown')
    if enabled and (vpn_app != PACKAGE or lockdown != '1'):
        raise RuntimeError('Android did not enable VPN lockdown. Check phone VPN settings.')
    if not enabled and (vpn_app not in ('null', '') or lockdown == '1'):
        raise RuntimeError('Android did not disable VPN lockdown/Always-on VPN. Check phone VPN settings.')

def disconnect_proxy(adb, serial):
    phone = Phone(adb, serial)
    vpn_app = phone.shell('settings', 'get', 'secure', 'always_on_vpn_app')
    if vpn_app not in ('null', '', PACKAGE):
        raise RuntimeError(f'Another Always-on VPN is configured: {vpn_app}. Refusing to change it.')
    lockdown = phone.shell('settings', 'get', 'secure', 'always_on_vpn_lockdown')
    if vpn_app == PACKAGE or lockdown == '1':
        phone.shell('input', 'keyevent', 'KEYCODE_WAKEUP')
        phone.shell('wm', 'dismiss-keyguard')
        configure_lockdown(phone, enabled=False)
    print('Stopping sing-box on selected phone...', flush=True)
    phone.shell('am', 'force-stop', PACKAGE)
    for line in phone.run('reverse', '--list').splitlines():
        if line.split()[1:] == ['tcp:18080', 'tcp:18080']:
            phone.run('reverse', '--remove', 'tcp:18080')
            break
    print('Phone proxy disconnected. PC relay and saved credentials kept.', flush=True)

def check_phone_ip(adb, serial):
    phone = Phone(adb, serial)
    print('Checking selected phone public IP through its current connection...', flush=True)
    address = phone.shell('curl', '-fsS', '--connect-timeout', '10', '--max-time', '25',
                          '--noproxy', '*', 'https://api.ipify.org')
    try:
        return str(ipaddress.ip_address(address))
    except ValueError:
        raise RuntimeError('IP check returned an invalid IP address. Check phone connectivity and retry.') from None



class Blob(ctypes.Structure):
    _fields_ = [('size', wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_ubyte))]


def protect(data, decrypt=False):
    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    destination = Blob()
    library = ctypes.WinDLL('crypt32', use_last_error=True)
    if decrypt:
        result = library.CryptUnprotectData(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(destination))
    else:
        result = library.CryptProtectData(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(destination))
    if not result:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(destination.data, destination.size)
    finally:
        free = ctypes.WinDLL('kernel32').LocalFree
        free.argtypes = [ctypes.c_void_p]
        free(ctypes.cast(destination.data, ctypes.c_void_p))


def macos_keychain():
    try:
        from keyring.backends.macOS import Keyring
    except ImportError:
        raise RuntimeError('macOS Keychain support missing. Run setup-macos.command first.') from None
    return Keyring()

def save_config(config):
    if sys.platform == 'darwin':
        try:
            macos_keychain().set_password('fb-page-automation.proxy', getpass.getuser(), json.dumps(config))
        except Exception:
            raise RuntimeError('Cannot save proxy credentials in macOS Keychain. Unlock your login Keychain '
                               'and retry. No plaintext fallback is used.') from None
        CREDENTIALS.write_text('macOS Keychain\n', encoding='utf-8')
        CREDENTIALS.chmod(0o600)
        return
    CREDENTIALS.write_bytes(protect(json.dumps(config).encode()))

def load_config():
    try:
        if sys.platform == 'darwin':
            try:
                saved = macos_keychain().get_password('fb-page-automation.proxy', getpass.getuser())
            except Exception:
                raise RuntimeError('Cannot read saved proxy credentials from macOS Keychain. '
                                   'Unlock your login Keychain, then retry or use Change Credentials.') from None
            if saved is None:
                raise ValueError('Saved Keychain item missing')
            config = json.loads(saved)
        else:
            config = json.loads(protect(CREDENTIALS.read_bytes(), decrypt=True))
        if (not isinstance(config, dict) or not isinstance(config.get('host'), str)
                or not isinstance(config.get('port'), int)
                or not 1 <= config['port'] <= 65535
                or not all(isinstance(config.get(key), str) for key in ('username', 'password'))):
            raise ValueError('Invalid saved configuration')
        return config
    except (OSError, ValueError, TypeError):
        raise RuntimeError('Cannot read saved proxy credentials. Use Change Credentials in the UI '
                           'or run python start_proxy.py --update-credentials to replace them.') from None


def parse_proxy(value):
    match = re.fullmatch(r'(\[[^\]\s]+\]|[^:\s]+):([0-9]+):([^:\r\n]*):([^\r\n]*)', value)
    if match is None or not 1 <= int(match[2]) <= 65535:
        raise ValueError('Use host:port:username:password with a port between 1 and 65535.')
    host, port, username, password = match.groups()
    if host.startswith('['):
        host = host[1:-1]
    return {'host': host, 'port': int(port), 'username': username, 'password': password}

def prompt_credentials(defaults=None):
    defaults = defaults or {'host': '171.246.219.139', 'port': 32469}
    while True:
        value = getpass.getpass('Proxy host:port:username:password (hidden; Enter for separate fields): ')
        if not value:
            break
        try:
            return parse_proxy(value)
        except ValueError as error:
            print(str(error), flush=True)
    host = input(f"Proxy host [{defaults['host']}]: ").strip() or defaults['host']
    port = int(input(f"Proxy port [{defaults['port']}]: ").strip() or defaults['port'])
    if not 1 <= port <= 65535:
        raise ValueError('Proxy port must be between 1 and 65535.')
    return {'host': host, 'port': port, 'username': input('Proxy username: '),
            'password': getpass.getpass('Proxy password: ')}

def health():
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open('http://127.0.0.1:18080/health', timeout=1) as response:
        return json.load(response)

def check_upstream(config):
    authorization = base64.b64encode(f"{config['username']}:{config['password']}".encode()).decode('ascii')
    try:
        with socket.create_connection((config['host'], config['port']), timeout=20) as upstream:
            upstream.settimeout(20)
            upstream.sendall(('CONNECT api.ipify.org:443 HTTP/1.1\r\nHost: api.ipify.org:443\r\n'
                              f'Proxy-Authorization: Basic {authorization}\r\n\r\n').encode('ascii'))
            with upstream.makefile('rb') as response:
                line = response.readline(8193)
            parts = line.split()
            if len(line) > 8192 or len(parts) < 2 or not parts[0].startswith(b'HTTP/'):
                raise RuntimeError('Upstream proxy returned an invalid HTTP response.')
            return int(parts[1])
    except OSError as error:
        raise RuntimeError(f'Cannot connect to upstream proxy: {error}') from error

def stop_owned_relay(status):
    pid = int(status['pid'])
    if pid <= 0:
        raise RuntimeError('Invalid relay PID. Refusing to stop it.')
    pidfile = ROOT / 'relay.pid'
    command = [sys.executable, '-u', str(ROOT / 'proxy-relay.py'), '--log', str(ROOT / 'relay.log')]
    inspection = (['powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
                   f'(Get-CimInstance Win32_Process -Filter "ProcessId = {pid}").CommandLine']
                  if os.name == 'nt' else ['ps', '-ww', '-p', str(pid), '-o', 'command='])
    expected = {subprocess.list2cmdline(command).casefold()} if os.name == 'nt' else {' '.join(command)}
    if sys.platform == 'darwin':
        framework = Path(sys.base_prefix) / 'Resources/Python.app/Contents/MacOS/Python'
        if framework.is_file():
            expected.add(' '.join([str(framework.resolve()), *command[1:]]))
    result = subprocess.run(inspection,
                            capture_output=True, text=True, timeout=20, **hidden_process_options())
    if (not pidfile.is_file() or pidfile.read_text().strip() != str(pid) or result.returncode
            or (result.stdout.strip().casefold() if os.name == 'nt' else result.stdout.strip()) not in expected):
        raise RuntimeError('Port 18080 belongs to a different relay. Refusing to stop an unrecognized process.')
    print('Restarting this launcher\'s relay with updated credentials...', flush=True)
    os.kill(pid, signal.SIGTERM)
    for attempt in range(30):
        try:
            health()
        except (OSError, ValueError):
            return
        time.sleep(0.2)
    raise RuntimeError('Previous relay did not stop.')


def run_setup(adb, serial, credential_provider=None, update_credentials=False):
    provider = credential_provider or prompt_credentials
    can_retry_credentials = credential_provider is not None or bool(sys.stdin and sys.stdin.isatty())
    phone = Phone(adb, serial)
    shell = phone.shell
    existing_vpn = shell('settings', 'get', 'secure', 'always_on_vpn_app')
    if existing_vpn not in ('null', '', PACKAGE):
        raise RuntimeError(f'Another Always-on VPN is configured: {existing_vpn}. Disable it on phone before continuing.')
    install_app(phone)
    credentials_changed = update_credentials or not CREDENTIALS.exists()
    if credentials_changed:
        defaults = None
        if CREDENTIALS.exists():
            try:
                defaults = load_config()
            except RuntimeError:
                print('Saved credentials cannot be read. New credentials will replace them.', flush=True)
        config = provider(defaults)
        save_config(config)
    config = load_config()
    print('Checking upstream proxy credentials...', flush=True)
    upstream_status = check_upstream(config)
    if upstream_status == 407 and can_retry_credentials and not credentials_changed:
        print('Saved proxy credentials rejected (HTTP 407). Enter current credentials.', flush=True)
        try:
            config = provider(config)
        except EOFError:
            raise RuntimeError('Proxy rejected saved credentials (HTTP 407). Run set-android-proxy.cmd and enter current credentials.') from None
        upstream_status = check_upstream(config)
        if upstream_status == 200:
            save_config(config)
            credentials_changed = True
    if upstream_status == 407:
        raise RuntimeError('Proxy rejected credentials (HTTP 407). Run set-android-proxy.cmd --update-credentials with valid credentials.')
    if upstream_status != 200:
        raise RuntimeError(f'Upstream proxy rejected CONNECT (HTTP {upstream_status}).')
    try:
        status = health()
    except (OSError, ValueError):
        status = None
    endpoint = f"{config['host']}:{config['port']}"
    if status and credentials_changed:
        stop_owned_relay(status)
        status = None
    if status and status.get('upstream') != endpoint:
        raise RuntimeError('A relay for another upstream is running on port 18080. Stop it before changing proxies.')
    if not status:
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 18080))
        process = subprocess.Popen([sys.executable, '-u', str(ROOT / 'proxy-relay.py'), '--log', str(ROOT / 'relay.log')],
                                   stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   text=True, start_new_session=os.name != 'nt', **hidden_process_options())
        process.stdin.write(json.dumps(config) + '\n')
        process.stdin.close()
        (ROOT / 'relay.pid').write_text(str(process.pid))
        for attempt in range(30):
            if process.poll() is not None:
                raise RuntimeError('Relay exited. Check relay.log.')
            try:
                status = health()
                if status.get('pid') == process.pid:
                    break
            except (OSError, ValueError):
                pass
            time.sleep(0.2)
        else:
            raise RuntimeError('Relay startup timed out.')
    config.clear()
    print('Connecting USB proxy relay...', flush=True)
    phone.run('reverse', 'tcp:18080', 'tcp:18080')
    exit_ip = shell('curl', '-fsS', '--connect-timeout', '10', '--max-time', '25', '--proxy', 'http://127.0.0.1:18080', 'https://api.ipify.org')
    ipaddress.ip_address(exit_ip)
    shell('settings', 'put', 'global', 'http_proxy', ':0')
    for setting in ('global_http_proxy_host', 'global_http_proxy_port', 'global_http_proxy_exclusion_list', 'global_proxy_pac_url'):
        shell('settings', 'delete', 'global', setting)
    shell('input', 'keyevent', 'KEYCODE_WAKEUP')
    shell('wm', 'dismiss-keyguard')
    print('Configuring device-wide VPN...', flush=True)
    configure_app(phone)
    configure_lockdown(phone)
    connectivity = shell('dumpsys', 'connectivity')
    if not re.search(r'(?:ni\{VPN CONNECTED|\bVPN\b[^\n]*\bCONNECTED\b)', connectivity):
        raise RuntimeError('VPN not connected. Check sing-box on the phone.')
    print('Verifying phone exit IP through VPN...', flush=True)
    vpn_ip = shell('curl', '-fsS', '--connect-timeout', '10', '--max-time', '25', 'https://api.ipify.org')
    if vpn_ip != exit_ip:
        raise RuntimeError(f'VPN exit IP mismatch: relay {exit_ip}, device {vpn_ip}.')
    phone.dashboard()
    print(f'Device-wide VPN verified. Exit IP: {vpn_ip}')
    print('Saved credentials loaded. No proxy login needed.')
    print('Keep PC and USB connected. TCP and DNS use proxy; other UDP is blocked.')

def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--adb')
    parser.add_argument('--serial')
    parser.add_argument('--wait', type=int, default=120, help='Seconds to wait for an authorized device')
    parser.add_argument('--update-credentials', action='store_true')
    args = parser.parse_args(argv)
    if os.name != 'nt' and sys.platform != 'darwin':
        parser.error('Saved proxy credentials require Windows DPAPI or macOS Keychain.')
    if args.wait < 0:
        parser.error('--wait must be zero or greater.')
    adb = find_adb(args.adb)
    serial = select_device(adb, args.serial, args.wait)
    run_setup(adb, serial, update_credentials=args.update_credentials)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(f'Error: {error}', file=sys.stderr)
        sys.exit(1)
