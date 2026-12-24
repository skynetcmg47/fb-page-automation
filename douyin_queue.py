from collections import deque
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid

import douyin
import douyin_storage
import reels
import shortlink_client
from reel_comments import CommentPhone, keyboard_shown
from search_keyboard import KeyboardRestoreError, SearchKeyboard
from start_proxy import hidden_process_options

COMMENT_DESTINATION = 'https://readmore24.online/nbwt4d'
MAX_COMMAND_BYTES = 1024 * 1024


def source_identity(source):
    parsed = urllib.parse.urlsplit(source)
    if parsed.hostname != 'v.douyin.com':
        return 'video:' + parsed.path.rstrip('/').split('/')[-1]
    return 'share:' + parsed.path.strip('/')


def parse_sources(value):
    lines = value.splitlines() if isinstance(value, str) else value
    if not isinstance(lines, list):
        raise RuntimeError('Enter Douyin links or share text, one video per line.')
    sources, errors = [], []
    for number, line in enumerate(lines, 1):
        if isinstance(line, str) and not line.strip():
            continue
        try:
            sources.append(douyin.normalize_source(line))
        except RuntimeError as error:
            errors.append(f'Line {number}: {error}')
    return sources, errors


def can_continue_job(job):
    if job.get('publication_started') is not False:
        return False
    return job.get('status') in ('Queued', 'Preparing', 'Pending') or (
        job.get('status') == 'Skipped' and job.get('resume_eligible') is True)


def load_session(session_id, serial):
    session_id = uuid.UUID(session_id).hex
    try:
        directory = douyin_storage.job_directory(douyin.JOB_ROOT, douyin.JOB_ROOT / session_id)
        douyin_storage.check_tree(directory)
        saved = json.loads((directory / 'session.json').read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        raise RuntimeError(f'Cannot read saved Douyin session: {error}') from error
    if not isinstance(saved, dict) or not isinstance(saved.get('settings'), dict):
        raise RuntimeError('Saved session predates safe continuation; cannot resume it automatically.')
    if saved.get('session_id') != session_id or saved['settings'].get('serial') != serial:
        raise RuntimeError('Continue requires the original session and Android device.')
    if not isinstance(saved.get('jobs'), list) or not all(isinstance(job, dict) for job in saved['jobs']):
        raise RuntimeError('Saved Douyin jobs are invalid.')
    return saved


class LiveQueue:
    def __init__(self, pages, session_id, emit, wants_comment=False):
        self.pages = reels.validate_pages(pages)
        self.session_id = session_id
        self.emit = emit
        self.wants_comment = wants_comment
        self.condition = threading.Condition()
        self.stopped = threading.Event()
        self.eof = False
        self.finished = False
        self.pending = deque()
        self.jobs = []
        self.seen = set()
        self.commands = {}

    def append(self, value, command_id):
        with self.condition:
            if command_id in self.commands:
                self.emit('douyin_queue', **self.commands[command_id])
                return
            sources, errors = parse_sources(value)
            added, duplicates = [], 0
            if self.stopped.is_set() or self.finished:
                errors.append('Session stopped; no new links accepted.')
            else:
                for source in sources:
                    identity = source_identity(source)
                    if identity in self.seen:
                        duplicates += 1
                        continue
                    self.seen.add(identity)
                    page = self.pages[len(self.jobs) % len(self.pages)]
                    job = dict(page, job_id=uuid.uuid4().hex, session_id=self.session_id,
                               source=source, status='Queued', detail='',
                               publication_started=False, resume_eligible=False,
                               comment_status='Pending' if self.wants_comment else 'Not requested',
                               comment_detail='')
                    self.jobs.append(job)
                    self.pending.append(job)
                    added.append(dict(job))
            event = dict(session_id=self.session_id, command_id=command_id, state='added',
                         jobs=added, errors=errors, duplicates=duplicates)
            self.commands[command_id] = event
            self.emit('douyin_queue', **event)
            self.condition.notify_all()

    def restore(self, jobs):
        pages = {page['key']: page for page in self.pages}
        if not isinstance(jobs, list):
            raise RuntimeError('Saved Douyin jobs are invalid.')
        for saved in jobs:
            job = dict(saved)
            page = pages.get(job.get('key'))
            if (not page or job.get('session_id') != self.session_id
                    or any(job.get(field) != page[field] for field in ('name', 'group'))):
                raise RuntimeError('Saved Douyin Page assignment is invalid.')
            if not job.get('job_id') or any(row['job_id'] == job['job_id'] for row in self.jobs):
                raise RuntimeError('Saved Douyin job IDs are invalid.')
            uuid.UUID(job['job_id'])
            self.seen.add(source_identity(douyin.normalize_source(job['source'])))
            if can_continue_job(job):
                job.update(status='Queued', detail='', resume_eligible=False,
                           comment_status='Pending' if self.wants_comment else 'Not requested',
                           comment_detail='')
                job.pop('failed', None)
                self.pending.append(job)
            elif job.get('status') in ('Publishing', 'Preparing', 'Pending', 'Queued'):
                job.update(status='Unknown', detail='Previous worker ended during publication; not retried.')
            self.jobs.append(job)
        if not self.pending:
            raise RuntimeError('No unstarted Douyin jobs remain to continue.')
        self.emit('douyin_queue', session_id=self.session_id, state='restored',
                  jobs=[dict(job) for job in self.jobs], errors=[], duplicates=0)

    def take(self):
        with self.condition:
            if not self.pending and not self.eof and not self.stopped.is_set():
                self.emit('douyin_queue', session_id=self.session_id, state='waiting')
            while not self.pending and not self.eof and not self.stopped.is_set():
                self.condition.wait()
            if self.stopped.is_set() or not self.pending:
                return None
            return self.pending.popleft()

    def stop(self):
        with self.condition:
            self.stopped.set()
            self.condition.notify_all()

    def close_input(self):
        with self.condition:
            self.eof = True
            self.condition.notify_all()


def read_commands(reader, queue):
    def accept(line):
        try:
            command = json.loads(line)
            if not isinstance(command, dict):
                raise ValueError()
            if command.get('type') == 'stop_douyin':
                queue.stop()
            elif command.get('type') == 'add_douyin_sources':
                command_id = command.get('command_id')
                if (command.get('session_id') != queue.session_id
                        or not isinstance(command_id, str) or not command_id or len(command_id) > 128):
                    raise ValueError()
                queue.append(command.get('sources'), command_id)
        except (ValueError, TypeError, RuntimeError):
            queue.emit('log', message='Invalid Douyin queue command ignored; paste links again if needed.')

    try:
        try:
            descriptor = reader.fileno()
        except (AttributeError, io.UnsupportedOperation):
            descriptor = None
        oversized = False
        pending = b''
        while True:
            if descriptor is not None:
                chunk = os.read(descriptor, 65536)
                if not chunk:
                    return
                pending += chunk
                while b'\n' in pending:
                    line, pending = pending.split(b'\n', 1)
                    if not oversized and len(line) <= MAX_COMMAND_BYTES:
                        accept(line)
                    oversized = False
                if len(pending) > MAX_COMMAND_BYTES:
                    pending = b''
                    oversized = True
                    queue.emit('log', message='Douyin append command too large; paste smaller batches.')
                continue
            line = reader.readline(MAX_COMMAND_BYTES + 1)
            if not line:
                return
            if len(line.encode('utf-8')) > MAX_COMMAND_BYTES:
                if not oversized:
                    queue.emit('log', message='Douyin append command too large; paste smaller batches.')
                oversized = True
            elif not oversized:
                accept(line)
            if line.endswith('\n'):
                oversized = False
    except (OSError, ValueError):
        queue.emit('log', message='Douyin command input closed.')
    finally:
        queue.close_input()


def generate_comment(stopped, used, timeout=30):
    douyin.check_stop(stopped)
    secret = shortlink_client.load_secret()
    douyin.check_stop(stopped)
    process = subprocess.Popen([sys.executable, str(Path(shortlink_client.__file__).resolve()), COMMENT_DESTINATION],
                               cwd=str(douyin.ROOT), stdin=subprocess.DEVNULL,
                               env=dict(os.environ, WORKERLINKS_SECRET=secret),
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               **hidden_process_options())
    deadline = time.monotonic() + timeout
    try:
        while True:
            douyin.check_stop(stopped)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError('Auto Link command timed out; no comment submitted.')
            try:
                output, unused = process.communicate(timeout=min(0.5, remaining))
                break
            except subprocess.TimeoutExpired:
                continue
    finally:
        if process.poll() is None:
            if os.name == 'nt':
                subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                               capture_output=True, timeout=10, **hidden_process_options())
            process.kill()
            process.communicate()
    if process.returncode:
        raise RuntimeError(shortlink_client.ERROR_MESSAGES.get(process.returncode, shortlink_client.ERROR_MESSAGES[1]))
    douyin.check_stop(stopped)
    value = output.decode('utf-8', errors='replace').strip()
    if not shortlink_client.valid_short_url(value) or value in used:
        raise RuntimeError('Auto Link returned no single fresh valid short URL; no comment submitted.')
    used.add(value)
    return value


def page_search_query(name):
    if all(32 <= ord(character) < 127 for character in name):
        return name
    fragments = [fragment.strip() for fragment in re.findall(r'[\x20-\x7e]+', name)]
    fragments = [fragment for fragment in fragments if sum(character.isalnum() for character in fragment) >= 3]
    return max(fragments, key=len) if fragments else name


class DouyinPhone(CommentPhone):
    allow_unicode_keyboard = False
    keyboard_restore_failed = False
    search_open = False

    def search_field(self, window):
        fields = [node for node in window.iter('node') if node.get('class') in
                  ('android.widget.EditText', 'android.widget.AutoCompleteTextView')]
        if len(fields) != 1:
            raise RuntimeError('Cannot identify exactly one Page search field.')
        return fields[0]

    def enter_search(self, text):
        if all(32 <= ord(character) < 127 for character in text):
            self.enter_caption(text)
            return
        if len(text.encode('utf-8')) > 4096:
            raise RuntimeError('Page name exceeds search input limit.')
        try:
            with SearchKeyboard(self, self.allow_unicode_keyboard) as keyboard:
                keyboard.type(text)
        except KeyboardRestoreError:
            self.keyboard_restore_failed = True
            raise

    def recover(self):
        self.recovery_detail = ''
        if self.keyboard_restore_failed:
            self.recovery_detail = 'Keyboard restoration failed; restore the original keyboard manually.'
            return False
        if self.search_open:
            try:
                for unused in range(3):
                    try:
                        window = self.window()
                    except reels.DEVICE_ERRORS as error:
                        self.recovery_detail = str(error)
                        time.sleep(0.5)
                        continue
                    if self.is_home(window):
                        self.search_open = False
                        self.owned_composer = False
                        self.recovery_detail = ''
                        return True
                    if self.is_insights(window) or self.has(window, 'Home') and self.has(window, 'Content'):
                        self.search_open = False
                        break
                    if len(self.comment_fields(window)) != 1 and not self.has(window, 'Search for accounts and profiles'):
                        self.recovery_detail = 'Page search recovery found an unsupported screen; no Back sent.'
                        return False
                    self.back()
                else:
                    self.recovery_detail = self.recovery_detail or 'Page search still open after three recovery steps.'
                    return False
            except reels.DEVICE_ERRORS as error:
                self.recovery_detail = str(error)
                return False
        return super().recover()

    def preflight_search(self, page):
        self.switch_page(page)

    def switch_page(self, page):
        if self.active_page == page['key']:
            window = self.home()
            if self.has(window, page['name']):
                return
            self.active_page = None
        query = page_search_query(page['name'])
        try:
            window, matches_found = self.search_page(page, query)
        except KeyboardRestoreError:
            raise
        except RuntimeError:
            if query == page['name'] or not self.allow_unicode_keyboard:
                raise
            self.emit('log', message='ASCII Page search was not unique; checking full Unicode name.')
            if not self.recover():
                raise RuntimeError('Cannot close Page search safely before Unicode fallback.')
            window, matches_found = self.search_page(page, page['name'])
        self.tap(matches_found[0])
        window = self.wait_window(self.is_home, 'Page switch did not reach Home.')
        if not self.has(window, page['name']):
            raise RuntimeError('Page switch did not verify expected Home name.')
        self.search_open = False
        self.active_page = page['key']

    def search_page(self, page, query):
        window = self.open_switcher(align_top=False)
        self.search_open = True
        if not self.comment_fields(window):
            search = self.label(window, 'Search for accounts and profiles')
            self.tap(reels.clickable(window, search))
        window = self.wait_window(lambda view: len(self.comment_fields(view)) == 1,
                                  'Page search input did not open.')
        field = self.search_field(window)
        self.tap(field)
        old = field.get('text', '')
        if old and old != 'Search for accounts and profiles':
            if len(old) > 1024:
                raise RuntimeError('Cannot safely clear existing Page search.')
            self.shell('input', 'keyevent', 'KEYCODE_MOVE_END')
            self.shell('input', 'keyevent', *(['KEYCODE_DEL'] * len(old)))
            self.wait_window(lambda view: self.search_field(view).get('text', '') in
                             ('', 'Search for accounts and profiles'), 'Page search could not be cleared.')
        self.enter_search(query)
        self.wait_window(lambda view: self.search_field(view).get('text') == query,
                         'Page search did not match requested name.')
        if keyboard_shown(self.shell('dumpsys', 'input_method')):
            self.back()
        previous = None

        def matches(view):
            nonlocal previous
            if self.search_field(view).get('text') != query:
                raise RuntimeError('Page search query changed unexpectedly.')
            entries = reels.switcher_entries(view, allow_static=True)
            signature = tuple(token for token, node in entries)
            stable = signature == previous
            previous = signature
            group, count = None, 0
            for kind, label in signature:
                if kind == 'group':
                    group = label
                elif label == page['name'] and group == page['group']:
                    count += 1
            return stable and count == 1

        window = self.wait_window(matches,
            f'Page search missing or ambiguous: {page["group"]} / {page["name"]}. No scrolling used.')
        group, matches_found = None, []
        for (kind, label), node in reels.switcher_entries(window, allow_static=True):
            if kind == 'group':
                group = label
            elif label == page['name'] and group == page['group']:
                matches_found.append(node)
        if len(matches_found) != 1:
            raise RuntimeError(f'Page search missing or ambiguous: {page["group"]} / {page["name"]}. No scrolling used.')
        return window, matches_found


def run_session(adb, serial, request, emit, reader, phone=None):
    session_id = uuid.UUID(request['session_id']).hex if request.get('session_id') else uuid.uuid4().hex
    douyin.JOB_ROOT.mkdir(parents=True, exist_ok=True)
    with douyin_storage.session_lock(douyin.JOB_ROOT, session_id) as acquired:
        if not acquired:
            raise RuntimeError('Douyin session is already running.')
        result = _run_session(adb, serial, dict(request, session_id=session_id), emit, reader, phone)
    if not douyin_storage.prune_sessions(douyin.JOB_ROOT, emit):
        result.update(ok=False, message=result['message'] + ' Session retention failed; see Progress.')
    return result


def _run_session(adb, serial, request, emit, reader, phone=None):
    resuming = request.get('resume_session') is True
    session_id = uuid.UUID(request['session_id']).hex if request.get('session_id') else uuid.uuid4().hex
    directory = douyin_storage.job_directory(douyin.JOB_ROOT, douyin.JOB_ROOT / session_id)
    saved = None
    if resuming:
        saved = load_session(session_id, serial)
        request = saved['settings']
    created_at = douyin_storage.creation_time(saved, directory) if saved else time.time()
    caption = reels.validate_caption(request.get('caption'))
    mode = request.get('comment_mode', 'Manual')
    if mode not in ('None', 'Manual', 'Auto Link'):
        raise RuntimeError('Invalid Douyin comment mode.')
    comment = reels.validate_comment(request.get('comment', '')) if mode == 'Manual' else ''
    wants_comment = bool(comment) or mode == 'Auto Link'
    queue = LiveQueue(request.get('pages'), session_id, emit, wants_comment)
    if resuming:
        queue.restore(saved['jobs'])
    else:
        queue.append(request.get('sources', [request.get('source', '')]), 'initial')
    if not queue.jobs:
        raise RuntimeError('No valid, unique Douyin videos queued.')
    directory.mkdir(parents=True, exist_ok=resuming)
    emit('douyin_job', directory=str(directory))
    settings = dict(serial=serial, caption=caption, comment=comment, comment_mode=mode,
                    pages=queue.pages, allow_unicode_keyboard=request.get('allow_unicode_keyboard') is True)
    used_links = set(saved.get('used_links', [])) if saved else set()
    used_videos = set(saved.get('used_videos', [])) if saved else set()

    def save(job=None):
        with queue.condition:
            records = [('session.json', dict(session_id=session_id, created_at=created_at,
                                            settings=settings, jobs=queue.jobs,
                                            used_links=sorted(used_links), used_videos=sorted(used_videos)))]
            if job:
                records.insert(0, (job['job_id'] + '.json', job))
            for name, data in records:
                target = directory / name
                temporary = target.with_suffix('.tmp')
                temporary.write_text(json.dumps(data, indent=2), encoding='utf-8')
                temporary.replace(target)

    threading.Thread(target=read_commands, args=(reader, queue), daemon=True).start()
    phone = phone or DouyinPhone(adb, serial, emit)
    phone.allow_unicode_keyboard = request.get('allow_unicode_keyboard') is True

    def accept_video(path):
        with path.open('rb') as video:
            digest = hashlib.file_digest(video, 'sha256').hexdigest()
        if digest in used_videos:
            return False
        used_videos.add(digest)
        save()
        return True

    failure = ''
    try:
        save()
        if not douyin_storage.prune_sessions(douyin.JOB_ROOT, emit):
            raise RuntimeError('Session retention failed; no new videos downloaded. See Progress.')
        douyin.check_stop(queue.stopped)
        if resuming and not phone.is_home(phone.window()):
            raise RuntimeError('Return Meta Business Suite to Home, then click Continue Remaining Jobs again.')
        phone.prepare()
        available = {page['key']: page for page in phone.load_pages()}
        for page in queue.pages:
            if page['key'] not in available or available[page['key']].get('ambiguous'):
                raise RuntimeError(f'Page unavailable or ambiguous: {page["group"]} / {page["name"]}. Load Pages again.')
        while True:
            job = queue.take()
            if job is None:
                break
            job.update(status='Preparing')
            emit('douyin_status', **job)
            save(job)

            try:
                phone.preflight_search(job)
                douyin.check_stop(queue.stopped)
            except KeyboardRestoreError:
                raise
            except douyin.Cancelled:
                raise
            except reels.DEVICE_ERRORS as error:
                job.update(status='Failed', detail=str(error), failed=True,
                           comment_status='Skipped' if wants_comment else 'Not requested')
                emit('douyin_status', **job)
                save(job)
                if not phone.recover():
                    detail = getattr(phone, 'recovery_detail', '')
                    raise RuntimeError(f'Cannot recover Home after Page search; remaining videos skipped. {detail}'.strip())
                continue

            def job_emit(kind, **fields):
                if kind == 'douyin_status':
                    job.update(fields)
                    fields = dict(job)
                    save(job)
                emit(kind, **fields)

            factory = (lambda page: generate_comment(queue.stopped, used_links)) if mode == 'Auto Link' else None
            job['publication_started'] = True
            save(job)
            result = douyin.run_pipeline(adb, serial,
                dict(source=job['source'], caption=caption, comment=comment,
                     pages=[{field: job[field] for field in ('key', 'group', 'name')}]),
                job_emit, queue.stopped, phone, prepared=True, comment_factory=factory,
                accept_video=accept_video, session_id=session_id)
            rows = result.get('douyin_results', [])
            job['failed'] = not result.get('ok') and not result.get('cancelled')
            if rows:
                job.update(rows[0])
            else:
                job.update(status='Failed', detail=result.get('message', 'Worker returned no video result.'))
            for field in ('job_directory', 'cleaned_video'):
                if field in result:
                    job[field] = result[field]
            emit('douyin_status', **job)
            save(job)
            if result.get('fatal'):
                emit('log', message=f'{job["group"]} / {job["name"]}: {job["status"]}. '
                     'Job will not be retried; inspect this Page manually. '
                     'Recovering Home before continuing remaining jobs.')
            if not queue.stopped.is_set() and not phone.recover():
                detail = getattr(phone, 'recovery_detail', '')
                raise RuntimeError(f'Cannot recover Business Suite Home; remaining videos skipped. {detail}'.strip())
    except douyin.Cancelled as error:
        emit('log', message=str(error))
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        failure = str(error)
        emit('log', message=failure)
    finally:
        with queue.condition:
            queue.finished = True
            for job in queue.jobs:
                if job['status'] in ('Queued', 'Preparing', 'Pending'):
                    job.update(status='Skipped', resume_eligible=can_continue_job(job),
                               detail=failure or 'Session stopped before publication.')
                elif job['status'] == 'Publishing':
                    job.update(status='Unknown', detail='Worker ended during publication. Inspect Page before retrying.')
                if job['comment_status'] in ('Pending', 'Posting'):
                    job['comment_status'] = 'Unknown' if job['comment_status'] == 'Posting' else 'Skipped'
                emit('douyin_status', **job)
            save()
    published = sum(job['status'] == 'Published' for job in queue.jobs)
    ok = not failure and all(job['status'] == 'Published' and job['comment_status'] in
                            ('Posted', 'Not requested') for job in queue.jobs)
    message = f'Douyin session: {published}/{len(queue.jobs)} Reels published.'
    cleanup_warnings = sum(job.get('cleanup_status') == 'Failed' for job in queue.jobs)
    if cleanup_warnings:
        message += f' Cleanup warnings: {cleanup_warnings}; see Progress for remaining files.'
    if failure:
        message += ' ' + failure
    cancelled = queue.stopped.is_set() and not failure and not any(
        job.get('failed') or job['status'] in ('Failed', 'Unknown')
        or job['comment_status'] in ('Failed', 'Unknown') for job in queue.jobs)
    return dict(ok=ok, cancelled=cancelled, message=message,
                session_id=session_id, job_directory=str(directory), douyin_results=queue.jobs)
