from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import douyin_pages
from reels import page_key


class DouyinPagesTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'storage' / 'douyin-pages.json'
        patcher = mock.patch('douyin_pages.CACHE_PATH', self.path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.page = dict(group='Business', name='One', key=page_key('Business', 'One'), ambiguous=False)

    def test_missing_cache_or_device_returns_none(self):
        self.assertIsNone(douyin_pages.load_pages('PHONE'))
        douyin_pages.save_pages('OTHER', [self.page])
        self.assertIsNone(douyin_pages.load_pages('PHONE'))

    def test_round_trip_stores_only_identity_and_aware_timestamp(self):
        page = dict(self.page, status='Published', detail='Done', comment_status='Posted',
                    comment_detail='Comment', selected=True, session_id='session')
        saved = douyin_pages.save_pages('PHONE', [page])
        self.assertEqual(douyin_pages.load_pages('PHONE'), saved)
        self.assertEqual(saved['pages'], [self.page])
        self.assertIsNotNone(datetime.fromisoformat(saved['loaded_at']).tzinfo)
        self.assertEqual(json.loads(self.path.read_text(encoding='utf-8'))['version'], 1)

    def test_device_lists_are_independent_and_empty_list_replaces_old_pages(self):
        other = dict(group='Other', name='Two', key=page_key('Other', 'Two'), ambiguous=True)
        douyin_pages.save_pages('PHONE', [self.page])
        douyin_pages.save_pages('OTHER', [other])
        douyin_pages.save_pages('PHONE', [])
        self.assertEqual(douyin_pages.load_pages('PHONE')['pages'], [])
        self.assertEqual(douyin_pages.load_pages('OTHER')['pages'], [other])

    def test_unicode_names_round_trip(self):
        page = dict(group='\u516c\u53f8', name='\u9875\u9762', ambiguous=False)
        page['key'] = page_key(page['group'], page['name'])
        douyin_pages.save_pages('PHONE', [page])
        self.assertEqual(douyin_pages.load_pages('PHONE')['pages'], [page])

    def test_malformed_and_unsupported_cache_rejected_and_recoverable(self):
        self.path.parent.mkdir()
        for text in ('{broken', '[]', json.dumps(dict(version=2, devices={})),
                     json.dumps(dict(version=True, devices={})), json.dumps(dict(version=1, devices=[]))):
            with self.subTest(text=text):
                self.path.write_text(text, encoding='utf-8')
                with self.assertRaises(ValueError):
                    douyin_pages.load_pages('PHONE')
                douyin_pages.save_pages('PHONE', [self.page])
                self.assertEqual(douyin_pages.load_pages('PHONE')['pages'], [self.page])

    def test_invalid_utf8_rejected_and_recoverable(self):
        self.path.parent.mkdir()
        self.path.write_bytes(b'\xff')
        with self.assertRaises(ValueError):
            douyin_pages.load_pages('PHONE')
        douyin_pages.save_pages('PHONE', [self.page])
        self.assertEqual(douyin_pages.load_pages('PHONE')['pages'], [self.page])

    def test_invalid_entry_timestamp_and_page_identities_rejected(self):
        saved = douyin_pages.save_pages('PHONE', [self.page])
        invalid = [None, dict(saved, loaded_at=None), dict(saved, loaded_at='bad'),
                   dict(saved, loaded_at='2026-12-23T00:00:00'), dict(saved, pages=None),
                   dict(saved, loaded_at='0001-01-01T00:00:00+23:00'),
                   dict(saved, loaded_at='9999-12-31T23:59:59-23:00'),
                   dict(saved, pages=[dict(self.page, key='wrong')]),
                   dict(saved, pages=[dict(self.page, name='')]),
                   dict(saved, pages=[dict(self.page, ambiguous='false')]),
                   dict(saved, pages=[self.page, self.page])]
        for entry in invalid:
            with self.subTest(entry=entry):
                cache = {'version': 1, 'devices': {'PHONE': entry}}
                self.path.write_text(json.dumps(cache), encoding='utf-8')
                with self.assertRaises(ValueError):
                    douyin_pages.load_pages('PHONE')

    def test_failed_atomic_replace_preserves_original_and_cleans_temporary_file(self):
        douyin_pages.save_pages('PHONE', [self.page])
        original = self.path.read_bytes()
        with mock.patch('douyin_pages.os.replace', side_effect=PermissionError('locked')):
            with self.assertRaises(PermissionError):
                douyin_pages.save_pages('PHONE', [])
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_unreadable_cache_reports_error(self):
        with mock.patch.object(Path, 'read_text', side_effect=PermissionError('denied')):
            with self.assertRaises(PermissionError):
                douyin_pages.load_pages('PHONE')
            with self.assertRaises(PermissionError):
                douyin_pages.save_pages('PHONE', [self.page])

    def test_invalid_save_does_not_replace_valid_cache(self):
        douyin_pages.save_pages('PHONE', [self.page])
        original = self.path.read_bytes()
        for serial, pages in (('', []), (None, []), ('PHONE', None),
                              ('PHONE', [dict(self.page, key='wrong')])):
            with self.subTest(serial=serial, pages=pages):
                with self.assertRaises(ValueError):
                    douyin_pages.save_pages(serial, pages)
                self.assertEqual(self.path.read_bytes(), original)


if __name__ == '__main__':
    unittest.main()
