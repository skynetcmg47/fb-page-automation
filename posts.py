from collections import Counter
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time

from reels import DEVICE_ERRORS, ReelPhone, bounds, clickable, read_stop_requests, validate_pages
from start_proxy import hidden_process_options


TEXT_CLASSES = ('android.widget.AutoCompleteTextView', 'android.widget.EditText')
EMPTY_POST_LABELS = ('No posts yet', 'No posts to show', 'No posts to show yet', 'No published posts')
POST_DATE = re.compile(r'^[A-Z][a-z]+ \d{1,2}, \d{4} \d{1,2}:\d{2} [AP]M$')


def validate_text(value):
    if not isinstance(value, str) or not value.strip():
        raise RuntimeError('Enter post text.')
    if any(ord(character) < 32 or ord(character) > 126 for character in value):
        raise RuntimeError('Post text supports printable ASCII only; no Unicode, emoji, or newlines.')
    return value


def post_identities(window):
    identities = []
    for date in window.iter('node'):
        if not POST_DATE.fullmatch(date.get('text', '')):
            continue
        row = clickable(window, date)
        parents = {child: parent for parent in row.iter() for child in parent}
        header = parents.get(date)
        if header is None:
            raise RuntimeError('Published Post timestamp has no identifiable text row.')
        titles = [node.get('text') for node in header.iter('node')
                  if node is not date and node.get('text') and not POST_DATE.fullmatch(node.get('text'))]
        if len(titles) != 1:
            raise RuntimeError('Cannot identify exact Published Post text. No submission made.')
        identities.append((titles[0], date.get('text')))
    if not identities and not any(node.get('text') in EMPTY_POST_LABELS or node.get('content-desc') in EMPTY_POST_LABELS
                                  for node in window.iter('node')):
        raise RuntimeError('Cannot distinguish empty Posts list from loading or unsupported screen.')
    return identities


def recent_post(identity, before, text, started, finished):
    if identity[0] != text or identity in before:
        return False
    try:
        published = datetime.strptime(identity[1], '%B %d, %Y %I:%M %p')
    except ValueError:
        return False
    return started.replace(second=0, microsecond=0) <= published <= finished


def review_indicator(window, label):
    node = next((node for node in reversed(list(window.iter('node'))) if node.get('text') == label), None)
    if node is None:
        raise RuntimeError(f'Cannot identify review setting: {label}.')
    row = clickable(window, node)
    label_left = bounds(node)[0]
    candidates = []
    for child in row.iter('node'):
        if child.get('text') or child.get('content-desc') or len(child):
            continue
        left, top, right, bottom = bounds(child)
        width, height = right - left, bottom - top
        if 24 <= width <= 180 and abs(width - height) <= 3 and right <= label_left:
            candidates.append((left, top, right, bottom))
    if len(candidates) != 1:
        raise RuntimeError(f'Cannot uniquely identify {label} indicator. No publication made.')
    return candidates[0]


def verify_review_image(adb, serial, rectangles):
    powershell = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    with tempfile.TemporaryDirectory(prefix='android-post-review-') as directory:
        image = Path(directory) / 'review.png'
        with image.open('wb') as output:
            screenshot = subprocess.run([str(adb), '-s', serial, 'exec-out', 'screencap', '-p'],
                                        stdout=output, stderr=subprocess.PIPE, timeout=15,
                                        **hidden_process_options())
        if screenshot.returncode or not 32 < image.stat().st_size < 20 * 1024 * 1024:
            raise RuntimeError('Cannot capture Post review safely.')
        if os.name != 'nt':
            verify_review_pixels(image, rectangles)
            return
        result = subprocess.run([str(powershell), '-NoLogo', '-NoProfile', '-NonInteractive',
                                 '-ExecutionPolicy', 'Bypass', '-File', str(Path(__file__).with_name('post_review.ps1')),
                                 '-ImagePath', str(image), '-RectanglesJson', json.dumps(rectangles)],
                                capture_output=True, text=True, encoding='utf-8', errors='replace',
                                timeout=20, **hidden_process_options())
        if result.returncode or result.stdout.strip() != 'verified':
            raise RuntimeError('Cannot verify Publish now selected and Boost post disabled. '
                               'Disable boosting manually and use supported light-theme review screen.')


def verify_review_pixels(image, rectangles):
    from PIL import Image

    failure = ('Cannot verify Publish now selected and Boost post disabled. '
               'Disable boosting manually and use supported light-theme review screen.')
    if len(rectangles) != 4:
        raise RuntimeError(failure)
    with Image.open(image) as screenshot:
        screenshot = screenshot.convert('RGB')
        for index, rectangle in enumerate(rectangles):
            if len(rectangle) != 4 or any(type(value) is not int for value in rectangle):
                raise RuntimeError(failure)
            left, top, right, bottom = rectangle
            width, height = right - left, bottom - top
            if (left < 0 or top < 0 or right > screenshot.width or bottom > screenshot.height
                    or not 24 <= width <= 180 or abs(width - height) > 3):
                raise RuntimeError(failure)
            pixels = screenshot.load()
            center = [pixels[position_x, position_y]
                      for position_x in range(int(left + width * 0.3), int(left + width * 0.7))
                      for position_y in range(int(top + height * 0.3), int(top + height * 0.7))]
            white = sum(red >= 245 and green >= 245 and blue >= 245 for red, green, blue in center)
            blue = sum(red < 70 and 80 <= green <= 180 and blue >= 120 and blue > green
                       for red, green, blue in center)
            gray = sum(150 <= red <= 230 and abs(red - green) <= 25 and abs(green - blue) <= 25
                       for red, green, blue in (pixels[position_x, position_y]
                       for position_x in range(left, right) for position_y in range(top, bottom)))
            if (gray < width * height * 0.03 or (index == 0 and blue < len(center) * 0.95)
                    or (index != 0 and white < len(center) * 0.99)):
                raise RuntimeError(failure)


class PostPhone(ReelPhone):
    def home(self):
        window = self.window()
        if any(self.has(window, label) for label in ('New post', 'Review', 'Save as draft?', 'Post to')):
            raise RuntimeError('Existing Post composer is open. Close or save it manually before continuing.')
        return super().home()

    def published_screen(self, refresh=False):
        window = self.window()
        if self.is_home(window):
            self.press(window, 'Posts & Stories')
            window = self.wait_window(lambda view: self.has(view, 'Posts') and self.has(view, 'Content'),
                                      'Content screen did not open.')
        self.label(window, 'Content')
        self.press(window, 'Posts')
        window = self.window()
        if not self.has(window, 'Published'):
            for label in ('Scheduled', 'Drafts'):
                if self.has(window, label):
                    self.press(window, label)
                    self.press(self.window(), 'Published')
                    break
            window = self.window()
        self.label(window, 'Published')
        if self.has(window, 'Feed'):
            self.press(window, 'Feed')
            window = self.wait_window(lambda view: self.has(view, 'Select list'), 'Post view selector unavailable.')
            self.press(window, 'Select list')
            window = self.window()
        self.label(window, 'List')
        if refresh:
            left, top, right, bottom = bounds(window[0])
            filter_bottom = bounds(self.label(window, 'Published'))[3]
            self.shell('input', 'swipe', str((left + right) // 2), str(filter_bottom + 100),
                       str((left + right) // 2), str(min(bottom - 300, filter_bottom + 800)), '500')
            time.sleep(1)
            window = self.window()
        return window

    def published_snapshot(self):
        identities = set(post_identities(self.published_screen(refresh=True)))
        self.home()
        return identities

    def verify_composer(self, window, page, text):
        self.label(window, 'New post')
        fields = [node for node in window.iter('node') if node.get('class') in TEXT_CLASSES]
        if len(fields) != 1 or fields[0].get('text') != text:
            raise RuntimeError('Post text did not match input field exactly.')
        if not any(node.get('text') == page['name'] and node not in fields for node in window.iter('node')):
            raise RuntimeError('Expected Facebook Page destination is missing.')

    def verify_destination(self, page):
        self.press(self.window(), page['name'])
        window = self.wait_window(lambda view: self.has(view, 'Post to'), 'Post destinations unavailable.')
        self.label(window, page['name'])
        controls = [node for node in window.iter('node') if node.get('class') == 'android.widget.CompoundButton'
                    or node.get('checkable') == 'true']
        active = [node for node in controls if node.get('enabled') != 'false']
        if not any(node.get('content-desc') == 'Facebook Feed selected' for node in active):
            raise RuntimeError('Facebook Feed destination is not verified selected.')
        instagram = [node for node in active if 'instagram' in node.get('content-desc', '').casefold()]
        if not self.has(window, 'Connect Instagram') and not instagram:
            raise RuntimeError('Cannot verify Instagram sharing is disabled.')
        for node in instagram:
            description = node.get('content-desc', '').casefold()
            unchecked = ('not selected' in description or 'unselected' in description
                         or node.get('checkable') == 'true' and node.get('checked') == 'false'
                         and 'selected' not in description)
            if not unchecked:
                raise RuntimeError('Instagram sharing enabled or unreadable. Disable cross-posting manually.')
        self.press(window, 'Done')
        self.wait_window(lambda view: self.has(view, 'New post'), 'Post composer did not reopen.')

    def compose(self, page, text):
        window = self.home()
        if not self.has(window, page['name']):
            raise RuntimeError('Active Page changed before composition.')
        self.owned_composer = False
        self.press(window, 'Create post')
        window = self.wait_window(lambda view: self.has(view, 'New post'), 'Post composer did not open.')
        fields = [node for node in window.iter('node') if node.get('class') in TEXT_CLASSES]
        if len(fields) != 1 or fields[0].get('text') not in ('', 'Write something...', 'Write something\u2026'):
            raise RuntimeError('New Post text field unavailable or already contains text.')
        self.owned_composer = True
        self.tap(fields[0])
        self.enter_caption(text)
        if re.search(r'(?:mInputShown|isInputViewShown)=true', self.shell('dumpsys', 'input_method')):
            self.back()
        self.verify_composer(self.window(), page, text)
        self.verify_destination(page)
        self.verify_composer(self.window(), page, text)
        self.press(self.window(), 'Next')
        self.wait_window(lambda view: self.has(view, 'Review'), 'Post review did not open.')

    def submit(self):
        window = self.window()
        self.label(window, 'Review')
        self.press(window, 'Publish now')
        window = self.window()
        rectangles = [review_indicator(window, label)
                      for label in ('Publish now', 'Save as draft', 'Schedule for later', 'Boost post')]
        verify_review_image(self.adb, self.serial, rectangles)
        current = self.window()
        self.label(current, 'Review')
        if rectangles != [review_indicator(current, label)
                          for label in ('Publish now', 'Save as draft', 'Schedule for later', 'Boost post')]:
            raise RuntimeError('Post review changed during verification. No submission made.')
        target = clickable(current, self.label(current, 'Publish'))
        self.submitted_at = self.device_time()
        self.share_attempted = True
        self.tap(target)
        self.owned_composer = False

    def verify_published(self, text, before, timeout=180):
        self.deadline = time.monotonic() + timeout
        last_error = ''
        try:
            while time.monotonic() < self.deadline:
                try:
                    identities = post_identities(self.published_screen(refresh=True))
                    for identity in identities:
                        if recent_post(identity, before, text, self.submitted_at, self.device_time()):
                            return identity
                except DEVICE_ERRORS as error:
                    last_error = str(error)
                time.sleep(min(3, max(0, self.deadline - time.monotonic())))
        finally:
            self.deadline = None
        raise RuntimeError(f'Post not verified within {timeout} seconds. {last_error} Inspect Page before retrying.')

    def recover(self):
        try:
            for unused in range(6):
                window = self.window(attempts=1)
                if self.is_home(window):
                    self.owned_composer = False
                    return True
                if self.owned_composer and not self.share_attempted:
                    if self.has(window, 'Save as draft?') and self.has(window, 'Discard post'):
                        self.press(window, 'Discard post')
                    elif any(self.has(window, label) for label in ('New post', 'Review', 'Post to')):
                        self.back()
                    else:
                        self.home()
                else:
                    self.home()
            return False
        except DEVICE_ERRORS:
            return False


def publish_batch(adb, serial, request, emit, stopped, phone=None):
    text = validate_text(request.get('text'))
    pages = validate_pages(request.get('pages'))
    phone = phone or PostPhone(adb, serial, emit)
    results = [dict(page, status='Pending', detail='') for page in pages]

    def update(index, status, detail=''):
        results[index].update(status=status, detail=detail)
        emit('post_status', **results[index])
        emit('progress', current=sum(row['status'] not in ('Pending', 'Publishing') for row in results),
             total=len(results), message=f'{index + 1}/{len(results)}: {pages[index]["name"]}: {status}')

    try:
        if stopped.is_set():
            raise RuntimeError('Stopped before Post batch started.')
        emit('log', message='Checking Business Suite and refreshing Page access before posting.')
        phone.prepare()
        available = {page['key']: page for page in phone.load_pages()}
        for page in pages:
            found = available.get(page['key'])
            if not found or found.get('ambiguous'):
                raise RuntimeError(f'Page unavailable or ambiguous: {page["group"]} / {page["name"]}. Load Pages again.')
        for index, page in enumerate(pages):
            if stopped.is_set():
                break
            phone.share_attempted = False
            update(index, 'Publishing')
            try:
                emit('log', message=f'Switching to {page["group"]} / {page["name"]} and checking existing Posts.')
                phone.switch_page(page)
                before = phone.published_snapshot()
                if stopped.is_set():
                    update(index, 'Skipped', 'Stop requested before composition.')
                    break
                phone.compose(page, text)
                if stopped.is_set():
                    update(index, 'Skipped', 'Stop requested before Publish; no submission made.')
                    phone.recover()
                    break
                phone.submit()
                phone.verify_published(text, before)
                update(index, 'Published', 'New Published Post verified with matching text and recent timestamp.')
            except DEVICE_ERRORS as error:
                if phone.share_attempted:
                    update(index, 'Unknown', f'{error} Do not retry until Page is inspected; duplicate post risk.')
                    break
                update(index, 'Failed', str(error))
                if not phone.recover():
                    emit('log', message='Cannot recover a known Home screen safely; remaining Pages skipped.')
                    break
    except DEVICE_ERRORS as error:
        emit('log', message=str(error))
        for index, row in enumerate(results):
            if row['status'] == 'Pending':
                update(index, 'Skipped', str(error))
    finally:
        for index, row in enumerate(results):
            if row['status'] == 'Pending':
                update(index, 'Skipped', 'Batch stopped before this Page.')
    counts = Counter(row['status'] for row in results)
    message = (f'Posts: {counts["Published"]}/{len(results)} published, {counts["Failed"]} failed, '
               f'{counts["Unknown"]} unknown, {counts["Skipped"]} skipped.')
    if counts['Unknown']:
        message += ' Inspect unknown Page before retrying; no automatic resubmission.'
    return {'ok': counts['Published'] == len(results), 'message': message,
            'cancelled': stopped.is_set() and not counts['Failed'] and not counts['Unknown'],
            'post_results': results}


def run_publish_worker(adb, serial, request, emit, reader):
    stopped = threading.Event()
    threading.Thread(target=read_stop_requests, args=(reader, stopped, 'stop_posts'), daemon=True).start()
    return publish_batch(adb, serial, request, emit, stopped)
