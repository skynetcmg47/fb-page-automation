from email.message import Message
from http.client import IncompleteRead
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request

import android_tools
import random_media

JPEG = b'\xff\xd8\xff\xe0test image\xff\xd9'
EDITED_JPEG = b'\xff\xd8\xff\xe0edited image\xff\xd9'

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

    def test_download_defaults_to_people_with_unique_seeds_and_timeout(self):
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
            self.assertRegex(urls[-1], r'^https://i\.pravatar\.cc/1000\?u=[0-9a-f]{32}$')
            self.assertTrue(path.name.startswith('pravatar_'))
        self.assertNotEqual(paths[0], paths[1])
        self.assertNotEqual(urls[0], urls[1])

    def test_scenery_download_requests_square_jpeg(self):
        self.response()
        path = random_media.download_image(self.directory, photo_type='scenery')
        self.assertEqual(path.read_bytes(), JPEG)
        self.assertTrue(path.name.startswith('picsum_'))
        request = self.opener.open.call_args.args[0]
        self.assertRegex(request.full_url,
                         r'^https://picsum\.photos/seed/[0-9a-f]{32}/1000/1000\.jpg$')

    def test_mixed_downloads_alternate_people_and_scenery(self):
        for index in range(4):
            with self.subTest(index=index):
                self.response()
                path = random_media.download_image(self.directory, photo_type='mixed', index=index)
                self.assertEqual(path.read_bytes(), JPEG)
                url = self.opener.open.call_args.args[0].full_url
                if index % 2 == 0:
                    self.assertRegex(url, r'^https://i\.pravatar\.cc/1000\?u=[0-9a-f]{32}$')
                else:
                    self.assertRegex(url,
                                     r'^https://picsum\.photos/seed/[0-9a-f]{32}/1000/1000\.jpg$')

    def test_invalid_photo_types_never_download(self):
        for value in (None, True, 1, [], {}, '', 'unknown'):
            with self.subTest(value=value), self.assertRaisesRegex(RuntimeError, 'Photo type'):
                random_media.download_image(self.directory, photo_type=value)
        self.opener.open.assert_not_called()
        self.assertEqual(list(self.directory.iterdir()), [])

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
        request = Request('https://picsum.photos/1000/1000.jpg')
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

class PillowDependencyTests(unittest.TestCase):
    def test_missing_pillow_has_exact_interpreter_install_command(self):
        with mock.patch.dict(sys.modules, {'PIL': None}):
            with self.assertRaisesRegex(RuntimeError, 'requires Pillow') as raised:
                random_media.require_pillow()
        prefix = '& ' if random_media.os.name == 'nt' else ''
        self.assertIn(f'{prefix}"{sys.executable}" -m pip install Pillow', str(raised.exception))

class PrepareImageTests(unittest.TestCase):
    def setUp(self):
        try:
            self.Image, unused_enhance, unused_ops = random_media.require_pillow()
        except RuntimeError as error:
            self.skipTest(str(error))
        directory = tempfile.TemporaryDirectory(prefix='test-edit-photos-')
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.path = self.directory / 'source.jpg'

    def create_photo(self, size=(1000, 1000), **options):
        width, height = size
        with self.Image.new('RGB', size, (60, 100, 160)) as image:
            image.paste((180, 50, 80), (width // 2, 0, width, height))
            image.paste((30, 190, 110), (0, height // 2, width // 2, height))
            image.save(self.path, format='JPEG', quality=95, **options)
        return self.path

    def assert_source_only(self, original):
        self.assertEqual(list(self.directory.iterdir()), [self.path])
        self.assertEqual(self.path.read_bytes(), original)

    def test_exports_changed_square_rgb_jpeg_and_keeps_source(self):
        self.create_photo()
        original = self.path.read_bytes()
        with mock.patch('random_media.random.uniform', side_effect=[0.02, 1.03, 0.97, 1.05]) as uniform:
            output = random_media.prepare_image(self.path)
        self.assertEqual(output.parent, self.directory)
        self.assertNotEqual(output, self.path)
        self.assertNotEqual(output.read_bytes(), original)
        self.assertEqual(self.path.read_bytes(), original)
        with self.Image.open(output) as edited, self.Image.open(self.path) as source:
            self.assertEqual((edited.format, edited.mode, edited.size),
                             ('JPEG', 'RGB', (1000, 1000)))
            self.assertNotEqual(edited.tobytes(), source.tobytes())
        self.assertEqual(uniform.call_args_list,
                         [mock.call(0.01, 0.03), mock.call(0.96, 1.04),
                          mock.call(0.96, 1.04), mock.call(0.94, 1.06)])

    def test_mocked_randomness_produces_deterministic_edits_with_unique_paths(self):
        self.create_photo(size=(120, 80))
        with mock.patch('random_media.random.uniform', side_effect=[0.02, 1.03, 0.97, 1.05] * 2):
            first = random_media.prepare_image(self.path)
            second = random_media.prepare_image(self.path)
        self.assertNotEqual(first, second)
        self.assertEqual(first.read_bytes(), second.read_bytes())

    def test_worker_imports_real_edited_jpeg_and_removes_both_temporary_files(self):
        exif = self.Image.Exif()
        exif[270] = 'source-description'
        self.create_photo(exif=exif)
        original = self.path.read_bytes()
        downloads = []
        imports = []
        def download(directory, **options):
            path = Path(directory) / 'download.jpg'
            path.write_bytes(original)
            downloads.append(path)
            return path
        def copy(adb, serial, path, scan_timeout):
            imports.append(path)
            self.assertEqual((adb, serial, scan_timeout), ('adb', 'PHONE', 30))
            self.assertNotEqual(path.read_bytes(), original)
            self.assertNotIn(path, downloads)
            with self.Image.open(path) as image:
                image.load()
                self.assertEqual((image.format, image.mode, image.size),
                                 ('JPEG', 'RGB', (1000, 1000)))
                self.assertEqual(len(image.getexif()), 0)
            return '/sdcard/Pictures/Imports/edited.jpg'
        request = {'action': 'random_media', 'serial': 'PHONE', 'count': 1}
        writer = io.StringIO()
        with mock.patch('android_tools.proxy.find_adb', return_value='adb'), \
                mock.patch('android_tools.proxy.select_device', return_value='PHONE'), \
                mock.patch('android_tools.random_media.download_image', side_effect=download), \
                mock.patch('android_tools.media.copy_file', side_effect=copy):
            code = android_tools.run_worker(io.StringIO(json.dumps(request) + '\n'), writer)
        self.assertEqual(code, 0, writer.getvalue())
        self.assertEqual(len(imports), 1)
        self.assertFalse(any(path.exists() for path in downloads + imports))
        self.assertFalse(downloads[0].parent.exists())
        self.assertEqual(self.path.read_bytes(), original)

    def test_removes_exif_gps_xmp_iptc_comments_and_color_profile(self):
        exif = self.Image.Exif()
        exif[270] = 'source-description'
        exif[34853] = {1: 'N', 2: (10.0, 20.0, 30.0)}
        self.create_photo(size=(120, 80), exif=exif, icc_profile=b'source-color-profile')
        payloads = [(0xe1, b'http://ns.adobe.com/xap/1.0/\x00source-xmp'),
                    (0xed, b'Photoshop 3.0\x00source-iptc'),
                    (0xfe, b'source-comment')]
        segments = b''.join(b'\xff' + bytes([marker]) + (len(payload) + 2).to_bytes(2, 'big')
                            + payload for marker, payload in payloads)
        self.path.write_bytes(self.path.read_bytes()[:2] + segments + self.path.read_bytes()[2:])
        original = self.path.read_bytes()
        with self.Image.open(self.path) as source:
            self.assertIn(34853, source.getexif())
            self.assertIn('icc_profile', source.info)
            self.assertIn('comment', source.info)
        output = random_media.prepare_image(self.path)
        with self.Image.open(output) as image:
            self.assertEqual(len(image.getexif()), 0)
            self.assertLessEqual(set(image.info),
                                 {'jfif', 'jfif_version', 'jfif_unit', 'jfif_density'})
        for marker in (b'Exif', b'source-description', b'source-color-profile',
                       b'source-xmp', b'source-iptc', b'source-comment'):
            with self.subTest(marker=marker):
                self.assertIn(marker, original)
                self.assertNotIn(marker, output.read_bytes())

    def test_applies_orientation_before_stripping_exif(self):
        exif = self.Image.Exif()
        exif[274] = 6
        with self.Image.new('RGB', (80, 40), (220, 20, 20)) as image:
            image.paste((20, 20, 220), (40, 0, 80, 40))
            image.save(self.path, format='JPEG', exif=exif)
        with mock.patch('random_media.random.uniform', side_effect=[0.02, 1, 1, 1]):
            output = random_media.prepare_image(self.path)
        with self.Image.open(output) as image:
            top = image.getpixel((500, 200))
            bottom = image.getpixel((500, 800))
            self.assertGreater(top[0], top[2] + 100)
            self.assertGreater(bottom[2], bottom[0] + 100)
            self.assertEqual(len(image.getexif()), 0)

    def test_grayscale_and_cmyk_jpegs_export_as_rgb(self):
        for mode in ('L', 'CMYK'):
            with self.subTest(mode=mode):
                with self.Image.new(mode, (120, 80)) as image:
                    image.save(self.path, format='JPEG')
                output = random_media.prepare_image(self.path)
                with self.Image.open(output) as image:
                    self.assertEqual(image.mode, 'RGB')

    def test_corrupt_and_non_jpeg_images_are_rejected_without_output(self):
        for body in (JPEG, b'not an image'):
            with self.subTest(body=body):
                self.path.write_bytes(body)
                with self.assertRaisesRegex(RuntimeError, 'Photo editing failed'):
                    random_media.prepare_image(self.path)
                self.assert_source_only(body)
        with self.Image.new('RGB', (10, 10)) as image:
            image.save(self.path, format='PNG')
        original = self.path.read_bytes()
        with self.assertRaisesRegex(RuntimeError, 'not a JPEG'):
            random_media.prepare_image(self.path)
        self.assert_source_only(original)

    def test_pixel_limit_rejects_before_loading_pixels(self):
        self.create_photo(size=(120, 80))
        original = self.path.read_bytes()
        with mock.patch('random_media.MAX_IMAGE_PIXELS', 120 * 80 - 1), \
                mock.patch.object(self.Image.Image, 'load') as load:
            with self.assertRaisesRegex(RuntimeError, '20 megapixel'):
                random_media.prepare_image(self.path)
        load.assert_not_called()
        self.assert_source_only(original)

    def test_decompression_bomb_warning_and_error_are_failures(self):
        self.create_photo(size=(120, 80))
        original = self.path.read_bytes()
        for limit in (120 * 80 - 1, 100):
            with self.subTest(limit=limit), mock.patch.object(self.Image, 'MAX_IMAGE_PIXELS', limit):
                with self.assertRaisesRegex(RuntimeError, 'decompression bomb'):
                    random_media.prepare_image(self.path)
                self.assert_source_only(original)

    def test_export_failure_removes_partial_output(self):
        self.create_photo(size=(120, 80))
        original = self.path.read_bytes()
        with mock.patch.object(self.Image.Image, 'save', side_effect=OSError('disk full')):
            with self.assertRaisesRegex(RuntimeError, 'disk full'):
                random_media.prepare_image(self.path)
        self.assert_source_only(original)

    def test_corrupt_export_is_rejected_and_removed(self):
        self.create_photo(size=(120, 80))
        original = self.path.read_bytes()
        with mock.patch.object(self.Image.Image, 'save',
                               side_effect=lambda target, **options: target.write(JPEG)):
            with self.assertRaisesRegex(RuntimeError, 'Photo editing failed'):
                random_media.prepare_image(self.path)
        self.assert_source_only(original)

    def test_identical_export_is_rejected_and_removed(self):
        self.create_photo()
        original = self.path.read_bytes()
        with mock.patch.object(self.Image.Image, 'save',
                               side_effect=lambda target, **options: target.write(original)):
            with self.assertRaisesRegex(RuntimeError, 'identical'):
                random_media.prepare_image(self.path)
        self.assert_source_only(original)

class RandomMediaWorkerTests(unittest.TestCase):
    def setUp(self):
        self.paths = []
        self.edited_paths = []
        self.directories = []
        patches = [mock.patch('android_tools.proxy.find_adb', return_value='adb'),
                   mock.patch('android_tools.proxy.select_device', return_value='PHONE'),
                   mock.patch('android_tools.random_media.download_image', side_effect=self.download),
                   mock.patch('android_tools.random_media.require_pillow'),
                   mock.patch('android_tools.random_media.prepare_image', side_effect=self.prepare),
                   mock.patch('android_tools.media.copy_file', side_effect=self.copy)]
        (self.find_adb, self.select_device, self.download_image,
         self.require_pillow, self.prepare_image, self.copy_file) = [
            patch.start() for patch in patches]
        for patch in patches:
            self.addCleanup(patch.stop)

    def download(self, directory, photo_type=random_media.DEFAULT_PHOTO_TYPE, index=0):
        self.assertFalse(any(path.exists() for path in self.paths))
        self.assertFalse(any(path.exists() for path in self.edited_paths))
        path = Path(directory) / f'image_{len(self.paths)}.jpg'
        path.write_bytes(JPEG)
        self.paths.append(path)
        self.directories.append(Path(directory))
        return path

    def prepare(self, path):
        self.assertEqual(path.read_bytes(), JPEG)
        edited = path.with_name(f'{path.stem}_edited.jpg')
        edited.write_bytes(EDITED_JPEG)
        self.edited_paths.append(edited)
        return edited

    def copy(self, adb, serial, path, scan_timeout):
        self.assertEqual((adb, serial, scan_timeout), ('adb', 'PHONE', 30))
        if path in self.edited_paths:
            self.assertNotIn(path, self.paths)
            self.assertEqual(path.read_bytes(), EDITED_JPEG)
        else:
            self.assertEqual(path.read_bytes(), JPEG)
        return f'/sdcard/Pictures/Imports/{path.name}'

    def run_request(self, count=2, serial='PHONE', action='random_media', **fields):
        request = {'action': action, 'adb': 'adb', 'serial': serial, 'count': count, **fields}
        writer = io.StringIO()
        code = android_tools.run_worker(io.StringIO(json.dumps(request) + '\n'), writer)
        events = [json.loads(line) for line in writer.getvalue().splitlines()]
        self.assertEqual(events[-1]['type'], 'done')
        self.assertFalse(any(path.exists() for path in self.paths))
        self.assertFalse(any(path.exists() for path in self.edited_paths))
        self.assertFalse(any(path.exists() for path in self.directories))
        return code, events

    def test_success_uses_selected_device_and_reports_verified_count(self):
        code, events = self.run_request()
        self.assertEqual(code, 0)
        self.assertTrue(events[-1]['ok'])
        self.assertIn('2/2 random photos copied and indexed', events[-1]['message'])
        self.select_device.assert_called_once_with('adb', 'PHONE', timeout=0)
        self.assertEqual(self.copy_file.call_count, 2)
        self.require_pillow.assert_called_once_with()
        self.assertEqual(self.prepare_image.call_count, 2)
        self.assertEqual([call.args[2] for call in self.copy_file.call_args_list], self.edited_paths)
        self.assertEqual([call.kwargs for call in self.download_image.call_args_list],
                         [{'photo_type': 'people', 'index': 0},
                          {'photo_type': 'people', 'index': 1}])
        progress = [event for event in events if event['type'] == 'progress']
        self.assertEqual([event['current'] for event in progress], [0, 0, 0, 1, 1, 1, 1, 2])
        self.assertEqual(sum('Editing random photo' in event['message'] for event in progress), 2)
        self.assertTrue(all(event['total'] == 2 for event in progress))
        self.assertTrue(any('Library verified: /sdcard/Pictures/Imports/' in event.get('message', '')
                            for event in events))

    def test_download_failure_continues_and_reports_partial_result(self):
        def download_after_failure(directory, **options):
            if self.download_image.call_count == 1:
                raise TimeoutError('timed out')
            return self.download(directory, **options)
        self.download_image.side_effect = download_after_failure
        code, events = self.run_request()
        self.assertEqual(code, 1)
        self.assertFalse(events[-1]['ok'])
        self.assertIn('1/2 random photos copied and indexed', events[-1]['message'])
        self.assertEqual(self.copy_file.call_count, 1)
        self.assertTrue(any('timed out' in event.get('message', '') for event in events))

    def test_selected_photo_type_and_indices_reach_downloader(self):
        for photo_type in random_media.PHOTO_TYPES:
            with self.subTest(photo_type=photo_type):
                self.download_image.reset_mock()
                code, events = self.run_request(count=3, photo_type=photo_type)
                self.assertEqual(code, 0)
                self.assertTrue(events[-1]['ok'])
                self.assertEqual([call.kwargs for call in self.download_image.call_args_list],
                                 [{'photo_type': photo_type, 'index': index} for index in range(3)])
                self.assertTrue(any(random_media.PHOTO_TYPES[photo_type] in event.get('message', '')
                                    for event in events))

    def test_missing_pillow_stops_before_downloading(self):
        self.require_pillow.side_effect = RuntimeError('Random photo editing requires Pillow')
        code, events = self.run_request()
        self.assertEqual(code, 1)
        self.assertIn('requires Pillow', events[-1]['message'])
        self.download_image.assert_not_called()
        self.prepare_image.assert_not_called()
        self.copy_file.assert_not_called()

    def test_editing_failure_never_imports_original_and_continues(self):
        def prepare_after_failure(path):
            if self.prepare_image.call_count == 1:
                raise RuntimeError('Photo editing failed: corrupt JPEG')
            return self.prepare(path)
        self.prepare_image.side_effect = prepare_after_failure
        code, events = self.run_request()
        self.assertEqual(code, 1)
        self.assertIn('1/2 random photos copied and indexed', events[-1]['message'])
        self.assertEqual(self.copy_file.call_count, 1)
        self.assertEqual(self.copy_file.call_args.args[2], self.edited_paths[0])
        self.assertTrue(any('corrupt JPEG' in event.get('message', '') for event in events))

    def test_invalid_photo_type_never_downloads_or_copies(self):
        for value in (None, True, 1, [], {}, '', 'unknown'):
            with self.subTest(photo_type=value):
                code, events = self.run_request(photo_type=value)
                self.assertEqual(code, 1)
                self.assertIn('Photo type', events[-1]['message'])
        self.download_image.assert_not_called()
        self.copy_file.assert_not_called()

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
            self.require_pillow.assert_not_called()
            self.prepare_image.assert_not_called()

if __name__ == '__main__':
    unittest.main()
