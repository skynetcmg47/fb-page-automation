import io
from pathlib import Path
import tempfile
import tkinter as tk
import unittest
from unittest import mock

from android_tools import AndroidToolsApp
from reels import page_key


class ReelUiTests(unittest.TestCase):
    def setUp(self):
        cache_directory = tempfile.TemporaryDirectory()
        self.addCleanup(cache_directory.cleanup)
        cache_patch = mock.patch('douyin_pages.CACHE_PATH', Path(cache_directory.name) / 'douyin-pages.json')
        cache_patch.start()
        self.addCleanup(cache_patch.stop)
        patcher = mock.patch('macro_tools.MacroTab.start')
        patcher.start()
        self.addCleanup(patcher.stop)
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.app = AndroidToolsApp(self.root, auto_refresh=False)
        self.root.update()
        self.app.devices = [{'serial': 'PHONE', 'model': 'TEST', 'state': 'device'}]
        self.app.device_box.configure(values=['PHONE'])
        self.app.device_box.current(0)
        self.app.adb = 'adb'
        self.tab = self.app.reel_tab
        self.pages = [{'group': group, 'name': name, 'key': page_key(group, name), 'ambiguous': False}
                      for group, name in [('Business', 'One'), ('Business', 'Two'), ('Your Account', 'Other')]]
        self.tab.finish('reels_pages', {'ok': True, 'serial': 'PHONE', 'pages': self.pages})
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.video = Path(directory.name) / 'video.mp4'
        self.video.write_bytes(b'test')
        self.tab.video.set(str(self.video))
        self.tab.caption.set('Test caption')
        self.app.update_controls()

    def test_load_pages_sends_selected_device_and_clears_stale_selection(self):
        self.tab.select_visible()
        with mock.patch.object(self.app, 'start_worker') as worker:
            self.tab.load_button.invoke()
        self.assertEqual(worker.call_args.args[0], {'action': 'reels_pages', 'adb': 'adb', 'serial': 'PHONE'})
        self.assertFalse(self.tab.selected)
        self.assertFalse(self.tab.pages)

    def test_filter_preserves_hidden_selection_and_select_all_only_adds_visible(self):
        self.tab.group.set('Business')
        self.tab.select_visible()
        self.assertEqual(len(self.tab.selected), 2)
        self.tab.group.set('Your Account')
        self.tab.select_visible()
        self.assertEqual(len(self.tab.selected), 3)
        self.root.update()
        self.assertEqual(len(self.tab.selected), 3)
        self.tab.search.set('missing')
        self.assertFalse(self.tab.visible)
        self.assertEqual(len(self.tab.selected), 3)
        self.tab.clear_selection()
        self.assertFalse(self.tab.selected)

    def test_device_change_invalidates_list_and_selection(self):
        self.tab.select_visible()
        self.app.devices[0]['serial'] = 'OTHER'
        self.app.update_controls()
        self.assertFalse(self.tab.pages)
        self.assertFalse(self.tab.selected)
        self.assertIsNone(self.tab.serial)
        self.assertEqual(str(self.tab.publish_button['state']), 'disabled')

    def test_ambiguous_pages_cannot_be_selected(self):
        self.tab.pages[self.pages[0]['key']]['ambiguous'] = True
        self.tab.render()
        self.tab.select_visible()
        self.assertNotIn(self.pages[0]['key'], self.tab.selected)
        self.assertEqual(len(self.tab.selected), 2)

    def test_confirmation_once_contains_full_batch_and_sends_one_video(self):
        self.tab.select_visible()
        with mock.patch('reel_tab.messagebox.askyesno', return_value=True) as confirm, \
                mock.patch.object(self.app, 'start_worker') as worker:
            self.tab.publish_button.invoke()
        confirm.assert_called_once()
        text = confirm.call_args.args[1]
        self.assertIn('Business / One', text)
        self.assertIn('Your Account / Other', text)
        self.assertIn('Test caption', text)
        request = worker.call_args.args[0]
        self.assertEqual(request['action'], 'reels_publish')
        self.assertEqual(request['serial'], 'PHONE')
        self.assertEqual(request['video'], str(self.video.resolve()))
        self.assertEqual(len(request['pages']), 3)

    def test_declined_confirmation_or_invalid_caption_never_starts_worker(self):
        self.tab.select_visible()
        with mock.patch('reel_tab.messagebox.askyesno', return_value=False), \
                mock.patch.object(self.app, 'start_worker') as worker:
            self.tab.publish()
        worker.assert_not_called()
        for caption in ('\u00e9', 'line\nbreak'):
            self.tab.caption.set(caption)
            with mock.patch('reel_tab.messagebox.showerror') as error, \
                    mock.patch.object(self.app, 'start_worker') as worker:
                self.tab.publish()
            worker.assert_not_called()
            error.assert_called_once()

    def test_busy_and_macro_capture_lock_publish_but_stop_stays_available(self):
        self.tab.select_visible()
        self.app.busy = True
        self.app.worker_action = 'reels_publish'
        self.app.update_controls()
        self.assertEqual(str(self.tab.publish_button['state']), 'disabled')
        self.assertEqual(str(self.tab.stop_button['state']), 'normal')
        self.app.busy = False
        self.app.worker_action = None
        self.app.macro_tab.state = 'recording'
        self.app.update_controls()
        self.assertEqual(str(self.tab.load_button['state']), 'disabled')
        self.assertEqual(str(self.tab.publish_button['state']), 'disabled')
        self.assertEqual(str(self.tab.stop_button['state']), 'disabled')

    def test_stop_sends_single_cooperative_request(self):
        self.app.busy = True
        self.app.worker_action = 'reels_publish'
        process = mock.Mock(stdin=io.StringIO())
        self.app.process = process
        self.tab.stop()
        self.tab.stop()
        self.assertEqual(process.stdin.getvalue(), '{"type": "stop_reels"}\n')
        self.assertTrue(self.tab.stop_requested)
        self.app.process = None

    def test_status_events_survive_failure_and_worker_crash_marks_unknown(self):
        key = self.pages[0]['key']
        self.app.handle_event({'type': 'reel_status', 'key': key, 'status': 'Published', 'detail': 'Verified'})
        self.assertEqual(self.tab.pages[key]['status'], 'Published')
        second = self.pages[1]['key']
        self.tab.pages[second]['status'] = 'Publishing'
        self.tab.pages[self.pages[2]['key']]['status'] = 'Pending'
        self.tab.finish('reels_publish', {'ok': False})
        self.assertEqual(self.tab.pages[key]['status'], 'Published')
        self.assertEqual(self.tab.pages[second]['status'], 'Unknown')
        self.assertEqual(self.tab.pages[self.pages[2]['key']]['status'], 'Skipped')


if __name__ == '__main__':
    unittest.main()
