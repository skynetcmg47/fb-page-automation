import io
from pathlib import Path
import tempfile
import tkinter as tk
import unittest
from unittest import mock

from android_tools import AndroidToolsApp
from reels import page_key


EXAMPLE = 'Check this video out: https://www.facebook.com/share/r/199duzEVFV/'


class PostUiTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        cache_patch = mock.patch('douyin_pages.CACHE_PATH', Path(directory.name) / 'douyin-pages.json')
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
        self.tab = self.app.post_tab
        self.pages = [{'group': group, 'name': name, 'key': page_key(group, name), 'ambiguous': False}
                      for group, name in [('Business', 'One'), ('Business', 'Two'), ('Account', 'Other')]]
        self.tab.finish('posts_pages', {'ok': True, 'serial': 'PHONE', 'pages': self.pages})
        self.tab.text.set(EXAMPLE)
        self.app.update_controls()

    def test_load_pages_uses_own_action(self):
        self.tab.select_visible()
        with mock.patch.object(self.app, 'start_worker') as worker:
            self.tab.load_button.invoke()
        self.assertEqual(worker.call_args.args[0], {'action': 'posts_pages', 'adb': 'adb', 'serial': 'PHONE'})
        self.assertFalse(self.tab.pages)
        self.assertFalse(self.tab.selected)

    def test_filters_preserve_hidden_selections_and_skip_ambiguous_pages(self):
        self.tab.pages[self.pages[0]['key']]['ambiguous'] = True
        self.tab.group.set('Business')
        self.tab.select_visible()
        self.assertEqual(len(self.tab.selected), 1)
        self.tab.group.set('Account')
        self.tab.select_visible()
        self.tab.search.set('missing')
        self.assertFalse(self.tab.visible)
        self.assertEqual(len(self.tab.selected), 2)
        self.tab.clear_selection()
        self.assertFalse(self.tab.selected)

    def test_confirmation_contains_entire_batch_and_no_video(self):
        self.tab.select_visible()
        with mock.patch('post_tab.messagebox.askyesno', return_value=True) as confirm, \
                mock.patch.object(self.app, 'start_worker') as worker:
            self.tab.publish_button.invoke()
        confirm.assert_called_once()
        self.assertIn(EXAMPLE, confirm.call_args.args[1])
        self.assertIn('Account / Other', confirm.call_args.args[1])
        request = worker.call_args.args[0]
        self.assertEqual(request['action'], 'posts_publish')
        self.assertEqual(request['text'], EXAMPLE)
        self.assertEqual(len(request['pages']), 3)
        self.assertNotIn('video', request)

    def test_invalid_text_disables_publish_and_declining_has_no_effect(self):
        self.tab.select_visible()
        for text in ('', '   ', '\n', '\u00e9', '\U0001f600'):
            self.tab.text.set(text)
            self.assertEqual(str(self.tab.publish_button['state']), 'disabled')
        self.tab.text.set(EXAMPLE)
        with mock.patch('post_tab.messagebox.askyesno', return_value=False), \
                mock.patch.object(self.app, 'start_worker') as worker:
            self.tab.publish()
        worker.assert_not_called()
        self.assertTrue(all(page['status'] == 'Ready' for page in self.tab.pages.values()))

    def test_retry_warning_is_explicit(self):
        self.tab.select_visible()
        self.tab.pages[self.pages[0]['key']]['status'] = 'Unknown'
        with mock.patch('post_tab.messagebox.askyesno', return_value=False) as confirm:
            self.tab.publish()
        self.assertIn('duplicate posts', confirm.call_args.args[1])

    def test_posts_and_reels_state_and_events_are_independent(self):
        self.app.reel_tab.finish('reels_pages', {'ok': True, 'serial': 'PHONE', 'pages': self.pages})
        self.tab.select_visible()
        self.app.handle_event({'type': 'post_status', 'key': self.pages[0]['key'], 'status': 'Published'})
        self.assertFalse(self.app.reel_tab.selected)
        self.assertEqual(self.app.reel_tab.pages[self.pages[0]['key']]['status'], 'Ready')
        self.assertFalse(self.app.reel_tab.caption.get())

    def test_device_change_clears_posts_selection(self):
        self.tab.select_visible()
        self.app.devices[0]['serial'] = 'OTHER'
        self.app.update_controls()
        self.assertFalse(self.tab.pages)
        self.assertFalse(self.tab.selected)
        self.assertIsNone(self.tab.serial)

    def test_busy_and_macro_locks_and_posts_only_stop(self):
        self.tab.select_visible()
        self.app.busy = True
        self.app.worker_action = 'posts_publish'
        self.app.update_controls()
        self.assertEqual(str(self.tab.publish_button['state']), 'disabled')
        self.assertEqual(str(self.tab.stop_button['state']), 'normal')
        self.assertEqual(str(self.app.reel_tab.stop_button['state']), 'disabled')
        self.app.busy = False
        self.app.macro_tab.state = 'recording'
        self.app.update_controls()
        self.assertEqual(str(self.tab.load_button['state']), 'disabled')
        self.assertEqual(str(self.tab.text_entry['state']), 'disabled')

    def test_stop_protocol_once_and_crash_results(self):
        self.app.busy = True
        self.app.worker_action = 'posts_publish'
        process = mock.Mock(stdin=io.StringIO())
        self.app.process = process
        self.tab.stop()
        self.tab.stop()
        self.assertEqual(process.stdin.getvalue(), '{"type": "stop_posts"}\n')
        self.app.process = None
        self.tab.pages[self.pages[0]['key']]['status'] = 'Published'
        self.tab.pages[self.pages[1]['key']]['status'] = 'Publishing'
        self.tab.pages[self.pages[2]['key']]['status'] = 'Pending'
        self.tab.finish('posts_publish', {'ok': False})
        self.assertEqual([page['status'] for page in self.tab.pages.values()], ['Published', 'Unknown', 'Skipped'])


if __name__ == '__main__':
    unittest.main()
