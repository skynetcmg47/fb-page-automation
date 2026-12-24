import re
import time

from reels import DEVICE_ERRORS, ReelPhone, bounds, clickable


def keyboard_shown(report):
    match = re.search(r'\bmInputShown=(true|false)', report)
    if match:
        return match.group(1) == 'true'
    match = re.search(r'\b(?:isInputViewShown|mIsInputViewShown)=(true|false)', report)
    return bool(match and match.group(1) == 'true')


def comment_count(window, author, text):
    parents = {child: parent for parent in window.iter() for child in parent}
    rows = set()
    for reply in window.iter('node'):
        if reply.get('content-desc') != f"Reply to {author}'s comment":
            continue
        row = parents.get(reply)
        while row is not None:
            if row.get('long-clickable') == 'true':
                if any(node.get('text') == author for node in row.iter('node')) and any(
                        node.get('text') == text for node in row.iter('node')):
                    rows.add(row)
                break
            row = parents.get(row)
    return len(rows)


class CommentPhone(ReelPhone):
    comment_attempted = False
    comment_open = False
    active_page = None
    comment_activity = None

    def switch_page(self, page):
        super().switch_page(page)
        self.active_page = page['key']

    def comment_fields(self, window):
        return [node for node in window.iter('node') if node.get('class') in
                ('android.widget.AutoCompleteTextView', 'android.widget.EditText')]

    def verify_comment_owner(self, window, page, caption):
        if self.active_page != page['key'] or not self.has(window, page['name']):
            raise RuntimeError('Active Page changed before commenting.')
        if not self.has(window, f'More options for {page["name"]}\u2019s post'):
            raise RuntimeError('Cannot verify Page-owned Reel comment surface.')
        if not self.has(window, caption):
            raise RuntimeError('Comment surface does not match verified Reel caption.')

    def verify_comment_context(self, window, page):
        headers = [node for node in window.iter('node') if node.get('text') == page['name']
                   and node.get('class') == 'android.widget.TextView']
        height = max(bounds(node)[3] for node in window.iter('node'))
        if (self.active_page != page['key'] or self.activity() != self.comment_activity
                or not any(bounds(header)[1] < height // 5 for header in headers)
                or len(self.comment_fields(window)) != 1):
            raise RuntimeError('Verified Reel comment context changed; no further action taken.')

    def add_comment(self, page, identity, text, stopped):
        self.comment_attempted = False
        if stopped.is_set():
            raise RuntimeError('Stopped before opening comment composer.')
        if self.active_page != page['key'] or self.reel_identity() != identity:
            raise RuntimeError('Published Reel identity changed; no comment submitted.')
        self.press(self.window(), identity[1])
        self.comment_open = True
        window = self.wait_window(lambda view: bool(self.comment_fields(view)),
                                  'Reel comment composer unavailable.')
        self.verify_comment_owner(window, page, identity[0])
        self.comment_activity = self.activity()
        if self.has(window, "Your video is muted in certain countries where Meta doesn't have music rights"):
            self.emit('log', message='Meta reports music-rights muting in some countries. Cleaning does not change music rights.')
        filters = [node for node in window.iter('node')
                   if node.get('content-desc', '').startswith('Showing ')
                   and 'comment filter' in node.get('content-desc', '')]
        if len(filters) > 1 or not filters and any(
                node.get('content-desc', '').startswith('Reply to ') for node in window.iter('node')):
            raise RuntimeError('Cannot identify Reel comment ordering safely.')
        if filters and not filters[0].get('content-desc', '').startswith('Showing Newest.'):
            self.tap(filters[0])
            window = self.wait_window(lambda view: self.has(view, 'Newest'), 'Comment filter unavailable.')
            self.press(window, 'Newest')
            window = self.wait_window(lambda view: any(
                node.get('content-desc', '').startswith('Showing Newest.') for node in view.iter('node')),
                'Newest comment ordering not verified.')
        self.verify_comment_owner(window, page, identity[0])
        before = comment_count(window, page['name'], text)
        fields = self.comment_fields(window)
        if len(fields) != 1 or fields[0].get('text') not in ('Write a comment\u2026', 'Write a comment...'):
            raise RuntimeError('Comment draft already exists or composer is unsupported; draft preserved.')
        if stopped.is_set():
            raise RuntimeError('Stopped before entering comment.')
        self.tap(fields[0])
        self.enter_caption('x' + text)
        if stopped.is_set():
            raise RuntimeError('Stopped before finishing comment input; no submission made.')
        window = self.window()
        self.verify_comment_owner(window, page, identity[0])
        self.verify_comment_context(window, page)
        fields = self.comment_fields(window)
        if len(fields) != 1 or fields[0].get('text') not in ('x' + text, 'X' + text):
            raise RuntimeError('Comment text did not match input field exactly before prefix removal; no submission made.')
        for offset in range(0, len(text), 16):
            if stopped.is_set():
                raise RuntimeError('Stopped before finishing comment input; no submission made.')
            self.shell('input', 'keyevent', *(['KEYCODE_DPAD_LEFT'] * min(16, len(text) - offset)))
        if stopped.is_set():
            raise RuntimeError('Stopped before finishing comment input; no submission made.')
        self.shell('input', 'keyevent', 'KEYCODE_DEL')
        window = self.window()
        self.verify_comment_owner(window, page, identity[0])
        self.verify_comment_context(window, page)
        fields = self.comment_fields(window)
        if len(fields) != 1 or fields[0].get('text') != text:
            raise RuntimeError('Comment text did not match input field exactly; no submission made.')
        send = self.label(window, 'Send')
        if send.get('enabled') == 'false':
            raise RuntimeError('Comment Send is disabled; no submission made.')
        send = clickable(window, send)
        if stopped.is_set():
            raise RuntimeError('Stopped before comment Send; no submission made.')
        self.comment_attempted = True
        self.tap(send)
        self.verify_comment(page, text, before)

    def verify_comment(self, page, text, before, timeout=60):
        self.deadline = time.monotonic() + timeout
        scrolls = 0
        try:
            while time.monotonic() < self.deadline:
                window = self.window()
                self.verify_comment_context(window, page)
                fields = self.comment_fields(window)
                if (len(fields) == 1 and fields[0].get('text') in ('Write a comment\u2026', 'Write a comment...')
                        and keyboard_shown(self.shell('dumpsys', 'input_method'))):
                    self.back()
                    window = self.window()
                    self.verify_comment_context(window, page)
                if comment_count(window, page['name'], text) > before:
                    fields = self.comment_fields(window)
                    if len(fields) == 1 and fields[0].get('text') in ('Write a comment\u2026', 'Write a comment...'):
                        return
                fields = self.comment_fields(window)
                if (scrolls < 4 and fields[0].get('text') in ('Write a comment\u2026', 'Write a comment...')
                        and any(node.get('scrollable') == 'true' for node in window.iter('node'))):
                    self.scroll(window, True)
                    scrolls += 1
                time.sleep(min(2, max(0, self.deadline - time.monotonic())))
        finally:
            self.deadline = None
        raise RuntimeError('Comment submission not verified. Inspect Reel before retrying; duplicate comment risk.')

    def recover(self):
        self.recovery_detail = ''
        if self.comment_open:
            try:
                for unused in range(4):
                    try:
                        window = self.window()
                    except DEVICE_ERRORS as error:
                        self.recovery_detail = str(error)
                        time.sleep(0.5)
                        continue
                    if (self.is_insights(window) or self.is_home(window)
                            or self.has(window, 'Home') and self.has(window, 'Content')):
                        self.comment_open = False
                        break
                    if not self.comment_fields(window):
                        self.recovery_detail = 'Comment recovery found an unsupported screen; no Back sent.'
                        return False
                    self.back()
                else:
                    self.recovery_detail = self.recovery_detail or 'Comment composer still open after four recovery steps.'
                    return False
            except DEVICE_ERRORS as error:
                self.recovery_detail = str(error)
                return False
        return super().recover()
