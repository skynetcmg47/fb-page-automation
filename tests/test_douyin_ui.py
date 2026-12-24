import io
import json
from pathlib import Path
import tempfile
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest import mock

from android_tools import AndroidToolsApp
import douyin_pages
from reels import page_key


class DouyinUiTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.cache_path = Path(directory.name) / 'douyin-pages.json'
        cache_patch = mock.patch('douyin_pages.CACHE_PATH', self.cache_path)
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
        self.app.devices = [dict(serial='PHONE', model='TEST', state='device')]
        self.app.device_box.configure(values=['PHONE'])
        self.app.device_box.current(0)
        self.app.adb = 'adb'
        self.tab = self.app.douyin_tab
        self.page = dict(group='Business', name='One', key=page_key('Business', 'One'), ambiguous=False)
        self.tab.finish('douyin_pages', dict(ok=True, serial='PHONE', pages=[self.page]))
        self.tab.source.set('shared text https://v.douyin.com/MShZqgsmg98/ ending')
        self.tab.caption.set('Test caption')
        self.tab.comment.set('Test comment')
        self.tab.select_visible()

    def select_device(self, serial, state='device'):
        self.app.devices = [dict(serial=serial, model='TEST', state=state)]
        self.app.device_box.configure(values=[serial])
        self.app.device_box.current(0)
        self.app.update_controls()

    def test_saved_pages_restore_in_new_app_without_worker_or_transient_state(self):
        bad = dict(group='Business', name='Duplicate', key=page_key('Business', 'Duplicate'), ambiguous=True)
        self.tab.finish('douyin_pages', dict(ok=True, serial='PHONE', pages=[self.page, bad]))
        self.tab.pages[self.page['key']].update(status='Published', detail='Done', comment_status='Posted')
        self.tab.select_visible()
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        app = AndroidToolsApp(root, auto_refresh=False)
        root.update()
        app.devices = [dict(serial='PHONE', model='TEST', state='device')]
        app.device_box.configure(values=['PHONE'])
        app.device_box.current(0)
        with mock.patch.object(app, 'start_worker') as worker, \
                mock.patch('douyin_pages.load_pages', wraps=douyin_pages.load_pages) as restore, \
                mock.patch('douyin_pages.save_pages') as save:
            app.update_controls()
            app.update_controls()
            app.douyin_tab.search.set('One')
        worker.assert_not_called()
        save.assert_not_called()
        restore.assert_called_once_with('PHONE')
        tab = app.douyin_tab
        self.assertEqual(set(tab.pages), {self.page['key'], bad['key']})
        self.assertFalse(tab.selected)
        self.assertEqual(tab.pages[self.page['key']]['status'], 'Ready')
        self.assertEqual(tab.pages[self.page['key']]['detail'], '')
        self.assertNotIn('comment_status', tab.pages[self.page['key']])
        self.assertEqual(tab.pages[bad['key']]['status'], 'Ambiguous')
        tab.select_all()
        self.assertEqual(tab.selected, {self.page['key']})
        self.assertEqual(tab.load_button['text'], 'Reload Pages')
        self.assertIn('Restored', tab.summary.get())
        self.assertIn('UTC', tab.summary.get())
        self.assertFalse(app.reel_tab.pages)
        self.assertFalse(app.post_tab.pages)

    def test_device_switch_restores_separate_lists_and_clears_selection(self):
        other = dict(group='Other Business', name='Two', key=page_key('Other Business', 'Two'), ambiguous=False)
        douyin_pages.save_pages('OTHER', [other])
        self.select_device('OTHER')
        self.assertEqual(set(self.tab.pages), {other['key']})
        self.assertFalse(self.tab.selected)
        self.assertEqual(self.tab.group_box['values'], ('All groups', 'Other Business'))
        self.tab.select_visible()
        self.select_device('PHONE')
        self.assertEqual(set(self.tab.pages), {self.page['key']})
        self.assertFalse(self.tab.selected)
        self.select_device('NEW')
        self.assertFalse(self.tab.pages)
        self.assertIsNone(self.tab.serial)
        self.assertEqual(self.tab.load_button['text'], 'Load Pages')
        with mock.patch.object(self.app, 'start_worker') as worker:
            self.tab.load_button.invoke()
        self.assertEqual(worker.call_args.args[0], dict(action='douyin_pages', adb='adb', serial='NEW'))

    def test_reload_scans_again_and_failed_reload_keeps_list_and_saved_file(self):
        original = self.cache_path.read_bytes()
        with mock.patch.object(self.app, 'start_worker') as worker:
            self.tab.load_button.invoke()
        self.assertEqual(worker.call_args.args[0], dict(action='douyin_pages', adb='adb', serial='PHONE'))
        self.assertEqual(set(self.tab.pages), {self.page['key']})
        self.assertEqual(self.tab.selected, {self.page['key']})
        self.tab.finish('douyin_pages', dict(ok=False, serial='PHONE'))
        self.assertEqual(set(self.tab.pages), {self.page['key']})
        self.assertEqual(self.tab.selected, {self.page['key']})
        self.assertEqual(self.cache_path.read_bytes(), original)
        replacement = dict(group='New Business', name='New', key=page_key('New Business', 'New'), ambiguous=False)
        self.tab.finish('douyin_pages', dict(ok=True, serial='PHONE', pages=[replacement]))
        self.assertEqual(set(self.tab.pages), {replacement['key']})
        self.assertFalse(self.tab.selected)
        self.assertEqual(douyin_pages.load_pages('PHONE')['pages'], [replacement])

    def test_empty_reload_replaces_stale_pages_and_restores_empty_list(self):
        self.tab.finish('douyin_pages', dict(ok=True, serial='PHONE', pages=[]))
        self.assertFalse(self.tab.pages)
        self.assertFalse(self.tab.selected)
        self.assertEqual(douyin_pages.load_pages('PHONE')['pages'], [])
        self.select_device('OTHER')
        self.select_device('PHONE')
        self.assertFalse(self.tab.pages)
        self.assertEqual(self.tab.serial, 'PHONE')
        self.assertEqual(self.tab.load_button['text'], 'Reload Pages')

    def test_invalid_cache_warns_once_and_fresh_load_repairs_storage(self):
        for cache in ('{broken', json.dumps(dict(version=2, devices={})),
                      json.dumps(dict(version=1, devices=dict(PHONE=dict(loaded_at='bad', pages=[]))))):
            with self.subTest(cache=cache):
                self.select_device('OTHER')
                self.cache_path.write_text(cache, encoding='utf-8')
                with mock.patch.object(self.app, 'append_log') as log:
                    self.select_device('PHONE')
                    self.app.update_controls()
                log.assert_called_once()
                self.assertFalse(self.tab.pages)
                self.assertFalse(self.tab.selected)
                self.assertEqual(self.tab.load_button['text'], 'Load Pages')
                self.assertIn('Saved Pages unavailable', self.tab.summary.get())
                self.tab.finish('douyin_pages', dict(ok=True, serial='PHONE', pages=[self.page]))
                self.assertEqual(douyin_pages.load_pages('PHONE')['pages'], [self.page])
                self.assertFalse(self.tab.pages_warning)

    def test_unreadable_cache_leaves_loading_available(self):
        self.select_device('OTHER')
        with mock.patch('douyin_pages.load_pages', side_effect=PermissionError('denied')), \
                mock.patch.object(self.app, 'append_log') as log:
            self.select_device('PHONE')
            self.app.update_controls()
        log.assert_called_once()
        self.assertFalse(self.tab.pages)
        self.assertEqual(self.tab.load_button['text'], 'Load Pages')
        self.assertEqual(str(self.tab.load_button['state']), 'normal')
        self.assertIn('Saved Pages unavailable', self.tab.summary.get())

    def test_save_failure_keeps_scanned_pages_usable_and_warns(self):
        original = self.cache_path.read_bytes()
        other = dict(group='Business', name='Two', key=page_key('Business', 'Two'), ambiguous=False)
        with mock.patch('douyin_pages.save_pages', side_effect=PermissionError('denied')), \
                mock.patch.object(self.app, 'append_log') as log:
            self.tab.finish('douyin_pages', dict(ok=True, serial='PHONE', pages=[other]))
        log.assert_called_once()
        self.assertEqual(set(self.tab.pages), {other['key']})
        self.assertIn('not saved', self.tab.summary.get())
        self.assertEqual(self.cache_path.read_bytes(), original)
        self.assertEqual(self.tab.load_button['text'], 'Reload Pages')
        self.tab.select_all()
        self.assertEqual(str(self.tab.publish_button['state']), 'normal')

    def test_reload_disabled_while_busy_or_macro_locked(self):
        for busy, state in ((True, 'idle'), (False, 'recording')):
            with self.subTest(busy=busy, state=state):
                self.app.busy = busy
                self.app.macro_tab.state = state
                self.app.update_controls()
                self.assertEqual(str(self.tab.load_button['state']), 'disabled')
                with mock.patch.object(self.app, 'start_worker') as worker:
                    self.tab.load_button.invoke()
                    self.tab.load_pages()
                worker.assert_not_called()

    def test_disconnected_device_clears_list_and_reconnect_restores(self):
        self.select_device('PHONE', state='offline')
        self.assertFalse(self.tab.pages)
        self.assertFalse(self.tab.selected)
        self.assertEqual(str(self.tab.load_button['state']), 'disabled')
        self.select_device('PHONE')
        self.assertEqual(set(self.tab.pages), {self.page['key']})
        self.assertFalse(self.tab.selected)

    def test_late_page_result_is_saved_only_for_origin_device(self):
        self.select_device('OTHER')
        self.tab.finish('douyin_pages', dict(ok=True, serial='PHONE', pages=[self.page]))
        self.assertFalse(self.tab.pages)
        self.assertEqual(self.tab.load_button['text'], 'Load Pages')
        self.assertEqual(douyin_pages.load_pages('PHONE')['pages'], [self.page])
        self.select_device('PHONE')
        self.assertEqual(set(self.tab.pages), {self.page['key']})

    def test_confirmation_contains_source_caption_comment_and_page(self):
        with mock.patch('douyin_tab.messagebox.askyesno', return_value=True) as confirm, \
                mock.patch.object(self.app, 'start_worker') as worker:
            self.tab.publish_button.invoke()
        confirmation = confirm.call_args.args[1]
        self.assertIn('Only 3 newest sessions', confirmation)
        self.assertIn('gallery entry', confirmation)
        for text in ('https://v.douyin.com/MShZqgsmg98/', 'Test caption', 'Test comment', 'Business / One'):
            self.assertIn(text, confirmation)
        request = worker.call_args.args[0]
        self.assertEqual(request['action'], 'douyin_publish')
        self.assertEqual(request['comment'], 'Test comment')
        self.assertNotIn('video', request)

    def test_empty_comment_allowed_and_invalid_text_disables_publish(self):
        self.tab.comment.set('')
        self.assertEqual(str(self.tab.publish_button['state']), 'normal')
        self.tab.comment.set('\u00e9')
        self.assertEqual(str(self.tab.publish_button['state']), 'disabled')
        self.tab.comment.set('text\nline')
        self.assertEqual(str(self.tab.publish_button['state']), 'disabled')
        self.tab.comment.set('')
        self.tab.source.set('https://example.com/video')
        self.assertEqual(str(self.tab.publish_button['state']), 'disabled')

    def test_declined_confirmation_never_starts_worker(self):
        with mock.patch('douyin_tab.messagebox.askyesno', return_value=False), \
                mock.patch.object(self.app, 'start_worker') as worker:
            self.tab.publish()
        worker.assert_not_called()

    def test_unicode_keyboard_fallback_consent_is_optional_and_sent_to_worker(self):
        target = dict(group='bomberhn.store', name='Damir Toma\u0161evi\u0107',
                      key=page_key('bomberhn.store', 'Damir Toma\u0161evi\u0107'), ambiguous=False)
        self.tab.finish('douyin_pages', dict(ok=True, serial='PHONE', pages=[target]))
        self.tab.select_visible()
        for allowed in (False, True):
            with self.subTest(allowed=allowed), \
                    mock.patch('douyin_tab.messagebox.askyesno', side_effect=[True, allowed]) as consent, \
                    mock.patch.object(self.app, 'start_worker') as worker:
                self.tab.publish()
            self.assertEqual(worker.call_args.args[0]['allow_unicode_keyboard'], allowed)
            self.assertEqual(worker.call_args.args[0]['pages'][0]['name'], target['name'])
            self.assertEqual(consent.call_args.args[0], 'Unicode Page Search')

    def test_shared_worker_and_stop_protocol(self):
        self.app.busy = True
        self.app.worker_action = 'douyin_publish'
        self.app.process = mock.Mock(stdin=io.StringIO())
        self.app.update_controls()
        self.assertEqual(str(self.tab.publish_button['state']), 'disabled')
        self.assertEqual(str(self.app.reel_tab.load_button['state']), 'disabled')
        self.tab.stop()
        self.tab.stop()
        self.assertEqual(self.app.process.stdin.getvalue(), '{"type": "stop_douyin"}\n')
        self.app.process = None

    def test_result_routing_and_worker_crash_preserve_published(self):
        self.app.handle_event(dict(type='douyin_status', key=self.page['key'], status='Published',
                                   detail='Verified', comment_status='Posting'))
        self.assertEqual(self.app.reel_tab.pages, {})
        self.tab.finish('douyin_publish', dict(ok=False, job_directory='C:\\test-output'))
        row = self.tab.pages[self.page['key']]
        self.assertEqual(row['status'], 'Published')
        self.assertEqual(row['comment_status'], 'Unknown')
        self.assertEqual(self.tab.job_directory.get(), 'C:\\test-output')

    def test_device_change_clears_page_selection(self):
        self.app.devices[0]['serial'] = 'OTHER'
        self.app.update_controls()
        self.assertFalse(self.tab.pages)
        self.assertFalse(self.tab.selected)

    def test_checkbox_toggles_without_ctrl_and_survives_filtering(self):
        other = dict(group='Business', name='Two', key=page_key('Business', 'Two'), ambiguous=False)
        self.tab.finish('douyin_pages', dict(ok=True, serial='PHONE', pages=[self.page, other]))
        event = SimpleNamespace(keysym='??', x=5, y=5)
        with mock.patch.object(self.tab.tree, 'identify_row', return_value='0'), \
                mock.patch.object(self.tab.tree, 'identify_column', return_value='#1'):
            self.tab.toggle_checkbox(event)
        self.assertEqual(self.tab.selected, {self.page['key']})
        self.assertEqual(self.tab.tree.item('0', 'values')[0], '\u2611')
        self.tab.search.set('Two')
        self.tab.select_visible()
        self.assertEqual(self.tab.selected, {self.page['key'], other['key']})
        self.tab.search.set('One')
        with mock.patch.object(self.tab.tree, 'identify_row', return_value='0'), \
                mock.patch.object(self.tab.tree, 'identify_column', return_value='#1'):
            self.tab.toggle_checkbox(event)
        self.assertEqual(self.tab.selected, {other['key']})

    def test_select_all_includes_hidden_pages_but_not_ambiguous_pages(self):
        other = dict(group='Other', name='Two', key=page_key('Other', 'Two'), ambiguous=False)
        bad = dict(group='Other', name='Duplicate', key=page_key('Other', 'Duplicate'), ambiguous=True)
        self.tab.finish('douyin_pages', dict(ok=True, serial='PHONE', pages=[self.page, other, bad]))
        self.tab.search.set('One')
        self.tab.all_pages_button.invoke()
        self.assertEqual(self.tab.selected, {self.page['key'], other['key']})
        self.tab.clear_button.invoke()
        self.assertFalse(self.tab.selected)

    def test_multiline_editor_and_auto_mode_request(self):
        self.tab.source_entry.delete('1.0', 'end')
        self.tab.source_entry.insert('1.0', 'https://v.douyin.com/first/\nhttps://v.douyin.com/second/')
        self.tab.source_edited()
        self.tab.comment_mode.set('Auto Link')
        self.tab.comment.set('\u00e9 ignored in auto mode')
        with mock.patch('douyin_tab.messagebox.askyesno', return_value=True), \
                mock.patch.object(self.app, 'start_worker') as worker:
            self.tab.publish_button.invoke()
        request = worker.call_args.args[0]
        self.assertEqual(len(request['sources']), 2)
        self.assertEqual(request['comment_mode'], 'Auto Link')
        self.assertEqual(request['comment'], '')

    def test_live_append_ack_keeps_input_and_session_settings_safe(self):
        self.app.busy = True
        self.app.worker_action = 'douyin_publish'
        self.app.process = mock.Mock(stdin=io.StringIO())
        self.addCleanup(lambda: setattr(self.app, 'process', None))
        self.tab.session_id = 'session'
        self.app.update_controls()
        self.assertEqual(str(self.tab.source_entry['state']), 'normal')
        self.assertEqual(str(self.tab.caption_entry['state']), 'disabled')
        self.assertEqual(str(self.tab.mode_box['state']), 'disabled')
        self.assertEqual(str(self.tab.all_pages_button['state']), 'disabled')
        selected = set(self.tab.selected)
        self.tab.toggle_checkbox(SimpleNamespace(keysym='space'))
        self.assertEqual(self.tab.selected, selected)
        text = self.tab.source.get()
        self.tab.add_button.invoke()
        command = json.loads(self.app.process.stdin.getvalue())
        self.assertEqual(command['type'], 'add_douyin_sources')
        self.assertEqual(command['sources'], text)
        self.assertEqual(self.tab.source.get(), text)
        self.assertEqual(str(self.tab.add_button['state']), 'disabled')
        self.app.handle_event(dict(type='douyin_queue', state='added', session_id='session',
                                   command_id=command['command_id'], jobs=[], duplicates=0, errors=[]))
        self.assertEqual(self.tab.source.get(), '')
        self.assertFalse(self.tab.pending_appends)

    def test_queue_jobs_keep_separate_results_for_same_page_and_survive_worker_exit(self):
        self.tab.session_id = 'session'
        first = dict(self.page, session_id='session', job_id='first', source='https://v.douyin.com/first/',
                     status='Published', comment_status='Posted')
        second = dict(first, job_id='second', source='https://v.douyin.com/second/',
                      status='Publishing', comment_status='Pending')
        self.app.handle_event(dict(type='douyin_queue', state='added', session_id='session', jobs=[first, second]))
        self.tab.finish('douyin_publish', dict(ok=False))
        self.assertEqual(self.tab.jobs['first']['status'], 'Published')
        self.assertEqual(self.tab.jobs['second']['status'], 'Unknown')
        self.assertEqual(len(self.tab.queue_tree.get_children()), 2)

    def test_replayed_ack_does_not_overwrite_finished_job(self):
        self.tab.session_id = 'session'
        job = dict(self.page, session_id='session', job_id='first', source='https://v.douyin.com/first/',
                   status='Queued', comment_status='Pending')
        event = dict(type='douyin_queue', state='added', session_id='session', jobs=[job])
        self.app.handle_event(event)
        self.tab.handle_status(dict(job, status='Published', comment_status='Posted'))
        self.app.handle_event(event)
        self.assertEqual(self.tab.jobs['first']['status'], 'Published')

    def prepare_stopped_session(self):
        with mock.patch('douyin_tab.messagebox.askyesno', return_value=True), \
                mock.patch.object(self.app, 'start_worker'):
            self.tab.publish()
        job = dict(self.page, session_id=self.tab.session_id, job_id='remaining',
                   source='https://v.douyin.com/remaining/', status='Queued',
                   publication_started=False, comment_status='Pending')
        self.tab.handle_status(job)
        self.tab.finish('douyin_publish', dict(ok=False))
        self.app.update_controls()
        return job

    def test_continue_enabled_after_exit_without_source_or_page_selection(self):
        self.prepare_stopped_session()
        self.tab.source.set('')
        self.tab.selected.clear()
        self.app.update_controls()
        self.assertEqual(str(self.tab.continue_button['state']), 'normal')
        self.assertEqual(str(self.tab.publish_button['state']), 'disabled')
        self.app.busy = True
        self.app.worker_action = 'douyin_publish'
        self.app.update_controls()
        self.assertEqual(str(self.tab.continue_button['state']), 'disabled')
        self.app.busy = False
        self.app.devices[0]['serial'] = 'OTHER'
        self.app.update_controls()
        self.assertEqual(str(self.tab.continue_button['state']), 'disabled')

    def test_continue_sends_only_original_session_reference_and_requires_confirmation(self):
        self.prepare_stopped_session()
        self.tab.caption.set('Changed caption')
        self.tab.comment_mode.set('Auto Link')
        with mock.patch('douyin_tab.messagebox.askyesno', return_value=False), \
                mock.patch.object(self.app, 'start_worker') as worker:
            self.tab.continue_button.invoke()
        worker.assert_not_called()
        with mock.patch('douyin_tab.messagebox.askyesno', return_value=True) as confirm, \
                mock.patch.object(self.app, 'start_worker') as worker:
            self.tab.continue_button.invoke()
        request = worker.call_args.args[0]
        self.assertEqual(request['session_id'], self.tab.session_id)
        self.assertTrue(request['resume_session'])
        self.assertNotIn('sources', request)
        self.assertNotIn('caption', request)
        self.assertIn('Published, Failed and Unknown jobs will not be retried', confirm.call_args.args[1])

    def test_continue_never_offered_for_started_or_ambiguous_jobs(self):
        job = self.prepare_stopped_session()
        for changes in (dict(status='Published'), dict(status='Failed'), dict(status='Unknown'),
                        dict(status='Skipped', publication_started=True),
                        dict(status='Skipped', publication_started=None)):
            with self.subTest(changes=changes):
                self.tab.handle_status(dict(job, **changes))
                self.app.update_controls()
                self.assertEqual(str(self.tab.continue_button['state']), 'disabled')

    def test_restore_checkpoint_updates_existing_skipped_rows(self):
        job = self.prepare_stopped_session()
        self.assertEqual(self.tab.jobs[job['job_id']]['status'], 'Skipped')
        self.tab.handle_queue(dict(session_id=self.tab.session_id, state='restored', jobs=[job]))
        self.assertEqual(self.tab.jobs[job['job_id']]['status'], 'Queued')

    def test_load_stopped_session_restores_history_without_starting_worker(self):
        import tempfile
        from pathlib import Path
        import douyin
        job = self.prepare_stopped_session()
        job = dict(self.tab.jobs[job['job_id']])
        saved = dict(session_id=self.tab.session_id, settings=self.tab.session_request, jobs=[job])
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch('douyin.JOB_ROOT', Path(directory)):
            path = douyin.JOB_ROOT / self.tab.session_id / 'session.json'
            path.parent.mkdir()
            path.write_text(json.dumps(saved))
            self.tab.session_request = None
            self.tab.session_id = None
            self.tab.jobs.clear()
            with mock.patch('douyin_tab.filedialog.askopenfilename', return_value=str(path)), \
                    mock.patch.object(self.app, 'start_worker') as worker:
                self.tab.restore_button.invoke()
        worker.assert_not_called()
        self.assertEqual(self.tab.session_id, saved['session_id'])
        self.assertEqual(self.tab.jobs[job['job_id']]['status'], 'Skipped')
        self.assertEqual(str(self.tab.continue_button['state']), 'normal')

    def test_editor_and_actions_fit_minimum_window(self):
        self.root.attributes('-alpha', 0.0)
        self.root.deiconify()
        self.root.geometry('620x740')
        self.app.notebook.select(self.tab.frame)
        self.root.update()
        frame = self.tab.frame
        bottom = self.tab.publish_button.winfo_rooty() + self.tab.publish_button.winfo_height()
        self.assertLessEqual(bottom, frame.winfo_rooty() + frame.winfo_height())
        queue_bottom = self.tab.queue_tree.winfo_rooty() + self.tab.queue_tree.winfo_height()
        self.assertLessEqual(queue_bottom, frame.winfo_rooty() + frame.winfo_height())
        self.assertGreater(self.tab.queue_tree.winfo_height(), 40)
        self.assertGreater(self.tab.tree.winfo_height(), 40)
        for button in (self.tab.continue_button, self.tab.restore_button):
            right = button.winfo_rootx() + button.winfo_width()
            self.assertLessEqual(right, frame.winfo_rootx() + frame.winfo_width())
        right = self.tab.comment_entry.winfo_rootx() + self.tab.comment_entry.winfo_width()
        self.assertLessEqual(right, frame.winfo_rootx() + frame.winfo_width())
        self.root.withdraw()


if __name__ == '__main__':
    unittest.main()
