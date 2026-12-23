import contextlib
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
import uuid

import copy_media as media
import random_media
import remove_media
import start_proxy as proxy
from macro_tools import MacroTab
from reel_tab import ReelTab
import reels
from post_tab import PostTab
import posts
from douyin_tab import DouyinTab
import douyin

SCRCPY_DIRECTORY = Path(__file__).resolve().parent / 'tools' / 'scrcpy'
APPS_DIRECTORY = Path(__file__).resolve().parent / 'tools' / 'apps'
INSTALLABLE_APPS = {
    'facebook': ('Facebook', 'facebook.apk', 'com.facebook.katana'),
    'facebook_lite': ('Facebook Lite', 'facebook-lite.apk', 'com.facebook.lite'),
    'gmail': ('Gmail', 'gmail.apk', 'com.google.android.gm'),
    'meta_business_suite': ('Meta Business Suite', 'meta-business-suite.apk', 'com.facebook.pages.app'),
}


def install_local_app(adb, serial, app_id):
    if not isinstance(app_id, str) or app_id not in INSTALLABLE_APPS:
        names = ', '.join(app[0] for app in INSTALLABLE_APPS.values())
        raise RuntimeError(f'Unknown app. Choose one of: {names}.')
    name, filename, package = INSTALLABLE_APPS[app_id]
    path = APPS_DIRECTORY / filename
    if path.is_file():
        paths = [path]
        command = 'install'
    else:
        bundle_directory = path.with_suffix('')
        base = bundle_directory / 'base.apk'
        splits = sorted(item for item in bundle_directory.glob('*.apk')
                        if item.is_file() and item != base)
        if not base.is_file() or not splits:
            raise RuntimeError(f'{name} APK not found: {path}. Place a standalone APK at this path, '
                               f'or base.apk and its configuration splits in {bundle_directory}.')
        paths = [base, *splits]
        command = 'install-multiple'
    print(f'Installing {name} on {serial} from {", ".join(map(str, paths))}', flush=True)
    try:
        output = proxy.adb_run(adb, '-s', serial, command, '-r', *map(str, paths), timeout=180)
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(f'{name} installation timed out after 180 seconds. '
                           'Check phone before retrying; installation may still finish.') from error
    if 'Success' not in output.splitlines():
        raise RuntimeError(f'{name} installation failed: {output or "ADB did not report Success."}')
    print(f'Verifying installed package: {package}', flush=True)
    installed = proxy.adb_run(adb, '-s', serial, 'shell', 'pm', 'path', package)
    if not any(line.startswith('package:') and line[8:].strip() for line in installed.splitlines()):
        raise RuntimeError(f'ADB reported Success, but {name} package ({package}) was not found. '
                           'Check that the supplied APK belongs to this app.')
    return f'{name} installed and verified on {serial}.'


def launch_scrcpy(adb, device):
    required = ('scrcpy.exe', 'scrcpy-server', 'SDL2.dll', 'avcodec-61.dll',
                'avformat-61.dll', 'avutil-59.dll', 'swresample-5.dll', 'libusb-1.0.dll')
    missing = [name for name in required if not (SCRCPY_DIRECTORY / name).is_file()] if os.name == 'nt' else []
    if missing:
        raise RuntimeError(f'Incomplete scrcpy bundle at {SCRCPY_DIRECTORY}. Missing: {", ".join(missing)}. '
                           'Restore the complete portable scrcpy folder.')
    if not adb or not Path(adb).is_file():
        raise RuntimeError('ADB executable not found. Refresh the device list before opening scrcpy.')
    log_directory = SCRCPY_DIRECTORY / 'logs'
    log_directory.mkdir(parents=True, exist_ok=True)
    log_path = log_directory / f'scrcpy-{uuid.uuid4().hex}.log'
    title = f'scrcpy - {device["model"]} ({device["serial"]})'
    environment = dict(os.environ, ADB=str(Path(adb).resolve()))
    if os.name == 'nt':
        executable = str(SCRCPY_DIRECTORY / 'scrcpy.exe')
        environment['SCRCPY_SERVER_PATH'] = str(SCRCPY_DIRECTORY / 'scrcpy-server')
    else:
        executable = shutil.which('scrcpy')
        if not executable:
            raise RuntimeError('scrcpy not found. On macOS, run: brew install scrcpy')
    with log_path.open('xb') as output:
        process = subprocess.Popen(
            [executable, '--serial', device['serial'], '--window-title', title],
            cwd=str(SCRCPY_DIRECTORY), env=environment, stdin=subprocess.DEVNULL,
            stdout=output, stderr=subprocess.STDOUT, close_fds=True, **proxy.hidden_process_options())
    return process, log_path


def credentials_from_fields(host='', port='', username='', password='', pasted=''):
    if pasted:
        return proxy.parse_proxy(pasted)
    host = host.strip()
    if ':' in host and not host.startswith('['):
        host = f'[{host}]'
    return proxy.parse_proxy(f'{host}:{port.strip()}:{username}:{password}')


def discover_devices(adb):
    proxy.adb_run(adb, 'start-server')
    devices = []
    for line in proxy.adb_run(adb, 'devices', '-l').splitlines()[1:]:
        parts = line.split()
        if len(parts) < 2:
            continue
        details = dict(part.split(':', 1) for part in parts[2:] if ':' in part)
        devices.append({'serial': parts[0], 'state': parts[1],
                        'model': details.get('model', parts[0]).replace('_', ' ')})
    return devices


class OperationCancelled(RuntimeError):
    pass


class WorkerProtocol:
    def __init__(self, reader, writer):
        self.reader = reader
        self.writer = writer
        self.secrets = set()
        self.lock = threading.Lock()

    def remember(self, config):
        self.secrets.update(config[key] for key in ('username', 'password') if config.get(key))

    def emit(self, event_type, **data):
        for key in ('message',):
            if key in data:
                for secret in sorted(self.secrets, key=len, reverse=True):
                    data[key] = data[key].replace(secret, '[hidden]')
        with self.lock:
            self.writer.write(json.dumps({'type': event_type, **data}, ensure_ascii=True) + '\n')
            self.writer.flush()

    def credentials(self, defaults=None):
        defaults = defaults or {}
        self.remember(defaults)
        self.emit('credentials', defaults={key: defaults.get(key, '')
                                          for key in ('host', 'port', 'username')})
        response = json.loads(self.reader.readline())
        if response.get('type') != 'credentials_response':
            raise RuntimeError('Invalid credential response from UI.')
        config = response.get('config')
        if config is None:
            raise OperationCancelled('Cancelled. Existing relay/VPN settings were not disabled.')
        if not isinstance(config, dict) or not all(isinstance(config.get(key), str)
                                                  for key in ('host', 'username', 'password')):
            raise RuntimeError('Invalid proxy credential fields.')
        self.remember(config)
        return credentials_from_fields(config['host'], str(config.get('port', '')),
                                       config['username'], config['password'])


class EventStream:
    encoding = 'utf-8'

    def __init__(self, protocol):
        self.protocol = protocol
        self.pending = ''

    def write(self, text):
        self.pending += text
        while '\n' in self.pending:
            line, self.pending = self.pending.split('\n', 1)
            if line.strip():
                self.protocol.emit('log', message=line.rstrip())
        return len(text)

    def flush(self):
        if self.pending.strip():
            self.protocol.emit('log', message=self.pending.rstrip())
        self.pending = ''

    def isatty(self):
        return False


def run_worker(reader, writer):
    protocol = WorkerProtocol(reader, writer)
    stream = EventStream(protocol)
    result = {'ok': False, 'message': 'Operation failed.'}
    with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
        try:
            request = json.loads(reader.readline())
            action = request['action']
            if action not in ('discover', 'proxy', 'disconnect', 'check_ip', 'media', 'install_app',
                              'random_media', 'remove_media', 'reels_pages', 'reels_publish', 'posts_pages', 'posts_publish',
                              'douyin_pages', 'douyin_publish'):
                raise RuntimeError('Unknown worker operation.')
            if action == 'remove_media' and request.get('confirmed') is not True:
                raise RuntimeError('Removing imported media requires explicit confirmation.')
            adb = proxy.find_adb(request.get('adb'))
            if action == 'discover':
                devices = discover_devices(adb)
                result = {'ok': True, 'message': 'Device list refreshed.', 'devices': devices, 'adb': adb}
            else:
                serial = request.get('serial')
                if not serial:
                    raise RuntimeError('Select an authorized device first.')
                serial = proxy.select_device(adb, serial, timeout=0)
                if action in ('reels_pages', 'posts_pages', 'douyin_pages'):
                    phone_type = posts.PostPhone if action == 'posts_pages' else reels.ReelPhone
                    phone = phone_type(adb, serial, protocol.emit)
                    phone.prepare()
                    pages = phone.load_pages()
                    result = {'ok': True, 'message': f'{len(pages)} Business Suite Pages loaded.',
                              'pages': pages, 'serial': serial}
                elif action == 'reels_publish':
                    result = reels.run_publish_worker(adb, serial, request, protocol.emit, reader)
                elif action == 'posts_publish':
                    result = posts.run_publish_worker(adb, serial, request, protocol.emit, reader)
                elif action == 'douyin_publish':
                    result = douyin.run_publish_worker(adb, serial, request, protocol.emit, reader)
                elif action == 'proxy':
                    if proxy.CREDENTIALS.exists():
                        try:
                            config = proxy.load_config()
                            protocol.remember(config)
                            config.clear()
                        except RuntimeError:
                            pass
                    proxy.run_setup(adb, serial, credential_provider=protocol.credentials,
                                    update_credentials=bool(request.get('update_credentials')))
                    result = {'ok': True, 'message': 'Proxy setup verified. Keep PC and USB connected.'}
                elif action == 'disconnect':
                    proxy.disconnect_proxy(adb, serial)
                    result = {'ok': True, 'message': 'Proxy disconnected. Direct internet is now allowed on this phone.'}
                elif action == 'check_ip':
                    address = proxy.check_phone_ip(adb, serial)
                    result = {'ok': True, 'message': f'Phone public IP ({serial}): {address}'}
                elif action == 'install_app':
                    message = install_local_app(adb, serial, request.get('app_id'))
                    result = {'ok': True, 'message': message}
                elif action == 'remove_media':
                    result = remove_media.remove_imported_media(adb, serial, protocol.emit)
                elif action == 'random_media':
                    count = random_media.validate_count(request.get('count'))
                    photo_type = random_media.validate_photo_type(
                        request.get('photo_type', random_media.DEFAULT_PHOTO_TYPE))
                    random_media.require_pillow()
                    failures = 0
                    with tempfile.TemporaryDirectory(prefix='android-random-photos-') as directory:
                        for index in range(1, count + 1):
                            path = None
                            edited_path = None
                            protocol.emit('progress', current=index - 1, total=count,
                                          message=f'Downloading random photo {index}/{count} '
                                                  f'({random_media.PHOTO_TYPES[photo_type]})')
                            try:
                                path = random_media.download_image(directory, photo_type=photo_type,
                                                                   index=index - 1)
                                protocol.emit('progress', current=index - 1, total=count,
                                              message=f'Editing random photo {index}/{count} '
                                                      '(subtle color/crop changes; removing metadata)')
                                edited_path = random_media.prepare_image(path)
                                protocol.emit('progress', current=index - 1, total=count,
                                              message=f'Importing random photo {index}/{count}')
                                destination = media.copy_file(adb, serial, edited_path, scan_timeout=30)
                                print(f'Library verified: {destination}', flush=True)
                            except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                                failures += 1
                                print(f'FAILED: random photo {index}/{count}: {error}', flush=True)
                            finally:
                                if edited_path is not None:
                                    edited_path.unlink(missing_ok=True)
                                if path is not None:
                                    path.unlink(missing_ok=True)
                            protocol.emit('progress', current=index, total=count,
                                          message=f'Processed {index}/{count} random photos')
                    result = {'ok': failures == 0,
                              'message': f'{count - failures}/{count} random photos copied and indexed. '
                                         'Temporary PC downloads removed. See gallery Pictures/Imports.'}
                else:
                    files = media.prepare_files(request.get('files', []))
                    if not files:
                        raise RuntimeError('Select at least one photo or video.')
                    failures = 0
                    for index, path in enumerate(files, 1):
                        protocol.emit('progress', current=index - 1, total=len(files),
                                      message=f'Copying {index}/{len(files)}: {path.name}')
                        try:
                            destination = media.copy_file(adb, serial, path, scan_timeout=30)
                            print(f'Library verified: {destination}', flush=True)
                        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                            failures += 1
                            print(f'FAILED: {path.name}: {error}', flush=True)
                        protocol.emit('progress', current=index, total=len(files),
                                      message=f'Processed {index}/{len(files)} files')
                    result = {'ok': failures == 0,
                              'message': f'{len(files) - failures}/{len(files)} files copied and indexed. '
                                         'PC originals kept. See gallery Imports folders.'}
        except OperationCancelled as error:
            result = {'ok': False, 'cancelled': True, 'message': str(error)}
        except Exception as error:
            result = {'ok': False, 'message': str(error) or type(error).__name__}
        finally:
            stream.flush()
    protocol.emit('done', **result)
    return 0 if result['ok'] else 1


class CredentialsDialog(simpledialog.Dialog):
    def __init__(self, parent, defaults):
        self.defaults = defaults
        self.fields = {}
        super().__init__(parent, title='Proxy Credentials')

    def body(self, master):
        master.columnconfigure(1, weight=1)
        first = None
        for index, (key, label) in enumerate((('host', 'Host'), ('port', 'Port'),
                                              ('username', 'Username'), ('password', 'Password'),
                                              ('pasted', 'Or paste proxy line'))):
            ttk.Label(master, text=label).grid(row=index, column=0, sticky='w', padx=5, pady=5)
            value = self.defaults.get(key, '') if key not in ('password', 'pasted') else ''
            variable = tk.StringVar(self, value=str(value))
            self.fields[key] = variable
            entry = ttk.Entry(master, textvariable=variable, width=44,
                              show='*' if key in ('password', 'pasted') else '')
            entry.grid(row=index, column=1, sticky='ew', padx=5, pady=5)
            if first is None:
                first = entry
        ttk.Label(master, text='Paste format: host:port:username:password\n'
                               'A pasted line replaces the separate fields.\n'
                               'OK saves credentials and continues proxy setup.').grid(
            row=5, column=0, columnspan=2, sticky='w', padx=5, pady=5)
        return first

    def validate(self):
        try:
            self.result = credentials_from_fields(**{key: field.get() for key, field in self.fields.items()})
            return True
        except ValueError as error:
            messagebox.showerror('Invalid Credentials', str(error), parent=self)
            return False

    def cancel(self, event=None):
        if event is not None or self.result is None:
            self.result = None
        super().cancel(event)

    def destroy(self):
        for field in self.fields.values():
            field.set('')
        super().destroy()


class AndroidToolsApp:
    def __init__(self, root, auto_refresh=True):
        self.root = root
        self.adb = None
        self.devices = []
        self.files = []
        self.process = None
        self.worker_action = None
        self.scrcpy_processes = {}
        self.busy = False
        self.close_when_finished = False
        self.closed = False
        self.poll_timer = None
        self.refresh_timer = None
        self.pending_result = None
        self.macro_tab = None
        self.reel_tab = None
        self.post_tab = None
        self.douyin_tab = None
        self.events = queue.Queue()
        self.status = tk.StringVar(root, value='Connect phone by USB and enable USB debugging.')
        self.device_hint = tk.StringVar(root, value='Refresh to find connected devices.')
        self.credential_status = tk.StringVar(root)
        self.file_count = tk.StringVar(root, value='No files selected')
        self.random_count = tk.StringVar(root, value='1')
        self.random_photo_type = tk.StringVar(
            root, value=random_media.PHOTO_TYPES[random_media.DEFAULT_PHOTO_TYPE])
        root.title('Android Tools')
        root.geometry('760x840')
        root.minsize(620, 740)
        root.protocol('WM_DELETE_WINDOW', self.close)
        root.bind('<Destroy>', self.on_destroy, add='+')
        self.build_window()
        self.update_controls()
        self.poll_timer = root.after(75, self.poll_events)
        if auto_refresh:
            self.refresh_timer = root.after(150, self.refresh)

    def build_window(self):
        frame = ttk.Frame(self.root, padding=12)
        frame.pack(fill='both', expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(1, weight=3)
        frame.rowconfigure(2, weight=1)

        device_frame = ttk.LabelFrame(frame, text='Device', padding=8)
        device_frame.grid(row=0, column=0, sticky='ew', pady=(0, 8))
        device_frame.columnconfigure(0, weight=1)
        self.device_box = ttk.Combobox(device_frame, state='readonly')
        self.device_box.grid(row=0, column=0, sticky='ew', padx=(0, 8))
        self.device_box.bind('<<ComboboxSelected>>', lambda event: self.update_controls())
        self.refresh_button = ttk.Button(device_frame, text='Refresh', command=self.refresh)
        self.refresh_button.grid(row=0, column=1)
        self.scrcpy_button = ttk.Button(device_frame, text='Open scrcpy', command=self.open_scrcpy)
        self.scrcpy_button.grid(row=0, column=2, padx=(8, 0))
        ttk.Label(device_frame, textvariable=self.device_hint, wraplength=570).grid(
            row=1, column=0, columnspan=3, sticky='w', pady=(6, 0))

        self.notebook = ttk.Notebook(frame)
        self.notebook.grid(row=1, column=0, sticky='nsew', pady=(0, 8))
        tools_frame = ttk.Frame(self.notebook, padding=8)
        tools_frame.columnconfigure(0, weight=1)
        self.notebook.add(tools_frame, text='Tools')
        proxy_frame = ttk.LabelFrame(tools_frame, text='Proxy', padding=8)
        proxy_frame.grid(row=0, column=0, sticky='ew', pady=(0, 8))
        self.proxy_button = ttk.Button(proxy_frame, text='Set Up Proxy', command=self.setup_proxy)
        self.proxy_button.grid(row=0, column=0, padx=(0, 8))
        self.credentials_button = ttk.Button(proxy_frame, text='Change Credentials',
                                             command=lambda: self.setup_proxy(update_credentials=True))
        self.credentials_button.grid(row=0, column=1, padx=(0, 8))
        ttk.Label(proxy_frame, textvariable=self.credential_status).grid(row=0, column=2, sticky='w')
        self.disconnect_button = ttk.Button(proxy_frame, text='Disconnect Proxy', command=self.disconnect_proxy)
        self.disconnect_button.grid(row=1, column=0, sticky='w', pady=(8, 0), padx=(0, 8))
        self.check_ip_button = ttk.Button(proxy_frame, text='Check IP', command=self.check_ip)
        self.check_ip_button.grid(row=1, column=1, sticky='w', pady=(8, 0))
        ttk.Label(proxy_frame, text='Keep phone unlocked. Approve USB debugging and VPN permission on phone.\n'
                                   'Change Credentials also reruns setup. Closing this app does not stop scrcpy or VPN.',
                  wraplength=670).grid(row=2, column=0, columnspan=3, sticky='w', pady=(8, 0))

        media_frame = ttk.LabelFrame(tools_frame, text='Photos / Videos', padding=8)
        media_frame.grid(row=1, column=0, sticky='ew', pady=(0, 8))
        media_frame.columnconfigure(0, weight=1)
        buttons = ttk.Frame(media_frame)
        buttons.grid(row=0, column=0, columnspan=2, sticky='ew', pady=(0, 6))
        self.choose_button = ttk.Button(buttons, text='Choose Files', command=self.choose_files)
        self.choose_button.pack(side='left', padx=(0, 8))
        self.clear_button = ttk.Button(buttons, text='Clear', command=self.clear_files)
        self.clear_button.pack(side='left', padx=(0, 8))
        self.copy_button = ttk.Button(buttons, text='Copy to Phone', command=self.copy_files)
        self.copy_button.pack(side='left', padx=(0, 8))
        self.remove_media_button = ttk.Button(buttons, text='Remove Imported Media',
                                              command=self.remove_imported_media)
        self.remove_media_button.pack(side='left', padx=(0, 8))
        ttk.Label(buttons, textvariable=self.file_count).pack(side='left')
        self.file_list = tk.Listbox(media_frame, height=4, exportselection=False)
        self.file_list.grid(row=1, column=0, sticky='ew')
        scrollbar = ttk.Scrollbar(media_frame, orient='vertical', command=self.file_list.yview)
        scrollbar.grid(row=1, column=1, sticky='ns')
        self.file_list.configure(yscrollcommand=scrollbar.set)
        ttk.Label(media_frame, text='Photos: Pictures/Imports    Videos: Movies/Imports    PC originals kept.',
                  wraplength=670).grid(row=2, column=0, columnspan=2, sticky='w', pady=(6, 0))
        random_frame = ttk.Frame(media_frame)
        random_frame.grid(row=3, column=0, columnspan=2, sticky='ew', pady=(8, 0))
        ttk.Label(random_frame, text='Random photos:').pack(side='left', padx=(0, 6))
        self.random_count_box = ttk.Spinbox(random_frame, from_=1, to=random_media.MAX_COUNT,
                                           textvariable=self.random_count, width=4)
        self.random_count_box.pack(side='left', padx=(0, 8))
        self.random_type_box = ttk.Combobox(random_frame, textvariable=self.random_photo_type,
                                            values=list(random_media.PHOTO_TYPES.values()),
                                            state='readonly', width=23)
        self.random_type_box.pack(side='left', padx=(0, 8))
        self.random_button = ttk.Button(random_frame, text='Download Random Photos',
                                        command=self.download_random_photos)
        self.random_button.pack(side='left')
        ttk.Label(media_frame, text='1000 x 1000 square JPEGs. People: Pravatar. Scenery: Picsum. Mixed alternates both.\n'
                                  'Automatic subtle color/crop edits; metadata removed. Requires Pillow.\n'
                                  'Temporary PC downloads; imports to phone. Photos can repeat.',
                  wraplength=670).grid(row=4, column=0, columnspan=2, sticky='w', pady=(6, 0))

        apps_frame = ttk.LabelFrame(tools_frame, text='Apps', padding=8)
        apps_frame.grid(row=2, column=0, sticky='ew', pady=(0, 8))
        self.facebook_button = ttk.Button(apps_frame, text='Install Facebook',
                                         command=lambda: self.install_app('facebook'))
        self.facebook_button.grid(row=0, column=0, sticky='w', padx=(0, 8))
        self.facebook_lite_button = ttk.Button(apps_frame, text='Install Facebook Lite',
                                               command=lambda: self.install_app('facebook_lite'))
        self.facebook_lite_button.grid(row=0, column=1, sticky='w')
        self.gmail_button = ttk.Button(apps_frame, text='Install Gmail',
                                      command=lambda: self.install_app('gmail'))
        self.gmail_button.grid(row=1, column=0, sticky='w', padx=(0, 8), pady=(6, 0))
        self.meta_business_suite_button = ttk.Button(apps_frame, text='Install Meta Business Suite',
                                                     command=lambda: self.install_app('meta_business_suite'))
        self.meta_business_suite_button.grid(row=1, column=1, sticky='w', pady=(6, 0))
        ttk.Label(apps_frame, text='Local APKs in tools/apps/: facebook.apk, facebook-lite.apk, gmail.apk, meta-business-suite.apk\n'
                                  'Split sets: matching folder with base.apk and configuration APKs.\n'
                                  'Installs on selected phone. Existing app data and PC APKs kept.',
                  wraplength=550).grid(row=2, column=0, columnspan=2, sticky='w', pady=(6, 0))

        self.macro_tab = MacroTab(self, self.notebook)
        self.notebook.add(self.macro_tab.frame, text='Macros')
        self.reel_tab = ReelTab(self, self.notebook)
        self.notebook.add(self.reel_tab.frame, text='Facebook Reels')
        self.post_tab = PostTab(self, self.notebook)
        self.notebook.add(self.post_tab.frame, text='Facebook Posts')
        self.douyin_tab = DouyinTab(self, self.notebook)
        self.notebook.add(self.douyin_tab.frame, text='Douyin Reels')
        log_frame = ttk.LabelFrame(frame, text='Progress', padding=8)
        log_frame.grid(row=2, column=0, sticky='nsew', pady=(0, 8))
        log_frame.rowconfigure(0, weight=1)
        log_frame.columnconfigure(0, weight=1)
        self.log = tk.Text(log_frame, height=9, wrap='word', state='disabled')
        self.log.grid(row=0, column=0, sticky='nsew')
        scrollbar = ttk.Scrollbar(log_frame, orient='vertical', command=self.log.yview)
        scrollbar.grid(row=0, column=1, sticky='ns')
        self.log.configure(yscrollcommand=scrollbar.set)
        self.progress = ttk.Progressbar(frame, mode='indeterminate')
        self.progress.grid(row=3, column=0, sticky='ew', pady=(0, 6))
        ttk.Label(frame, textvariable=self.status, wraplength=680).grid(row=4, column=0, sticky='w')

    def selected_device(self):
        index = self.device_box.current()
        return self.devices[index] if 0 <= index < len(self.devices) else None

    def update_controls(self):
        device = self.selected_device()
        ready = device is not None and device['state'] == 'device'
        blocked = self.busy or bool(self.macro_tab and self.macro_tab.locked)
        recovery = self.macro_tab and self.macro_tab.state == 'attention' and not self.macro_tab.pending
        for button, enabled in ((self.refresh_button, not self.busy and (not blocked or recovery)),
                                (self.scrcpy_button, not self.busy and ready
                                 and device['serial'] not in self.scrcpy_processes),
                                (self.proxy_button, not blocked and ready),
                                (self.credentials_button, not blocked and ready),
                                (self.disconnect_button, not blocked and ready),
                                (self.check_ip_button, not blocked and ready),
                                (self.facebook_button, not blocked and ready),
                                (self.facebook_lite_button, not blocked and ready),
                                (self.gmail_button, not blocked and ready),
                                (self.meta_business_suite_button, not blocked and ready),
                                (self.choose_button, not blocked),
                                (self.clear_button, not blocked and bool(self.files)),
                                (self.copy_button, not blocked and ready and bool(self.files)),
                                (self.remove_media_button, not blocked and ready),
                                (self.random_button, not blocked and ready),
                                (self.random_count_box, not blocked and ready)):
            button.configure(state='normal' if enabled else 'disabled')
        self.device_box.configure(state='disabled' if blocked else 'readonly')
        self.random_type_box.configure(state='readonly' if not blocked and ready else 'disabled')
        if self.macro_tab:
            self.macro_tab.update_controls()
        if self.reel_tab:
            self.reel_tab.update_controls()
        if self.post_tab:
            self.post_tab.update_controls()
        if self.douyin_tab:
            self.douyin_tab.update_controls()
        self.credential_status.set('Saved credentials found' if proxy.CREDENTIALS.exists()
                                   else 'Credentials needed on first setup')
        if device:
            hints = {'device': 'Device authorized and ready.',
                     'unauthorized': 'Unlock phone and approve USB debugging, then Refresh.',
                     'offline': 'Device offline. Reconnect USB, then Refresh.'}
            self.device_hint.set(hints.get(device['state'], 'Device is not authorized. Check phone and Refresh.'))

    def append_log(self, text):
        self.log.configure(state='normal')
        self.log.insert('end', text + '\n')
        if int(self.log.index('end-1c').split('.')[0]) > 2000:
            self.log.delete('1.0', '201.0')
        self.log.see('end')
        self.log.configure(state='disabled')

    def refresh(self):
        if not self.busy:
            self.start_worker({'action': 'discover'}, 'Finding connected devices...')

    def open_scrcpy(self):
        request = self.device_request('scrcpy')
        if not request or request['serial'] in self.scrcpy_processes:
            return
        device = self.selected_device()
        try:
            process, log_path = launch_scrcpy(self.adb, device)
        except (OSError, RuntimeError) as error:
            message = f'Cannot open scrcpy: {error}'
            self.status.set(message)
            self.append_log(message)
            messagebox.showerror('Cannot Open scrcpy', message, parent=self.root)
            return
        self.scrcpy_processes[device['serial']] = (process, log_path)
        message = f'Opening scrcpy for {device["model"]} ({device["serial"]}). Log: {log_path}'
        self.status.set(message)
        self.append_log(message)
        self.update_controls()

    def poll_scrcpy(self):
        for serial, (process, log_path) in list(self.scrcpy_processes.items()):
            if self.closed:
                return
            code = process.poll()
            if code is None:
                continue
            del self.scrcpy_processes[serial]
            message = (f'scrcpy closed for {serial}.' if code == 0
                       else f'scrcpy for {serial} exited with code {code}. Log: {log_path}')
            self.append_log(message)
            if not self.busy:
                self.status.set(message)
            self.update_controls()
            if code != 0:
                try:
                    with log_path.open('rb') as source:
                        source.seek(0, os.SEEK_END)
                        source.seek(max(0, source.tell() - 8192))
                        details = source.read().decode('utf-8', errors='replace').strip()
                except OSError:
                    details = 'Cannot read scrcpy log.'
                if details:
                    self.append_log(details)
                messagebox.showerror('scrcpy Failed', message + '\n\n' + details, parent=self.root)

    def choose_files(self):
        if self.busy:
            return
        patterns = lambda extensions: ' '.join('*' + extension for extension in sorted(extensions))
        selected = filedialog.askopenfilenames(
            parent=self.root, title='Choose photos and videos',
            filetypes=[('Photos and videos', patterns(media.IMAGE_EXTENSIONS | media.VIDEO_EXTENSIONS)),
                       ('Photos', patterns(media.IMAGE_EXTENSIONS)),
                       ('Videos', patterns(media.VIDEO_EXTENSIONS)), ('All files', '*.*')])
        if not selected:
            return
        try:
            files = media.prepare_files([str(path) for path in self.files] + list(selected))
        except (OSError, RuntimeError) as error:
            messagebox.showerror('Cannot Select Files', str(error), parent=self.root)
            return
        self.files = files
        self.file_list.delete(0, 'end')
        for path in self.files:
            self.file_list.insert('end', str(path))
        self.file_count.set(f'{len(self.files)} file(s) selected')
        self.update_controls()

    def clear_files(self):
        if not self.busy:
            self.files = []
            self.file_list.delete(0, 'end')
            self.file_count.set('No files selected')
            self.update_controls()

    def device_request(self, action):
        device = self.selected_device()
        if self.busy or not device or device['state'] != 'device':
            return None
        return {'action': action, 'adb': self.adb, 'serial': device['serial']}

    def setup_proxy(self, update_credentials=False):
        request = self.device_request('proxy')
        if request:
            request['update_credentials'] = update_credentials
            self.start_worker(request, 'Setting up proxy. Keep phone unlocked...')

    def copy_files(self):
        request = self.device_request('media')
        if request and self.files:
            request['files'] = [str(path) for path in self.files]
            self.start_worker(request, f'Preparing {len(self.files)} files...')

    def remove_imported_media(self):
        request = self.device_request('remove_media')
        if not request or (self.macro_tab and self.macro_tab.locked):
            return
        if messagebox.askyesno(
                'Remove Imported Media',
                f'Permanently delete all imported photos and videos from {request["serial"]}?\n\n'
                'This removes photos/videos in Pictures/Imports, Movies/Imports, and '
                'app-created AndroidToolsReel_* video albums, including their phone gallery/library entries. '
                'Files placed manually in these import folders are also removed.\n\n'
                'Camera photos, other albums, and PC originals are kept. '
                'This cannot be undone.', parent=self.root, icon='warning', default='no'):
            request['confirmed'] = True
            self.start_worker(request, f'Removing imported photos/videos from {request["serial"]}...')

    def download_random_photos(self):
        request = self.device_request('random_media')
        if not request or (self.macro_tab and self.macro_tab.locked):
            return
        try:
            count = random_media.validate_count(int(self.random_count.get()))
        except (ValueError, RuntimeError):
            messagebox.showerror('Invalid Image Count',
                                 f'Enter a whole number from 1 to {random_media.MAX_COUNT}.',
                                 parent=self.root)
            return
        request['count'] = count
        photo_type = next((key for key, label in random_media.PHOTO_TYPES.items()
                           if label == self.random_photo_type.get()), None)
        try:
            request['photo_type'] = random_media.validate_photo_type(photo_type)
        except RuntimeError as error:
            messagebox.showerror('Invalid Photo Type', str(error), parent=self.root)
            return
        self.start_worker(request, f'Preparing {count} random photos '
                                   f'({random_media.PHOTO_TYPES[photo_type]})...')

    def install_app(self, app_id):
        request = self.device_request('install_app')
        if request:
            request['app_id'] = app_id
            self.start_worker(request, f'Installing {INSTALLABLE_APPS[app_id][0]} on {request["serial"]}...')

    def disconnect_proxy(self):
        request = self.device_request('disconnect')
        if request and messagebox.askyesno(
                'Disconnect Proxy',
                f'Disconnect proxy on {request["serial"]}?\n\n'
                'This disables sing-box Always-on VPN and connection lockdown, stops sing-box, '
                'and allows direct internet on this phone. Your real public IP may be exposed.\n\n'
                'The PC relay and saved credentials will be kept. Other phones are not changed.',
                parent=self.root):
            self.start_worker(request, 'Disconnecting proxy. Keep phone unlocked...')

    def check_ip(self):
        request = self.device_request('check_ip')
        if request:
            self.start_worker(request, 'Checking phone public IP...')

    def start_worker(self, request, status):
        if self.busy or (self.macro_tab and self.macro_tab.locked and request.get('action') != 'discover'):
            return
        self.busy = True
        self.worker_action = request.get('action')
        self.pending_result = None
        self.status.set(status)
        self.append_log(status)
        self.progress.configure(mode='indeterminate', value=0)
        self.progress.start(12)
        self.update_controls()
        executable = Path(sys.executable)
        if executable.name.lower() == 'pythonw.exe':
            executable = executable.with_name('python.exe')
        environment = dict(os.environ, PYTHONIOENCODING='utf-8')
        try:
            self.process = subprocess.Popen(
                [str(executable), '-u', str(Path(__file__).resolve()), '--worker'],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding='utf-8', errors='replace', env=environment,
                **proxy.hidden_process_options())
            threading.Thread(target=self.read_worker, args=(self.process,), daemon=True).start()
            self.process.stdin.write(json.dumps(request, ensure_ascii=True) + '\n')
            self.process.stdin.flush()
        except OSError as error:
            if self.process is not None:
                if self.process.stdin:
                    try:
                        self.process.stdin.close()
                    except OSError:
                        pass
                self.append_log(f'Cannot send worker request: {error}')
            else:
                self.finish({'ok': False, 'message': f'Cannot start operation: {error}'})

    def read_worker(self, process):
        try:
            for line in process.stdout:
                try:
                    event = json.loads(line)
                    if not isinstance(event, dict) or 'type' not in event:
                        raise ValueError('Invalid worker event')
                    self.events.put(event)
                except (ValueError, TypeError):
                    self.events.put({'type': 'log', 'message': 'Worker returned invalid progress data.'})
        except OSError:
            self.events.put({'type': 'log', 'message': 'Worker output connection closed.'})
        finally:
            process.stdout.close()
            self.events.put({'type': 'exited', 'code': process.wait()})

    def handle_event(self, event):
        event_type = event['type']
        if event_type == 'macro':
            self.macro_tab.handle_event(event)
        elif event_type == 'reel_status':
            self.reel_tab.handle_status(event)
        elif event_type == 'post_status':
            self.post_tab.handle_status(event)
        elif event_type == 'douyin_status':
            self.douyin_tab.handle_status(event)
        elif event_type == 'douyin_queue':
            self.douyin_tab.handle_queue(event)
        elif event_type == 'douyin_job':
            self.douyin_tab.job_directory.set(event['directory'])
        elif event_type == 'log':
            self.append_log(event['message'])
        elif event_type == 'progress':
            self.progress.stop()
            self.progress.configure(mode='determinate', maximum=event['total'], value=event['current'])
            self.status.set(event['message'])
        elif event_type == 'credentials':
            dialog = CredentialsDialog(self.root, event.get('defaults', {}))
            config = dialog.result
            try:
                self.process.stdin.write(json.dumps({'type': 'credentials_response', 'config': config}) + '\n')
                self.process.stdin.flush()
            except (OSError, ValueError):
                self.append_log('Credential request ended before response could be sent.')
            finally:
                if config:
                    config.clear()
                dialog.result = None
        elif event_type == 'done':
            self.pending_result = event
        elif event_type == 'exited':
            result = self.pending_result or {'ok': False,
                                            'message': f'Worker stopped unexpectedly (exit code {event["code"]}).'}
            if event['code'] != 0 and result.get('ok'):
                result = {'ok': False, 'message': f'Worker exited with code {event["code"]}.'}
            self.finish(result)

    def poll_events(self):
        try:
            for unused in range(100):
                self.handle_event(self.events.get_nowait())
                if self.closed:
                    return
        except queue.Empty:
            pass
        if not self.closed:
            self.poll_scrcpy()
        if not self.closed:
            self.poll_timer = self.root.after(75, self.poll_events)

    def finish(self, result):
        action = self.worker_action
        determinate = str(self.progress['mode']) == 'determinate'
        completed = self.progress['value'] if determinate else 0
        self.progress.stop()
        self.progress.configure(mode='determinate', value=completed,
                                maximum=self.progress['maximum'] if determinate else 1)
        if self.process:
            try:
                self.process.stdin.close()
            except OSError:
                pass
            self.process = None
        self.busy = False
        self.worker_action = None
        self.pending_result = None
        if 'devices' in result:
            previous = self.selected_device()
            self.adb = result['adb']
            self.devices = result['devices']
            self.device_box.configure(values=[f'{device["model"]} - {device["serial"]} ({device["state"]})'
                                              for device in self.devices])
            ready = [index for index, device in enumerate(self.devices) if device['state'] == 'device']
            retained = next((index for index, device in enumerate(self.devices)
                             if previous and device['serial'] == previous['serial']), None)
            index = retained if retained is not None else ready[0] if len(ready) == 1 else None
            if index is not None:
                self.device_box.current(index)
            elif len(self.devices) == 1:
                self.device_box.current(0)
            else:
                self.device_box.set('')
            self.device_hint.set('No devices found. Connect USB, enable USB debugging, then Refresh.'
                                 if not self.devices else 'Choose an authorized device from the list.')
        self.reel_tab.finish(action, result)
        self.post_tab.finish(action, result)
        self.douyin_tab.finish(action, result)
        message = result['message']
        self.status.set(message)
        self.append_log(message)
        self.update_controls()
        if self.close_when_finished:
            self.close()
        elif not result['ok'] and not result.get('cancelled'):
            messagebox.showerror('Operation Failed', message, parent=self.root)

    def close(self):
        if self.busy:
            self.close_when_finished = messagebox.askyesno(
                'Operation Running', 'Close when this operation finishes?\n\n'
                'Yes: finish safely, then close.\nNo: keep this window open.\n\n'
                'Running scrcpy, relay and VPN will remain enabled.', parent=self.root)
            if self.close_when_finished:
                self.append_log('Window will close when current operation finishes.')
            return
        if self.macro_tab and not self.macro_tab.request_close():
            return
        self.root.destroy()

    def on_destroy(self, event):
        if event.widget is self.root:
            self.closed = True
            if self.macro_tab:
                self.macro_tab.on_destroy()
            for timer in (self.poll_timer, self.refresh_timer):
                if timer:
                    self.root.after_cancel(timer)


def main():
    if sys.argv[1:] == ['--worker']:
        return run_worker(sys.stdin, sys.stdout)
    root = None
    try:
        root = tk.Tk()
        AndroidToolsApp(root)
        root.mainloop()
    except Exception as error:
        if root is not None:
            messagebox.showerror('Android Tools Error', str(error), parent=root)
            root.destroy()
        elif os.name == 'nt':
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, f'Cannot open Android Tools: {error}', 'Android Tools', 16)
        else:
            raise
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
