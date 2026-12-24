import io
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock
import xml.etree.ElementTree as ElementTree

import reel_comments
import reels


def node(text='', **attributes):
    return ElementTree.Element('node', dict(text=text, enabled='true', clickable='true',
        bounds='[0,0][100,100]', **attributes))


def screen(text='Write a comment\u2026', comment=False, author='One'):
    window = ElementTree.Element('hierarchy')
    window.extend([node('One', **{'class': 'android.widget.TextView'}), node('Test caption'),
                   node(**{'content-desc': 'More options for One\u2019s post'}),
                   node(**{'content-desc': 'Showing Newest. Tap to change the comment filter.'}),
                   node(text, **{'class': 'android.widget.AutoCompleteTextView'}),
                   node(**{'content-desc': 'Send'})])
    if comment:
        row = node(**{'long-clickable': 'true'})
        row.extend([node(author), node('Test comment'),
                    node(**{'content-desc': f"Reply to {author}'s comment"})])
        window.append(row)
    return window


def page(name='One'):
    return dict(group='Business', name=name, key=reels.page_key('Business', name))


class CommentPhoneTests(unittest.TestCase):
    def setUp(self):
        self.phone = reel_comments.CommentPhone('adb', 'PHONE', mock.Mock())
        self.page = page()
        self.phone.active_page = self.page['key']
        self.identity = ('Test caption', 'Reel Sun Dec 20, 1:00pm')
        self.phone.reel_identity = mock.Mock(return_value=self.identity)
        self.phone.window = mock.Mock(side_effect=[screen(), screen('XTest comment'),
                                                  screen('Test comment'), screen(comment=True)])
        self.phone.wait_window = mock.Mock(return_value=screen())
        self.phone.press = mock.Mock()
        self.phone.tap = mock.Mock()
        self.phone.enter_caption = mock.Mock()
        self.phone.shell = mock.Mock(return_value='mInputShown=false')
        self.phone.activity = mock.Mock(return_value='business-suite/reel-view')
        self.stopped = threading.Event()

    def test_exact_reel_and_new_author_comment_verified_after_one_send(self):
        self.phone.add_comment(self.page, self.identity, 'Test comment', self.stopped)
        self.assertTrue(self.phone.comment_attempted)
        self.phone.enter_caption.assert_called_once_with('xTest comment')
        self.assertEqual(self.phone.tap.call_count, 2)
        self.assertIsNone(self.phone.deadline)

    def test_wrong_reel_or_page_never_opens_composer(self):
        for wrong_page in (False, True):
            with self.subTest(wrong_page=wrong_page):
                self.phone.active_page = 'other' if wrong_page else self.page['key']
                self.phone.reel_identity.return_value = self.identity if wrong_page else ('wrong', 'wrong')
                with self.assertRaises(RuntimeError):
                    self.phone.add_comment(self.page, self.identity, 'Test comment', self.stopped)
                self.phone.press.assert_not_called()
                self.assertFalse(self.phone.comment_attempted)

    def test_existing_comment_draft_is_preserved(self):
        self.phone.wait_window.return_value = screen('Existing draft')
        with self.assertRaisesRegex(RuntimeError, 'draft'):
            self.phone.add_comment(self.page, self.identity, 'Test comment', self.stopped)
        self.phone.enter_caption.assert_not_called()
        self.assertFalse(self.phone.comment_attempted)

    def test_empty_reel_without_comment_filter_can_receive_first_comment(self):
        window = screen()
        window.remove(window[3])
        self.phone.wait_window.return_value = window
        self.phone.add_comment(self.page, self.identity, 'Test comment', self.stopped)
        self.assertTrue(self.phone.comment_attempted)

    def test_foreground_change_after_send_is_not_verified(self):
        self.phone.activity.side_effect = ['business-suite/reel-view'] * 3 + ['other/activity']
        with self.assertRaisesRegex(RuntimeError, 'context changed'):
            self.phone.add_comment(self.page, self.identity, 'Test comment', self.stopped)
        self.assertTrue(self.phone.comment_attempted)

    def test_comment_below_tall_video_is_verified_after_controlled_scroll(self):
        before_scroll = screen()
        before_scroll.append(node(**{'scrollable': 'true'}))
        after_scroll = screen(comment=True)
        after_scroll.remove(after_scroll[1])
        after_scroll.remove(after_scroll[1])
        self.phone.window.side_effect = [screen(), screen('XTest comment'), screen('Test comment'),
                                         before_scroll, after_scroll]
        self.phone.scroll = mock.Mock()
        with mock.patch('reel_comments.time.sleep'):
            self.phone.add_comment(self.page, self.identity, 'Test comment', self.stopped)
        self.phone.scroll.assert_called_once()

    def test_wrong_input_never_sends(self):
        self.phone.window.side_effect = [screen(), screen('Wrong input')]
        with self.assertRaisesRegex(RuntimeError, 'match input'):
            self.phone.add_comment(self.page, self.identity, 'Test comment', self.stopped)
        self.assertFalse(self.phone.comment_attempted)
        self.assertEqual(self.phone.tap.call_count, 1)

    def test_keyboard_capitalization_does_not_change_requested_url(self):
        text = 'https://example.com/Case_Sensitive123'
        for prefix in ('x', 'X'):
            with self.subTest(prefix=prefix):
                self.phone.window.side_effect = [screen(), screen(prefix + text), screen(text)]
                self.phone.verify_comment = mock.Mock()
                self.phone.tap.reset_mock()
                self.phone.shell.reset_mock()
                self.phone.add_comment(self.page, self.identity, text, self.stopped)
                self.phone.enter_caption.assert_called_with('x' + text)
                movements = [call.args[2:] for call in self.phone.shell.call_args_list
                             if call.args[:2] == ('input', 'keyevent') and 'KEYCODE_DPAD_LEFT' in call.args]
                self.assertEqual(sum(map(len, movements)), len(text))
                self.assertTrue(all(len(keys) <= 16 for keys in movements))
                self.phone.shell.assert_any_call('input', 'keyevent', 'KEYCODE_DEL')
                self.assertEqual(self.phone.tap.call_count, 2)
                self.phone.verify_comment.assert_called_once_with(self.page, text, 0)

    def test_long_comment_navigation_is_batched(self):
        text = 'https://example.com/' + 'a' * 80
        self.phone.window.side_effect = [screen(), screen('X' + text), screen(text)]
        self.phone.verify_comment = mock.Mock()
        self.phone.add_comment(self.page, self.identity, text, self.stopped)
        movements = [call.args[2:] for call in self.phone.shell.call_args_list
                     if call.args[:2] == ('input', 'keyevent') and 'KEYCODE_DPAD_LEFT' in call.args]
        self.assertEqual(sum(map(len, movements)), len(text))
        self.assertTrue(all(len(keys) <= 16 for keys in movements))

    def test_final_input_mismatch_after_prefix_removal_never_sends(self):
        self.phone.window.side_effect = [screen(), screen('XTest comment'), screen('Wrong input')]
        with self.assertRaisesRegex(RuntimeError, 'match input'):
            self.phone.add_comment(self.page, self.identity, 'Test comment', self.stopped)
        self.assertFalse(self.phone.comment_attempted)
        self.assertEqual(self.phone.tap.call_count, 1)

    def test_changed_page_before_prefix_removal_is_not_edited_or_sent(self):
        changed = screen('XTest comment')
        changed.remove(changed[2])
        self.phone.window.side_effect = [screen(), changed]
        with self.assertRaisesRegex(RuntimeError, 'Page-owned'):
            self.phone.add_comment(self.page, self.identity, 'Test comment', self.stopped)
        self.phone.shell.assert_not_called()
        self.assertFalse(self.phone.comment_attempted)

    def test_stop_during_prefix_navigation_never_deletes_or_sends(self):
        def stop_on_navigation(*arguments):
            self.stopped.set()
            return ''
        self.phone.shell.side_effect = stop_on_navigation
        with self.assertRaisesRegex(RuntimeError, 'Stopped'):
            self.phone.add_comment(self.page, self.identity, 'Test comment', self.stopped)
        self.assertFalse(self.phone.comment_attempted)
        self.assertNotIn(mock.call('input', 'keyevent', 'KEYCODE_DEL'), self.phone.shell.call_args_list)

    def test_disabled_send_is_never_tapped(self):
        window = screen('Test comment')
        window[-1].set('enabled', 'false')
        self.phone.window.side_effect = [screen(), screen('XTest comment'), window]
        with self.assertRaisesRegex(RuntimeError, 'Send is disabled'):
            self.phone.add_comment(self.page, self.identity, 'Test comment', self.stopped)
        self.assertFalse(self.phone.comment_attempted)
        self.assertEqual(self.phone.tap.call_count, 1)

    def test_stop_before_send_does_not_submit(self):
        self.phone.enter_caption.side_effect = lambda text: self.stopped.set()
        with self.assertRaisesRegex(RuntimeError, 'Stopped'):
            self.phone.add_comment(self.page, self.identity, 'Test comment', self.stopped)
        self.assertFalse(self.phone.comment_attempted)

    def test_unverified_send_is_not_retried(self):
        with mock.patch('reel_comments.time.monotonic', side_effect=[0, 61]), self.assertRaisesRegex(
                RuntimeError, 'not verified'):
            self.phone.add_comment(self.page, self.identity, 'Test comment', self.stopped)
        self.assertTrue(self.phone.comment_attempted)
        self.assertEqual(self.phone.tap.call_count, 2)

    def test_comment_keyboard_hides_only_after_input_clears(self):
        self.phone.shell.return_value = 'mInputShown=true'
        self.phone.back = mock.Mock()
        self.phone.window.side_effect = [screen(), screen('XTest comment'), screen('Test comment'),
                                         screen(), screen(comment=True)]
        self.phone.add_comment(self.page, self.identity, 'Test comment', self.stopped)
        self.phone.back.assert_called_once()

    def test_stale_ime_view_state_never_navigates_away_from_comment(self):
        self.phone.shell.return_value = 'mInputShown=false\nmIsInputViewShown=true'
        self.phone.back = mock.Mock()
        self.phone.add_comment(self.page, self.identity, 'Test comment', self.stopped)
        self.phone.back.assert_not_called()

    def test_keyboard_visibility_fallback_does_not_override_explicit_hidden_state(self):
        self.assertFalse(reel_comments.keyboard_shown('mInputShown=false mIsInputViewShown=true'))
        self.assertTrue(reel_comments.keyboard_shown('mInputShown=true mIsInputViewShown=false'))
        self.assertTrue(reel_comments.keyboard_shown('isInputViewShown=true'))
        self.assertFalse(reel_comments.keyboard_shown('unknown'))

    def test_identical_preexisting_comment_is_not_new_success(self):
        self.phone.wait_window.return_value = screen(comment=True)
        self.phone.window.side_effect = [screen(), screen('XTest comment'), screen('Test comment'),
                                         screen(comment=True)]
        with mock.patch('reel_comments.time.monotonic', side_effect=[0, 0, 59, 61]), \
                mock.patch('reel_comments.time.sleep'), self.assertRaisesRegex(RuntimeError, 'not verified'):
            self.phone.add_comment(self.page, self.identity, 'Test comment', self.stopped)

    def test_comment_matching_never_counts_caption_or_wrong_author(self):
        self.assertEqual(reel_comments.comment_count(screen('Test comment'), 'One', 'Test comment'), 0)
        self.assertEqual(reel_comments.comment_count(screen(comment=True, author='Other'), 'One', 'Test comment'), 0)
        self.assertEqual(reel_comments.comment_count(screen(comment=True), 'One', 'Test comment'), 1)


class RecoveryTests(unittest.TestCase):
    def test_stale_comment_flag_on_post_insights_delegates_to_home_recovery(self):
        phone = reel_comments.CommentPhone('adb', 'PHONE')
        phone.comment_open = True
        insights = node('Post insights')
        phone.window = mock.Mock(return_value=insights)
        phone.back = mock.Mock()
        with mock.patch.object(reels.ReelPhone, 'recover', return_value=True) as recover:
            self.assertTrue(phone.recover())
        self.assertFalse(phone.comment_open)
        recover.assert_called_once_with()
        phone.back.assert_not_called()

    def test_comment_read_error_retries_without_blind_back(self):
        phone = reel_comments.CommentPhone('adb', 'PHONE')
        phone.comment_open = True
        phone.window = mock.Mock(side_effect=[RuntimeError('UI busy'), node('Post insights')])
        phone.back = mock.Mock()
        with mock.patch.object(reels.ReelPhone, 'recover', return_value=True), mock.patch('reel_comments.time.sleep'):
            self.assertTrue(phone.recover())
        self.assertFalse(phone.comment_open)
        phone.back.assert_not_called()

class CommentBatchTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.video = Path(directory.name) / 'video.mp4'
        self.video.write_bytes(b'test')
        self.request = dict(video=str(self.video), caption='Test caption', comment='Test comment',
                            pages=[page(), page('Two')])
        self.phone = mock.Mock(spec=reel_comments.CommentPhone)
        self.phone.share_attempted = False
        self.phone.comment_attempted = False
        self.phone.load_pages.return_value = self.request['pages']
        self.phone.published_snapshot.return_value = set()
        self.phone.verify_published.return_value = ('Test caption', 'date')
        self.phone.recover.return_value = True
        self.phone.submit.side_effect = lambda: setattr(self.phone, 'share_attempted', True)
        self.stopped = threading.Event()
        self.events = []

    def run_batch(self, **kwargs):
        with mock.patch('reels.media.copy_file') as copy, mock.patch('sys.stdout', new_callable=io.StringIO):
            result = reels.publish_batch('adb', 'PHONE', self.request,
                lambda kind, **fields: self.events.append(dict(type=kind, **fields)),
                self.stopped, self.phone, status_event='douyin_status', results_key='douyin_results', **kwargs)
        copy.assert_called_once()
        return result

    def test_one_comment_per_verified_reel(self):
        result = self.run_batch()
        self.assertTrue(result['ok'])
        self.assertEqual(self.phone.add_comment.call_count, 2)
        self.assertTrue(all(row['comment_status'] == 'Posted' for row in result['douyin_results']))
        self.assertEqual(self.phone.add_comment.call_args.args[1], ('Test caption', 'date'))
        progress = [event for event in self.events if event['type'] == 'progress']
        posting = next(event for event in progress if 'comment: Posting' in event['message'])
        self.assertEqual(posting['current'], 0)
        self.assertEqual(progress[-1]['current'], 2)

    def test_auto_comment_generated_after_verified_publish_and_persisted(self):
        self.request['comment'] = ''
        generated = []

        def generate(page):
            self.assertEqual(self.phone.verify_published.call_count, len(generated) + 1)
            text = f'https://short.dudutools.store/{len(generated)}'
            generated.append(text)
            return text

        result = self.run_batch(comment_factory=generate, prepared=True)
        self.assertTrue(result['ok'])
        self.phone.prepare.assert_not_called()
        self.phone.load_pages.assert_not_called()
        self.assertEqual([row['generated_comment'] for row in result['douyin_results']], generated)
        self.assertEqual([call.args[2] for call in self.phone.add_comment.call_args_list], generated)

    def test_auto_generation_failure_leaves_reel_published_and_continues(self):
        self.request['comment'] = ''
        generate = mock.Mock(side_effect=[RuntimeError('generator failed'), 'https://short.dudutools.store/fresh'])
        result = self.run_batch(comment_factory=generate)
        self.assertEqual([row['status'] for row in result['douyin_results']], ['Published', 'Published'])
        self.assertEqual([row['comment_status'] for row in result['douyin_results']], ['Failed', 'Posted'])
        self.phone.add_comment.assert_called_once()

    def test_comment_failure_preserves_published_and_continues_after_recovery(self):
        self.phone.add_comment.side_effect = [RuntimeError('unsupported'), None]
        result = self.run_batch()
        self.assertFalse(result['ok'])
        self.assertEqual([row['status'] for row in result['douyin_results']], ['Published', 'Published'])
        self.assertEqual([row['comment_status'] for row in result['douyin_results']], ['Failed', 'Posted'])
        self.assertTrue(any(event['type'] == 'log' and 'Comment Failed: unsupported' in event['message']
                            for event in self.events))

    def test_uncertain_comment_not_retried_and_does_not_stop_safe_batch(self):
        def fail_after_send(*args):
            self.phone.comment_attempted = True
            raise RuntimeError('timed out')
        self.phone.add_comment.side_effect = fail_after_send
        result = self.run_batch()
        self.assertEqual([row['comment_status'] for row in result['douyin_results']], ['Unknown', 'Unknown'])
        self.assertEqual(self.phone.submit.call_count, 2)
        self.assertEqual(self.phone.add_comment.call_count, 2)

    def test_failed_recovery_skips_remaining_pages(self):
        self.phone.add_comment.side_effect = RuntimeError('unsupported')
        self.phone.recover.return_value = False
        result = self.run_batch()
        self.assertEqual([row['status'] for row in result['douyin_results']], ['Published', 'Skipped'])
        self.phone.submit.assert_called_once()

    def test_empty_comment_skips_comment_automation(self):
        self.request['comment'] = ''
        self.assertTrue(self.run_batch()['ok'])
        self.phone.add_comment.assert_not_called()

    def test_stop_after_reel_publish_skips_comment(self):
        self.phone.verify_published.side_effect = lambda *args: self.stopped.set()
        result = self.run_batch()
        self.assertEqual([row['status'] for row in result['douyin_results']], ['Published', 'Skipped'])
        self.phone.add_comment.assert_not_called()
        self.assertTrue(all(row['comment_status'] == 'Skipped' for row in result['douyin_results']))

    def test_stop_after_comment_send_still_verifies_before_next_page(self):
        self.phone.add_comment.side_effect = lambda *args: self.stopped.set()
        result = self.run_batch()
        self.assertEqual([row['status'] for row in result['douyin_results']], ['Published', 'Skipped'])
        self.assertEqual(result['douyin_results'][0]['comment_status'], 'Posted')
        self.assertTrue(result['cancelled'])

    def test_uncertain_comment_during_stop_is_not_plain_cancellation(self):
        def uncertain(*args):
            self.phone.comment_attempted = True
            self.stopped.set()
            raise RuntimeError('unverified send')
        self.phone.add_comment.side_effect = uncertain
        result = self.run_batch()
        self.assertEqual(result['douyin_results'][0]['comment_status'], 'Unknown')
        self.assertFalse(result['cancelled'])

    def test_unverified_reel_never_receives_comment(self):
        self.phone.verify_published.side_effect = RuntimeError('unknown publication')
        result = self.run_batch()
        self.assertEqual([row['status'] for row in result['douyin_results']], ['Unknown', 'Skipped'])
        self.phone.add_comment.assert_not_called()


if __name__ == '__main__':
    unittest.main()
