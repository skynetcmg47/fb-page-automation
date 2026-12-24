import io
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest import mock
import urllib.error

import android_tools
import douyin
import reels

SOURCE = 'https://v.douyin.com/MShZqgsmg98/'
SHARED = '2.82 \u590d\u5236\u6253\u5f00\u6296\u97f3 ' + SOURCE + ' Zmq:/ :9pm W@m.dN 02/16'
VIDEO_URL = 'https://v3.douyinvod.com/path/video.mp4?token=SECRET'


def page(name='One'):
    return dict(group='Business', name=name, key=reels.page_key('Business', name), ambiguous=False)


def response(body=b'', content_type='text/html', length=None):
    stream = io.BytesIO(body)
    stream.headers = {'Content-Type': content_type}
    if length is not None:
        stream.headers['Content-Length'] = str(length)
    return stream


def valid_report():
    return dict(ok=True, metadata_only=False, dry_run=False, original_unchanged=True,
                verification=dict(ok=True, sei=dict(checked=True, unsupported_video_streams=[],
                                                    encoder_message_count=0)))


class SourceTests(unittest.TestCase):
    def test_shared_text_and_direct_video(self):
        self.assertEqual(douyin.normalize_source(SHARED), SOURCE)
        self.assertEqual(douyin.normalize_source(SOURCE + '\u3002'), SOURCE)
        self.assertEqual(douyin.normalize_source('https://www.douyin.com/video/123#fragment'),
                         'https://www.douyin.com/video/123')

    def test_invalid_or_ambiguous_sources(self):
        for source in ('', None, 42, SOURCE + ' https://v.douyin.com/other/',
                       'http://v.douyin.com/test/', 'https://douyin.com.evil.test/video/123',
                       'https://www.douyin.com/user/test', 'https://user@v.douyin.com/test/',
                       'https://v.douyin.com:123/test/', 'https://v.douyin.com:bad/test/',
                       'https://[invalid/video/'):
            with self.subTest(source=source), self.assertRaises(RuntimeError):
                douyin.normalize_source(source)

    def test_video_selection_prefers_direct_hd_and_decodes_entities(self):
        html = ('<a href="https://snapcdn.app/video.mp4">MP4 HD</a>'
                '<a href="https://v3.douyinvod.com/std.mp4">MP4</a>'
                '<a href="https://v3.douyinvod.com/hd.mp4?a=1&amp;b=2">MP4 HD</a>'
                '<a href="https://v3.douyinvod.com/bad.mp4">MP4 with watermark</a>')
        self.assertEqual(douyin.pick_video(dict(status='ok', data=html)),
                         'https://v3.douyinvod.com/hd.mp4?a=1&b=2')

    def test_bad_results_and_carousels(self):
        for payload in ([], {}, dict(status='error'), dict(status='ok', data=None),
                        dict(status='ok', data='<div class="photo-list"></div>'),
                        dict(status='ok', data='<a href="https://evil.test/video.mp4">MP4</a>'),
                        dict(status='ok', data=f'<a href="{VIDEO_URL}">MP3</a>')):
            with self.subTest(payload=payload), self.assertRaises(RuntimeError):
                douyin.pick_video(payload)

    def test_download_results_take_precedence_over_unrelated_video_links(self):
        html = ('<a href="https://v3.douyinvod.com/advert.mp4">MP4 HD</a>'
                '<div class="dl-action"><img src="thumb.jpg"><div><a '
                'href="https://v3.douyinvod.com/wanted.mp4"><span>MP4</span><span>HD</span>'
                '</a></div></div>')
        self.assertEqual(douyin.pick_video(dict(status='ok', data=html)),
                         'https://v3.douyinvod.com/wanted.mp4')

    def test_download_hosts_and_redirects(self):
        for url in ('http://v3.douyinvod.com/video.mp4', 'https://127.0.0.1/video.mp4',
                    'https://douyinvod.com.evil.test/video.mp4', 'https://user@v3.douyinvod.com/v.mp4',
                    'https://[invalid/video.mp4'):
            self.assertFalse(douyin.media_url(url))
        with self.assertRaises(RuntimeError):
            douyin.SafeRedirect().redirect_request(None, None, 302, '', {}, 'http://127.0.0.1/')


class DownloadTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.destination = Path(directory.name) / 'original.mp4'
        self.stopped = threading.Event()
        self.emit = mock.Mock()

    def responses(self, video=b'mp4 data', content_type='video/mp4', length=8):
        payload = dict(status='ok', data=f'<div class="dl-action"><a href="{VIDEO_URL}">MP4</a></div>')
        return [response(), response(json.dumps(payload).encode()), response(video, content_type, length)]

    def test_success_uses_reference_form_and_keeps_signed_url_out_of_logs(self):
        with mock.patch('douyin.open_request', side_effect=self.responses()) as request:
            douyin.download_video(SOURCE, self.destination, self.emit, self.stopped)
        self.assertEqual(self.destination.read_bytes(), b'mp4 data')
        self.assertIn(b'q=https%3A%2F%2Fv.douyin.com', request.call_args_list[1].args[1].data)
        self.assertNotIn('SECRET', str(self.emit.call_args_list))
        self.assertFalse(self.destination.with_suffix('.part').exists())

    def test_incomplete_html_empty_and_oversize_downloads_never_finalize(self):
        for video, content_type, length, limit in ((b'abc', 'video/mp4', 10, 100),
                (b'html', 'text/html', 4, 100), (b'', 'video/mp4', 0, 100),
                (b'large', 'video/mp4', 5, 3)):
            with self.subTest(video=video), mock.patch('douyin.open_request', side_effect=
                    self.responses(video, content_type, length)), mock.patch('douyin.MAX_VIDEO_BYTES', limit):
                with self.assertRaises(RuntimeError):
                    douyin.download_video(SOURCE, self.destination, self.emit, self.stopped)
                self.assertFalse(self.destination.exists())
                self.assertFalse(self.destination.with_suffix('.part').exists())

    def test_access_blocks_are_sanitized_without_retry(self):
        for code in (403, 429, 503, 500):
            opener = mock.Mock()
            opener.open.side_effect = urllib.error.HTTPError(VIDEO_URL, code, 'SECRET', {}, None)
            with self.subTest(code=code), self.assertRaises(RuntimeError) as raised:
                douyin.open_request(opener, VIDEO_URL)
            self.assertNotIn('SECRET', str(raised.exception))
            self.assertIn(str(code), str(raised.exception))
            opener.open.assert_called_once()

    def test_stop_before_download_performs_no_network(self):
        self.stopped.set()
        with mock.patch('douyin.open_request') as request, self.assertRaises(douyin.Cancelled):
            douyin.download_video(SOURCE, self.destination, self.emit, self.stopped)
        request.assert_not_called()

    def test_existing_partial_file_is_never_deleted_or_replaced(self):
        partial = self.destination.with_suffix('.part')
        partial.write_bytes(b'existing')
        with mock.patch('douyin.open_request', side_effect=self.responses()), self.assertRaises(RuntimeError):
            douyin.download_video(SOURCE, self.destination, self.emit, self.stopped)
        self.assertEqual(partial.read_bytes(), b'existing')

    def test_stop_mid_download_discards_only_own_partial_file(self):
        class Interrupted(io.BytesIO):
            headers = {'Content-Type': 'video/mp4'}

            def read(stream, size):
                self.stopped.set()
                return b'partial'
        replies = self.responses()
        replies[2] = Interrupted()
        with mock.patch('douyin.open_request', side_effect=replies), self.assertRaises(douyin.Cancelled):
            douyin.download_video(SOURCE, self.destination, self.emit, self.stopped)
        self.assertFalse(self.destination.exists())
        self.assertFalse(self.destination.with_suffix('.part').exists())


class CleanerCommandTests(unittest.TestCase):
    def setUp(self):
        self.cleaner_root = douyin.CLEANER_ROOT
        directory = tempfile.TemporaryDirectory(prefix='bundled cleaner ')
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        package = self.root / 'video_processor'
        package.mkdir()
        (package / '__main__.py').write_text('', encoding='utf-8')
        patcher = mock.patch('douyin.CLEANER_ROOT', self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_cleaner_root_is_android_repo(self):
        self.assertEqual(self.cleaner_root, douyin.ROOT)
        self.assertTrue((self.cleaner_root / 'video_processor' / '__main__.py').is_file())

    def test_uses_worker_python_without_repo_venv(self):
        self.assertEqual(douyin.cleaner_command(), [str(Path(douyin.sys.executable))])

    def test_prefers_repo_venv(self):
        interpreter = self.root / '.venv' / ('Scripts/python.exe' if douyin.os.name == 'nt' else 'bin/python')
        interpreter.parent.mkdir(parents=True)
        interpreter.write_bytes(b'')
        self.assertEqual(douyin.cleaner_command(), [str(interpreter)])

    def test_missing_bundled_module_reports_local_path(self):
        (self.root / 'video_processor' / '__main__.py').unlink()
        with self.assertRaises(RuntimeError) as raised:
            douyin.cleaner_command()
        self.assertIn(str(self.root), str(raised.exception))

class CleanerDependencyTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch('douyin.cleaner_command', return_value=['cleaner python.exe'])
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_dependency_check_does_not_inherit_worker_stop_pipe(self):
        result = subprocess.CompletedProcess([], 0, stdout='', stderr='')
        with mock.patch('douyin.subprocess.run', return_value=result) as run:
            self.assertEqual(douyin.check_cleaner(), ['cleaner python.exe'])
        self.assertEqual(run.call_args.kwargs['stdin'], subprocess.DEVNULL)
        self.assertEqual(run.call_args.kwargs['cwd'], str(douyin.CLEANER_ROOT))
        self.assertEqual(run.call_args.kwargs['timeout'], 45)

    def test_worker_uses_bundled_module_from_repo(self):
        result = subprocess.CompletedProcess([], 0, stdout='', stderr='')
        with mock.patch('douyin.subprocess.run', return_value=result) as run:
            douyin.check_cleaner()
        self.assertEqual(run.call_args.kwargs['cwd'], str(douyin.ROOT))

    def test_missing_dependency_error_has_local_install_command(self):
        result = subprocess.CompletedProcess([], 1, stdout='', stderr='missing av')
        with mock.patch('douyin.subprocess.run', return_value=result), \
                self.assertRaises(RuntimeError) as raised:
            douyin.check_cleaner()
        self.assertIn('python -m pip install -e ".[sei]"', str(raised.exception))
        self.assertNotIn('../video-processor', str(raised.exception))

    def test_timeout_has_distinct_actionable_error(self):
        error = subprocess.TimeoutExpired(['cleaner python.exe'], 45)
        with mock.patch('douyin.subprocess.run', side_effect=error), \
                self.assertRaises(RuntimeError) as raised:
            douyin.check_cleaner()
        self.assertIn('timed out after 45 seconds', str(raised.exception))
        self.assertIn('cleaner python.exe', str(raised.exception))

    def test_startup_failure_preserves_os_error_and_paths(self):
        with mock.patch('douyin.subprocess.run', side_effect=OSError('Access is denied')), \
                self.assertRaises(RuntimeError) as raised:
            douyin.check_cleaner()
        self.assertIn('Access is denied', str(raised.exception))
        self.assertIn('cleaner python.exe', str(raised.exception))
        self.assertIn(str(douyin.CLEANER_ROOT), str(raised.exception))

    def test_missing_dependency_error_includes_interpreter_and_stderr(self):
        result = subprocess.CompletedProcess([], 1, stdout='', stderr="ModuleNotFoundError: No module named 'av'")
        with mock.patch('douyin.subprocess.run', return_value=result), \
                self.assertRaises(RuntimeError) as raised:
            douyin.check_cleaner()
        self.assertIn("No module named 'av'", str(raised.exception))
        self.assertIn('cleaner python.exe', str(raised.exception))

class CleanerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='cleaner test ')
        self.addCleanup(directory.cleanup)
        self.source = Path(directory.name) / 'original.mp4'
        self.source.write_bytes(b'original')
        self.output = self.source.with_name('cleaned.mp4')
        self.output.write_bytes(b'cleaned')
        self.stopped = threading.Event()

    def clean(self, report, code=0):
        process = mock.Mock(returncode=code)
        process.communicate.return_value = (json.dumps(report).encode(), b'')
        with mock.patch('douyin.subprocess.Popen', return_value=process) as popen:
            result = douyin.clean_video(['python'], self.source, self.output, self.stopped, mock.Mock())
        self.assertIn(str(self.source), popen.call_args.args[0])
        self.assertEqual(popen.call_args.args[0][1:3], ['-m', 'video_processor'])
        self.assertEqual(popen.call_args.kwargs['cwd'], str(douyin.ROOT))
        self.assertNotIn('--metadata-only', popen.call_args.args[0])
        return result

    def test_full_report_required_and_saved(self):
        self.assertTrue(self.clean(valid_report())['ok'])
        self.assertTrue(self.output.with_name('cleaning-report.json').is_file())
        self.assertEqual(self.source.read_bytes(), b'original')

    def test_nonzero_failed_unchecked_tags_only_and_malformed_reports_rejected(self):
        reports = [[], {}, dict(valid_report(), metadata_only=True), dict(valid_report(), dry_run=True),
                   dict(valid_report(), original_unchanged=False), dict(valid_report(), verification=[]),
                   dict(valid_report(), verification=dict(ok=True, sei=dict(checked=False))),
                   dict(valid_report(), verification=dict(ok=True, sei=dict(checked=True,
                       unsupported_video_streams=[0], encoder_message_count=0)))]
        for report in reports:
            with self.subTest(report=report), self.assertRaises(RuntimeError):
                self.clean(report)
        with self.assertRaises(RuntimeError):
            self.clean(valid_report(), code=1)

    def test_missing_output_and_stop_never_succeed(self):
        self.output.unlink()
        with self.assertRaises(RuntimeError):
            self.clean(valid_report())
        self.stopped.set()
        with mock.patch('douyin.subprocess.Popen') as popen, self.assertRaises(douyin.Cancelled):
            self.clean(valid_report())
        popen.assert_not_called()


class PipelineTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.request = dict(source=SHARED, caption='Test caption', comment='Test comment', pages=[page()])
        self.stopped = threading.Event()
        self.emit = mock.Mock()
        for name, value in [('JOB_ROOT', self.root), ('check_cleaner', mock.Mock(return_value=['python'])),
                            ('download_video', mock.Mock()), ('clean_video', mock.Mock()),
                            ('reels.publish_batch', mock.Mock(return_value=dict(ok=True, douyin_results=[])))]:
            patcher = mock.patch('douyin.' + name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_pipeline(self):
        return douyin.run_pipeline('adb', 'PHONE', self.request, self.emit, self.stopped, phone=mock.Mock())

    def test_download_clean_publish_once_with_cleaned_path(self):
        result = self.run_pipeline()
        self.assertTrue(result['ok'])
        douyin.download_video.assert_called_once()
        douyin.clean_video.assert_called_once()
        reels.publish_batch.assert_called_once()
        publish = reels.publish_batch.call_args
        self.assertEqual(Path(publish.args[2]['video']).name, 'cleaned.mp4')
        self.assertEqual(publish.args[2]['comment'], 'Test comment')
        self.assertEqual(publish.kwargs['status_event'], 'douyin_status')
        self.assertTrue((Path(result['job_directory']) / 'result.json').exists())

    def test_any_prepublication_failure_prevents_upload(self):
        for operation in (douyin.check_cleaner, douyin.download_video, douyin.clean_video):
            operation.side_effect = RuntimeError('failed')
            result = self.run_pipeline()
            self.assertFalse(result['ok'])
            self.assertEqual(result['douyin_results'][0]['status'], 'Skipped')
            reels.publish_batch.assert_not_called()
            operation.side_effect = None

    def generated_videos(self, status='Published', cleanup_status='Phone removed'):
        def download(source, destination, *args):
            destination.write_bytes(b'original')
        def clean(command, source, destination, *args):
            destination.write_bytes(b'cleaned')
            destination.with_name('cleaning-report.json').write_text('{}')
        douyin.download_video.side_effect = download
        douyin.clean_video.side_effect = clean
        reels.publish_batch.return_value = dict(ok=status == 'Published', message='Result',
            douyin_results=[dict(page(), status=status, comment_status='Failed', cleanup_status=cleanup_status,
                                cleanup_detail='Phone result')])

    def test_published_media_removed_even_when_comment_fails_reports_kept(self):
        self.generated_videos()
        result = self.run_pipeline()
        directory = Path(result['job_directory'])
        self.assertFalse((directory / 'original.mp4').exists())
        self.assertFalse((directory / 'cleaned.mp4').exists())
        self.assertTrue((directory / 'cleaning-report.json').exists())
        self.assertEqual(result['douyin_results'][0]['cleanup_status'], 'Removed')
        self.assertEqual(json.loads((directory / 'result.json').read_text())['douyin_results'][0]['status'], 'Published')
        self.assertTrue(reels.publish_batch.call_args.kwargs['cleanup_imported'])

    def test_unknown_publication_keeps_both_pc_videos(self):
        self.generated_videos(status='Unknown', cleanup_status='Retained')
        result = self.run_pipeline()
        directory = Path(result['job_directory'])
        self.assertTrue((directory / 'original.mp4').exists())
        self.assertTrue((directory / 'cleaned.mp4').exists())

    def test_phone_cleanup_failure_still_reclaims_pc_space_without_stopping_queue(self):
        self.generated_videos(cleanup_status='Failed')
        result = self.run_pipeline()
        self.assertTrue(result['ok'])
        self.assertFalse(result.get('fatal', False))
        self.assertFalse((Path(result['job_directory']) / 'original.mp4').exists())
        self.assertEqual(result['douyin_results'][0]['status'], 'Published')
        self.assertIn('Media cleanup warning', result['message'])

    def test_pc_cleanup_failure_preserves_published_and_is_nonfatal(self):
        self.generated_videos()
        with mock.patch('douyin_storage.remove_local_videos', side_effect=RuntimeError('disk denied')):
            result = self.run_pipeline()
        self.assertTrue(result['ok'])
        self.assertFalse(result.get('fatal', False))
        self.assertEqual(result['douyin_results'][0]['status'], 'Published')
        self.assertIn('disk denied', result['douyin_results'][0]['cleanup_detail'])
        saved = json.loads((Path(result['job_directory']) / 'result.json').read_text())
        self.assertEqual(saved['douyin_results'][0]['cleanup_status'], 'Failed')
        self.assertTrue(saved['ok'])

    def test_media_cleanup_warning_does_not_clear_existing_fatal_state(self):
        self.generated_videos(cleanup_status='Failed')
        reels.publish_batch.return_value.update(ok=False, fatal=True)
        result = self.run_pipeline()
        self.assertFalse(result['ok'])
        self.assertTrue(result['fatal'])

    def test_session_ownership_written_before_download_starts(self):
        session_id = 'a' * 32
        def download(source, destination, *args):
            owner = json.loads(destination.with_name('owner.json').read_text())
            self.assertEqual(owner['session_id'], session_id)
        douyin.download_video.side_effect = download
        douyin.run_pipeline('adb', 'PHONE', self.request, self.emit, self.stopped,
                            phone=mock.Mock(), session_id=session_id)

    def test_stop_during_cleaning_prevents_publication(self):
        douyin.clean_video.side_effect = lambda *args: self.stopped.set()
        result = self.run_pipeline()
        self.assertTrue(result['cancelled'])
        reels.publish_batch.assert_not_called()

    def test_duplicate_download_rejected_before_cleaning_or_publication(self):
        accept = mock.Mock(return_value=False)
        result = douyin.run_pipeline('adb', 'PHONE', self.request, self.emit, self.stopped,
                                     phone=mock.Mock(), accept_video=accept)
        self.assertEqual(result['douyin_results'][0]['status'], 'Skipped')
        accept.assert_called_once()
        douyin.clean_video.assert_not_called()
        reels.publish_batch.assert_not_called()

    def test_worker_dispatches_douyin_actions(self):
        request = dict(self.request, action='douyin_publish', adb='adb', serial='PHONE')
        output = io.StringIO()
        with mock.patch('android_tools.proxy.find_adb', return_value='adb'), \
                mock.patch('android_tools.proxy.select_device', return_value='PHONE'), \
                mock.patch('android_tools.douyin.run_publish_worker', return_value={'ok': True}) as worker:
            self.assertEqual(android_tools.run_worker(io.StringIO(json.dumps(request) + '\n'), output), 0)
        self.assertEqual(worker.call_args.args[:2], ('adb', 'PHONE'))


if __name__ == '__main__':
    unittest.main()
