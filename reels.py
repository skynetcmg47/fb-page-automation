from collections import Counter
from datetime import datetime
import io
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time
import uuid
import xml.etree.ElementTree as ElementTree

import copy_media as media
from start_proxy import Phone
from reel_ocr import read_preview

PACKAGE = 'com.facebook.pages.app'
EDITOR_ACTIVITY = PACKAGE + '/com.facebook.inspiration.activity.InspirationCameraActivity'
CAPTION_HINT = 'Describe your reel. You can also add hashtags or tag people.'
EMPTY_REEL_LABELS = ('No reels yet', 'No published reels', 'No content yet',
                     'No reels', 'No reels to show', 'No reels to show yet')
DEVICE_ERRORS = (OSError, RuntimeError, subprocess.SubprocessError)


def page_key(group, name):
    return json.dumps([group, name], ensure_ascii=True)


def validate_caption(value):
    if not isinstance(value, str) or not value.strip():
        raise RuntimeError('Enter a Reel title / caption.')
    if any(ord(character) < 32 or ord(character) > 126 for character in value):
        raise RuntimeError('Caption supports printable ASCII only; no Unicode, emoji, or newlines.')
    return value

def validate_comment(value):
    if not isinstance(value, str):
        raise RuntimeError('Comment must be text.')
    if any(ord(character) < 32 or ord(character) > 126 for character in value):
        raise RuntimeError('Comment supports printable ASCII only; no Unicode, emoji, or newlines.')
    return value if value.strip() else ''


def validate_video(value):
    if not isinstance(value, str) or not value:
        raise RuntimeError('Choose one video from this PC.')
    path = Path(value).resolve()
    if not path.is_file() or path.suffix.lower() not in media.VIDEO_EXTENSIONS:
        raise RuntimeError('Choose an existing supported video file.')
    if not path.stat().st_size:
        raise RuntimeError('Selected video is empty.')
    return path


def validate_pages(pages):
    if not isinstance(pages, list) or not pages:
        raise RuntimeError('Select at least one Page.')
    keys = set()
    result = []
    for page in pages:
        if not isinstance(page, dict) or not all(isinstance(page.get(field), str) and page[field]
                                                for field in ('group', 'name')):
            raise RuntimeError('Invalid Page selection. Load Pages again.')
        key = page_key(page['group'], page['name'])
        if key in keys or page.get('ambiguous'):
            raise RuntimeError('Ambiguous or repeated Page selection. Duplicate names cannot be published safely.')
        keys.add(key)
        result.append({'key': key, 'group': page['group'], 'name': page['name']})
    return result


def bounds(node):
    match = re.fullmatch(r'\[(\d+),(\d+)\]\[(\d+),(\d+)\]', node.get('bounds', ''))
    if not match:
        raise RuntimeError('Android control has invalid bounds.')
    rectangle = tuple(map(int, match.groups()))
    if rectangle[2] <= rectangle[0] or rectangle[3] <= rectangle[1]:
        raise RuntimeError('Android control is not visible.')
    return rectangle


def clickable(window, node):
    parents = {child: parent for parent in window.iter() for child in parent}
    while node is not None:
        if node.get('clickable') == 'true' and node.get('enabled') != 'false':
            return node
        node = parents.get(node)
    raise RuntimeError('Android control has no enabled clickable row.')


def switcher_entries(window, allow_static=False):
    lists = [node for node in window.iter('node') if (node.get('scrollable') == 'true' or
             (allow_static and node.get('class', '').endswith(('RecyclerView', 'ListView', 'ScrollView'))))
             and any(child.get('text') == 'Facebook Page' for child in node.iter('node'))]
    if not lists:
        raise RuntimeError('Page list is missing or empty. Check Business Suite login and Page access.')
    entries = []
    for row in lists[-1]:
        page = next((node for node in row.iter('node') if node.get('text') == 'Facebook Page'), None)
        if page is not None:
            parents = {child: parent for parent in row.iter() for child in parent}
            parent = parents.get(page)
            names = [node for node in parent if node.get('text') and node.get('text') != 'Facebook Page'
                     and bounds(node)[0] == bounds(page)[0]] if parent is not None else []
            if len(names) > 1:
                label_left, label_top, unused_right, unused_bottom = bounds(page)
                names = [node for node in names if bounds(node)[0] == label_left
                         and bounds(node)[3] <= label_top]
                if len(names) != 1:
                    raise RuntimeError('Cannot distinguish Page name from badges safely. Load Pages again.')
            if names:
                entries.append((('page', names[0].get('text')), clickable(window, page)))
        elif row.get('text') and row.get('class') != 'android.widget.EditText':
            entries.append((('group', row.get('text')), row))
    if not entries:
        raise RuntimeError('Cannot read Page rows on this Business Suite version.')
    return entries


def merge_entries(previous, current):
    if not previous:
        return list(current), 0
    overlap = next((size for size in range(min(len(previous), len(current)), 0, -1)
                    if previous[-size:] == current[:size]), 0)
    if not overlap:
        raise RuntimeError('Page list changed or scrolling lost overlap. Load Pages again.')
    start = len(previous) - overlap
    return previous + current[overlap:], start


def pages_from_tokens(tokens):
    group = None
    pages = []
    for kind, label in tokens:
        if kind == 'group':
            group = label
        else:
            if not group:
                raise RuntimeError('Cannot determine business/account group for Page.')
            pages.append({'key': page_key(group, label), 'group': group, 'name': label})
    counts = Counter(page['key'] for page in pages)
    unique = {}
    for page in pages:
        unique[page['key']] = dict(page, ambiguous=counts[page['key']] > 1)
    return list(unique.values())


def recent_publication(identity, before, caption, started, finished):
    if identity[0] != caption or identity in before:
        return False
    match = re.fullmatch(r'Reel\s+\S+\s+([A-Za-z]{3} [A-Za-z]{3} +\d{1,2}, +\d{1,2}:\d{2}[ap]m)', identity[1])
    if not match:
        return False
    for year in (started.year, started.year + 1):
        try:
            published = datetime.strptime(f'{year} {match.group(1)}', '%Y %a %b %d, %I:%M%p')
        except ValueError:
            continue
        if started.replace(second=0, microsecond=0) <= published <= finished:
            return True
    return False


class ReelPhone(Phone):
    def __init__(self, adb, serial, emit=None):
        super().__init__(adb, serial)
        self.emit = emit or (lambda *arguments, **fields: None)
        self.share_attempted = False
        self.owned_composer = False
        self.deadline = None
        self.recovery_detail = ''

    def run(self, *arguments, timeout=45):
        timeout = min(timeout, 15)
        if self.deadline is not None:
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError('Reel verification deadline reached.')
            timeout = min(timeout, remaining)
        return super().run(*arguments, timeout=timeout)

    def window(self, attempts=2):
        last_error = None
        for unused in range(attempts):
            path = '/data/local/tmp/android-reels-' + uuid.uuid4().hex + '.xml'
            try:
                output = self.shell('uiautomator', 'dump', '--compressed', path)
                if 'ERROR:' in output or 'Exception' in output:
                    raise RuntimeError(output)
                window = ElementTree.fromstring(self.shell('cat', path))
                if window.tag != 'hierarchy' or not any(node.get('package') == PACKAGE for node in window.iter('node')):
                    raise RuntimeError('Business Suite screen unavailable. Unlock phone and handle system prompts manually.')
                return window
            except (*DEVICE_ERRORS, ElementTree.ParseError) as error:
                last_error = error
            finally:
                try:
                    self.shell('rm', '-f', path)
                except DEVICE_ERRORS:
                    pass
        raise RuntimeError(f'Cannot read Business Suite UI: {last_error}') from last_error

    def activity(self):
        output = self.shell('dumpsys', 'activity', 'activities')
        match = re.search(r'(?:topResumedActivity|mResumedActivity)=ActivityRecord\{[^\n]*?\s(\S+/\S+)\s', output)
        if not match:
            raise RuntimeError('Cannot verify foreground activity for editor fallback.')
        return match.group(1)

    def advance_editor(self):
        try:
            window = self.window(attempts=1)
            if self.has(window, 'New reel'):
                return
            if self.has(window, 'Next'):
                self.press(window, 'Next')
                return
        except DEVICE_ERRORS:
            pass
        if self.activity() != EDITOR_ACTIVITY:
            raise RuntimeError('Expected Reel editor is not foreground. No fallback tap made.')
        self.emit('log', message='Reading animated editor toolbar with English OCR; Next only.')
        position_x, position_y = read_preview(self.adb, self.serial)
        if self.activity() != EDITOR_ACTIVITY:
            raise RuntimeError('Editor activity changed during OCR. No fallback tap made.')
        self.shell('input', 'tap', str(position_x), str(position_y))
        time.sleep(0.6)

    def label(self, window, text):
        node = self.find(window, text)
        if node is None:
            raise RuntimeError(f'Cannot find "{text}". Unsupported screen; keep Business Suite in English.')
        return node

    def press(self, window, text):
        self.tap(clickable(window, self.label(window, text)))

    def has(self, window, text):
        return self.find(window, text) is not None

    def is_insights(self, window):
        return any(self.has(window, label) for label in ('Reel insights', 'Post insights'))

    def wait_window(self, predicate, message, timeout=20):
        deadline = time.monotonic() + timeout
        last_error = ''
        while True:
            try:
                window = self.window()
                if predicate(window):
                    return window
            except DEVICE_ERRORS as error:
                last_error = str(error)
            if time.monotonic() >= deadline:
                raise RuntimeError(f'{message} {last_error}'.strip())
            time.sleep(0.5)

    def is_home(self, window):
        return self.has(window, 'Edit profile') and any(
            self.has(window, label) for label in ('Facebook follower', 'Facebook followers'))

    def home(self):
        for unused in range(5):
            window = self.window()
            if self.is_home(window):
                return window
            if self.has(window, 'New reel') or self.has(window, 'Create reel') and self.has(window, 'Cancel'):
                raise RuntimeError('Existing Reel composer is open. Close or save it manually before continuing.')
            if self.has(window, 'Search for accounts and profiles'):
                self.back()
            elif self.has(window, 'Not now') and self.has(window, 'Connect to Instagram'):
                self.press(window, 'Not now')
            elif self.has(window, 'Home') and self.has(window, 'Content'):
                self.press(window, 'Home')
            elif self.is_insights(window):
                self.press(window, 'Back')
            else:
                raise RuntimeError('Unsupported Business Suite screen. Open Home and retry; existing drafts are kept.')
        raise RuntimeError('Cannot return to Business Suite Home safely.')

    def prepare(self):
        if not self.shell('pm', 'path', PACKAGE).startswith('package:'):
            raise RuntimeError('Install Meta Business Suite on selected device first.')
        power = self.shell('dumpsys', 'power')
        trust = self.shell('dumpsys', 'trust')
        if 'mWakefulness=Asleep' in power or re.search(r'deviceLocked=true', trust):
            raise RuntimeError('Unlock selected phone before loading Pages or publishing.')
        self.shell('monkey', '-p', PACKAGE, '-c', 'android.intent.category.LAUNCHER', '1')
        time.sleep(1)
        return self.home()

    def scroll(self, window, forward):
        candidates = [node for node in window.iter('node') if node.get('scrollable') == 'true']
        if not candidates:
            raise RuntimeError('Page list cannot be scrolled safely.')
        left, top, right, bottom = bounds(candidates[-1])
        position = (left + 3 * right) // 4
        upper = top + (bottom - top) * 25 // 100
        lower = top + (bottom - top) * 70 // 100
        start, end = (lower, upper) if forward else (upper, lower)
        self.shell('input', 'swipe', str(position), str(start), str(position), str(end), '500')
        time.sleep(0.5)

    def open_switcher(self, align_top=True):
        window = self.home()
        home_nodes = [node for node in window.iter('node') if node.get('text') == 'Home']
        for node in home_nodes:
            row = clickable(window, node)
            if bounds(row)[1] < bounds(window[0])[3] // 5:
                icons = [child for child in row.iter('node')
                         if child.get('class') == 'android.widget.ImageView'
                         and bounds(child)[2] < bounds(node)[0]]
                if len(icons) != 1:
                    raise RuntimeError('Cannot identify account icon inside Home header.')
                self.tap(icons[0])
                self.wait_window(lambda view: self.has(view, 'Search for accounts and profiles') or
                                 (not align_top and any(node.get('class') in
                                                        ('android.widget.EditText', 'android.widget.AutoCompleteTextView')
                                                        for node in view.iter('node'))),
                                 'Page switcher did not open.')
                break
        else:
            raise RuntimeError('Cannot identify Page switcher on this Business Suite version.')
        if not align_top:
            return self.window()
        previous = None
        for unused in range(80):
            window = self.window()
            search = self.label(window, 'Search for accounts and profiles')
            entries = switcher_entries(window)
            signature = tuple(token for token, node in entries)
            if signature[0][0] == 'group' and bounds(entries[0][1])[1] > bounds(search)[3]:
                return window
            if signature == previous:
                raise RuntimeError('Cannot verify beginning of Page list without business/account header.')
            previous = signature
            self.scroll(window, False)
        raise RuntimeError('Page switcher did not reach top within 80 scrolls.')

    def walk_pages(self):
        window = self.open_switcher()
        tokens = []
        previous = None
        for unused in range(120):
            entries = switcher_entries(window)
            signature = [token for token, node in entries]
            if signature == previous:
                return
            tokens, start = merge_entries(tokens, signature)
            yield window, entries, tokens, start
            previous = signature
            self.scroll(window, True)
            window = self.window()
        raise RuntimeError('Page list exceeds 120 scrolls; list not considered complete.')

    def load_pages(self):
        tokens = []
        for window, entries, tokens, start in self.walk_pages():
            pass
        pages = pages_from_tokens(tokens)
        self.back()
        if not self.is_home(self.window()):
            raise RuntimeError('Page list read, but original Home screen could not be restored.')
        return pages

    def switch_page(self, page):
        for window, entries, tokens, start in self.walk_pages():
            group = None
            for kind, label in tokens[:start]:
                if kind == 'group':
                    group = label
            for (kind, label), node in entries:
                if kind == 'group':
                    group = label
                elif group == page['group'] and label == page['name']:
                    self.tap(node)
                    window = self.wait_window(self.is_home, 'Page switch did not reach Home.')
                    if not self.has(window, page['name']):
                        raise RuntimeError('Page switch did not verify expected Home name.')
                    return
        self.back()
        raise RuntimeError(f'Page no longer available: {page["group"]} / {page["name"]}')

    def published_screen(self, refresh=False):
        window = self.window()
        if self.has(window, 'Not now') and self.has(window, 'Connect to Instagram'):
            self.press(window, 'Not now')
            window = self.window()
        if self.is_insights(window):
            self.press(window, 'Back')
            window = self.window()
        if self.is_home(window):
            self.press(window, 'Posts & Stories')
            window = self.wait_window(lambda view: self.has(view, 'Reels') and self.has(view, 'Content'),
                                      'Content screen did not open.')
        self.label(window, 'Content')
        self.press(window, 'Reels')
        window = self.window()
        if not self.has(window, 'Published'):
            for label in ('Scheduled', 'Drafts'):
                if self.has(window, label):
                    self.press(window, label)
                    self.press(self.window(), 'Published')
                    break
            window = self.window()
        self.label(window, 'Published')
        if refresh:
            left, top, right, bottom = bounds(window[0])
            filter_bottom = bounds(self.label(window, 'Published'))[3]
            self.shell('input', 'swipe', str((left + right) // 2), str(filter_bottom + 100),
                       str((left + right) // 2), str(min(bottom - 300, filter_bottom + 800)), '500')
            time.sleep(1)
            window = self.window()
        return window

    def reel_cards(self, window):
        if any(self.has(window, label) for label in EMPTY_REEL_LABELS):
            return []
        left, top, right, bottom = bounds(window[0])
        filter_bottom = bounds(self.label(window, 'Published'))[3]
        navigation_top = bounds(clickable(window, self.label(window, 'Home')))[1]
        rectangles = {}
        for node in window.iter('node'):
            if node.get('clickable') != 'true' or node.get('text') or node.get('content-desc'):
                continue
            if self.has(node, 'Create reel'):
                continue
            card_left, card_top, card_right, card_bottom = bounds(node)
            if (card_top > filter_bottom and card_bottom < navigation_top
                    and 100 < card_right - card_left <= (right - left) // 2
                    and card_bottom - card_top > 150):
                rectangles[(card_top, card_left)] = node
        return [rectangles[key] for key in sorted(rectangles)][:6]

    def reel_identity(self):
        window = self.wait_window(self.is_insights, 'Reel/Post insights did not open.')
        date = next((node for node in window.iter('node')
                     if re.match(r'^Reel\s+\S+\s+[A-Za-z]{3}\s+[A-Za-z]{3}\s+\d', node.get('text', ''))), None)
        if date is None:
            raise RuntimeError('Cannot identify published Reel timestamp.')
        row = clickable(window, date)
        texts = [node.get('text') for node in row.iter('node') if node.get('text')]
        caption = next((text for text in texts if text != date.get('text')), '')
        return caption, date.get('text')

    def published_snapshot(self):
        window = self.published_screen()
        identities = set()
        cards = self.reel_cards(window)
        if not cards and not any(self.has(window, label) for label in EMPTY_REEL_LABELS):
            raise RuntimeError('Cannot distinguish empty Reels list from loading or unsupported screen.')
        for index in range(len(cards)):
            current = self.published_screen()
            current_cards = self.reel_cards(current)
            if len(current_cards) != len(cards):
                raise RuntimeError('Published Reels changed during pre-publish check. Retry later.')
            self.tap(current_cards[index])
            identities.add(self.reel_identity())
            self.press(self.window(), 'Back')
        self.home()
        return identities

    def enter_caption(self, caption):
        for part in re.split(r'(%s)', caption):
            fragments = ('%', 's') if part == '%s' else (part,)
            for fragment in fragments:
                if fragment:
                    self.shell('input', 'text', fragment.replace(' ', '%s'))

    def verify_composer(self, window, page, caption):
        self.label(window, 'New reel')
        fields = [node for node in window.iter('node')
                  if node.get('class') in ('android.widget.AutoCompleteTextView', 'android.widget.EditText')]
        if len(fields) != 1 or fields[0].get('text') != caption:
            raise RuntimeError('Reel caption did not match input field exactly.')
        self.label(window, 'Share to')
        if not any(node.get('text') == page['name'] and node not in fields for node in window.iter('node')):
            raise RuntimeError('Expected Facebook Page destination is missing.')
        instagram = self.find(window, 'Instagram feed')
        if instagram is not None and instagram.get('enabled') != 'false':
            raise RuntimeError('Instagram destination is enabled. Disable cross-posting manually before retrying.')

    def compose(self, page, album, caption):
        window = self.home()
        if not self.has(window, page['name']):
            raise RuntimeError('Active Page changed before composition.')
        self.press(window, 'Reel')
        self.owned_composer = False
        has_album = lambda view: any(node.get('content-desc', '').startswith('Select album,')
                                    for node in view.iter('node'))
        def album_menu(view):
            options = [node for node in view.iter('node')
                       if node.get('content-desc', '').startswith('Select album,')]
            return bool(options) and not any(node.get('class') == 'android.widget.Spinner' for node in options) \
                and (len(options) > 1 or any(node.get('content-desc', '').endswith(', selected') for node in options))

        gallery_ready = lambda view: (has_album(view) or self.has(view, 'All video posts are now reels')
                                      or self.has(view, 'Continue editing your last reel?'))
        window = self.wait_window(gallery_ready,
                                  'Reel gallery did not open. Handle permission prompts manually.')
        for unused in range(3):
            if self.has(window, 'Continue editing your last reel?'):
                self.owned_composer = False
                self.label(window, 'There were unsaved edits to your most recent reel.')
                self.emit('log', message='Saving previous unsaved Reel as a draft before opening imported video.')
                self.press(window, 'SAVE AS DRAFT')
                window = self.wait_window(lambda view: gallery_ready(view)
                                          and not self.has(view, 'Continue editing your last reel?'),
                                          'Previous Reel draft dialog did not close after saving.')
            elif self.has(window, 'All video posts are now reels'):
                self.owned_composer = True
                for attempt in range(3):
                    self.press(window, 'Got it')
                    try:
                        window = self.wait_window(lambda view: gallery_ready(view)
                                                  and not self.has(view, 'All video posts are now reels'),
                                                  'Reel gallery did not open after introduction.', timeout=5)
                        break
                    except DEVICE_ERRORS:
                        if attempt == 2:
                            raise
                        window = self.window()
                        self.label(window, 'All video posts are now reels')
                        self.emit('log', message='Reel introduction still visible; retrying Got it only.')
            else:
                self.owned_composer = True
                break
        else:
            raise RuntimeError('Reel gallery remained blocked after saving previous edits or introduction.')
        if not album_menu(window):
            album_button = next((node for node in window.iter('node')
                                 if node.get('class') == 'android.widget.Spinner'
                                 and node.get('content-desc', '').startswith('Select album,')), None)
            if album_button is None:
                raise RuntimeError('Cannot identify gallery album selector.')
            self.tap(clickable(window, album_button))
            window = self.wait_window(album_menu, 'Reel album list did not open. No gallery item selected.')
        for unused in range(40):
            if not album_menu(window):
                raise RuntimeError('Reel album list closed before album selection. No gallery item selected.')
            target = self.find(window, f'Select album, {album}')
            if target is None:
                target = self.find(window, f'Select album, {album}, selected')
            if target is None:
                target = self.find(window, album)
            if target is not None:
                self.tap(clickable(window, target))
                break
            signature = tuple((node.get('text'), node.get('content-desc')) for node in window.iter('node')
                              if node.get('text') or node.get('content-desc'))
            self.scroll(window, True)
            window = self.window()
            if signature == tuple((node.get('text'), node.get('content-desc')) for node in window.iter('node')
                                  if node.get('text') or node.get('content-desc')):
                raise RuntimeError('Imported video album is not visible. No gallery item selected.')
        else:
            raise RuntimeError('Imported video album was not found within 40 scrolls.')
        window = self.window()
        self.label(window, f'Select album, {album}')
        videos = [node for node in window.iter('node')
                  if node.get('content-desc', '').startswith('Create reel with Video,')]
        photos = [node for node in window.iter('node')
                  if node.get('content-desc', '').startswith('Create reel with Photo,')]
        if len(videos) != 1 or photos:
            raise RuntimeError('Batch album must contain exactly one video and no photos.')
        self.tap(clickable(window, videos[0]))
        time.sleep(1)
        self.advance_editor()
        window = self.wait_window(lambda view: self.has(view, 'New reel'), 'Reel caption screen did not open.')
        field = next((node for node in window.iter('node')
                      if node.get('class') in ('android.widget.AutoCompleteTextView', 'android.widget.EditText')
                      and node.get('text') in ('', CAPTION_HINT)), None)
        if field is None:
            raise RuntimeError('New Reel caption field unavailable or already contains text.')
        self.tap(field)
        self.enter_caption(caption)
        keyboard = self.shell('dumpsys', 'input_method')
        if re.search(r'(?:mInputShown|isInputViewShown)=true', keyboard):
            self.back()
        window = self.window()
        self.verify_composer(window, page, caption)
        self.press(window, 'Publish now')
        window = self.window()
        self.verify_composer(window, page, caption)
        share = self.label(window, 'Share reel')
        self.tap_target = clickable(window, share)

    def submit(self):
        self.submitted_at = self.device_time()
        self.share_attempted = True
        self.tap(self.tap_target)
        self.owned_composer = False

    def device_time(self):
        try:
            return datetime.strptime(self.shell('date', '+%Y-%m-%dT%H:%M:%S'), '%Y-%m-%dT%H:%M:%S')
        except ValueError as error:
            raise RuntimeError('Cannot read device-local time for publication verification.') from error

    def verify_published(self, caption, before, timeout=180):
        self.deadline = time.monotonic() + timeout
        last_error = ''
        try:
            while time.monotonic() < self.deadline:
                try:
                    window = self.window()
                    if self.has(window, 'New reel') or self.has(window, 'Share reel'):
                        last_error = 'Composer has not returned to Published Reels.'
                    else:
                        window = self.published_screen(refresh=True)
                        cards = self.reel_cards(window)
                        if cards:
                            self.tap(cards[0])
                            identity = self.reel_identity()
                            if recent_publication(identity, before, caption, self.submitted_at, self.device_time()):
                                return identity
                            self.press(self.window(), 'Back')
                except DEVICE_ERRORS as error:
                    last_error = str(error)
                time.sleep(min(3, max(0, self.deadline - time.monotonic())))
        finally:
            self.deadline = None
        raise RuntimeError(f'Publication not verified within {timeout} seconds. {last_error} Inspect Page before retrying.')

    def recover(self):
        self.recovery_detail = ''
        try:
            for unused in range(6):
                try:
                    window = self.window(attempts=1)
                except DEVICE_ERRORS as error:
                    self.recovery_detail = str(error)
                    if self.owned_composer and not self.share_attempted and self.activity() == EDITOR_ACTIVITY:
                        self.back()
                        continue
                    time.sleep(0.5)
                    continue
                if self.is_home(window):
                    self.owned_composer = False
                    self.recovery_detail = ''
                    return True
                if self.owned_composer:
                    if self.has(window, 'Discard') and any(self.has(window, label) for label in
                                                          ('Discard reel?', 'Discard changes?', 'Save draft')):
                        self.press(window, 'Discard')
                    elif self.has(window, 'Cancel'):
                        self.press(window, 'Cancel')
                    else:
                        self.back()
                else:
                    self.home()
            if not self.recovery_detail:
                self.recovery_detail = 'Home not reached after six recovery steps.'
        except DEVICE_ERRORS as error:
            self.recovery_detail = str(error)
        self.emit('log', message='Home recovery failed: ' + self.recovery_detail)
        return False


def publish_batch(adb, serial, request, emit, stopped, phone=None,
                  status_event='reel_status', results_key='reel_results',
                  prepared=False, comment_factory=None, cleanup_imported=False):
    video = validate_video(request.get('video'))
    caption = validate_caption(request.get('caption'))
    comment = validate_comment(request.get('comment', ''))
    wants_comment = bool(comment or comment_factory)
    pages = validate_pages(request.get('pages'))
    if cleanup_imported and len(pages) != 1:
        raise RuntimeError('Automatic import cleanup requires exactly one Page per video.')
    if phone is None:
        if wants_comment:
            from reel_comments import CommentPhone
            phone = CommentPhone(adb, serial, emit)
        else:
            phone = ReelPhone(adb, serial, emit)
    results = [dict(page, status='Pending', detail='',
                    comment_status='Pending' if wants_comment else 'Not requested', comment_detail='') for page in pages]
    fatal = False
    destination = None
    if cleanup_imported:
        results[0].update(cleanup_status='Pending', cleanup_detail='')

    def update(index, status, detail=''):
        results[index].update(status=status, detail=detail)
        emit(status_event, **results[index])
        display = status + (f'; comment: {results[index]["comment_status"]}' if wants_comment else '')
        emit('progress', current=sum(row['status'] not in ('Pending', 'Publishing')
                                     and row['comment_status'] not in ('Pending', 'Posting') for row in results),
             total=len(results), message=f'{index + 1}/{len(results)}: {pages[index]["name"]}: {display}')
        print(f'{pages[index]["group"]} / {pages[index]["name"]}: {display} {detail}', flush=True)

    try:
        if not prepared:
            emit('log', message='Checking Business Suite and refreshing Page access before importing video.')
            phone.prepare()
            available = {page['key']: page for page in phone.load_pages()}
            for page in pages:
                found = available.get(page['key'])
                if not found or found.get('ambiguous'):
                    raise RuntimeError(f'Page unavailable or ambiguous: {page["group"]} / {page["name"]}. Load Pages again.')
        if stopped.is_set():
            raise RuntimeError('Stopped before video import.')
        album = 'AndroidToolsReel_' + uuid.uuid4().hex
        emit('log', message=f'Importing {video.name} into unique album {album}; ' + (
            'PC copies kept until publication is verified.' if cleanup_imported else 'PC original kept.'))
        destination = media.copy_file(adb, serial, video, scan_timeout=30,
                                      destination_directory='/sdcard/Movies/' + album)
        emit('log', message=f'Video indexed: {destination}. ' + (
            'Import will be removed after verified publication and commenting.' if cleanup_imported
            else 'Imported video will remain on phone.'))
        if cleanup_imported:
            results[0]['imported_video'] = destination
        for index, page in enumerate(pages):
            if stopped.is_set():
                break
            phone.share_attempted = False
            update(index, 'Publishing')
            try:
                emit('log', message=f'Switching to {page["group"]} / {page["name"]} and checking existing Reels.')
                phone.switch_page(page)
                before = phone.published_snapshot()
                emit('log', message=f'Preparing imported video and caption for {page["name"]}.')
                phone.compose(page, album, caption)
                if stopped.is_set():
                    update(index, 'Skipped', 'Stop requested before Share; no submission made.')
                    phone.recover()
                    break
                emit('log', message=f'Submitting once to {page["name"]}; waiting for a verified Published Reel.')
                phone.submit()
                identity = phone.verify_published(caption, before)
                update(index, 'Published', 'New Published Reel verified with matching caption.')
            except DEVICE_ERRORS as error:
                if phone.share_attempted:
                    update(index, 'Unknown', f'{error} Do not retry until Page is inspected; duplicate post risk.')
                    fatal = True
                    break
                update(index, 'Failed', str(error))
                if not phone.recover():
                    fatal = True
                    emit('log', message='Cannot recover a known Home screen safely; remaining Pages skipped.')
                    break
            if results[index]['status'] == 'Published' and wants_comment:
                if stopped.is_set():
                    results[index].update(comment_status='Skipped', comment_detail='Stopped before commenting.')
                    update(index, 'Published', results[index]['detail'])
                    break
                phone.comment_attempted = False
                results[index]['comment_status'] = 'Posting'
                update(index, 'Published', results[index]['detail'])
                try:
                    text = validate_comment(comment_factory(page) if comment_factory else comment)
                    if not text:
                        raise RuntimeError('Comment generator returned empty text.')
                    results[index]['generated_comment'] = text
                    update(index, 'Published', results[index]['detail'])
                    if stopped.is_set():
                        raise RuntimeError('Stopped before comment submission.')
                    phone.add_comment(page, identity, text, stopped)
                    results[index].update(comment_status='Posted', comment_detail='New Page comment verified.')
                except DEVICE_ERRORS as error:
                    state = 'Unknown' if phone.comment_attempted else 'Skipped' if stopped.is_set() else 'Failed'
                    results[index].update(comment_status=state, comment_detail=str(error))
                    emit('log', message=f'Reel remains Published. Comment {state}: {error} '
                         'No automatic comment retry; inspect Unknown comments manually.')
                update(index, 'Published', results[index]['detail'])
                if not phone.recover():
                    fatal = True
                    emit('log', message='Cannot recover Home after commenting; remaining Pages skipped.')
                    break
    except DEVICE_ERRORS as error:
        fatal = True
        emit('log', message=str(error))
        for index, row in enumerate(results):
            if row['status'] == 'Pending':
                update(index, 'Skipped', str(error))
    finally:
        for index, row in enumerate(results):
            pending_comment = row['comment_status'] == 'Pending'
            if pending_comment:
                row.update(comment_status='Skipped', comment_detail='No comment submission made.')
            if row['status'] == 'Pending':
                update(index, 'Skipped', 'Batch stopped before this Page.')
            elif pending_comment:
                update(index, row['status'], row['detail'])
        if cleanup_imported:
            row = results[0]
            if row['status'] == 'Published' and destination:
                try:
                    from remove_media import remove_reel_import
                    detail = remove_reel_import(adb, serial, destination)
                    row.update(cleanup_status='Phone removed', cleanup_detail=detail)
                    emit('log', message=detail)
                except DEVICE_ERRORS as error:
                    row.update(cleanup_status='Failed', cleanup_detail=f'Phone cleanup failed for {destination}: {error}')
                    emit('log', message=f'Cleanup warning; Reel remains Published. Phone cleanup failed: {error}')
            else:
                row.update(cleanup_status='Retained',
                           cleanup_detail='Publication not verified; media kept for inspection.')
            update(0, row['status'], row['detail'])
    counts = Counter(row['status'] for row in results)
    message = (f'Reels: {counts["Published"]}/{len(results)} published, {counts["Failed"]} failed, '
               f'{counts["Unknown"]} unknown, {counts["Skipped"]} skipped.')
    if counts['Unknown']:
        message += ' Inspect unknown Page before retrying; no automatic resubmission.'
    comment_ok = not wants_comment or all(row['comment_status'] == 'Posted' for row in results)
    if wants_comment:
        message += f' Comments: {sum(row["comment_status"] == "Posted" for row in results)}/{len(results)} verified.'
        if any(row['comment_status'] == 'Unknown' for row in results):
            message += ' Inspect unknown comments before retrying; no automatic resubmission.'
    if cleanup_imported and results[0]['cleanup_status'] == 'Failed':
        message += ' Phone cleanup warning; publication unchanged. ' + results[0]['cleanup_detail']
    return {'ok': counts['Published'] == len(results) and comment_ok, 'message': message,
            'cancelled': stopped.is_set() and not counts['Failed'] and not counts['Unknown']
                         and not any(row['comment_status'] in ('Failed', 'Unknown') for row in results),
            results_key: results, 'fatal': fatal}


def read_stop_requests(reader, stopped, stop_type='stop_reels'):
    def accept(line):
        try:
            request = json.loads(line)
            if isinstance(request, dict) and request.get('type') == stop_type:
                stopped.set()
        except (ValueError, TypeError):
            pass
    try:
        descriptor = reader.fileno()
    except (AttributeError, io.UnsupportedOperation):
        for line in reader:
            accept(line)
        return
    pending = b''
    try:
        while True:
            chunk = os.read(descriptor, 4096)
            if not chunk:
                return
            pending += chunk
            while b'\n' in pending:
                line, pending = pending.split(b'\n', 1)
                accept(line)
            if len(pending) > 4096:
                pending = b''
    except OSError:
        return


def run_publish_worker(adb, serial, request, emit, reader):
    stopped = threading.Event()
    threading.Thread(target=read_stop_requests, args=(reader, stopped), daemon=True).start()
    return publish_batch(adb, serial, request, emit, stopped)
