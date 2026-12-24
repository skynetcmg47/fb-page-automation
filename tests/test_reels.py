from datetime import datetime
import io
import itertools
import json
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
import xml.etree.ElementTree as ElementTree

import android_tools
import copy_media
import reels
from reel_ocr import preview_next_point


def node(text='', description='', children=(), rectangle='[0,0][1440,2960]', press=False, **attributes):
    values = {'text': text, 'content-desc': description, 'bounds': rectangle,
              'package': reels.PACKAGE, 'enabled': 'true', 'clickable': 'true' if press else 'false',
              'class': 'android.view.ViewGroup'}
    values.update(attributes)
    element = ElementTree.Element('node', values)
    element.extend(children)
    return element


def screen(*children):
    window = ElementTree.Element('hierarchy')
    window.append(node(children=children))
    return window


def row(name):
    return node(children=[node(children=[node(name), node('Facebook Page')])], press=True)


def listing(*entries):
    children = [node(label, rectangle='[56,494][1384,575]') if kind == 'group' else row(label)
                for kind, label in entries]
    return screen(node(children=children, scrollable='true'),
                  node('Search for accounts and profiles', rectangle='[186,377][1310,448]'))


def page(name='One', group='Business'):
    return {'name': name, 'group': group, 'key': reels.page_key(group, name), 'ambiguous': False}


class ValidationTests(unittest.TestCase):
    def test_caption_requires_nonempty_printable_ascii(self):
        for value in (None, '', '  ', 'line\nbreak', '\t', '\x7f', '\u00e9', '\U0001f600'):
            with self.subTest(value=value), self.assertRaises(RuntimeError):
                reels.validate_caption(value)
        self.assertEqual(reels.validate_caption('  100% real; "hello" & it\'s %s!  '),
                         '  100% real; "hello" & it\'s %s!  ')

    def test_video_requires_existing_nonempty_supported_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'clip.mp4'
            for value in ('', str(path)):
                with self.assertRaises(RuntimeError):
                    reels.validate_video(value)
            path.touch()
            with self.assertRaisesRegex(RuntimeError, 'empty'):
                reels.validate_video(str(path))
            path.write_bytes(b'video')
            self.assertEqual(reels.validate_video(str(path)), path.resolve())
            other = path.with_suffix('.txt')
            other.write_bytes(b'not video')
            with self.assertRaises(RuntimeError):
                reels.validate_video(str(other))

    def test_pages_require_group_and_name_and_reject_duplicates(self):
        for values in ([], None, [{}], [page(), page()], [dict(page(), ambiguous=True)]):
            with self.subTest(values=values), self.assertRaises(RuntimeError):
                reels.validate_pages(values)
        self.assertEqual(len(reels.validate_pages([page(), page(group='Your Account')])), 2)

    def test_page_key_cannot_collide_on_delimiters(self):
        self.assertNotEqual(reels.page_key('a / b', 'c'), reels.page_key('a', 'b / c'))


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.phone = reels.ReelPhone('adb', 'PHONE')

    def test_home_accepts_singular_and_plural_follower_labels_without_navigation(self):
        for label in ('Facebook follower', 'Facebook followers'):
            with self.subTest(label=label):
                window = screen(node('Home'), node('Edit profile'), node(label))
                self.phone.window = mock.Mock(return_value=window)
                self.phone.press = mock.Mock()
                self.phone.back = mock.Mock()
                self.assertTrue(self.phone.is_home(window))
                self.assertIs(self.phone.home(), window)
                self.phone.press.assert_not_called()
                self.phone.back.assert_not_called()

    def test_home_requires_profile_and_exact_facebook_follower_label(self):
        for window in (screen(node('Home'), node('Edit profile')),
                       screen(node('Home'), node('Facebook follower')),
                       screen(node('Edit profile'), node('Instagram followers')),
                       screen(node('Edit profile'), node('Facebook followers unavailable'))):
            with self.subTest(window=ElementTree.tostring(window)):
                self.assertFalse(self.phone.is_home(window))

    def test_parse_group_and_clickable_parent(self):
        window = listing(('group', 'Business'), ('page', 'One'))
        entries = reels.switcher_entries(window)
        self.assertEqual([token for token, control in entries], [('group', 'Business'), ('page', 'One')])
        self.assertEqual(entries[1][1].get('clickable'), 'true')

    def test_notification_badge_descendants_are_not_page_names(self):
        content = node(children=[node(children=[node('1')]), node('One'), node('Facebook Page')])
        window = screen(node(children=[node('Business'), node(children=[content], press=True)], scrollable='true'))
        self.assertEqual([token for token, control in reels.switcher_entries(window)],
                         [('group', 'Business'), ('page', 'One')])

    def test_direct_badge_is_distinguished_by_name_column(self):
        content = node(children=[node('1', rectangle='[90,610][120,640]'),
            node('One', rectangle='[308,630][673,699]'),
            node('Facebook Page', rectangle='[308,699][646,759]')])
        window = screen(node(children=[node('Business'), node(children=[content], press=True)], scrollable='true'))
        self.assertEqual([token for token, control in reels.switcher_entries(window)],
                         [('group', 'Business'), ('page', 'One')])

    def test_clipped_name_does_not_fall_back_to_notification_badge(self):
        content = node(children=[node(children=[node('1')]), node('Facebook Page')])
        window = screen(node(children=[node('Business'), node(children=[content], press=True)], scrollable='true'))
        self.assertEqual([token for token, control in reels.switcher_entries(window)], [('group', 'Business')])

    def test_direct_badge_without_name_is_not_a_page(self):
        content = node(children=[node('1', rectangle='[90,610][120,640]'),
            node('Facebook Page', rectangle='[308,699][646,759]')])
        window = screen(node(children=[node('Business'), node(children=[content], press=True)], scrollable='true'))
        self.assertEqual([token for token, control in reels.switcher_entries(window)], [('group', 'Business')])

    def test_switcher_uses_account_icon_bounds_not_full_header_center(self):
        icon = node(rectangle='[70,143][182,255]', **{'class': 'android.widget.ImageView'})
        header = node(children=[icon, node('Home', rectangle='[651,154][816,244]')],
                      rectangle='[0,108][1440,290]', press=True)
        self.phone.home = mock.Mock(return_value=screen(header))
        top = listing(('group', 'Business'), ('page', 'One'))
        self.phone.window = mock.Mock(return_value=top)
        self.phone.tap = mock.Mock()
        self.phone.scroll = mock.Mock()
        self.phone.open_switcher()
        self.phone.tap.assert_called_once_with(icon)

    def test_overlapping_scrolls_preserve_business_boundary_and_stop(self):
        first = listing(('group', 'Business'), ('page', 'One'), ('page', 'Two'))
        second = listing(('page', 'Two'), ('group', 'Your Account'), ('page', 'One'))
        self.phone.open_switcher = mock.Mock(return_value=first)
        self.phone.window = mock.Mock(side_effect=[second, second])
        self.phone.scroll = mock.Mock()
        windows = list(self.phone.walk_pages())
        pages = reels.pages_from_tokens(windows[-1][2])
        self.assertEqual([(item['group'], item['name']) for item in pages],
                         [('Business', 'One'), ('Business', 'Two'), ('Your Account', 'One')])
        self.assertEqual(self.phone.scroll.call_count, 2)

    def test_no_scroll_overlap_fails_instead_of_silently_losing_pages(self):
        with self.assertRaisesRegex(RuntimeError, 'lost overlap'):
            reels.merge_entries([('page', 'One')], [('page', 'Other')])

    def test_same_name_in_one_group_is_ambiguous(self):
        pages = reels.pages_from_tokens([('group', 'Business'), ('page', 'One'), ('page', 'One')])
        self.assertEqual(len(pages), 1)
        self.assertTrue(pages[0]['ambiguous'])
        with self.assertRaises(RuntimeError):
            reels.validate_pages(pages)

    def test_missing_group_does_not_assign_page_to_wrong_business(self):
        with self.assertRaisesRegex(RuntimeError, 'group'):
            reels.pages_from_tokens([('page', 'One')])

    def test_switch_uses_group_not_only_name(self):
        window = listing(('group', 'Other'), ('page', 'One'), ('group', 'Business'), ('page', 'One'))
        entries = reels.switcher_entries(window)
        self.phone.walk_pages = mock.Mock(return_value=iter([(window, entries, [token for token, control in entries], 0)]))
        self.phone.tap = mock.Mock()
        self.phone.home = mock.Mock(return_value=screen(node('One')))
        self.phone.wait_window = mock.Mock(return_value=self.phone.home.return_value)
        self.phone.switch_page(page())
        self.phone.tap.assert_called_once_with(entries[3][1])

    def test_switch_requires_home_name_verification(self):
        window = listing(('group', 'Business'), ('page', 'One'))
        entries = reels.switcher_entries(window)
        self.phone.walk_pages = mock.Mock(return_value=iter([(window, entries, [token for token, control in entries], 0)]))
        self.phone.tap = mock.Mock()
        self.phone.home = mock.Mock(return_value=screen(node('Different Page')))
        self.phone.wait_window = mock.Mock(return_value=self.phone.home.return_value)
        with self.assertRaisesRegex(RuntimeError, 'did not verify'):
            self.phone.switch_page(page())

    def test_unrelated_or_existing_composer_screen_is_not_dismissed(self):
        for window in (screen(node('New reel')), screen(node('Create reel'), node(description='Cancel')),
                       screen(node('Login'))):
            with self.subTest(window=ElementTree.tostring(window)):
                self.phone.window = mock.Mock(return_value=window)
                self.phone.back = mock.Mock()
                self.phone.press = mock.Mock()
                with self.assertRaises(RuntimeError):
                    self.phone.home()
                self.phone.back.assert_not_called()
                self.phone.press.assert_not_called()

    def test_missing_package_and_locked_phone_fail_before_launch(self):
        self.phone.shell = mock.Mock(return_value='')
        with self.assertRaisesRegex(RuntimeError, 'Install'):
            self.phone.prepare()
        self.phone.shell.side_effect = ['package:/app/base.apk', 'mWakefulness=Awake', 'deviceLocked=true']
        with self.assertRaisesRegex(RuntimeError, 'Unlock'):
            self.phone.prepare()
        self.assertFalse(any(call.args[0] == 'monkey' for call in self.phone.shell.call_args_list))


class ComposerTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch('reels.time.sleep')
        patcher.start()
        self.addCleanup(patcher.stop)
        self.phone = reels.ReelPhone('adb', 'PHONE')
        self.phone.tap = mock.Mock()
        self.phone.press = mock.Mock()
        self.phone.shell = mock.Mock(return_value='mInputShown=false')
        self.phone.home = mock.Mock(return_value=screen(node('One'), node('Reel')))

    def composer_windows(self, video_count=1, instagram_enabled='false', caption='Test caption'):
        gallery = screen(node(description='Select album, Gallery', press=True,
                              **{'class': 'android.widget.Spinner'}))
        albums = screen(node(description='Select album, Gallery, selected', press=True),
                        node(description='Select album, BatchAlbum', press=True))
        videos = screen(node(description='Select album, BatchAlbum'),
                        *[node(description=f'Create reel with Video, item {index}', press=True)
                          for index in range(video_count)])
        editor = screen(node(description='Next', press=True))
        new = screen(node('New reel'), node(reels.CAPTION_HINT, press=True,
                                           **{'class': 'android.widget.AutoCompleteTextView'}))
        final = screen(node('New reel'), node(caption, **{'class': 'android.widget.AutoCompleteTextView'}),
                       node('Share to'), node('One'),
                       node('Instagram feed', enabled=instagram_enabled),
                       node(description='Publish now', press=True), node(description='Share reel', press=True))
        return [gallery, albums, videos, editor, new, final, final]

    def test_exact_single_video_from_dedicated_album_and_caption_verified_before_share(self):
        self.phone.window = mock.Mock(side_effect=self.composer_windows())
        self.phone.compose(page(), 'BatchAlbum', 'Test caption')
        self.assertFalse(self.phone.share_attempted)
        self.assertTrue(self.phone.owned_composer)
        self.assertEqual(self.phone.tap_target.get('content-desc'), 'Share reel')
        self.assertFalse(any(call.args[1] == 'Share reel' for call in self.phone.press.call_args_list))
        self.phone.press.assert_any_call(mock.ANY, 'Next')

    def test_multiple_videos_and_caption_mismatch_fail_before_submit(self):
        for options in ({'video_count': 2}, {'caption': 'Changed caption'}):
            with self.subTest(options=options):
                self.phone.window = mock.Mock(side_effect=self.composer_windows(**options))
                with self.assertRaises(RuntimeError):
                    self.phone.compose(page(), 'BatchAlbum', 'Test caption')
                self.assertFalse(self.phone.share_attempted)

    def test_enabled_instagram_is_not_crossposted(self):
        self.phone.window = mock.Mock(side_effect=self.composer_windows(instagram_enabled='true'))
        with self.assertRaisesRegex(RuntimeError, 'Instagram'):
            self.phone.compose(page(), 'BatchAlbum', 'Test caption')
        self.assertFalse(self.phone.share_attempted)

    def test_unreadable_editor_does_not_trigger_blind_taps(self):
        windows = self.composer_windows()[:3]
        self.phone.window = mock.Mock(side_effect=itertools.chain(windows, itertools.repeat(RuntimeError('could not get idle state'))))
        self.phone.activity = mock.Mock(return_value='other.activity')
        with self.assertRaisesRegex(RuntimeError, 'foreground'):
            self.phone.compose(page(), 'BatchAlbum', 'Test caption')
        self.assertFalse(self.phone.share_attempted)
        self.assertFalse(any(call.args[1] == 'Next' for call in self.phone.press.call_args_list))

    def test_known_reels_introduction_is_dismissed_before_gallery(self):
        windows = self.composer_windows()
        intro = screen(node('All video posts are now reels'), node('Got it', press=True))
        self.phone.window = mock.Mock(side_effect=[intro] + windows)
        with mock.patch('reels.time.sleep'):
            self.phone.compose(page(), 'BatchAlbum', 'Test caption')
        self.phone.press.assert_any_call(intro, 'Got it')
        self.assertFalse(self.phone.share_attempted)

    def test_previous_unsaved_reel_is_saved_before_introduction_and_gallery(self):
        previous = screen(node('Continue editing your last reel?'),
                          node('There were unsaved edits to your most recent reel.'),
                          node('SAVE AS DRAFT', press=True), node('DISCARD', press=True))
        intro = screen(node('All video posts are now reels'), node('Got it', press=True))
        self.phone.window = mock.Mock(side_effect=[previous, intro] + self.composer_windows())
        self.phone.compose(page(), 'BatchAlbum', 'Test caption')
        self.phone.press.assert_any_call(previous, 'SAVE AS DRAFT')
        self.assertFalse(any(call.args[1] in ('DISCARD', 'CONTINUE EDITING')
                             for call in self.phone.press.call_args_list))
        self.assertTrue(self.phone.owned_composer)
        self.assertFalse(self.phone.share_attempted)

    def test_previous_reel_without_save_option_is_not_discarded_or_claimed(self):
        previous = screen(node('Continue editing your last reel?'),
                          node('There were unsaved edits to your most recent reel.'),
                          node('DISCARD', press=True))
        self.phone.window = mock.Mock(return_value=previous)
        self.phone.home.return_value = screen(node('One'), node('Reel', press=True))
        self.phone.press = reels.ReelPhone.press.__get__(self.phone)
        with self.assertRaisesRegex(RuntimeError, 'SAVE AS DRAFT'):
            self.phone.compose(page(), 'BatchAlbum', 'Test caption')
        self.assertFalse(self.phone.owned_composer)
        self.assertFalse(self.phone.share_attempted)
        self.assertEqual(self.phone.tap.call_count, 1)

    def test_repeated_previous_reel_prompt_is_bounded_without_claiming_old_edits(self):
        previous = screen(node('Continue editing your last reel?'),
                          node('There were unsaved edits to your most recent reel.'),
                          node('SAVE AS DRAFT', press=True))
        self.phone.window = mock.Mock(return_value=previous)
        with mock.patch('reels.time.monotonic', side_effect=itertools.count(0, 5)), \
                self.assertRaisesRegex(RuntimeError, 'draft dialog did not close'):
            self.phone.compose(page(), 'BatchAlbum', 'Test caption')
        self.assertLess(self.phone.window.call_count, 10)
        self.phone.press.assert_any_call(previous, 'SAVE AS DRAFT')
        self.assertEqual(sum(call.args[1] == 'SAVE AS DRAFT' for call in self.phone.press.call_args_list), 1)
        self.assertFalse(self.phone.owned_composer)
        self.assertFalse(self.phone.share_attempted)

    def test_slow_draft_and_introduction_transitions_are_each_tapped_once(self):
        previous = screen(node('Continue editing your last reel?'),
                          node('There were unsaved edits to your most recent reel.'),
                          node('SAVE AS DRAFT', press=True))
        intro = screen(node('All video posts are now reels'), node('Got it', press=True))
        self.phone.window = mock.Mock(side_effect=[previous, previous, previous, intro, intro, intro]
                                       + self.composer_windows())
        self.phone.compose(page(), 'BatchAlbum', 'Test caption')
        labels = [call.args[1] for call in self.phone.press.call_args_list]
        self.assertEqual(labels.count('SAVE AS DRAFT'), 1)
        self.assertEqual(labels.count('Got it'), 1)
        self.assertTrue(self.phone.owned_composer)
        self.assertFalse(self.phone.share_attempted)

    def test_previous_reel_after_introduction_does_not_inherit_new_composer_ownership(self):
        intro = screen(node('All video posts are now reels'), node('Got it', press=True))
        previous = screen(node('Continue editing your last reel?'), node('DISCARD', press=True))
        self.phone.window = mock.Mock(side_effect=[intro, previous])
        with self.assertRaisesRegex(RuntimeError, 'unsaved edits'):
            self.phone.compose(page(), 'BatchAlbum', 'Test caption')
        self.assertFalse(self.phone.owned_composer)
        self.assertFalse(self.phone.share_attempted)

    def test_introduction_claims_new_composer_before_gallery_failure(self):
        intro = screen(node('All video posts are now reels'), node('Got it', press=True))
        self.phone.window = mock.Mock(return_value=intro)
        self.phone.wait_window = mock.Mock(side_effect=[intro] + [RuntimeError('gallery unavailable')] * 3)
        with self.assertRaisesRegex(RuntimeError, 'gallery unavailable'):
            self.phone.compose(page(), 'BatchAlbum', 'Test caption')
        self.assertTrue(self.phone.owned_composer)
        self.assertFalse(self.phone.share_attempted)

    def test_ignored_introduction_tap_is_retried_only_after_fresh_known_screen(self):
        intro = screen(node('All video posts are now reels'), node('Got it', press=True))
        self.phone.window = mock.Mock(side_effect=[intro] * 7 + self.composer_windows())
        with mock.patch('reels.time.monotonic', side_effect=itertools.count(0, 1)):
            self.phone.compose(page(), 'BatchAlbum', 'Test caption')
        self.assertEqual(sum(call.args[1] == 'Got it' for call in self.phone.press.call_args_list), 2)
        self.assertFalse(self.phone.share_attempted)

    def test_introduction_retry_does_not_tap_unknown_screen(self):
        intro = screen(node('All video posts are now reels'), node('Got it', press=True))
        self.phone.wait_window = mock.Mock(side_effect=[intro, RuntimeError('gallery unavailable')])
        self.phone.window = mock.Mock(return_value=screen(node('Other dialog'), node('Got it', press=True)))
        with self.assertRaisesRegex(RuntimeError, 'All video posts are now reels'):
            self.phone.compose(page(), 'BatchAlbum', 'Test caption')
        self.assertEqual(sum(call.args[1] == 'Got it' for call in self.phone.press.call_args_list), 1)
        self.assertFalse(self.phone.share_attempted)

    def test_album_scroll_uses_full_accessibility_labels_when_names_are_clipped(self):
        windows = self.composer_windows()
        albums = [screen(node(description='Select album, Gallery, selected', press=True),
                         node('AndroidToolsReel_', description=f'Select album, AndroidToolsReel_{index}',
                              press=True)) for index in range(2)]
        self.phone.window = mock.Mock(side_effect=windows[:1] + albums + windows[1:])
        self.phone.scroll = mock.Mock()
        self.phone.compose(page(), 'BatchAlbum', 'Test caption')
        self.assertEqual(self.phone.scroll.call_count, 2)
        self.assertFalse(self.phone.share_attempted)

    def test_album_menu_waits_for_options_before_scrolling(self):
        windows = self.composer_windows()
        self.phone.window = mock.Mock(side_effect=[windows[0]] * 3 + windows[1:])
        self.phone.scroll = mock.Mock()
        self.phone.compose(page(), 'BatchAlbum', 'Test caption')
        self.phone.scroll.assert_not_called()
        self.assertFalse(self.phone.share_attempted)

    def test_unopened_album_menu_does_not_scroll_underlying_gallery(self):
        self.phone.window = mock.Mock(return_value=self.composer_windows()[0])
        self.phone.scroll = mock.Mock()
        with mock.patch('reels.time.monotonic', side_effect=itertools.count(0, 5)), \
                self.assertRaisesRegex(RuntimeError, 'album list did not open'):
            self.phone.compose(page(), 'BatchAlbum', 'Test caption')
        self.phone.scroll.assert_not_called()
        self.assertFalse(self.phone.share_attempted)

    def test_already_open_album_menu_does_not_tap_first_option_as_selector(self):
        windows = self.composer_windows()
        self.phone.window = mock.Mock(side_effect=windows[1:])
        self.phone.compose(page(), 'BatchAlbum', 'Test caption')
        self.assertEqual(self.phone.tap.call_args_list[0].args[0].get('content-desc'), 'Select album, BatchAlbum')
        self.assertFalse(self.phone.share_attempted)

    def test_selected_target_album_is_recognized_by_full_label(self):
        windows = self.composer_windows()
        windows[1] = screen(node(description='Select album, BatchAlbum, selected', press=True),
                            node(description='Select album, Gallery', press=True))
        self.phone.window = mock.Mock(side_effect=windows)
        self.phone.compose(page(), 'BatchAlbum', 'Test caption')
        self.assertEqual(self.phone.tap.call_args_list[1].args[0].get('content-desc'),
                         'Select album, BatchAlbum, selected')
        self.assertFalse(self.phone.share_attempted)

    def test_changed_gallery_album_header_is_not_an_open_album_menu(self):
        gallery = self.composer_windows()[0]
        other = screen(node(description='Select album, OtherAlbum', press=True,
                            **{'class': 'android.widget.Spinner'}))
        self.phone.window = mock.Mock(side_effect=itertools.chain([gallery], itertools.repeat(other)))
        self.phone.scroll = mock.Mock()
        with mock.patch('reels.time.monotonic', side_effect=itertools.count(0, 5)), \
                self.assertRaisesRegex(RuntimeError, 'album list did not open'):
            self.phone.compose(page(), 'BatchAlbum', 'Test caption')
        self.phone.scroll.assert_not_called()
        self.assertFalse(self.phone.share_attempted)

    def test_album_scroll_stops_when_full_labels_do_not_change(self):
        gallery = self.composer_windows()[0]
        albums = screen(node(description='Select album, Gallery, selected', press=True),
                        node('OtherAlbum', description='Select album, OtherAlbum', press=True))
        self.phone.window = mock.Mock(side_effect=[gallery, albums, albums])
        self.phone.scroll = mock.Mock()
        with self.assertRaisesRegex(RuntimeError, 'album is not visible'):
            self.phone.compose(page(), 'BatchAlbum', 'Test caption')
        self.phone.scroll.assert_called_once()
        self.assertFalse(self.phone.share_attempted)

    def test_ascii_shell_quoting_and_literal_percent_s_preserve_caption(self):
        caption = '100% real %s; "hello" & it\'s $(touch bad) \\ end'
        self.phone.shell = reels.ReelPhone('adb', 'PHONE').shell
        with mock.patch('start_proxy.adb_run', return_value='') as run:
            self.phone.enter_caption(caption)
        reconstructed = ''
        for call in run.call_args_list:
            command = shlex.split(call.args[-1])
            self.assertEqual(command[:2], ['input', 'text'])
            reconstructed += command[2].replace('%s', ' ')
            self.assertEqual(call.args[:4], ('adb', '-s', 'PHONE', 'shell'))
        self.assertEqual(reconstructed, caption)

    def test_submission_marks_uncertain_before_adb_command(self):
        self.phone.tap_target = node(description='Share reel', press=True)
        self.phone.device_time = mock.Mock(return_value=datetime(2026, 12, 17, 5, 22))
        self.phone.tap.side_effect = subprocess.TimeoutExpired('adb', 15)
        with self.assertRaises(subprocess.TimeoutExpired):
            self.phone.submit()
        self.assertTrue(self.phone.share_attempted)
        self.phone.tap.assert_called_once()


class VerificationTests(unittest.TestCase):
    def published_list(self, *children):
        return screen(node('Content'), node('Reels'),
                      node('Published', rectangle='[112,545][365,615]'),
                      *children,
                      node(children=[node('Home')], press=True,
                           rectangle='[56,2736][262,2890]'))

    def empty_list(self, label='No reels to show yet'):
        create = node(children=[node('Create reel')], press=True,
                      rectangle='[525,1860][915,2014]')
        return self.published_list(node(label), create)

    def test_new_page_empty_list_does_not_open_create_reel_during_snapshot(self):
        phone = reels.ReelPhone('adb', 'PHONE')
        phone.published_screen = mock.Mock(return_value=self.empty_list())
        phone.home = mock.Mock()
        phone.tap = mock.Mock()
        phone.reel_identity = mock.Mock(side_effect=RuntimeError('Not Reel insights'))
        self.assertEqual(phone.published_snapshot(), set())
        phone.tap.assert_not_called()
        phone.reel_identity.assert_not_called()

    def test_known_empty_states_have_no_reel_cards_even_with_create_button(self):
        phone = reels.ReelPhone('adb', 'PHONE')
        for label in ('No reels yet', 'No published reels', 'No content yet',
                      'No reels', 'No reels to show', 'No reels to show yet'):
            with self.subTest(label=label):
                window = self.empty_list(label)
                self.assertEqual(phone.reel_cards(window), [])
                phone.published_screen = mock.Mock(return_value=window)
                phone.home = mock.Mock()
                self.assertEqual(phone.published_snapshot(), set())

    def test_create_reel_action_is_not_a_card_without_empty_state_label(self):
        phone = reels.ReelPhone('adb', 'PHONE')
        create = node(children=[node('Create reel')], press=True,
                      rectangle='[525,1860][915,2014]')
        card = node(press=True, rectangle='[28,700][700,1400]')
        self.assertEqual(phone.reel_cards(self.published_list(create, card)), [card])

    def test_unrecognized_empty_or_loading_list_still_fails_without_tapping(self):
        phone = reels.ReelPhone('adb', 'PHONE')
        phone.published_screen = mock.Mock(return_value=self.published_list(node('Loading')))
        phone.tap = mock.Mock()
        with self.assertRaisesRegex(RuntimeError, 'Cannot distinguish empty Reels list'):
            phone.published_snapshot()
        phone.tap.assert_not_called()

    def test_existing_page_snapshot_still_reads_real_reel_cards(self):
        phone = reels.ReelPhone('adb', 'PHONE')
        card = node(press=True, rectangle='[28,700][700,1400]')
        phone.published_screen = mock.Mock(return_value=self.published_list(card))
        identity = ('Existing caption', 'Reel timestamp')
        phone.reel_identity = mock.Mock(return_value=identity)
        phone.tap = mock.Mock()
        phone.press = mock.Mock()
        phone.window = mock.Mock(return_value=screen(node('Reel insights')))
        phone.home = mock.Mock()
        self.assertEqual(phone.published_snapshot(), {identity})
        phone.tap.assert_called_once_with(card)
        phone.reel_identity.assert_called_once_with()
        phone.home.assert_called_once_with()

    def test_first_publication_waits_for_real_card_without_tapping_empty_action(self):
        phone = reels.ReelPhone('adb', 'PHONE')
        card = node(press=True, rectangle='[28,700][700,1400]')
        phone.window = mock.Mock(return_value=screen(node('Content')))
        phone.published_screen = mock.Mock(side_effect=[self.empty_list(), self.published_list(card)])
        phone.submitted_at = datetime(2026, 12, 17, 5, 22)
        phone.device_time = mock.Mock(return_value=datetime(2026, 12, 17, 5, 24))
        identity = ('Caption', 'Reel \u00b7 Thu Dec 17, 5:22am')
        phone.reel_identity = mock.Mock(return_value=identity)
        phone.tap = mock.Mock()
        phone.submit = mock.Mock()
        with mock.patch('reels.time.monotonic', side_effect=itertools.count(0, 0.1)), mock.patch('reels.time.sleep'):
            self.assertEqual(phone.verify_published('Caption', set(), timeout=2), identity)
        phone.tap.assert_called_once_with(card)
        phone.submit.assert_not_called()
        self.assertIsNone(phone.deadline)

    def test_identity_skips_reel_insights_header_and_reads_timestamp_row(self):
        phone = reels.ReelPhone('adb', 'PHONE')
        timestamp = 'Reel \u00b7 Wed Dec 16, 5:30am'
        phone.window = mock.Mock(return_value=screen(node('Reel insights'),
                                 node(children=[node('See more below'), node(timestamp)], press=True)))
        self.assertEqual(phone.reel_identity(), ('See more below', timestamp))

    def test_post_insights_reel_identity_waits_for_loaded_screen(self):
        phone = reels.ReelPhone('adb', 'PHONE')
        timestamp = 'Reel \u00b7 Wed Dec 16, 5:30am'
        insights = screen(node('Post insights'),
                          node(children=[node('Existing caption'), node(timestamp)], press=True))
        phone.window = mock.Mock(side_effect=[screen(node('Content')), insights])
        with mock.patch('reels.time.sleep'):
            self.assertEqual(phone.reel_identity(), ('Existing caption', timestamp))

    def test_post_insights_without_reel_timestamp_cannot_verify_publication(self):
        phone = reels.ReelPhone('adb', 'PHONE')
        phone.window = mock.Mock(return_value=screen(node('Post insights'),
            node(children=[node('Existing caption'), node('Post Wed Dec 16, 5:30am')], press=True)))
        with self.assertRaisesRegex(RuntimeError, 'published Reel timestamp'):
            phone.reel_identity()

    def test_published_screen_exits_post_insights_before_reading_reels(self):
        phone = reels.ReelPhone('adb', 'PHONE')
        insights = screen(node('Post insights'), node('Back', press=True))
        content = screen(node('Content'), node('Reels', press=True))
        published = self.empty_list()
        phone.window = mock.Mock(side_effect=[insights, content, published])
        phone.press = mock.Mock()
        self.assertIs(phone.published_screen(), published)
        self.assertEqual(phone.press.call_args_list, [mock.call(insights, 'Back'), mock.call(content, 'Reels')])

    def test_matching_old_caption_does_not_prove_success(self):
        start = datetime(2026, 12, 17, 5, 22, 13)
        end = datetime(2026, 12, 17, 5, 24)
        identity = ('Caption', 'Reel \u00b7 Thu Dec 17, 5:22am')
        self.assertTrue(reels.recent_publication(identity, set(), 'Caption', start, end))
        self.assertFalse(reels.recent_publication(identity, {identity}, 'Caption', start, end))
        self.assertFalse(reels.recent_publication(identity, set(), 'Other', start, end))
        self.assertFalse(reels.recent_publication(('Caption', 'Reel \u00b7 Wed Dec 16, 5:22am'),
                                                set(), 'Caption', start, end))
        self.assertFalse(reels.recent_publication(('Caption', 'unsupported timestamp'), set(), 'Caption', start, end))

    def test_new_year_publication_is_supported(self):
        self.assertTrue(reels.recent_publication(('Caption', 'Reel \u00b7 Fri Jan 1, 12:00am'), set(), 'Caption',
                                                datetime(2026, 12, 31, 23, 59), datetime(2027, 1, 1, 0, 1)))

    def test_delayed_list_and_transient_read_errors_are_polled_without_resubmission(self):
        phone = reels.ReelPhone('adb', 'PHONE')
        phone.submitted_at = datetime(2026, 12, 17, 5, 22)
        phone.device_time = mock.Mock(return_value=datetime(2026, 12, 17, 5, 24))
        phone.window = mock.Mock(return_value=screen(node('Content')))
        phone.published_screen = mock.Mock(side_effect=[RuntimeError('loading'), screen(), screen()])
        phone.reel_cards = mock.Mock(return_value=[node(press=True)])
        old = ('Caption', 'Reel \u00b7 Wed Dec 16, 5:22am')
        new = ('Caption', 'Reel \u00b7 Thu Dec 17, 5:22am')
        phone.reel_identity = mock.Mock(side_effect=[old, new])
        phone.tap = mock.Mock()
        phone.press = mock.Mock()
        phone.submit = mock.Mock()
        with mock.patch('reels.time.monotonic', side_effect=itertools.count(0, 0.1)), mock.patch('reels.time.sleep'):
            self.assertEqual(phone.verify_published('Caption', {old}, timeout=2), new)
        phone.submit.assert_not_called()
        self.assertIsNone(phone.deadline)


class PreviewOcrTests(unittest.TestCase):
    def toolbar(self):
        return {'width': 1000, 'height': 2000,
                'words': [{'text': label, 'left': 50 + index * 160, 'top': 1900, 'width': 60, 'height': 30}
                          for index, label in enumerate(('Audio', 'Edit', 'Effects', 'Text', 'Stickers', 'Next'))]}

    def test_next_requires_all_six_toolbar_anchors_in_order(self):
        self.assertEqual(preview_next_point(self.toolbar()), (880, 1915))
        for change in ('missing', 'duplicate', 'misplaced', 'wrong_order'):
            with self.subTest(change=change):
                result = self.toolbar()
                if change == 'missing':
                    result['words'].pop(0)
                elif change == 'duplicate':
                    result['words'].append(dict(result['words'][-1]))
                elif change == 'misplaced':
                    result['words'][-1]['top'] = 100
                else:
                    result['words'][0]['left'] = 900
                with self.assertRaises(RuntimeError):
                    preview_next_point(result)

    def test_ocr_tap_requires_same_known_editor_before_and_after_recognition(self):
        phone = reels.ReelPhone('adb', 'PHONE')
        phone.window = mock.Mock(side_effect=RuntimeError('idle state'))
        phone.activity = mock.Mock(return_value=reels.EDITOR_ACTIVITY)
        phone.shell = mock.Mock()
        with mock.patch('reels.read_preview', return_value=(880, 1915)), mock.patch('reels.time.sleep'):
            phone.advance_editor()
        phone.shell.assert_called_once_with('input', 'tap', '880', '1915')
        self.assertFalse(phone.share_attempted)
        phone.shell.reset_mock()
        phone.activity.side_effect = [reels.EDITOR_ACTIVITY, 'other.activity']
        with mock.patch('reels.read_preview', return_value=(880, 1915)), self.assertRaisesRegex(RuntimeError, 'changed'):
            phone.advance_editor()
        phone.shell.assert_not_called()

    def test_wrong_activity_or_failed_ocr_never_taps(self):
        phone = reels.ReelPhone('adb', 'PHONE')
        phone.window = mock.Mock(side_effect=RuntimeError('idle state'))
        phone.shell = mock.Mock()
        phone.activity = mock.Mock(return_value='other.activity')
        with mock.patch('reels.read_preview') as read, self.assertRaisesRegex(RuntimeError, 'foreground'):
            phone.advance_editor()
        read.assert_not_called()
        phone.activity.return_value = reels.EDITOR_ACTIVITY
        with mock.patch('reels.read_preview', side_effect=RuntimeError('OCR failed')), self.assertRaisesRegex(RuntimeError, 'OCR'):
            phone.advance_editor()
        phone.shell.assert_not_called()

    def test_unreadable_owned_preview_can_back_out_but_existing_preview_is_kept(self):
        phone = reels.ReelPhone('adb', 'PHONE')
        home = screen(node('Edit profile'), node('Facebook followers'))
        phone.window = mock.Mock(side_effect=[RuntimeError('idle state'), home])
        phone.activity = mock.Mock(return_value=reels.EDITOR_ACTIVITY)
        phone.back = mock.Mock()
        phone.owned_composer = True
        self.assertTrue(phone.recover())
        phone.back.assert_called_once()
        phone.owned_composer = False
        phone.window = mock.Mock(side_effect=RuntimeError('idle state'))
        phone.back.reset_mock()
        self.assertFalse(phone.recover())
        phone.back.assert_not_called()

    def test_timeout_clears_deadline_and_never_submits(self):
        phone = reels.ReelPhone('adb', 'PHONE')
        phone.window = mock.Mock(side_effect=RuntimeError('device disconnected'))
        phone.submit = mock.Mock()
        with mock.patch('reels.time.monotonic', side_effect=itertools.count(0, 0.1)), mock.patch('reels.time.sleep'):
            with self.assertRaisesRegex(RuntimeError, 'not verified'):
                phone.verify_published('Caption', set(), timeout=1)
        phone.submit.assert_not_called()
        self.assertIsNone(phone.deadline)


class RecoveryTests(unittest.TestCase):
    def test_home_accepts_both_insights_titles(self):
        for title in ('Reel insights', 'Post insights'):
            with self.subTest(title=title):
                phone = reels.ReelPhone('adb', 'PHONE')
                insights = screen(node(title), node('Back', press=True))
                home = screen(node('Edit profile'), node('Facebook followers'))
                phone.window = mock.Mock(side_effect=[insights, home])
                phone.press = mock.Mock()
                self.assertIs(phone.home(), home)
                phone.press.assert_called_once_with(insights, 'Back')

    def test_post_submit_recovery_leaves_post_insights_without_resubmitting(self):
        phone = reels.ReelPhone('adb', 'PHONE')
        phone.share_attempted = True
        insights = screen(node('Post insights'), node('Back', press=True))
        home = screen(node('Edit profile'), node('Facebook followers'))
        phone.window = mock.Mock(side_effect=[insights, insights, home, home])
        phone.press = mock.Mock()
        phone.submit = mock.Mock()
        self.assertTrue(phone.recover())
        phone.press.assert_called_once_with(insights, 'Back')
        phone.submit.assert_not_called()
        self.assertEqual(phone.recovery_detail, '')

    def test_transient_unreadable_screen_is_retried_without_blind_back(self):
        phone = reels.ReelPhone('adb', 'PHONE')
        phone.share_attempted = True
        home = screen(node('Edit profile'), node('Facebook followers'))
        phone.window = mock.Mock(side_effect=[RuntimeError('UI busy'), home])
        phone.back = mock.Mock()
        phone.shell = mock.Mock()
        with mock.patch('reels.time.sleep'):
            self.assertTrue(phone.recover())
        phone.back.assert_not_called()
        phone.shell.assert_not_called()

    def test_persistent_unreadable_screen_preserves_failure_reason_without_navigation(self):
        phone = reels.ReelPhone('adb', 'PHONE', mock.Mock())
        phone.window = mock.Mock(side_effect=RuntimeError('ADB disconnected'))
        phone.back = mock.Mock()
        phone.shell = mock.Mock()
        with mock.patch('reels.time.sleep'):
            self.assertFalse(phone.recover())
        self.assertEqual(phone.window.call_count, 6)
        self.assertIn('ADB disconnected', phone.recovery_detail)
        phone.back.assert_not_called()
        phone.shell.assert_not_called()

    def test_unowned_composer_draft_is_not_discarded(self):
        phone = reels.ReelPhone('adb', 'PHONE')
        phone.window = mock.Mock(return_value=screen(node('New reel'), node('Cancel', press=True)))
        phone.press = mock.Mock()
        phone.back = mock.Mock()
        self.assertFalse(phone.recover())
        self.assertIn('Existing Reel composer', phone.recovery_detail)
        phone.press.assert_not_called()
        phone.back.assert_not_called()

class BatchTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.video = Path(directory.name) / 'video.mp4'
        self.video.write_bytes(b'test video')
        self.pages = [page('One'), page('Two')]
        self.request = {'video': str(self.video), 'caption': 'Test caption', 'pages': self.pages}
        self.events = []
        self.stopped = threading.Event()
        self.phone = mock.Mock(spec=reels.ReelPhone)
        self.phone.share_attempted = False
        self.phone.load_pages.return_value = self.pages
        self.phone.published_snapshot.return_value = set()
        self.phone.recover.return_value = True
        self.phone.submit.side_effect = self.submit
        patcher = mock.patch('reels.media.copy_file', return_value='/sdcard/Movies/Batch/video.mp4')
        self.copy = patcher.start()
        self.addCleanup(patcher.stop)

    def submit(self):
        self.phone.share_attempted = True

    def run_batch(self, **kwargs):
        with mock.patch('sys.stdout', new_callable=io.StringIO):
            return reels.publish_batch('adb', 'PHONE', self.request,
                                       lambda kind, **fields: self.events.append(dict(type=kind, **fields)),
                                       self.stopped, self.phone, **kwargs)

    def statuses(self, result):
        return [row['status'] for row in result['reel_results']]

    def test_one_import_reused_for_all_pages_in_order(self):
        result = self.run_batch()
        self.assertTrue(result['ok'])
        self.assertEqual(self.statuses(result), ['Published', 'Published'])
        self.copy.assert_called_once()
        self.assertTrue(self.copy.call_args.kwargs['destination_directory'].startswith('/sdcard/Movies/AndroidToolsReel_'))
        self.assertEqual([call.args[0]['name'] for call in self.phone.switch_page.call_args_list], ['One', 'Two'])
        self.assertEqual(self.phone.submit.call_count, 2)
        self.assertTrue(self.video.exists())

    def test_douyin_cleanup_runs_only_after_publication_verification(self):
        self.request['pages'] = self.pages[:1]
        order = []
        self.phone.verify_published.side_effect = lambda *args: order.append('verified')
        with mock.patch('remove_media.remove_reel_import', side_effect=lambda *args: order.append('cleanup') or 'Removed'):
            result = self.run_batch(cleanup_imported=True)
        self.assertTrue(result['ok'])
        self.assertEqual(order, ['verified', 'cleanup'])
        self.assertEqual(result['reel_results'][0]['cleanup_status'], 'Phone removed')

    def test_standard_reels_do_not_run_cleanup(self):
        with mock.patch('remove_media.remove_reel_import') as cleanup:
            self.assertTrue(self.run_batch()['ok'])
        cleanup.assert_not_called()

    def test_cleanup_refuses_shared_multi_page_video(self):
        with self.assertRaisesRegex(RuntimeError, 'exactly one Page'):
            self.run_batch(cleanup_imported=True)
        self.copy.assert_not_called()

    def test_unknown_publish_retains_media(self):
        self.request['pages'] = self.pages[:1]
        self.phone.verify_published.side_effect = RuntimeError('timeout')
        with mock.patch('remove_media.remove_reel_import') as cleanup:
            result = self.run_batch(cleanup_imported=True)
        cleanup.assert_not_called()
        self.assertEqual(result['reel_results'][0]['status'], 'Unknown')
        self.assertEqual(result['reel_results'][0]['cleanup_status'], 'Retained')

    def test_cleanup_failure_keeps_published_and_is_nonfatal_warning(self):
        self.request['pages'] = self.pages[:1]
        with mock.patch('remove_media.remove_reel_import', side_effect=RuntimeError('Permission denied')):
            result = self.run_batch(cleanup_imported=True)
        self.assertTrue(result['ok'])
        self.assertFalse(result['fatal'])
        self.assertEqual(result['reel_results'][0]['status'], 'Published')
        self.assertEqual(result['reel_results'][0]['cleanup_status'], 'Failed')
        self.assertIn('cleanup warning', result['message'])
        self.assertNotIn('queue stopped', result['message'])

    def test_stop_after_verified_publish_still_cleans(self):
        self.request['pages'] = self.pages[:1]
        self.request['comment'] = 'Test comment'
        self.phone.verify_published.side_effect = lambda *args: self.stopped.set()
        with mock.patch('remove_media.remove_reel_import', return_value='Removed') as cleanup:
            result = self.run_batch(cleanup_imported=True)
        cleanup.assert_called_once()
        self.assertEqual(result['reel_results'][0]['comment_status'], 'Skipped')

    def test_comment_failure_still_cleans_after_attempt(self):
        self.request['pages'] = self.pages[:1]
        self.request['comment'] = 'Test comment'
        self.phone = mock.Mock(spec=reels.ReelPhone)
        self.phone.load_pages.return_value = self.pages
        self.phone.recover.return_value = True
        self.phone.add_comment = mock.Mock()
        order = []
        def comment(*args):
            order.append('comment')
            raise RuntimeError('comment failed')
        self.phone.add_comment.side_effect = comment
        with mock.patch('remove_media.remove_reel_import', side_effect=lambda *args: order.append('cleanup') or 'Removed'):
            result = self.run_batch(cleanup_imported=True)
        self.assertEqual(order, ['comment', 'cleanup'])
        self.assertEqual(result['reel_results'][0]['status'], 'Published')
        self.assertEqual(result['reel_results'][0]['comment_status'], 'Failed')

    def test_cleanup_warning_does_not_override_user_stop(self):
        self.request['pages'] = self.pages[:1]
        self.phone.verify_published.side_effect = lambda *args: self.stopped.set()
        with mock.patch('remove_media.remove_reel_import', side_effect=RuntimeError('cleanup failed')):
            result = self.run_batch(cleanup_imported=True)
        self.assertTrue(result['cancelled'])
        self.assertFalse(result['fatal'])

    def test_cleanup_warning_does_not_hide_unrecoverable_phone(self):
        self.request['pages'] = self.pages[:1]
        self.request['comment'] = 'Test comment'
        self.phone.add_comment = mock.Mock()
        self.phone.recover.return_value = False
        with mock.patch('remove_media.remove_reel_import', side_effect=RuntimeError('cleanup failed')):
            result = self.run_batch(cleanup_imported=True)
        self.assertTrue(result['fatal'])
        self.assertEqual(result['reel_results'][0]['status'], 'Published')

    def test_safe_pre_submit_error_continues_only_after_recovery(self):
        self.phone.compose.side_effect = [RuntimeError('editor unreadable'), None]
        result = self.run_batch()
        self.assertEqual(self.statuses(result), ['Failed', 'Published'])
        self.phone.recover.assert_called_once()
        self.phone.submit.assert_called_once()

    def test_failed_recovery_skips_remaining_pages(self):
        self.phone.compose.side_effect = RuntimeError('unknown dialog')
        self.phone.recover.return_value = False
        result = self.run_batch()
        self.assertEqual(self.statuses(result), ['Failed', 'Skipped'])
        self.phone.submit.assert_not_called()

    def test_uncertain_submission_stops_without_retry_or_recovery(self):
        def timed_out():
            self.phone.share_attempted = True
            raise subprocess.TimeoutExpired('adb', 15)
        self.phone.submit.side_effect = timed_out
        result = self.run_batch()
        self.assertEqual(self.statuses(result), ['Unknown', 'Skipped'])
        self.phone.submit.assert_called_once()
        self.phone.recover.assert_not_called()
        self.assertIn('no automatic resubmission', result['message'])

    def test_unverified_publication_is_unknown_not_failed(self):
        self.phone.verify_published.side_effect = RuntimeError('verification timeout')
        result = self.run_batch()
        self.assertEqual(self.statuses(result), ['Unknown', 'Skipped'])
        self.phone.submit.assert_called_once()

    def test_stop_during_current_publish_verifies_then_skips_next(self):
        self.phone.verify_published.side_effect = lambda *arguments: self.stopped.set()
        result = self.run_batch()
        self.assertEqual(self.statuses(result), ['Published', 'Skipped'])
        self.phone.verify_published.assert_called_once()
        self.assertTrue(result['cancelled'])

    def test_stop_before_share_does_not_submit(self):
        self.phone.compose.side_effect = lambda *arguments: self.stopped.set()
        result = self.run_batch()
        self.assertEqual(self.statuses(result), ['Skipped', 'Skipped'])
        self.phone.submit.assert_not_called()
        self.phone.recover.assert_called_once()

    def test_invalid_or_removed_page_stops_before_import(self):
        self.phone.load_pages.return_value = [page('One')]
        result = self.run_batch()
        self.assertEqual(self.statuses(result), ['Skipped', 'Skipped'])
        self.copy.assert_not_called()

    def test_disconnect_before_import_marks_all_skipped(self):
        self.phone.prepare.side_effect = RuntimeError('device disconnected')
        result = self.run_batch()
        self.assertEqual(self.statuses(result), ['Skipped', 'Skipped'])
        self.copy.assert_not_called()

    def test_worker_routes_page_loading_to_selected_device(self):
        output = io.StringIO()
        request = {'action': 'reels_pages', 'adb': 'adb', 'serial': 'PHONE'}
        with mock.patch('android_tools.proxy.find_adb', return_value='adb'), \
                mock.patch('android_tools.proxy.select_device', return_value='PHONE'), \
                mock.patch('android_tools.reels.ReelPhone', return_value=self.phone):
            self.assertEqual(android_tools.run_worker(io.StringIO(json.dumps(request) + '\n'), output), 0)
        result = json.loads(output.getvalue().splitlines()[-1])
        self.assertEqual(result['pages'], self.pages)
        self.assertEqual(result['serial'], 'PHONE')

    def test_stop_protocol_ignores_invalid_commands(self):
        reels.read_stop_requests(io.StringIO('bad\n{}\n[]\n{"type":"stop_reels"}\n'), self.stopped)
        self.assertTrue(self.stopped.is_set())

    def test_stop_reader_allows_process_exit_while_stdin_remains_open(self):
        program = ('import sys,threading,time; from reels import read_stop_requests; '
                   'threading.Thread(target=read_stop_requests,args=(sys.stdin,threading.Event()),daemon=True).start(); '
                   'time.sleep(0.1); print("done")')
        with subprocess.Popen([sys.executable, '-c', program], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              **android_tools.proxy.hidden_process_options()) as process:
            try:
                self.assertEqual(process.wait(timeout=5), 0)
                self.assertEqual(process.stdout.read().strip(), b'done')
            finally:
                if process.poll() is None:
                    process.kill()


class MediaDestinationTests(unittest.TestCase):
    def test_optional_album_keeps_existing_copy_verification(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'video.mp4'
            path.write_bytes(b'video')
            with mock.patch('copy_media.device_shell', side_effect=['', '5', '']), \
                    mock.patch('copy_media.subprocess.run', return_value=mock.Mock(returncode=0, stdout='', stderr='')) as push, \
                    mock.patch('copy_media.verify_index') as verify:
                destination = copy_media.copy_file('adb', 'PHONE', path, 30,
                                                   destination_directory='/sdcard/Movies/AndroidToolsReel_test')
            self.assertTrue(destination.startswith('/sdcard/Movies/AndroidToolsReel_test/'))
            self.assertEqual(push.call_args.args[0][-1], destination)
            verify.assert_called_once_with('adb', 'PHONE', destination, 'video/media', 5, 30)

    def test_default_album_unchanged_and_unsafe_paths_rejected_before_copy(self):
        path = Path('video.mp4')
        self.assertTrue(copy_media.media_destination(path)[0].startswith('/sdcard/Movies/Imports/'))
        for directory in ('/sdcard/Movies/../DCIM', '/data/local/tmp', '/sdcard/Movies/a;bad'):
            with self.subTest(directory=directory), mock.patch('copy_media.subprocess.run') as push:
                with self.assertRaisesRegex(RuntimeError, 'destination'):
                    copy_media.copy_file('adb', 'PHONE', path, 30, destination_directory=directory)
                push.assert_not_called()


if __name__ == '__main__':
    unittest.main()
