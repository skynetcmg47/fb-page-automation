from datetime import datetime, timedelta
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest import mock
import xml.etree.ElementTree as ElementTree

import android_tools
import posts
from reels import page_key, read_stop_requests


EXAMPLE = 'Check this video out: https://www.facebook.com/share/r/199duzEVFV/'
STAMP = 'December 19, 2026 4:52 AM'
NOW = datetime(2026, 12, 19, 4, 52, 15)


def node(text='', children=(), **attributes):
    values = {'text': text, 'content-desc': '', 'class': 'android.view.ViewGroup',
              'bounds': '[0,0][1440,2904]', 'enabled': 'true', 'clickable': 'false'}
    values.update(attributes)
    element = ElementTree.Element('node', values)
    element.extend(children)
    return element


def screen(*children):
    window = ElementTree.Element('hierarchy')
    window.append(node(children=children))
    return window


def page(name='One'):
    return {'group': 'Business', 'name': name, 'key': page_key('Business', name)}


def published(text=EXAMPLE, stamp=STAMP):
    return screen(node(children=[node(children=[node(text), node(stamp)])], clickable='true'))


def review():
    rows = [node('Review'), node('Publish', clickable='true')]
    for index, label in enumerate(('Publish now', 'Save as draft', 'Schedule for later', 'Boost post')):
        top = 400 + index * 200
        rows.append(node(children=[node(bounds=f'[80,{top}][164,{top + 84}]'),
                                   node(label, bounds=f'[210,{top}][1000,{top + 84}]')], clickable='true'))
    return screen(*rows)


class ValidationTests(unittest.TestCase):
    def test_ascii_links_and_punctuation_preserved(self):
        for text in (EXAMPLE, '  spaced text  ', "https://example.test/?a=1&b=%s; 'quoted' $value | <> `"):
            self.assertEqual(posts.validate_text(text), text)

    def test_blank_unicode_and_controls_rejected(self):
        for text in (None, 1, '', '   ', '\t', 'line\nbreak', '\r', '\x00', '\x7f', '\u00e9', '\U0001f600'):
            with self.subTest(text=text), self.assertRaises(RuntimeError):
                posts.validate_text(text)

    def test_input_preserves_literal_percent_s_without_shell_interpolation(self):
        phone = posts.PostPhone('adb', 'PHONE')
        phone.shell = mock.Mock()
        text = "A %s https://example.test/?a=1&b=2 'quoted'"
        phone.enter_caption(text)
        typed = ''.join(call.args[2].replace('%s', ' ') for call in phone.shell.call_args_list)
        self.assertEqual(typed, text)


class VerificationTests(unittest.TestCase):
    def test_snapshot_reads_text_and_full_timestamp(self):
        self.assertEqual(posts.post_identities(published()), [(EXAMPLE, STAMP)])

    def test_loading_is_not_mistaken_for_empty(self):
        for window in (screen(node('Loading')), screen(node('Create post'))):
            with self.assertRaises(RuntimeError):
                posts.post_identities(window)
        for label in posts.EMPTY_POST_LABELS:
            self.assertEqual(posts.post_identities(screen(node(label))), [])

    def test_only_new_exact_recent_text_verifies(self):
        identity = (EXAMPLE, STAMP)
        self.assertTrue(posts.recent_post(identity, set(), EXAMPLE, NOW, NOW))
        self.assertFalse(posts.recent_post(identity, {identity}, EXAMPLE, NOW, NOW))
        self.assertFalse(posts.recent_post(identity, set(), 'Other', NOW, NOW))
        self.assertFalse(posts.recent_post(identity, set(), EXAMPLE, NOW + timedelta(minutes=1), NOW))
        self.assertFalse(posts.recent_post((EXAMPLE, 'Just now'), set(), EXAMPLE, NOW, NOW))

    def test_transient_read_error_polls_without_submission(self):
        phone = posts.PostPhone('adb', 'PHONE')
        phone.submitted_at = NOW
        phone.device_time = mock.Mock(return_value=NOW)
        phone.published_screen = mock.Mock(side_effect=[RuntimeError('Loading'), published()])
        phone.submit = mock.Mock()
        with mock.patch('posts.time.sleep'):
            self.assertEqual(phone.verify_published(EXAMPLE, set(), timeout=1), (EXAMPLE, STAMP))
        phone.submit.assert_not_called()
        self.assertIsNone(phone.deadline)

    def test_timeout_is_unknown_not_a_resubmission(self):
        phone = posts.PostPhone('adb', 'PHONE')
        phone.submit = mock.Mock()
        with self.assertRaisesRegex(RuntimeError, 'not verified'):
            phone.verify_published(EXAMPLE, set(), timeout=0)
        phone.submit.assert_not_called()
        self.assertIsNone(phone.deadline)


class ComposerTests(unittest.TestCase):
    def test_resumed_existing_draft_is_not_claimed_or_modified(self):
        phone = posts.PostPhone('adb', 'PHONE')
        phone.home = mock.Mock(return_value=screen(node('One')))
        phone.press = mock.Mock()
        phone.wait_window = mock.Mock(return_value=screen(node('New post'), node('Existing draft',
                                                                     **{'class': posts.TEXT_CLASSES[0]})))
        phone.tap = mock.Mock()
        with self.assertRaisesRegex(RuntimeError, 'already contains text'):
            phone.compose(page(), EXAMPLE)
        self.assertFalse(phone.owned_composer)
        phone.tap.assert_not_called()

    def test_composer_requires_exact_text_and_expected_page(self):
        phone = posts.PostPhone('adb', 'PHONE')
        window = screen(node('New post'), node('One'), node(EXAMPLE, **{'class': posts.TEXT_CLASSES[0]}))
        phone.verify_composer(window, page(), EXAMPLE)
        with self.assertRaises(RuntimeError):
            phone.verify_composer(window, page('Other'), EXAMPLE)
        with self.assertRaises(RuntimeError):
            phone.verify_composer(window, page(), EXAMPLE + ' changed')

    def test_existing_composer_is_never_dismissed(self):
        phone = posts.PostPhone('adb', 'PHONE')
        phone.back = mock.Mock()
        for label in ('New post', 'Review', 'Save as draft?', 'Post to'):
            phone.window = mock.Mock(return_value=screen(node(label)))
            with self.assertRaisesRegex(RuntimeError, 'Existing Post'):
                phone.home()
        phone.back.assert_not_called()

    def test_instagram_selection_blocks_publication(self):
        phone = posts.PostPhone('adb', 'PHONE')
        phone.window = mock.Mock(return_value=screen(node('New post')))
        phone.press = mock.Mock()
        destination = screen(node('Post to'), node('One'),
                             node(**{'class': 'android.widget.CompoundButton', 'content-desc': 'Facebook Feed selected'}),
                             node(**{'class': 'android.widget.CompoundButton', 'content-desc': 'Instagram feed selected'}))
        phone.wait_window = mock.Mock(return_value=destination)
        with self.assertRaisesRegex(RuntimeError, 'Instagram sharing enabled'):
            phone.verify_destination(page())
        self.assertNotIn(mock.call(destination, 'Done'), phone.press.call_args_list)

    def test_unlinked_instagram_with_facebook_selected_is_supported(self):
        phone = posts.PostPhone('adb', 'PHONE')
        phone.window = mock.Mock(return_value=screen(node('New post')))
        phone.press = mock.Mock()
        destination = screen(node('Post to'), node('One'), node('Connect Instagram'),
                             node(**{'class': 'android.widget.CompoundButton', 'content-desc': 'Facebook Feed selected'}))
        phone.wait_window = mock.Mock(return_value=destination)
        phone.verify_destination(page())
        self.assertIn(mock.call(destination, 'Done'), phone.press.call_args_list)

    def test_review_indicators_use_verified_hierarchy_bounds(self):
        self.assertEqual(posts.review_indicator(review(), 'Publish now'), (80, 400, 164, 484))
        with self.assertRaises(RuntimeError):
            posts.review_indicator(screen(node('Publish now', clickable='true')), 'Publish now')

    def test_unverified_review_never_submits(self):
        phone = posts.PostPhone('adb', 'PHONE')
        phone.window = mock.Mock(return_value=review())
        phone.press = mock.Mock()
        phone.tap = mock.Mock()
        with mock.patch('posts.verify_review_image', side_effect=RuntimeError('Boost enabled')):
            with self.assertRaises(RuntimeError):
                phone.submit()
        self.assertFalse(phone.share_attempted)
        phone.tap.assert_not_called()

    def test_attempt_flag_set_before_final_tap_can_fail(self):
        phone = posts.PostPhone('adb', 'PHONE')
        phone.window = mock.Mock(return_value=review())
        phone.press = mock.Mock()
        phone.device_time = mock.Mock(return_value=NOW)
        phone.tap = mock.Mock(side_effect=RuntimeError('USB disconnected'))
        with mock.patch('posts.verify_review_image'):
            with self.assertRaises(RuntimeError):
                phone.submit()
        self.assertTrue(phone.share_attempted)
        phone.tap.assert_called_once()

    def test_only_owned_draft_can_be_discarded(self):
        phone = posts.PostPhone('adb', 'PHONE')
        prompt = screen(node('Save as draft?'), node('Discard post'))
        home = screen(node('Edit profile'), node('Facebook followers'))
        phone.window = mock.Mock(side_effect=[prompt, home])
        phone.press = mock.Mock()
        phone.owned_composer = True
        self.assertTrue(phone.recover())
        phone.press.assert_called_once_with(prompt, 'Discard post')
        phone.window = mock.Mock(return_value=prompt)
        phone.press.reset_mock()
        self.assertFalse(phone.recover())
        phone.press.assert_not_called()


@unittest.skipUnless(os.name == 'nt', 'Windows built-in image support')
class ReviewImageTests(unittest.TestCase):
    def test_real_image_checker_accepts_only_immediate_unboosted_review(self):
        script = Path(posts.__file__).with_name('post_review.ps1')
        powershell = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / 'review.png'
            program = '''
param($Checker, $ImagePath)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
$bitmap = [System.Drawing.Bitmap]::new(600, 600)
$graphics = [System.Drawing.Graphics]::FromImage($bitmap)
$pen = [System.Drawing.Pen]::new([System.Drawing.Color]::FromArgb(200, 206, 210), 5)
$brush = [System.Drawing.SolidBrush]::new([System.Drawing.Color]::FromArgb(10, 120, 190))
$rectangles = '[[20,20,100,100],[20,120,100,200],[20,220,100,300],[20,320,100,400]]'
try {
    foreach ($mode in @('valid', 'boosted', 'draft', 'missing', 'dark')) {
        $graphics.Clear([System.Drawing.Color]::White)
        foreach ($top in @(20, 120, 220)) { $graphics.DrawEllipse($pen, 22, $top + 2, 76, 76) }
        if ($mode -ne 'missing') { $graphics.DrawRectangle($pen, 22, 322, 76, 76) }
        if ($mode -eq 'draft') {
            $graphics.FillEllipse($brush, 40, 140, 40, 40)
        } else {
            $graphics.FillEllipse($brush, 40, 40, 40, 40)
        }
        if ($mode -eq 'boosted') { $graphics.FillRectangle($brush, 30, 330, 60, 60) }
        if ($mode -eq 'dark') { $graphics.Clear([System.Drawing.Color]::Black) }
        $bitmap.Save($ImagePath, [System.Drawing.Imaging.ImageFormat]::Png)
        $accepted = $false
        try { $accepted = ((& $Checker -ImagePath $ImagePath -RectanglesJson $rectangles) -eq 'verified') } catch {}
        if (($mode -eq 'valid') -ne $accepted) { throw "Wrong acceptance: $mode" }
    }
    'all review image cases passed'
} finally {
    $pen.Dispose(); $brush.Dispose(); $graphics.Dispose(); $bitmap.Dispose()
}
'''
            fixture = Path(directory) / 'fixture.ps1'
            fixture.write_text(program, encoding='ascii')
            result = subprocess.run([str(powershell), '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                                     '-File', str(fixture), '-Checker', str(script), '-ImagePath', str(image)],
                                    capture_output=True, text=True, timeout=30,
                                    **android_tools.proxy.hidden_process_options())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('all review image cases passed', result.stdout)


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.pages = [page('One'), page('Two')]
        self.request = {'text': EXAMPLE, 'pages': self.pages}
        self.phone = mock.Mock(share_attempted=False)
        self.phone.load_pages.return_value = self.pages
        self.phone.published_snapshot.return_value = set()
        self.phone.recover.return_value = True
        self.phone.submit.side_effect = lambda: setattr(self.phone, 'share_attempted', True)
        self.stopped = threading.Event()
        self.emit = mock.Mock()

    def run_batch(self):
        return posts.publish_batch('adb', 'PHONE', self.request, self.emit, self.stopped, self.phone)

    def test_same_text_to_each_page_without_media_upload(self):
        with mock.patch('copy_media.copy_file') as copy:
            result = self.run_batch()
        self.assertTrue(result['ok'])
        self.assertEqual(self.phone.compose.call_args_list, [mock.call(target, EXAMPLE) for target in self.pages])
        self.assertEqual(self.phone.submit.call_count, 2)
        self.assertEqual([row['status'] for row in result['post_results']], ['Published', 'Published'])
        copy.assert_not_called()

    def test_invalid_text_or_selection_fails_before_device_work(self):
        for request in ({'text': '\n', 'pages': self.pages}, {'text': EXAMPLE, 'pages': []},
                        {'text': EXAMPLE, 'pages': [self.pages[0], self.pages[0]]}):
            self.request = request
            with self.assertRaises(RuntimeError):
                self.run_batch()
        self.phone.prepare.assert_not_called()

    def test_removed_page_blocks_entire_batch(self):
        self.phone.load_pages.return_value = self.pages[:1]
        result = self.run_batch()
        self.assertEqual([row['status'] for row in result['post_results']], ['Skipped', 'Skipped'])
        self.phone.compose.assert_not_called()

    def test_safe_failure_continues_only_after_recovery(self):
        self.phone.compose.side_effect = [RuntimeError('Wrong screen'), None]
        result = self.run_batch()
        self.assertEqual([row['status'] for row in result['post_results']], ['Failed', 'Published'])
        self.phone.recover.assert_called_once()

    def test_failed_recovery_skips_rest(self):
        self.phone.compose.side_effect = RuntimeError('Wrong screen')
        self.phone.recover.return_value = False
        result = self.run_batch()
        self.assertEqual([row['status'] for row in result['post_results']], ['Failed', 'Skipped'])

    def test_post_submit_error_stops_without_retry_or_recovery(self):
        self.phone.verify_published.side_effect = RuntimeError('Unverified')
        result = self.run_batch()
        self.assertEqual([row['status'] for row in result['post_results']], ['Unknown', 'Skipped'])
        self.phone.submit.assert_called_once()
        self.phone.recover.assert_not_called()

    def test_stop_before_batch_never_touches_device(self):
        self.stopped.set()
        self.assertTrue(self.run_batch()['cancelled'])
        self.phone.prepare.assert_not_called()

    def test_stop_during_compose_prevents_submission(self):
        self.phone.compose.side_effect = lambda *arguments: self.stopped.set()
        self.assertTrue(self.run_batch()['cancelled'])
        self.phone.submit.assert_not_called()
        self.phone.recover.assert_called_once()

    def test_stop_after_submit_completes_verification(self):
        def submit():
            self.phone.share_attempted = True
            self.stopped.set()
        self.phone.submit.side_effect = submit
        result = self.run_batch()
        self.assertEqual([row['status'] for row in result['post_results']], ['Published', 'Skipped'])
        self.phone.verify_published.assert_called_once_with(EXAMPLE, set())

    def test_posts_stop_protocol_is_distinct(self):
        for command, expected in (('stop_reels', False), ('stop_posts', True)):
            stopped = threading.Event()
            read_stop_requests(io.StringIO(json.dumps({'type': command}) + '\n'), stopped, 'stop_posts')
            self.assertEqual(stopped.is_set(), expected)

    def test_worker_routes_posts_pages_and_publish(self):
        for action in ('posts_pages', 'posts_publish'):
            request = {'action': action, 'serial': 'PHONE', 'text': EXAMPLE, 'pages': self.pages}
            output = io.StringIO()
            with mock.patch('android_tools.proxy.find_adb', return_value='adb'), \
                    mock.patch('android_tools.proxy.select_device', return_value='PHONE'), \
                    mock.patch('posts.PostPhone', return_value=self.phone), \
                    mock.patch('posts.run_publish_worker', return_value={'ok': True, 'message': 'Done'}) as publish:
                self.assertEqual(android_tools.run_worker(io.StringIO(json.dumps(request) + '\n'), output), 0)
            events = [json.loads(line) for line in output.getvalue().splitlines()]
            self.assertTrue(events[-1]['ok'])
            if action == 'posts_publish':
                publish.assert_called_once()
            else:
                self.assertEqual(events[-1]['pages'], self.pages)


if __name__ == '__main__':
    unittest.main()
