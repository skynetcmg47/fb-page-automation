import base64
import json
from pathlib import Path
import re
import subprocess
import time

from start_proxy import adb_run

KEYBOARDS = ('local.androidtools.recorder/.RecorderKeyboard',
             'local.androidtools.recorder/local.androidtools.recorder.RecorderKeyboard')
KEYBOARD_APK = Path(__file__).resolve().parent / 'tools' / 'macros' / 'recorder-keyboard.apk'


class KeyboardRestoreError(RuntimeError):
    pass


class SearchKeyboard:
    def __init__(self, phone, allowed=False):
        self.phone = phone
        self.allowed = allowed
        self.previous = None
        self.changed = False
        self.selected = False
        self.enabled = False
        self.keyboard = KEYBOARDS[0]

    def setting(self, name):
        return self.phone.shell('settings', 'get', 'secure', name).strip()

    def command(self, method, text=None):
        arguments = ['content', 'call', '--uri', 'content://local.androidtools.recorder.bridge', '--method', method]
        if text is not None:
            arguments.extend(['--extra', 'payload:s:' + base64.b64encode(text.encode('utf-8')).decode('ascii')])
        output = self.phone.shell(*arguments)
        encoded = re.search(r'\bresult=([A-Za-z0-9+/=]+)', output)
        try:
            result = json.loads(base64.b64decode(encoded[1])) if encoded else {}
        except (ValueError, UnicodeError):
            result = {}
        if not isinstance(result, dict) or result.get('protocol') != 1 or result.get('ok') is not True:
            raise RuntimeError('Recorder keyboard bridge unavailable or rejected input. No text retried.')
        if result.get('recording'):
            raise RuntimeError('Recorder keyboard is capturing text. Stop recording before Page search.')
        return result

    def __enter__(self):
        current = self.setting('default_input_method')
        if current in KEYBOARDS:
            return self
        if not self.allowed:
            raise RuntimeError('Unicode search requires Recorder keyboard fallback consent when starting the Douyin queue.')
        if not re.fullmatch(r'[\w.]+/[\w.]+', current):
            raise RuntimeError('Previous keyboard is unknown. Select a normal Android keyboard before starting.')
        self.previous = dict(default=current, enabled=self.setting('enabled_input_methods'),
                             subtype=self.setting('selected_input_method_subtype'))
        methods = self.phone.shell('ime', 'list', '-a', '-s').splitlines()
        self.keyboard = next((method.strip() for method in methods if method.strip() in KEYBOARDS), None)
        if self.keyboard is None:
            if not KEYBOARD_APK.is_file():
                raise RuntimeError('Recorder keyboard APK missing: tools/macros/recorder-keyboard.apk.')
            result = adb_run(self.phone.adb, '-s', self.phone.serial, 'install', '--no-incremental',
                             '-r', str(KEYBOARD_APK), timeout=60)
            if not re.search(r'\bSuccess\b', result):
                raise RuntimeError('Recorder keyboard installation failed. No app was uninstalled.')
            self.phone.shell('pm', 'enable', '--user', 'current', 'local.androidtools.recorder')
            deadline = time.monotonic() + 10
            while self.keyboard is None:
                methods = self.phone.shell('ime', 'list', '-a', '-s').splitlines()
                self.keyboard = next((method.strip() for method in methods if method.strip() in KEYBOARDS), None)
                if self.keyboard is None:
                    if time.monotonic() >= deadline:
                        raise RuntimeError('Android did not register Recorder keyboard. Reconnect phone and retry.')
                    time.sleep(0.25)
        if self.setting('default_input_method') != current:
            raise RuntimeError('Keyboard changed before Unicode search. Your selection was kept.')
        was_enabled = any(entry.split(';')[0] in KEYBOARDS for entry in self.previous['enabled'].split(':'))
        self.enabled = not was_enabled
        self.changed = True
        try:
            if self.enabled:
                self.phone.shell('ime', 'enable', self.keyboard)
            self.phone.shell('settings', 'put', 'secure', 'selected_input_method_subtype', '-1')
            self.phone.shell('settings', 'put', 'secure', 'default_input_method', self.keyboard)
            if self.setting('default_input_method') not in KEYBOARDS:
                raise RuntimeError('Android did not select Recorder keyboard.')
            self.selected = True
        except Exception:
            self.restore()
            raise
        return self

    def type(self, text):
        deadline = time.monotonic() + 10
        while True:
            try:
                layout = self.command('layout')
                if layout.get('visible') is True:
                    break
            except (OSError, RuntimeError, subprocess.SubprocessError):
                pass
            if time.monotonic() >= deadline:
                raise RuntimeError('Recorder keyboard is not visible on Page search. No text submitted.')
            time.sleep(0.25)
        self.command('type', text)

    def restore(self):
        if not self.changed:
            return
        try:
            current = self.setting('default_input_method')
            if current not in KEYBOARDS and (self.selected or current != self.previous['default']):
                self.phone.emit('log', message='Keyboard changed manually; your selection was kept.')
                self.changed = False
                return
            if current in KEYBOARDS:
                self.phone.shell('settings', 'put', 'secure', 'default_input_method', self.previous['default'])
                if self.setting('default_input_method') != self.previous['default']:
                    raise RuntimeError('Previous keyboard did not restore.')
            subtype = self.previous['subtype']
            if re.fullmatch(r'-?\d+', subtype):
                self.phone.shell('settings', 'put', 'secure', 'selected_input_method_subtype', subtype)
            elif subtype == 'null':
                self.phone.shell('settings', 'delete', 'secure', 'selected_input_method_subtype')
            if self.enabled:
                self.phone.shell('ime', 'disable', self.keyboard)
            self.changed = False
        except Exception as error:
            raise KeyboardRestoreError('Could not restore previous keyboard. Restore it in Android Settings before continuing.') from error

    def __exit__(self, error_type, error, traceback):
        self.restore()
