from email.message import Message
from http.client import IncompleteRead
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request

import android_tools
import random_media

JPEG = b'\xff\xd8\xff\xe0test image\xff\xd9'

class DownloadTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='test-random-photos-')
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        patch = mock.patch('random_media.build_opener')
        self.opener = patch.start().return_value
        self.addCleanup(patch.stop)

    def response(self, body=JPEG, content_type='image/jpeg', length=None):
        response = io.BytesIO(body)
        response.headers = Message()
        response.headers['Content-Type'] = content_type
        if length is not None:
            response.headers['Content-Length'] = str(length)
        self.opener.open.return_value = response
        return response

    def test_download_uses_portrait_jpeg_unique_seeds_and_timeout(self):
        paths = []
        urls = []
        for unused in range(2):
            self.response(length=len(JPEG))
            path = random_media.download_image(self.directory)
            self.assertEqual(path.read_bytes(), JPEG)
            paths.append(path)
            arguments, keywords = self.opener.open.call_args
            urls.append(arguments[0].full_url)
            self.assertEqual(keywords, {'timeout': 30})
            self.assertEqual(arguments[0].get_header('Accept'), 'image/jpeg')
            self.assertRegex(urls[-1], r'^https://picsum\.photos/seed/[0-9a-f]{32}/1080/1920\.jpg$')
        self.assertNotEqual(paths[0], paths[1])
        self.assertNotEqual(urls[0], urls[1])

    def test_invalid_content_is_rejected_and_removed(self):
        cases = [
            (b'', 'image/jpeg', None, 'empty'),
            (b'<html>error</html>', 'text/html', None, 'JPEG'),
            (b'not an image', 'image/jpeg', None, 'invalid'),
            (JPEG[:-2], 'image/jpeg', None, 'incomplete'),
            (b'x', 'image/jpeg', None, 'invalid'),
            (JPEG, 'image/jpeg', len(JPEG) + 1, 'size mismatch'),
            (JPEG, 'image/jpeg', 'bad', 'Content-Length'),
            (JPEG, 'image/jpeg', -1, 'invalid size'),
        ]
        for body, content_type, length, message in cases:
            with self.subTest(message=message, length=length):
                self.response(body, content_type, length)
                with self.assertRaisesRegex(RuntimeError, message):
                    random_media.download_image(self.directory)
                self.assertEqual(list(self.directory.iterdir()), [])

    def test_declared_and_streamed_size_limits(self):
        with mock.patch('random_media.MAX_IMAGE_BYTES', 8):
            for length in (None, len(JPEG)):
                with self.subTest(length=length):
                    response = self.response(length=length)
                    with self.assertRaisesRegex(RuntimeError, '20 MB'):
                        random_media.download_image(self.directory)
                    self.assertTrue(response.closed)
                    self.assertEqual(list(self.directory.iterdir()), [])

    def test_network_errors_remove_partial_downloads(self):
        errors = [TimeoutError('timed out'),
                  HTTPError('https://picsum.photos/', 503, 'Unavailable', {}, None)]
        for error in errors:
            with self.subTest(error=error):
                self.opener.open.side_effect = error
                with self.assertRaises(type(error)):
                    random_media.download_image(self.directory)
                self.assertEqual(list(self.directory.iterdir()), [])
        self.opener.open.side_effect = None
        for error in (TimeoutError('timed out'), IncompleteRead(b'partial', 20)):
            with self.subTest(error=error):
                response = mock.MagicMock()
                response.headers = Message()
                response.headers['Content-Type'] = 'image/jpeg'
                response.read.side_effect = [JPEG[:4], error]
                response.__enter__.return_value = response
                self.opener.open.return_value = response
                with self.assertRaises((OSError, RuntimeError)):
                    random_media.download_image(self.directory)
                self.assertEqual(list(self.directory.iterdir()), [])

    def test_redirects_allow_https_and_reject_downgrades(self):
        handler = random_media.HttpsRedirectHandler()
        request = Request('https://picsum.photos/1080/1920.jpg')
        redirected = handler.redirect_request(request, None, 302, '', {},
                                              'https://fastly.picsum.photos/image.jpg')
        self.assertEqual(redirected.full_url, 'https://fastly.picsum.photos/image.jpg')
        for url in ('http://picsum.photos/image.jpg', 'file:///image.jpg'):
            with self.subTest(url=url), self.assertRaisesRegex(RuntimeError, 'non-HTTPS'):
                handler.redirect_request(request, None, 302, '', {}, url)

    def test_count_requires_integer_in_range(self):
        for value in (1, 50):
            self.assertEqual(random_media.validate_count(value), value)
        for value in (None, False, True, '1', 1.0, [], 0, -1, 51):
            with self.subTest(value=value), self.assertRaisesRegex(RuntimeError, 'whole number'):
                random_media.validate_count(value)

class RandomMediaWorkerTests(unittest.TestCase):
    def setUp(self):
        self.paths = []
        self.directories = []
        patches = [mock.patch('android_tools.proxy.find_adb', return_value='adb'),
                   mock.patch('android_tools.proxy.select_device', return_value='PHONE'),
                   mock.patch('android_tools.random_media.download_image', side_effect=self.download),
                   mock.patch('android_tools.media.copy_file', side_effect=self.copy)]
        self.find_adb, self.select_device, self.download_image, self.copy_file = [
            patch.start() for patch in patches]
        for patch in patches:
            self.addCleanup(patch.stop)

    def download(self, directory):
        self.assertFalse(any(path.exists() for path in self.paths))
        path = Path(directory) / f'image_{len(self.paths)}.jpg'
        path.write_bytes(JPEG)
        self.paths.append(path)
        self.directories.append(Path(directory))
        return path

    def copy(self, adb, serial, path, scan_timeout):
        self.assertEqual((adb, serial, scan_timeout), ('adb', 'PHONE', 30))
        self.assertEqual(path.read_bytes(), JPEG)
        return f'/sdcard/Pictures/Imports/{path.name}'

    def run_request(self, count=2, serial='PHONE', action='random_media', **fields):
        request = {'action': action, 'adb': 'adb', 'serial': serial, 'count': count, **fields}
        writer = io.StringIO()
        code = android_tools.run_worker(io.StringIO(json.dumps(request) + '\n'), writer)
        events = [json.loads(line) for line in writer.getvalue().splitlines()]
        self.assertEqual(events[-1]['type'], 'done')
        self.assertFalse(any(path.exists() for path in self.paths))
        self.assertFalse(any(path.exists() for path in self.directories))
        return code, events

    def test_success_uses_selected_device_and_reports_verified_count(self):
        code, events = self.run_request()
        self.assertEqual(code, 0)
        self.assertTrue(events[-1]['ok'])
        self.assertIn('2/2 random photos copied and indexed', events[-1]['message'])
        self.select_device.assert_called_once_with('adb', 'PHONE', timeout=0)
        self.assertEqual(self.copy_file.call_count, 2)
        progress = [event for event in events if event['type'] == 'progress']
        self.assertEqual([event['current'] for event in progress], [0, 0, 1, 1, 1, 2])
        self.assertTrue(all(event['total'] == 2 for event in progress))
        self.assertTrue(any('Library verified: /sdcard/Pictures/Imports/' in event.get('message', '')
                            for event in events))

    def test_download_failure_continues_and_reports_partial_result(self):
        def download_after_failure(directory):
            if self.download_image.call_count == 1:
                raise TimeoutError('timed out')
            return self.download(directory)
        self.download_image.side_effect = download_after_failure
        code, events = self.run_request()
        self.assertEqual(code, 1)
        self.assertFalse(events[-1]['ok'])
        self.assertIn('1/2 random photos copied and indexed', events[-1]['message'])
        self.assertEqual(self.copy_file.call_count, 1)
        self.assertTrue(any('timed out' in event.get('message', '') for event in events))

    def test_copy_and_index_failures_continue_with_cleanup(self):
        for error in (RuntimeError('File copied but indexing failed at /sdcard/Pictures/Imports/test.jpg'),
                      subprocess.TimeoutExpired('adb', 30)):
            with self.subTest(error=error):
                self.copy_file.side_effect = [error, '/sdcard/Pictures/Imports/verified.jpg']
                code, events = self.run_request()
                self.assertEqual(code, 1)
                self.assertIn('1/2 random photos copied and indexed', events[-1]['message'])
                self.assertTrue(any('FAILED: random photo 1/2' in event.get('message', '')
                                    for event in events))

    def test_invalid_count_or_missing_device_never_downloads(self):
        for value in (None, True, '2', 0, 51):
            with self.subTest(count=value):
                code, events = self.run_request(count=value)
                self.assertEqual(code, 1)
                self.assertIn('whole number', events[-1]['message'])
        code, events = self.run_request(serial=None)
        self.assertEqual(code, 1)
        self.assertIn('authorized device', events[-1]['message'])
        self.download_image.assert_not_called()
        self.copy_file.assert_not_called()

    def test_existing_local_copy_does_not_download_or_remove_original(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.download(directory)
            self.paths.clear()
            self.directories.clear()
            code, events = self.run_request(action='media', files=[str(path)])
            self.assertEqual(code, 0)
            self.assertIn('1/1 files copied and indexed', events[-1]['message'])
            self.assertEqual(path.read_bytes(), JPEG)
            self.download_image.assert_not_called()

if __name__ == '__main__':
    unittest.main()
