import io
from pathlib import Path
import tempfile
import tkinter as tk
import unittest
from unittest import mock

from android_tools import AndroidToolsApp
from macro_tools import MacroTab, RunMacroDialog


START_ENGINE = MacroTab.start


class FakeProcess:
    def __init__(self):
        self.stdin = io.StringIO()
        self.terminate = mock.Mock()


class MacroUiTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='android-macro-ui-')
        self.addCleanup(self.directory.cleanup)
        self.directory_patch = mock.patch('macro_tools.DIRECTORY', Path(self.directory.name))
        self.directory_patch.start()
        self.addCleanup(self.directory_patch.stop)
        self.start_patch = mock.patch('macro_tools.MacroTab.start')
        self.start_patch.start()
        self.addCleanup(self.start_patch.stop)
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = AndroidToolsApp(self.root, auto_refresh=False)
        self.root.update()
        self.addCleanup(self.root.destroy)
        self.tab = self.app.macro_tab
        self.tab.process = FakeProcess()
        self.tab.ready = True
        self.tab.loading = False
        self.app.devices = [{'serial': 'PHONE', 'model': 'TEST MODEL', 'state': 'device'}]
        self.app.device_box.configure(values=['PHONE'])
        self.app.device_box.current(0)
        self.app.adb = str(Path('tools/scrcpy/adb.exe').resolve())
        self.app.update_controls()

    def event(self, event):
        self.tab.handle_event({'process': self.tab.process, 'event': event})

    def macro(self):
        return {'id': 'saved', 'name': 'Test', 'model': 'TEST MODEL', 'serial': 'PHONE',
                'width': 1080, 'height': 1920, 'durationMs': 1000, 'requiresKeyboard': True,
                'textInputs': [{'name': 'text1', 'value': 'Original'}]}

    def test_separate_tabs_preserve_tools_and_shared_device_controls(self):
        self.assertEqual([self.app.notebook.tab(item, 'text') for item in self.app.notebook.tabs()],
                         ['Tools', 'Macros', 'Facebook Reels', 'Facebook Posts', 'Douyin Reels'])
        self.assertEqual(str(self.app.proxy_button['state']), 'normal')
        self.assertEqual(str(self.tab.record_button['state']), 'normal')
        self.assertEqual(str(self.tab.setup_button['state']), 'normal')

    def test_random_photos_default_count_and_selected_device_request(self):
        self.assertEqual(self.app.random_count.get(), '1')
        self.assertEqual(self.app.random_photo_type.get(), 'People / avatars')
        self.assertEqual(str(self.app.random_type_box['state']), 'readonly')
        self.assertEqual(str(self.app.random_button['state']), 'normal')
        self.app.files = [Path('existing.jpg')]
        self.app.random_count.set('3')
        with mock.patch.object(self.app, 'start_worker') as start:
            self.app.random_button.invoke()
        self.assertEqual(start.call_args.args[0], {
            'action': 'random_media', 'adb': self.app.adb, 'serial': 'PHONE', 'count': 3,
            'photo_type': 'people'})
        self.assertEqual(self.app.files, [Path('existing.jpg')])

    def test_random_photos_send_selected_photo_type(self):
        for label, photo_type in (('People / avatars', 'people'),
                                  ('Mixed: people + scenery', 'mixed'), ('Scenery', 'scenery')):
            with self.subTest(photo_type=photo_type), \
                    mock.patch.object(self.app, 'start_worker') as start:
                self.app.random_photo_type.set(label)
                self.app.random_button.invoke()
                self.assertEqual(start.call_args.args[0]['photo_type'], photo_type)
                self.assertIn(label, start.call_args.args[1])

    def test_random_photos_reject_invalid_photo_type(self):
        self.app.random_photo_type.set('unknown')
        with mock.patch('android_tools.messagebox.showerror') as error, \
                mock.patch.object(self.app, 'start_worker') as start:
            self.app.random_button.invoke()
        error.assert_called_once()
        start.assert_not_called()

    def test_facebook_button_sends_selected_device_request(self):
        self.assertEqual(str(self.app.facebook_button['state']), 'normal')
        self.assertEqual(self.app.facebook_button['text'], 'Install Facebook')
        with mock.patch.object(self.app, 'start_worker') as start:
            self.app.facebook_button.invoke()
        self.assertEqual(start.call_args.args[0], {
            'action': 'install_app', 'adb': self.app.adb, 'serial': 'PHONE', 'app_id': 'facebook'})

    def test_facebook_button_locks_for_busy_missing_or_unauthorized_device(self):
        for state in ('busy', 'missing', 'unauthorized'):
            with self.subTest(state=state):
                self.app.busy = state == 'busy'
                self.app.devices = ([] if state == 'missing' else [
                    {'serial': 'PHONE', 'model': 'TEST MODEL',
                     'state': 'unauthorized' if state == 'unauthorized' else 'device'}])
                self.app.update_controls()
                self.assertEqual(str(self.app.facebook_button['state']), 'disabled')
                with mock.patch.object(self.app, 'start_worker') as start:
                    self.app.facebook_button.invoke()
                start.assert_not_called()

    def test_random_photos_reject_invalid_counts(self):
        for value in ('', 'zero', '1.5', '0', '-1', '51'):
            with self.subTest(value=value), \
                    mock.patch('android_tools.messagebox.showerror') as error, \
                    mock.patch.object(self.app, 'start_worker') as start:
                self.app.random_count.set(value)
                self.app.random_button.invoke()
                error.assert_called_once()
                start.assert_not_called()

    def test_random_photos_lock_for_busy_missing_or_unauthorized_device(self):
        for state in ('busy', 'missing', 'unauthorized'):
            with self.subTest(state=state):
                self.app.busy = state == 'busy'
                self.app.devices = ([] if state == 'missing' else [
                    {'serial': 'PHONE', 'model': 'TEST MODEL',
                     'state': 'unauthorized' if state == 'unauthorized' else 'device'}])
                self.app.update_controls()
                self.assertEqual(str(self.app.random_button['state']), 'disabled')
                self.assertEqual(str(self.app.random_count_box['state']), 'disabled')
                self.assertEqual(str(self.app.random_type_box['state']), 'disabled')
                with mock.patch.object(self.app, 'start_worker') as start:
                    self.app.download_random_photos()
                start.assert_not_called()

    def test_random_photos_lock_during_macro_capture(self):
        self.event({'type': 'state', 'state': 'recording', 'message': 'Recording'})
        self.assertEqual(str(self.app.random_button['state']), 'disabled')
        self.assertEqual(str(self.app.random_count_box['state']), 'disabled')
        self.assertEqual(str(self.app.random_type_box['state']), 'disabled')
        with mock.patch.object(self.app, 'start_worker') as start:
            self.app.download_random_photos()
        start.assert_not_called()

    def test_setup_requires_consent_and_sends_selected_device(self):
        with mock.patch('macro_tools.messagebox.askyesno', return_value=False), \
                mock.patch.object(self.tab, 'send') as send:
            self.tab.setup_button.invoke()
        send.assert_not_called()
        with mock.patch('macro_tools.messagebox.askyesno', return_value=True) as consent:
            self.tab.setup_button.invoke()
        request_id = next(iter(self.tab.pending))
        self.assertEqual(self.tab.pending[request_id], 'setup')
        self.assertIn('"serial": "PHONE"', self.tab.process.stdin.getvalue())
        self.assertIn('Michanger', consent.call_args.args[1])
        self.assertEqual(str(self.tab.setup_button['state']), 'disabled')
        self.assertEqual(str(self.app.proxy_button['state']), 'disabled')
        self.event({'type': 'state', 'state': 'idle', 'message': 'Macro setup complete: helpers verified.'})
        with mock.patch('macro_tools.messagebox.showinfo') as info:
            self.event({'type': 'result', 'id': request_id, 'action': 'setup', 'ok': True})
        info.assert_called_once()
        self.assertEqual(str(self.tab.setup_button['state']), 'normal')

    def test_setup_disabled_without_authorized_phone_or_during_session(self):
        for state in ['starting', 'recording', 'playing', 'attention']:
            self.tab.state = state
            self.app.update_controls()
            self.assertEqual(str(self.tab.setup_button['state']), 'disabled')
        self.tab.state = 'idle'
        self.app.devices[0]['state'] = 'unauthorized'
        self.app.update_controls()
        self.assertEqual(str(self.tab.setup_button['state']), 'disabled')
        with mock.patch('macro_tools.messagebox.askyesno') as consent:
            self.tab.setup_macro()
        consent.assert_not_called()

    def test_failed_setup_shows_error_not_success(self):
        self.tab.pending['setup-id'] = 'setup'
        with mock.patch('macro_tools.messagebox.showinfo') as info, \
                mock.patch('macro_tools.messagebox.showerror') as error:
            self.event({'type': 'result', 'id': 'setup-id', 'action': 'setup',
                        'ok': False, 'message': 'Touchscreen read access denied.'})
        error.assert_called_once()
        info.assert_not_called()

    def test_setup_starting_exposes_stop_and_keeps_other_device_actions_locked(self):
        self.tab.pending['setup-id'] = 'setup'
        self.event({'type': 'state', 'state': 'starting', 'message': 'Macro setup: checking helpers.'})
        self.assertEqual(str(self.tab.stop_button['state']), 'normal')
        self.assertEqual(str(self.app.device_box['state']), 'disabled')
        self.assertEqual(str(self.app.proxy_button['state']), 'disabled')
        self.assertEqual(str(self.tab.repair_button['state']), 'disabled')
        self.tab.stop_button.invoke()
        self.assertIn('stop', self.tab.pending.values())

    def test_capture_locks_conflicts_but_not_scrcpy_or_tab_switching(self):
        self.event({'type': 'state', 'state': 'recording', 'message': 'Recording'})
        self.assertEqual(str(self.app.proxy_button['state']), 'disabled')
        self.assertEqual(str(self.app.facebook_button['state']), 'disabled')
        self.assertEqual(str(self.app.facebook_lite_button['state']), 'disabled')
        self.assertEqual(str(self.app.device_box['state']), 'disabled')
        self.assertEqual(str(self.app.scrcpy_button['state']), 'normal')
        self.assertEqual(str(self.tab.save_button['state']), 'normal')
        self.app.notebook.select(self.tab.frame)
        with mock.patch('android_tools.subprocess.Popen') as process:
            self.app.start_worker({'action': 'install_app'}, 'Installing')
        process.assert_not_called()

    def test_recovery_allows_refresh_but_requires_reset_before_replay(self):
        self.event({'type': 'state', 'state': 'attention', 'message': 'Reconnect original phone'})
        self.assertEqual(str(self.app.refresh_button['state']), 'normal')
        self.assertEqual(str(self.tab.reset_button['state']), 'normal')
        self.assertEqual(str(self.tab.record_button['state']), 'disabled')
        self.assertEqual(str(self.app.proxy_button['state']), 'disabled')

    def test_recovery_reset_waits_for_device_refresh_to_finish(self):
        self.tab.state = 'attention'
        self.app.busy = True
        self.app.update_controls()
        self.assertEqual(str(self.tab.reset_button['state']), 'disabled')
        with mock.patch.object(self.tab, 'send') as send:
            self.tab.reset()
        send.assert_not_called()

    def test_protocol_requests_have_ids_and_results_release_controls(self):
        self.assertTrue(self.tab.send('list'))
        self.assertTrue(self.tab.locked)
        request_id = next(iter(self.tab.pending))
        self.assertIn(request_id, self.tab.process.stdin.getvalue())
        self.event({'type': 'result', 'id': request_id, 'action': 'list', 'ok': True})
        self.assertFalse(self.tab.locked)

    def test_library_refresh_keeps_selection_and_shows_summary_not_private_text(self):
        entry = self.macro()
        self.event({'type': 'library', 'macros': [entry]})
        self.tab.tree.selection_set(entry['id'])
        self.event({'type': 'library', 'macros': [entry]})
        self.assertEqual(self.tab.selected()['id'], entry['id'])
        self.assertNotIn('Original', str(self.tab.tree.item(entry['id'], 'values')))

    def test_no_node_disables_macros_without_disabling_existing_tools(self):
        self.tab.process = None
        self.tab.ready = False
        with mock.patch('macro_tools.shutil.which', return_value=None):
            START_ENGINE(self.tab)
        self.assertIn('Node.js 22.12+', self.tab.hint.get())
        self.assertEqual(str(self.tab.record_button['state']), 'disabled')
        self.assertEqual(str(self.app.proxy_button['state']), 'normal')

    def test_large_requests_reject_before_protocol_write(self):
        with mock.patch('macro_tools.messagebox.showerror') as error:
            self.assertFalse(self.tab.send('play', data={'text1': 'x' * (1024 * 1024)}))
        error.assert_called_once()
        self.assertFalse(self.tab.pending)
        self.assertEqual(self.tab.process.stdin.getvalue(), '')

    def test_recording_close_can_cancel_save_or_discard(self):
        self.tab.state = 'recording'
        with mock.patch('macro_tools.messagebox.askyesnocancel', return_value=None):
            self.assertFalse(self.tab.request_close())
        self.assertFalse(self.tab.exiting)
        with mock.patch('macro_tools.messagebox.askyesnocancel', return_value=True), \
                mock.patch.object(self.tab, 'save', return_value=True) as save:
            self.assertFalse(self.tab.request_close())
        save.assert_called_once()
        self.assertTrue(self.tab.close_after_save)
        self.tab.close_after_save = False
        with mock.patch('macro_tools.messagebox.askyesnocancel', return_value=False):
            self.assertFalse(self.tab.request_close())
        self.assertTrue(self.tab.exiting)
        self.assertIn('shutdown', self.tab.pending.values())

    def test_stale_worker_events_cannot_change_active_session(self):
        self.tab.handle_event({'process': FakeProcess(), 'event': {'type': 'fatal', 'message': 'Stale'}})
        self.assertTrue(self.tab.ready)

    def test_broken_worker_stdin_does_not_break_ui_polling_on_exit(self):
        self.tab.process.stdin = mock.Mock()
        self.tab.process.stdin.close.side_effect = BrokenPipeError()
        self.event({'type': 'fatal', 'message': 'Macros require Node.js 22.12 or newer.'})
        self.event({'type': 'exited', 'code': 1})
        self.assertIsNone(self.tab.process)
        self.assertIn('Node.js 22.12', self.tab.hint.get())

    def test_close_during_worker_startup_waits_until_ready(self):
        self.tab.ready = False
        self.tab.loading = True
        self.assertFalse(self.tab.request_close())
        self.assertTrue(self.tab.close_on_ready)
        with mock.patch.object(self.app, 'close') as close:
            self.event({'type': 'ready'})
            self.root.update()
        close.assert_called_once()

    def test_capture_text_requires_keyboard_consent(self):
        with mock.patch.object(self.tab, 'keyboard_consent', return_value=False), \
                mock.patch.object(self.tab, 'send') as send:
            self.tab.record()
        send.assert_not_called()
        self.tab.capture_text.set(False)
        with mock.patch.object(self.tab, 'send') as send:
            self.tab.record()
        self.assertEqual(send.call_args.kwargs['captureText'], False)

    def test_run_dialog_requires_screen_confirmation_and_keeps_only_changed_values(self):
        entry = self.macro()
        entry['textInputs'].append({'name': 'text2', 'value': 'Second'})
        with mock.patch('tkinter.simpledialog.Dialog.__init__', return_value=None):
            dialog = RunMacroDialog(self.root, entry, self.app.devices[0])
        body = tk.Frame(self.root)
        dialog.body(body)
        with mock.patch('macro_tools.messagebox.showwarning'):
            self.assertFalse(dialog.validate())
        dialog.editor.delete('1.0', 'end')
        dialog.input_list.selection_clear(0, 'end')
        dialog.input_list.selection_set(1)
        dialog.select_input()
        dialog.confirmed.set(True)
        self.assertTrue(dialog.validate())
        self.assertEqual(dialog.result, {'text1': ''})
        self.assertEqual(entry['textInputs'][0]['value'], 'Original')
        body.destroy()


if __name__ == '__main__':
    unittest.main()
