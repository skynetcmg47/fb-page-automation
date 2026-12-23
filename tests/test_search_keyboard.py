import base64
import json
import unittest
from unittest import mock

import search_keyboard as keyboard

NORMAL = 'com.google.android.inputmethod.latin/com.android.inputmethod.latin.LatinIME'


class SearchKeyboardTests(unittest.TestCase):
    def setUp(self):
        self.settings = dict(default_input_method=NORMAL, enabled_input_methods=NORMAL,
                             selected_input_method_subtype='7')
        self.installed = True
        self.typed = []
        self.reject_text = False
        self.recording = False
        self.phone = mock.Mock(adb='adb', serial='PHONE')
        self.phone.shell.side_effect = self.shell

    def shell(self, *arguments):
        if arguments[:3] == ('settings', 'get', 'secure'):
            return self.settings[arguments[3]]
        if arguments[:3] == ('settings', 'put', 'secure'):
            self.settings[arguments[3]] = arguments[4]
        elif arguments[:2] == ('ime', 'list'):
            return NORMAL + ('\n' + keyboard.KEYBOARDS[0] if self.installed else '')
        elif arguments[:2] == ('ime', 'enable'):
            self.settings['enabled_input_methods'] += ':' + arguments[2]
        elif arguments[:2] == ('ime', 'disable'):
            self.settings['enabled_input_methods'] = ':'.join(
                item for item in self.settings['enabled_input_methods'].split(':') if item != arguments[2])
        elif arguments[:2] == ('content', 'call'):
            method = arguments[5]
            if method == 'type':
                self.typed.append(base64.b64decode(arguments[7].removeprefix('payload:s:')).decode())
            result = dict(protocol=1, ok=not (self.reject_text and method == 'type'),
                          visible=True, recording=self.recording)
            return 'Bundle[{result=' + base64.b64encode(json.dumps(result).encode()).decode() + '}]'
        return ''

    def test_normal_keyboard_requires_consent_before_any_settings_change(self):
        with self.assertRaisesRegex(RuntimeError, 'consent'):
            with keyboard.SearchKeyboard(self.phone):
                pass
        self.assertEqual(self.settings['default_input_method'], NORMAL)
        self.assertEqual(len(self.phone.shell.call_args_list), 1)

    def test_temporary_keyboard_types_unicode_once_and_restores_previous_settings(self):
        original = dict(self.settings)
        with keyboard.SearchKeyboard(self.phone, allowed=True) as bridge:
            self.assertEqual(self.settings['default_input_method'], keyboard.KEYBOARDS[0])
            bridge.type('Damir Toma\u0161evi\u0107')
        self.assertEqual(self.settings, original)
        self.assertEqual(self.typed, ['Damir Toma\u0161evi\u0107'])

    def test_rejected_text_is_not_retried_and_keyboard_restores(self):
        self.reject_text = True
        with self.assertRaisesRegex(RuntimeError, 'No text retried'):
            with keyboard.SearchKeyboard(self.phone, allowed=True) as bridge:
                bridge.type('\u9875\u9762')
        self.assertEqual(self.typed, ['\u9875\u9762'])
        self.assertEqual(self.settings['default_input_method'], NORMAL)
        self.assertEqual(self.settings['selected_input_method_subtype'], '7')

    def test_already_selected_recorder_keyboard_is_left_selected(self):
        self.settings['default_input_method'] = keyboard.KEYBOARDS[0]
        with keyboard.SearchKeyboard(self.phone) as bridge:
            bridge.type('\u9875\u9762')
        self.assertEqual(self.settings['default_input_method'], keyboard.KEYBOARDS[0])
        self.assertFalse(any(call.args[1] == 'put' for call in self.phone.shell.call_args_list if call.args[0] == 'settings'))

    def test_manual_keyboard_change_is_not_overwritten(self):
        other = 'other.keyboard/.InputMethod'
        with keyboard.SearchKeyboard(self.phone, allowed=True):
            self.settings['default_input_method'] = other
        self.assertEqual(self.settings['default_input_method'], other)
        self.phone.emit.assert_called_once()

    def test_manual_return_to_normal_keyboard_keeps_new_subtype(self):
        with keyboard.SearchKeyboard(self.phone, allowed=True):
            self.settings['default_input_method'] = NORMAL
            self.settings['selected_input_method_subtype'] = '42'
        self.assertEqual(self.settings['selected_input_method_subtype'], '42')
        self.phone.emit.assert_called_once()

    def test_newly_enabled_other_keyboard_is_preserved_during_restore(self):
        with keyboard.SearchKeyboard(self.phone, allowed=True):
            self.settings['enabled_input_methods'] += ':other.keyboard/.InputMethod'
        self.assertEqual(self.settings['enabled_input_methods'], NORMAL + ':other.keyboard/.InputMethod')

    def test_body_failure_restores_keyboard(self):
        with self.assertRaisesRegex(RuntimeError, 'search failed'):
            with keyboard.SearchKeyboard(self.phone, allowed=True):
                raise RuntimeError('search failed')
        self.assertEqual(self.settings['default_input_method'], NORMAL)

    def test_missing_keyboard_installs_bundled_apk_without_uninstalling(self):
        self.installed = False

        def install(*args, **kwargs):
            self.installed = True
            return 'Success'

        with mock.patch('search_keyboard.adb_run', side_effect=install) as install:
            with keyboard.SearchKeyboard(self.phone, allowed=True) as bridge:
                bridge.type('\u9875\u9762')
        self.assertEqual(install.call_count, 1)
        self.assertIn('install', install.call_args.args)
        self.assertNotIn('uninstall', install.call_args.args)
        self.assertEqual(self.settings['default_input_method'], NORMAL)

    def test_restoration_failure_is_distinct_and_not_silently_ignored(self):
        shell = self.shell

        def fail_restore(*args):
            if args == ('settings', 'put', 'secure', 'default_input_method', NORMAL):
                raise RuntimeError('denied')
            return shell(*args)

        self.phone.shell.side_effect = fail_restore
        with self.assertRaises(keyboard.KeyboardRestoreError):
            with keyboard.SearchKeyboard(self.phone, allowed=True):
                pass

    def test_bridge_readiness_is_polled_but_text_submission_is_not_retried(self):
        shell = self.shell
        layouts = []

        def delayed(*args):
            if args[:2] == ('content', 'call') and args[5] == 'layout':
                layouts.append(1)
                if len(layouts) == 1:
                    raise RuntimeError('not started')
            return shell(*args)

        self.phone.shell.side_effect = delayed
        with mock.patch('search_keyboard.time.sleep'):
            with keyboard.SearchKeyboard(self.phone, allowed=True) as bridge:
                bridge.type('\u9875\u9762')
        self.assertEqual(len(layouts), 2)
        self.assertEqual(self.typed, ['\u9875\u9762'])


if __name__ == '__main__':
    unittest.main()
