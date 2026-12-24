import base64
import io
import json
import os
from pathlib import Path
import queue as queue_module
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
import uuid

import douyin
import douyin_queue as worker
import reels
from test_reels import node, page, row, screen

SOURCE = 'https://v.douyin.com/first/'
OTHER = 'https://v.douyin.com/second/'
LINK = 'https://short.dudutools.store/fresh'


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.queue = worker.LiveQueue([page(), page('Two')], 'session', self.emit)

    def emit(self, kind, **fields):
        self.events.append(dict(type=kind, **fields))

    def test_long_list_accepts_valid_lines_and_reports_invalid_independently(self):
        text = '\n'.join(f'https://www.douyin.com/video/{number}' for number in range(2000))
        sources, errors = worker.parse_sources(text + '\nnot a link\n\n' + SOURCE)
        self.assertEqual(len(sources), 2001)
        self.assertEqual(len(errors), 1)
        self.assertIn('Line 2001', errors[0])

    def test_round_robin_skips_duplicates_without_consuming_turn(self):
        self.queue.append([SOURCE, SOURCE + '?tracking=1', OTHER, 'https://douyin.com/video/123'], 'first')
        self.queue.append(['https://www.douyin.com/video/123/', 'https://v.douyin.com/third'], 'next')
        self.assertEqual([job['name'] for job in self.queue.jobs], ['One', 'Two', 'One', 'Two'])
        self.assertEqual(len({job['job_id'] for job in self.queue.jobs}), 4)
        self.assertEqual([event['duplicates'] for event in self.events], [1, 1])

    def test_command_replay_is_idempotent(self):
        self.queue.append([SOURCE], 'same')
        self.queue.append([OTHER], 'same')
        self.assertEqual(len(self.queue.jobs), 1)
        self.assertEqual(self.events[0], self.events[1])

    def test_waiting_queue_wakes_for_append_then_stop(self):
        waiting = threading.Event()
        self.queue.emit = lambda *args, **kwargs: waiting.set()
        results = []
        thread = threading.Thread(target=lambda: results.append(self.queue.take()))
        thread.start()
        self.addCleanup(self.queue.stop)
        self.assertTrue(waiting.wait(2))
        self.queue.append([SOURCE], 'append')
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results[0]['source'], SOURCE)
        self.queue.stop()
        self.assertIsNone(self.queue.take())

    def test_eof_drains_accepted_work_but_does_not_wait(self):
        self.queue.append([SOURCE], 'first')
        self.queue.close_input()
        self.assertEqual(self.queue.take()['source'], SOURCE)
        self.assertIsNone(self.queue.take())

    def test_eof_wakes_an_idle_worker(self):
        waiting = threading.Event()
        self.queue.emit = lambda *args, **kwargs: waiting.set()
        results = []
        thread = threading.Thread(target=lambda: results.append(self.queue.take()))
        thread.start()
        self.assertTrue(waiting.wait(2))
        self.queue.close_input()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results, [None])

    def test_stop_and_append_race_never_starts_job_after_stop(self):
        barrier = threading.Barrier(2)
        thread = threading.Thread(target=lambda: (barrier.wait(), self.queue.append([SOURCE], 'append')))
        thread.start()
        barrier.wait()
        self.queue.stop()
        thread.join(2)
        self.assertIsNone(self.queue.take())
        self.queue.append([OTHER], 'late')
        self.assertIn('Session stopped', self.events[-1]['errors'][-1])

    def test_reader_accepts_buffered_commands_ignores_stale_and_malformed(self):
        command = dict(type='add_douyin_sources', session_id='session', command_id='add', sources=[SOURCE])
        lines = ['bad json', json.dumps(dict(command, session_id='old')), json.dumps(command),
                 json.dumps(command), json.dumps(dict(type='stop_douyin'))]
        worker.read_commands(io.StringIO('\n'.join(lines) + '\n'), self.queue)
        self.assertEqual(len(self.queue.jobs), 1)
        self.assertTrue(self.queue.stopped.is_set())
        self.assertTrue(self.queue.eof)

    def test_oversized_command_discarded_before_next_valid_command(self):
        command = json.dumps(dict(type='add_douyin_sources', session_id='session', command_id='add', sources=[SOURCE]))
        with mock.patch.object(worker, 'MAX_COMMAND_BYTES', 200):
            worker.read_commands(io.StringIO('x' * 600 + '\n' + command + '\n'), self.queue)
        self.assertEqual(len(self.queue.jobs), 1)
        self.assertEqual(sum('too large' in event.get('message', '') for event in self.events), 1)

    def test_worker_exits_cleanly_with_command_pipe_still_open(self):
        code = '\n'.join([
            'import sys, threading, time',
            'from douyin_queue import LiveQueue, read_commands',
            'queue = LiveQueue([dict(group="Business", name="One")], "session", lambda *args, **kwargs: None)',
            'threading.Thread(target=read_commands, args=(sys.stdin, queue), daemon=True).start()',
            'print("ready", flush=True)',
            'time.sleep(0.1)',
        ])
        process = subprocess.Popen([sys.executable, '-u', '-c', code], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   cwd=str(Path(worker.__file__).parent), **worker.hidden_process_options())
        try:
            self.assertEqual(process.stdout.readline().strip(), b'ready')
            self.assertEqual(process.wait(timeout=8), 0)
            self.assertEqual(process.stderr.read(), b'')
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            for stream in (process.stdin, process.stdout, process.stderr):
                stream.close()

    def test_real_command_pipe_accepts_long_list_without_truncation(self):
        read_fd, write_fd = os.pipe()
        with os.fdopen(read_fd, 'r', encoding='utf-8') as reader:
            thread = threading.Thread(target=worker.read_commands, args=(reader, self.queue), daemon=True)
            thread.start()
            with os.fdopen(write_fd, 'w', encoding='utf-8') as writer:
                command = dict(type='add_douyin_sources', session_id='session', command_id='large',
                               sources=[f'https://www.douyin.com/video/{number}' for number in range(3000)])
                writer.write(json.dumps(command) + '\n')
            thread.join(3)
            self.assertFalse(thread.is_alive())
        self.assertEqual(len(self.queue.jobs), 3000)
        self.assertEqual(self.events[-1]['command_id'], 'large')


class CommentGeneratorTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        patcher = mock.patch('douyin_queue.shortlink_client.load_secret', return_value='test-worker-secret')
        patcher.start()
        self.addCleanup(patcher.stop)
        self.process = mock.Mock(returncode=0, pid=123)
        self.process.poll.return_value = 0
        self.process.communicate.return_value = ((LINK + '\n').encode(), b'')
        self.stopped = threading.Event()

    def generate(self, used=None, **kwargs):
        with mock.patch('douyin_queue.subprocess.Popen', return_value=self.process) as popen:
            result = worker.generate_comment(self.stopped, used if used is not None else set(), **kwargs)
        self.assertEqual(popen.call_args.kwargs['cwd'], str(douyin.ROOT))
        self.assertEqual(popen.call_args.args[0], [sys.executable,
            str(Path(worker.shortlink_client.__file__).resolve()), worker.COMMENT_DESTINATION])
        self.assertEqual(popen.call_args.kwargs['stdin'], subprocess.DEVNULL)
        self.assertEqual(popen.call_args.kwargs['env']['WORKERLINKS_SECRET'], 'test-worker-secret')
        self.assertNotIn('test-worker-secret', str(popen.call_args.args[0]))
        return result

    def test_local_client_returns_fresh_url_without_npm(self):
        used = set()
        with mock.patch.dict(os.environ, {'PATH': ''}):
            self.assertEqual(self.generate(used), LINK)
        self.assertEqual(used, {LINK})
        with self.assertRaisesRegex(RuntimeError, 'fresh'):
            self.generate(used)

    def test_invalid_multiple_credentialed_or_foreign_urls_rejected(self):
        outputs = ['no result', LINK + '\n' + LINK, 'https://evil.test/test',
                   'https://secret@short.dudutools.store/test', 'https://short.dudutools.store/',
                   LINK + '?secret=value', LINK + ' invalid text', '> npm banner\n' + LINK]
        for output in outputs:
            self.process.communicate.return_value = (output.encode(), b'')
            with self.subTest(output=output), self.assertRaises(RuntimeError):
                self.generate()

    def test_nonzero_error_does_not_expose_stderr(self):
        self.process.returncode = 1
        self.process.communicate.return_value = (b'', b'credential-value')
        with self.assertRaisesRegex(RuntimeError, 'request failed') as error:
            self.generate()
        self.assertNotIn('credential-value', str(error.exception))

    def test_client_error_codes_have_safe_actionable_messages(self):
        for code, message in worker.shortlink_client.ERROR_MESSAGES.items():
            self.process.returncode = code
            self.process.communicate.return_value = (b'credential-value', b'credential-value')
            with self.subTest(code=code), self.assertRaisesRegex(RuntimeError, 'Auto Link|WORKERLINKS_SECRET') as error:
                self.generate()
            self.assertEqual(str(error.exception), message)
            self.assertNotIn('credential-value', str(error.exception))

    def test_stop_during_request_kills_client_and_does_not_accept_link(self):
        self.process.poll.return_value = None
        def respond(timeout=None):
            if timeout is not None:
                self.stopped.set()
                raise subprocess.TimeoutExpired(['python'], timeout)
            return (b'', b'')
        self.process.communicate.side_effect = respond
        used = set()
        with mock.patch('douyin_queue.subprocess.run'), self.assertRaises(douyin.Cancelled):
            self.generate(used)
        self.process.kill.assert_called_once()
        self.assertFalse(used)

    def test_stop_after_response_does_not_accept_link(self):
        def respond(**kwargs):
            self.stopped.set()
            return (LINK.encode(), b'')
        self.process.communicate.side_effect = respond
        used = set()
        with self.assertRaises(douyin.Cancelled):
            self.generate(used)
        self.assertFalse(used)

    def test_timeout_and_cancel_terminate_process_tree(self):
        self.process.poll.return_value = None
        with mock.patch('douyin_queue.subprocess.run') as terminate, self.assertRaisesRegex(RuntimeError, 'timed out'):
            self.generate(timeout=0)
        self.process.kill.assert_called_once()
        if worker.os.name == 'nt':
            self.assertIn('/T', terminate.call_args.args[0])
        self.stopped.set()
        with mock.patch('douyin_queue.subprocess.Popen') as popen, self.assertRaises(douyin.Cancelled):
            self.generate()
        popen.assert_not_called()

    def test_missing_credentials_does_not_start_process(self):
        with mock.patch('douyin_queue.shortlink_client.load_secret', side_effect=worker.shortlink_client.ShortlinkError(2)), \
                mock.patch('douyin_queue.subprocess.Popen') as popen, self.assertRaises(RuntimeError):
            worker.generate_comment(self.stopped, set())
        popen.assert_not_called()


class PageSearchTests(unittest.TestCase):
    def setUp(self):
        self.phone = worker.DouyinPhone('adb', 'PHONE')
        self.query = 'previous query'
        self.selected = False
        self.target_name = 'One'
        self.entries = [('group', 'Business'), ('page', 'One')]
        self.phone.open_switcher = mock.Mock(side_effect=lambda **kwargs: self.window())
        self.phone.window = mock.Mock(side_effect=self.window)
        self.phone.scroll = mock.Mock(side_effect=AssertionError('Search must never scroll'))
        self.phone.walk_pages = mock.Mock(side_effect=AssertionError('Search must not enumerate Pages'))
        self.phone.tap = mock.Mock(side_effect=self.tap)
        self.phone.shell = mock.Mock(side_effect=self.shell)
        self.phone.enter_search = mock.Mock(side_effect=lambda text: setattr(self, 'query', text))
        wait = self.phone.wait_window
        self.phone.wait_window = lambda predicate, message: wait(predicate, message, timeout=0.02)
        patcher = mock.patch('reels.time.sleep')
        patcher.start()
        self.addCleanup(patcher.stop)

    def window(self):
        if self.selected:
            return screen(node('Edit profile'), node('Facebook followers'), node(self.target_name))
        listing = [node(label) if kind == 'group' else row(label) for kind, label in self.entries]
        return screen(node('Search for accounts and profiles', press=True),
                      node(self.query, **{'class': 'android.widget.EditText'}),
                      node(children=listing, scrollable='true'))

    def tap(self, control):
        if any(child.get('text') == 'Facebook Page' for child in control.iter('node')):
            self.selected = True

    def shell(self, *arguments):
        if arguments[:2] == ('input', 'keyevent') and 'KEYCODE_DEL' in arguments:
            self.query = ''
        return 'mInputShown=false'

    def test_search_clears_query_matches_group_and_verifies_home_without_scroll(self):
        self.entries = [('group', 'Other'), ('page', 'One'), ('group', 'Business'), ('page', 'One')]
        self.phone.switch_page(page())
        self.phone.open_switcher.assert_called_once_with(align_top=False)
        self.phone.enter_search.assert_called_once_with('One')
        self.assertEqual(self.phone.active_page, page()['key'])
        self.phone.scroll.assert_not_called()
        self.phone.walk_pages.assert_not_called()

    def test_duplicate_missing_or_unverified_group_never_selects_result(self):
        for entries in ([('page', 'One')], [('group', 'Other'), ('page', 'One')],
                        [('group', 'Business'), ('page', 'One'), ('page', 'One')],
                        [('group', 'Business'), ('page', 'One More')]):
            self.entries = entries
            with self.subTest(entries=entries), self.assertRaisesRegex(RuntimeError, 'missing or ambiguous'):
                self.phone.switch_page(page())
            self.assertFalse(self.selected)
        self.phone.scroll.assert_not_called()

    def test_unverified_input_fails_without_selecting(self):
        self.phone.enter_search.side_effect = None
        with self.assertRaisesRegex(RuntimeError, 'search did not match'):
            self.phone.switch_page(page())
        self.assertFalse(self.selected)

    def test_missing_search_box_fails_without_scroll(self):
        self.phone.open_switcher.return_value = screen(node('Home'))
        self.phone.open_switcher.side_effect = None
        with self.assertRaisesRegex(RuntimeError, 'Cannot find'):
            self.phone.switch_page(page())
        self.phone.scroll.assert_not_called()

    def test_static_filtered_list_does_not_require_scrollable_attribute(self):
        window = self.window

        def static_window():
            view = window()
            for control in view.iter('node'):
                if control.get('scrollable') == 'true':
                    control.set('scrollable', 'false')
                    control.set('class', 'androidx.recyclerview.widget.RecyclerView')
            return view

        self.phone.window.side_effect = static_window
        self.phone.switch_page(page())
        self.assertTrue(self.selected)
        self.phone.scroll.assert_not_called()

    def test_stale_nonmatching_results_wait_for_search_refresh(self):
        window = self.window
        queried = 0

        def delayed_window():
            nonlocal queried
            if self.query == 'One' and not self.selected:
                queried += 1
                self.entries = [('group', 'Business'), ('page', 'Old' if queried < 4 else 'One')]
            return window()

        self.phone.window.side_effect = delayed_window
        self.phone.switch_page(page())
        self.assertTrue(self.selected)
        self.assertGreaterEqual(queried, 5)

    def test_unicode_requires_existing_keyboard_and_uses_base64_payload(self):
        phone = worker.DouyinPhone('adb', 'PHONE')
        phone.shell = mock.Mock(return_value='other.keyboard')
        with self.assertRaisesRegex(RuntimeError, 'Recorder keyboard'):
            phone.enter_search('Caf\u00e9')
        reply = base64.b64encode(json.dumps(dict(protocol=1, ok=True, visible=True)).encode()).decode()
        phone.shell.side_effect = ['local.androidtools.recorder/.RecorderKeyboard',
                                  'Bundle[{result=' + reply + '}]', 'Bundle[{result=' + reply + '}]']
        phone.enter_search('Caf\u00e9')
        payload = phone.shell.call_args.args[-1].removeprefix('payload:s:')
        self.assertEqual(base64.b64decode(payload).decode(), 'Caf\u00e9')

    def test_unicode_name_searches_ascii_segment_but_verifies_full_page_and_group(self):
        self.target_name = 'Damir Toma\u0161evi\u0107'
        self.entries = [('group', 'Other'), ('page', self.target_name),
                        ('group', 'Business'), ('page', self.target_name)]
        self.phone.switch_page(page(self.target_name))
        self.phone.enter_search.assert_called_once_with('Damir Toma')
        self.assertEqual(self.phone.active_page, page(self.target_name)['key'])
        self.assertFalse(any(call.args[0] == 'settings' for call in self.phone.shell.call_args_list))
        self.phone.scroll.assert_not_called()

    def test_ascii_segment_never_selects_partial_name_match(self):
        self.entries = [('group', 'Business'), ('page', 'Damir Toma')]
        with self.assertRaisesRegex(RuntimeError, 'missing or ambiguous'):
            self.phone.switch_page(page('Damir Toma\u0161evi\u0107'))
        self.assertFalse(self.selected)

    def test_unicode_fallback_requires_consent_and_preserves_original_identity(self):
        self.target_name = 'Damir Toma\u0161evi\u0107'
        target = page(self.target_name)
        self.phone.allow_unicode_keyboard = True
        self.phone.search_page = mock.Mock(side_effect=[RuntimeError('Not unique'),
                                                        (self.window(), [row(self.target_name)])])
        self.phone.recover = mock.Mock(return_value=True)
        self.phone.switch_page(target)
        self.assertEqual([call.args[1] for call in self.phone.search_page.call_args_list],
                         ['Damir Toma', self.target_name])
        self.assertEqual(self.phone.active_page, target['key'])

    def test_preflight_verified_page_does_not_search_again_before_upload(self):
        self.phone.home = mock.Mock(side_effect=self.window)
        self.phone.preflight_search(page())
        self.phone.switch_page(page())
        self.phone.open_switcher.assert_called_once()

    def test_non_latin_name_without_ascii_segment_keeps_unicode_query(self):
        self.assertEqual(worker.page_search_query('\u9875\u9762'), '\u9875\u9762')
        self.assertEqual(worker.page_search_query('A\u00e9'), 'A\u00e9')

    def test_failed_owned_search_can_close_without_placeholder_text(self):
        self.phone.search_open = True
        searching = screen(node('Damir Toma', **{'class': 'android.widget.EditText'}))
        home = screen(node('Edit profile'), node('Facebook followers'), node('One'))
        self.phone.window.side_effect = [searching, home]
        self.phone.back = mock.Mock()
        self.assertTrue(self.phone.recover())
        self.phone.back.assert_called_once()
        self.assertFalse(self.phone.search_open)

    def test_keyboard_restore_failure_blocks_device_recovery(self):
        self.phone.keyboard_restore_failed = True
        self.phone.back = mock.Mock()
        self.assertFalse(self.phone.recover())
        self.phone.back.assert_not_called()

    def test_stale_search_flag_on_post_insights_delegates_to_home_recovery(self):
        self.phone.search_open = True
        self.phone.window.side_effect = None
        self.phone.window.return_value = screen(node('Post insights'), node('Back', press=True))
        self.phone.back = mock.Mock()
        with mock.patch.object(worker.CommentPhone, 'recover', return_value=True) as recover:
            self.assertTrue(self.phone.recover())
        self.assertFalse(self.phone.search_open)
        recover.assert_called_once_with()
        self.phone.back.assert_not_called()

    def test_search_read_error_retries_without_blind_back(self):
        self.phone.search_open = True
        home = screen(node('Edit profile'), node('Facebook followers'))
        self.phone.window.side_effect = [RuntimeError('UI busy'), home]
        self.phone.back = mock.Mock()
        self.assertTrue(self.phone.recover())
        self.assertFalse(self.phone.search_open)
        self.phone.back.assert_not_called()


class BlockingReader:
    def __init__(self):
        self.lines = queue_module.Queue()

    def feed(self, command):
        self.lines.put(json.dumps(command) + '\n')

    def readline(self, size=-1):
        return self.lines.get(timeout=5)


class SessionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        patcher = mock.patch('douyin.JOB_ROOT', self.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.session_id = uuid.uuid4().hex
        self.request = dict(sources=[SOURCE, OTHER], pages=[page(), page('Two')],
                            caption='Caption', comment_mode='None', session_id=self.session_id)
        self.phone = mock.Mock(spec=worker.DouyinPhone)
        self.phone.load_pages.return_value = self.request['pages']
        self.phone.recover.return_value = True
        self.events = []
        self.calls = []

    def emit(self, kind, **fields):
        self.events.append(dict(type=kind, **fields))

    def pipeline(self, adb, serial, request, emit, stopped, phone, **kwargs):
        self.calls.append(request)
        self.assertTrue(kwargs['prepared'])
        status = next(event for event in reversed(self.events) if event['type'] == 'douyin_status')
        self.assertTrue((self.root / self.session_id / (status['job_id'] + '.json')).is_file())
        result = dict(request['pages'][0], status='Published', detail='Verified',
                      comment_status='Not requested', comment_detail='')
        emit('douyin_status', **result)
        return dict(ok=True, douyin_results=[result])

    def run_session(self, reader=None, pipeline=None, emit=None):
        with mock.patch('douyin.run_pipeline', side_effect=pipeline or self.pipeline):
            return worker.run_session('adb', 'PHONE', self.request, emit or self.emit,
                                      reader if reader is not None else io.StringIO(), self.phone)

    def test_inventory_refreshed_once_and_each_video_sent_to_one_assigned_page(self):
        self.request['sources'].append('https://v.douyin.com/third/')
        result = self.run_session()
        self.assertTrue(result['ok'])
        self.assertEqual([request['pages'][0]['name'] for request in self.calls], ['One', 'Two', 'One'])
        self.assertTrue(all(len(request['pages']) == 1 for request in self.calls))
        self.phone.prepare.assert_called_once()
        self.phone.load_pages.assert_called_once()
        saved = json.loads((self.root / self.session_id / 'session.json').read_text())
        self.assertEqual(len(saved['jobs']), 3)

    def test_session_creation_timestamp_persisted_and_owner_passed_to_pipeline(self):
        def pipeline(*args, **kwargs):
            self.assertEqual(kwargs['session_id'], self.session_id)
            return self.pipeline(*args, **kwargs)
        self.run_session(pipeline=pipeline)
        saved = json.loads((self.root / self.session_id / 'session.json').read_text())
        self.assertIsInstance(saved['created_at'], (float, int))

    def test_cleanup_failure_continues_all_jobs_without_changing_published(self):
        def pipeline(*args, **kwargs):
            result = self.pipeline(*args, **kwargs)
            result['douyin_results'][0].update(cleanup_status='Failed', cleanup_detail='Permission denied')
            return result
        result = self.run_session(pipeline=pipeline)
        self.assertTrue(result['ok'])
        self.assertEqual(len(self.calls), 2)
        self.assertEqual([job['status'] for job in result['douyin_results']], ['Published', 'Published'])
        self.assertTrue(all(not job['failed'] for job in result['douyin_results']))
        self.assertIn('Cleanup warnings: 2', result['message'])
        saved = json.loads((self.root / self.session_id / 'session.json').read_text())
        self.assertTrue(all(job['cleanup_status'] == 'Failed' for job in saved['jobs']))

    def test_cleanup_warning_keeps_unknown_publication_and_continues_other_page(self):
        def pipeline(*args, **kwargs):
            result = self.pipeline(*args, **kwargs)
            if len(self.calls) == 1:
                result.update(ok=False, fatal=True)
                result['douyin_results'][0]['status'] = 'Unknown'
            result['douyin_results'][0].update(cleanup_status='Failed', cleanup_detail='Permission denied')
            return result
        result = self.run_session(pipeline=pipeline)
        self.assertFalse(result['ok'])
        self.assertEqual(len(self.calls), 2)
        self.assertEqual([job['status'] for job in result['douyin_results']], ['Unknown', 'Published'])
        self.assertIn('Cleanup warnings: 2', result['message'])

    def test_retention_runs_before_first_download(self):
        expired = []
        for created in range(3):
            directory = self.root / uuid.uuid4().hex
            directory.mkdir()
            (directory / 'session.json').write_text(json.dumps(dict(session_id=directory.name,
                                                                  created_at=created, jobs=[])))
            expired.append(directory)
        def pipeline(*args, **kwargs):
            self.assertFalse(expired[0].exists())
            self.assertEqual(len(list(self.root.glob('*/session.json'))), 3)
            return self.pipeline(*args, **kwargs)
        self.assertTrue(self.run_session(pipeline=pipeline)['ok'])

    def test_retention_failure_prevents_new_downloads(self):
        with mock.patch('douyin_storage.prune_sessions', return_value=False):
            result = self.run_session()
        self.assertFalse(result['ok'])
        self.assertFalse(self.calls)
        self.phone.prepare.assert_not_called()

    def test_live_append_while_waiting_resumes_rotation_and_stop_ends_session(self):
        reader = BlockingReader()

        def emit(kind, **fields):
            self.emit(kind, **fields)
            if kind == 'douyin_queue' and fields.get('state') == 'waiting':
                if len(self.calls) == 2:
                    reader.feed(dict(type='add_douyin_sources', session_id=self.session_id,
                                     command_id='live', sources='https://v.douyin.com/third/'))
                else:
                    reader.feed(dict(type='stop_douyin'))

        result = self.run_session(reader=reader, emit=emit)
        reader.lines.put('')
        self.assertEqual([request['pages'][0]['name'] for request in self.calls], ['One', 'Two', 'One'])
        self.assertTrue(result['cancelled'])
        self.assertEqual(len(result['douyin_results']), 3)

    def test_stop_before_processing_marks_all_jobs_skipped(self):
        result = self.run_session(reader=io.StringIO('{"type":"stop_douyin"}\n'))
        self.assertTrue(result['cancelled'])
        self.assertFalse(self.calls)
        self.assertTrue(all(job['status'] == 'Skipped' for job in result['douyin_results']))

    def test_search_failure_is_reported_before_download_and_next_page_can_continue(self):
        self.phone.preflight_search.side_effect = [RuntimeError('Unicode fallback requires consent'), None]
        result = self.run_session()
        self.assertEqual([job['status'] for job in result['douyin_results']], ['Failed', 'Published'])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0]['pages'][0]['name'], 'Two')

    def test_keyboard_restore_failure_stops_before_any_download(self):
        self.phone.preflight_search.side_effect = worker.KeyboardRestoreError('Restore keyboard first')
        result = self.run_session()
        self.assertFalse(result['ok'])
        self.assertFalse(self.calls)
        self.assertIn('Restore keyboard', result['message'])

    def test_live_append_while_current_video_runs_preserves_assignment(self):
        reader = BlockingReader()
        acknowledged = threading.Event()

        def emit(kind, **fields):
            self.emit(kind, **fields)
            if fields.get('command_id') == 'live':
                acknowledged.set()

        def pipeline(*args, **kwargs):
            result = self.pipeline(*args, **kwargs)
            if len(self.calls) == 1:
                reader.feed(dict(type='add_douyin_sources', session_id=self.session_id,
                                 command_id='live', sources='https://v.douyin.com/third/'))
                self.assertTrue(acknowledged.wait(2))
                reader.lines.put('')
            return result

        result = self.run_session(reader=reader, pipeline=pipeline, emit=emit)
        self.assertTrue(result['ok'])
        self.assertEqual([request['pages'][0]['name'] for request in self.calls], ['One', 'Two', 'One'])

    def test_auto_mode_creates_fresh_comment_for_every_job_including_repeated_page(self):
        self.request['comment_mode'] = 'Auto Link'
        self.request['sources'].append('https://v.douyin.com/third/')

        def pipeline(*args, **kwargs):
            result = self.pipeline(*args, **kwargs)
            row = result['douyin_results'][0]
            row.update(comment_status='Posted', generated_comment=kwargs['comment_factory'](row))
            return result

        links = [LINK + str(number) for number in range(3)]
        with mock.patch('douyin_queue.generate_comment', side_effect=links) as generate:
            result = self.run_session(pipeline=pipeline)
        self.assertTrue(result['ok'])
        self.assertEqual(generate.call_count, 3)
        self.assertEqual([job['generated_comment'] for job in result['douyin_results']], links)
        self.assertIs(generate.call_args_list[0].args[1], generate.call_args_list[-1].args[1])

    def test_isolated_download_failure_continues_without_reassignment(self):
        def pipeline(*args, **kwargs):
            result = self.pipeline(*args, **kwargs)
            if len(self.calls) == 1:
                result['douyin_results'][0]['status'] = 'Skipped'
            return result
        result = self.run_session(pipeline=pipeline)
        self.assertEqual([job['status'] for job in result['douyin_results']], ['Skipped', 'Published'])
        self.assertEqual([request['pages'][0]['name'] for request in self.calls], ['One', 'Two'])

    def test_uncertain_publication_recovers_home_and_continues_without_retry_or_reassignment(self):
        def pipeline(*args, **kwargs):
            self.assertEqual(self.phone.recover.call_count, len(self.calls))
            result = self.pipeline(*args, **kwargs)
            if len(self.calls) == 1:
                result.update(ok=False, fatal=True)
                result['douyin_results'][0].update(status='Unknown', detail='Inspect Page before retrying.')
            return result
        result = self.run_session(pipeline=pipeline)
        self.assertFalse(result['ok'])
        self.assertEqual(len(self.calls), 2)
        self.assertEqual([job['status'] for job in result['douyin_results']], ['Unknown', 'Published'])
        self.assertEqual([request['source'] for request in self.calls], [SOURCE, OTHER])
        self.assertEqual([request['pages'][0]['name'] for request in self.calls], ['One', 'Two'])
        self.assertEqual(self.phone.recover.call_count, 2)
        saved = json.loads((self.root / self.session_id / 'session.json').read_text())
        self.assertEqual(saved['jobs'][0]['status'], 'Unknown')
        self.assertEqual(saved['jobs'][0]['detail'], 'Inspect Page before retrying.')
        self.assertFalse(worker.can_continue_job(saved['jobs'][0]))
        self.assertTrue(any('Job will not be retried' in event.get('message', '') for event in self.events))

    def test_failed_publication_with_fatal_flag_continues_other_page_after_home(self):
        def pipeline(*args, **kwargs):
            self.assertEqual(self.phone.recover.call_count, len(self.calls))
            result = self.pipeline(*args, **kwargs)
            if len(self.calls) == 1:
                result.update(ok=False, fatal=True)
                result['douyin_results'][0]['status'] = 'Failed'
            return result
        result = self.run_session(pipeline=pipeline)
        self.assertFalse(result['ok'])
        self.assertEqual([job['status'] for job in result['douyin_results']], ['Failed', 'Published'])
        self.assertEqual([request['source'] for request in self.calls], [SOURCE, OTHER])

    def test_uncertain_publication_stops_only_when_home_recovery_fails(self):
        self.phone.recover.return_value = False
        self.phone.recovery_detail = 'ADB disconnected during Home recovery.'

        def pipeline(*args, **kwargs):
            result = self.pipeline(*args, **kwargs)
            result.update(ok=False, fatal=True)
            result['douyin_results'][0]['status'] = 'Unknown'
            return result
        result = self.run_session(pipeline=pipeline)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual([job['status'] for job in result['douyin_results']], ['Unknown', 'Skipped'])
        self.phone.recover.assert_called_once()
        self.assertIn('Cannot recover Business Suite Home', result['message'])
        self.assertIn('ADB disconnected during Home recovery.', result['message'])
        self.assertTrue(worker.can_continue_job(result['douyin_results'][1]))

    def test_stop_after_uncertain_publication_does_not_start_other_page(self):
        def pipeline(*args, **kwargs):
            result = self.pipeline(*args, **kwargs)
            result.update(ok=False, fatal=True)
            result['douyin_results'][0]['status'] = 'Unknown'
            args[4].set()
            return result
        result = self.run_session(pipeline=pipeline)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual([job['status'] for job in result['douyin_results']], ['Unknown', 'Skipped'])
        self.assertFalse(result['cancelled'])
        self.phone.recover.assert_not_called()

    def test_unrecoverable_home_stops_remaining_videos(self):
        self.phone.recover.return_value = False
        result = self.run_session()
        self.assertEqual([job['status'] for job in result['douyin_results']], ['Published', 'Skipped'])

    def test_continue_preserves_history_assignments_ids_and_original_settings(self):
        self.request['sources'].append('https://v.douyin.com/third/')
        self.phone.recover.return_value = False
        first = self.run_session()
        original_ids = [job['job_id'] for job in first['douyin_results']]
        session_file = self.root / self.session_id / 'session.json'
        original_created_at = json.loads(session_file.read_text())['created_at']
        self.assertEqual([job['status'] for job in first['douyin_results']],
                         ['Published', 'Skipped', 'Skipped'])
        self.phone.recover.return_value = True
        self.request = dict(session_id=self.session_id, resume_session=True, caption='Changed',
                            comment_mode='Auto Link', pages=[page('Wrong')])
        result = self.run_session()
        self.assertTrue(result['ok'])
        self.assertEqual([job['job_id'] for job in result['douyin_results']], original_ids)
        self.assertEqual([call['pages'][0]['name'] for call in self.calls], ['One', 'Two', 'One'])
        self.assertTrue(all(call['caption'] == 'Caption' and call['comment'] == '' for call in self.calls))
        self.assertEqual(json.loads(session_file.read_text())['created_at'], original_created_at)
        self.phone.is_home.assert_called_once()

    def test_continue_excludes_failed_unknown_and_published_jobs(self):
        self.request['sources'] += ['https://v.douyin.com/third/', 'https://v.douyin.com/fourth/']
        self.phone.recover.side_effect = [True, True, False]

        def pipeline(*args, **kwargs):
            result = self.pipeline(*args, **kwargs)
            state = ['Published', 'Failed', 'Unknown'][len(self.calls) - 1]
            result['douyin_results'][0]['status'] = state
            result['fatal'] = state == 'Unknown'
            return result

        first = self.run_session(pipeline=pipeline)
        self.assertEqual([job['status'] for job in first['douyin_results']],
                         ['Published', 'Failed', 'Unknown', 'Skipped'])
        self.phone.recover.side_effect = None
        self.request = dict(session_id=self.session_id, resume_session=True)
        result = self.run_session()
        self.assertEqual(len(self.calls), 4)
        self.assertEqual(self.calls[-1]['source'], 'https://v.douyin.com/fourth/')
        self.assertEqual(self.calls[-1]['pages'][0]['name'], 'Two')
        self.assertEqual([job['status'] for job in result['douyin_results']],
                         ['Published', 'Failed', 'Unknown', 'Published'])

    def test_continue_requires_home_and_preserves_unstarted_jobs_for_another_attempt(self):
        self.phone.recover.return_value = False
        self.run_session()
        self.phone.prepare.reset_mock()
        self.phone.is_home.return_value = False
        self.request = dict(session_id=self.session_id, resume_session=True)
        blocked = self.run_session()
        self.assertFalse(blocked['ok'])
        self.assertIn('Return Meta Business Suite to Home', blocked['message'])
        self.assertEqual(len(self.calls), 1)
        self.phone.prepare.assert_not_called()
        self.assertTrue(worker.can_continue_job(blocked['douyin_results'][1]))
        self.phone.is_home.return_value = True
        self.phone.recover.return_value = True
        self.assertTrue(self.run_session()['ok'])
        self.assertEqual(len(self.calls), 2)

    def test_continue_rejects_different_device_before_touching_phone(self):
        self.phone.recover.return_value = False
        self.run_session()
        self.phone.reset_mock()
        with self.assertRaisesRegex(RuntimeError, 'original session and Android device'):
            worker.run_session('adb', 'OTHER', dict(session_id=self.session_id, resume_session=True),
                               self.emit, io.StringIO(), self.phone)
        self.phone.window.assert_not_called()
        self.phone.prepare.assert_not_called()

    def test_continue_recovers_crash_checkpoint_without_retrying_started_job(self):
        self.phone.recover.return_value = False
        self.run_session()
        path = self.root / self.session_id / 'session.json'
        saved = json.loads(path.read_text())
        saved['jobs'][0].update(status='Publishing', publication_started=True)
        saved['jobs'][1].update(status='Queued', publication_started=False, resume_eligible=False)
        path.write_text(json.dumps(saved))
        self.request = dict(session_id=self.session_id, resume_session=True)
        self.phone.recover.return_value = True
        result = self.run_session()
        self.assertEqual([job['status'] for job in result['douyin_results']], ['Unknown', 'Published'])
        self.assertEqual(len(self.calls), 2)

    def test_continue_preserves_duplicate_video_and_comment_link_history(self):
        self.request['comment_mode'] = 'Auto Link'
        original = self.root / 'video.mp4'
        original.write_bytes(b'previously accepted video')
        decisions = []
        histories = []

        def generate(stopped, used):
            histories.append(set(used))
            link = LINK + str(len(histories))
            used.add(link)
            return link

        def pipeline(*args, **kwargs):
            decisions.append(kwargs['accept_video'](original))
            result = self.pipeline(*args, **kwargs)
            row = result['douyin_results'][0]
            row.update(comment_status='Posted', generated_comment=kwargs['comment_factory'](row))
            return result

        with mock.patch('douyin_queue.generate_comment', side_effect=generate):
            self.phone.recover.return_value = False
            self.run_session(pipeline=pipeline)
            self.request = dict(session_id=self.session_id, resume_session=True)
            self.phone.recover.return_value = True
            self.run_session(pipeline=pipeline)
        self.assertEqual(decisions, [True, False])
        self.assertEqual(histories, [set(), {LINK + '1'}])

    def test_continue_keeps_original_rotation_and_source_deduplication_for_live_append(self):
        self.phone.recover.return_value = False
        self.run_session()
        self.phone.recover.return_value = True
        self.request = dict(session_id=self.session_id, resume_session=True)
        commands = [dict(type='add_douyin_sources', session_id=self.session_id, command_id='more',
                         sources=[SOURCE, 'https://v.douyin.com/third/'])]
        result = self.run_session(reader=io.StringIO(''.join(json.dumps(command) + '\n' for command in commands)))
        self.assertTrue(result['ok'])
        self.assertEqual([call['pages'][0]['name'] for call in self.calls], ['One', 'Two', 'One'])
        self.assertEqual(len(result['douyin_results']), 3)

    def test_continue_rejects_finished_or_legacy_sessions(self):
        self.run_session()
        self.request = dict(session_id=self.session_id, resume_session=True)
        with self.assertRaisesRegex(RuntimeError, 'No unstarted'):
            self.run_session()
        path = self.root / self.session_id / 'session.json'
        saved = json.loads(path.read_text())
        saved.pop('settings')
        path.write_text(json.dumps(saved))
        with self.assertRaisesRegex(RuntimeError, 'predates safe continuation'):
            self.run_session()

    def test_continuation_requires_explicit_unstarted_evidence(self):
        for job in [dict(status='Skipped'), dict(status='Skipped', publication_started=False),
                    dict(status='Unknown', publication_started=False, resume_eligible=True),
                    dict(status='Failed', publication_started=False, resume_eligible=True),
                    dict(status='Published', publication_started=False, resume_eligible=True),
                    dict(status='Skipped', publication_started=True, resume_eligible=True)]:
            with self.subTest(job=job):
                self.assertFalse(worker.can_continue_job(job))

    def test_identical_downloaded_bytes_not_accepted_twice(self):
        original = self.root / 'video.mp4'
        original.write_bytes(b'same video')
        decisions = []

        def pipeline(*args, **kwargs):
            decisions.append(kwargs['accept_video'](original))
            return self.pipeline(*args, **kwargs)

        self.run_session(pipeline=pipeline)
        self.assertEqual(decisions, [True, False])


if __name__ == '__main__':
    unittest.main()
