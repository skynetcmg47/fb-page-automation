import http.cookiejar
import http.client
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import reels
import douyin_storage
from start_proxy import hidden_process_options

ROOT = Path(__file__).resolve().parent
CLEANER_ROOT = ROOT
JOB_ROOT = Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'AndroidTools' / 'douyin-jobs'
SAVETIK_PAGE = 'https://savetik.io/vi/douyin-video-downloader'
SAVETIK_API = 'https://savetik.io/api/ajaxSearch'
MEDIA_HOSTS = ('douyinvod.com', 'tiktokcdn.com', 'zjcdn.com', 'byteoversea.com',
               'snapcdn.app', 'tik-cdn.com')
MAX_VIDEO_BYTES = 1024 * 1024 * 1024


class Cancelled(RuntimeError):
    pass


def check_stop(stopped):
    if stopped.is_set():
        raise Cancelled('Stopped; no further submissions will be made.')


def normalize_source(value):
    if not isinstance(value, str):
        raise RuntimeError('Paste one Douyin video link or shared text.')
    links = list(dict.fromkeys(re.findall(r'https?://[^\s<>"\u3000]+', value)))
    if len(links) != 1:
        raise RuntimeError('Paste exactly one Douyin video link or shared text.')
    link = links[0].rstrip(".,;!?)\u3002\uff0c\uff09\u3011\u201d'")
    try:
        parsed = urllib.parse.urlsplit(link)
        host = (parsed.hostname or '').lower()
        valid_port = parsed.port in (None, 443)
    except ValueError:
        raise RuntimeError('Douyin link contains an invalid host or port.') from None
    if (parsed.scheme != 'https' or parsed.username or parsed.password or not valid_port
            or host not in ('v.douyin.com', 'www.douyin.com', 'douyin.com')):
        raise RuntimeError('Use an HTTPS douyin.com or v.douyin.com video link.')
    if host == 'v.douyin.com':
        valid_path = re.fullmatch(r'/[A-Za-z0-9_-]+/?', parsed.path)
    else:
        valid_path = re.fullmatch(r'/video/\d+/?', parsed.path)
    if not valid_path:
        raise RuntimeError('Only individual Douyin videos are supported, not profiles or collections.')
    return urllib.parse.urlunsplit(('https', host, parsed.path, parsed.query, ''))


def media_url(value):
    if not isinstance(value, str):
        return False
    try:
        parsed = urllib.parse.urlsplit(value)
        host = (parsed.hostname or '').lower()
        valid_port = parsed.port in (None, 443)
    except ValueError:
        return False
    return (parsed.scheme == 'https' and not parsed.username and not parsed.password and valid_port
            and any(host == suffix or host.endswith('.' + suffix) for suffix in MEDIA_HOSTS))


class SavetikHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.anchors = []
        self.anchor = None
        self.carousel = False
        self.stack = []
        self.action_seen = False

    def handle_starttag(self, tag, attributes):
        attributes = dict(attributes)
        if set(attributes.get('class', '').split()) & {'photo-list', 'image-list'}:
            self.carousel = True
        action = 'dl-action' in attributes.get('class', '').split()
        self.action_seen = self.action_seen or action
        if tag not in ('area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr'):
            self.stack.append((tag, action))
        if tag == 'a':
            self.anchor = [attributes.get('href', ''), '', any(action for tag, action in self.stack)]

    def handle_data(self, value):
        if self.anchor is not None:
            self.anchor[1] += value + ' '

    def handle_endtag(self, tag):
        if tag == 'a' and self.anchor is not None:
            self.anchors.append(self.anchor)
            self.anchor = None
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break


def pick_video(payload):
    if not isinstance(payload, dict) or payload.get('status') != 'ok':
        raise RuntimeError('Savetik could not resolve this video.')
    html = payload.get('data')
    if not isinstance(html, str) or not html:
        raise RuntimeError('Savetik response contains no download results.')
    parser = SavetikHTML()
    parser.feed(html)
    if parser.carousel:
        raise RuntimeError('Douyin photo carousels are not supported.')
    candidates = []
    for href, label, in_action in parser.anchors:
        if parser.action_seen and not in_action:
            continue
        label = label.lower()
        if not media_url(href) or 'mp3' in label:
            continue
        if 'watermark' in label and 'without' not in label and 'no watermark' not in label:
            continue
        if not ('mp4' in label or '.mp4' in href.lower() or 'mime_type=video_mp4' in href.lower()):
            continue
        host = urllib.parse.urlsplit(href).hostname
        redirect = any(host == suffix or host.endswith('.' + suffix)
                       for suffix in ('snapcdn.app', 'tik-cdn.com'))
        candidates.append(((redirect, 'hd' not in label.split()), href))
    if not candidates:
        raise RuntimeError('Savetik returned no supported MP4 video link.')
    return min(candidates, key=lambda item: item[0])[1]


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        parsed = urllib.parse.urlsplit(new_url)
        if not media_url(new_url) and not (parsed.scheme == 'https' and parsed.netloc == 'savetik.io'):
            raise RuntimeError('Download redirected to an unsupported host; stopped safely.')
        return super().redirect_request(request, response, code, message, headers, new_url)


def open_request(opener, request):
    try:
        return opener.open(request, timeout=30)
    except urllib.error.HTTPError as error:
        if error.code in (401, 403, 429, 503):
            raise RuntimeError(f'Savetik/CDN access blocked or rate limited (HTTP {error.code}). '
                               'No challenge bypass or automatic retry attempted.') from None
        raise RuntimeError(f'Savetik/CDN request failed (HTTP {error.code}).') from None
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError):
        raise RuntimeError('Savetik/CDN connection failed or timed out.') from None


def download_video(source, destination, emit, stopped):
    check_stop(stopped)
    opener = urllib.request.build_opener(SafeRedirect(),
                                        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    opener.addheaders = [('User-Agent', 'AndroidTools/1.0'), ('Accept', '*/*')]
    with open_request(opener, SAVETIK_PAGE) as response:
        response.read(1024 * 1024)
    check_stop(stopped)
    body = urllib.parse.urlencode({'q': source, 'lang': 'vi'}).encode('ascii')
    request = urllib.request.Request(SAVETIK_API, data=body, headers={
        'Origin': 'https://savetik.io', 'Referer': SAVETIK_PAGE,
        'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
        'X-Requested-With': 'XMLHttpRequest',
    })
    with open_request(opener, request) as response:
        raw = response.read(2 * 1024 * 1024 + 1)
    if len(raw) > 2 * 1024 * 1024:
        raise RuntimeError('Savetik response exceeded size limit.')
    try:
        url = pick_video(json.loads(raw))
    except (ValueError, UnicodeError):
        raise RuntimeError('Savetik returned invalid JSON or an access challenge.') from None
    check_stop(stopped)
    temporary = destination.with_suffix('.part')
    created = False
    started = time.monotonic()
    try:
        with open_request(opener, url) as response, temporary.open('xb') as output:
            created = True
            content_type = response.headers.get('Content-Type', '').lower()
            if any(kind in content_type for kind in ('text/', 'json', 'image/')):
                raise RuntimeError('Download response is not video.')
            size = 0
            expected = response.headers.get('Content-Length')
            expected = int(expected) if expected and expected.isdigit() else None
            if expected is not None and expected > MAX_VIDEO_BYTES:
                raise RuntimeError('Video exceeds 1 GiB limit.')
            while True:
                check_stop(stopped)
                if time.monotonic() - started > 1200:
                    raise RuntimeError('Video download exceeded 20 minutes.')
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_VIDEO_BYTES:
                    raise RuntimeError('Video exceeds 1 GiB limit.')
                output.write(chunk)
            if not size or expected is not None and expected != size:
                raise RuntimeError('Video download is empty or incomplete.')
        check_stop(stopped)
        temporary.rename(destination)
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError):
        raise RuntimeError('Video download failed; partial file discarded.') from None
    finally:
        if created:
            temporary.unlink(missing_ok=True)
    emit('log', message=f'Download saved: {destination}')


def cleaner_command():
    if not (CLEANER_ROOT / 'video_processor' / '__main__.py').is_file():
        raise RuntimeError(f'Video cleaner missing: {CLEANER_ROOT}')
    environment_python = CLEANER_ROOT / '.venv' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
    return [str(environment_python if environment_python.is_file() else Path(sys.executable))]


def check_cleaner():
    command = cleaner_command()
    try:
        result = subprocess.run(command + ['-c',
            'import sys; assert sys.version_info >= (3, 11); import av; '
            'from video_processor.tools import Tools; Tools.resolve(None, None)'],
            cwd=str(CLEANER_ROOT), stdin=subprocess.DEVNULL, capture_output=True,
            text=True, encoding='utf-8', errors='replace', timeout=45, **hidden_process_options())
    except subprocess.TimeoutExpired:
        raise RuntimeError(f'Video cleaner dependency check timed out after 45 seconds using {command[0]}. '
                           'Check FFmpeg and FFprobe availability before retrying.') from None
    except OSError as error:
        raise RuntimeError(f'Could not start video cleaner dependency check using {command[0]} '
                           f'in {CLEANER_ROOT}: {error}') from None
    if result.returncode:
        detail = result.stderr.strip()[-2000:] or result.stdout.strip()[-2000:]
        raise RuntimeError('Cleaner needs Python 3.11+, PyAV, FFmpeg and FFprobe. '
                           'Install the bundled cleaner dependencies with python -m pip install -e ".[sei]" '
                           'from the Android Tools repo before retrying. '
                           f'Interpreter: {command[0]}. {detail}'.rstrip())
    return command


def clean_video(command, source, destination, stopped, emit):
    check_stop(stopped)
    arguments = command + ['-m', 'video_processor', 'clean', str(source),
                           '--output', str(destination), '--json']
    process = subprocess.Popen(arguments, cwd=str(CLEANER_ROOT), stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               **hidden_process_options())
    started = time.monotonic()
    announced = False
    while True:
        try:
            stdout, stderr = process.communicate(timeout=0.25)
            break
        except subprocess.TimeoutExpired:
            if stopped.is_set() and not announced:
                emit('log', message='Stop requested; waiting for cleaner to finish safely. No upload will follow.')
                announced = True
            if time.monotonic() - started > 1800:
                if os.name == 'nt':
                    subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                                   capture_output=True, **hidden_process_options())
                else:
                    process.kill()
                process.communicate()
                raise RuntimeError('Video cleaning exceeded 30 minutes; publication stopped.')
    try:
        report = json.loads(stdout)
    except (ValueError, UnicodeError):
        raise RuntimeError('Cleaner returned an invalid report; publication stopped.') from None
    destination.with_name('cleaning-report.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    check_stop(stopped)
    if not isinstance(report, dict):
        raise RuntimeError('Cleaner returned an invalid report; publication stopped.')
    verification = report.get('verification')
    if not isinstance(verification, dict) or not isinstance(verification.get('sei'), dict):
        raise RuntimeError('Cleaner did not provide full verification; publication stopped.')
    sei = verification['sei']
    if (process.returncode or report.get('ok') is not True or report.get('dry_run') is not False
            or report.get('metadata_only') is not False or report.get('original_unchanged') is not True
            or verification.get('ok') is not True or sei.get('checked') is not True
            or sei.get('unsupported_video_streams') or sei.get('encoder_message_count') != 0
            or not destination.is_file() or destination.stat().st_size == 0):
        raise RuntimeError('Full tags + encoder SEI cleaning was not verified. '
                           'No video uploaded. Inspect cleaning-report.json.')
    return report


def run_pipeline(adb, serial, request, emit, stopped, phone=None, prepared=False,
                 comment_factory=None, accept_video=None, session_id=None):
    source = normalize_source(request.get('source'))
    caption = reels.validate_caption(request.get('caption'))
    comment = reels.validate_comment(request.get('comment', ''))
    pages = reels.validate_pages(request.get('pages'))
    job = None
    try:
        check_stop(stopped)
        emit('progress', current=0, total=3, message='Checking cleaner dependencies...')
        command = check_cleaner()
        check_stop(stopped)
        job = douyin_storage.create_job(JOB_ROOT, session_id)
        emit('douyin_job', directory=str(job))
        emit('log', message=f'Job reports kept at {job}; published video copies are removed. '
             'Cleaning does not remove proprietary invisible watermarks.')
        emit('progress', current=0, total=3, message='Downloading Douyin video through Savetik...')
        original = job / 'original.mp4'
        cleaned = job / 'cleaned.mp4'
        download_video(source, original, emit, stopped)
        if accept_video is not None and not accept_video(original):
            raise RuntimeError('Duplicate downloaded video in this session; no publication started.')
        emit('progress', current=1, total=3, message='Cleaning tags and known encoder SEI; verifying output...')
        clean_video(command, original, cleaned, stopped, emit)
        check_stop(stopped)
        emit('progress', current=2, total=3, message='Cleaned video verified. Preparing Facebook publication...')
        if phone is None:
            from reel_comments import CommentPhone
            phone = CommentPhone(adb, serial, emit)
        result = reels.publish_batch(adb, serial,
                                     dict(video=str(cleaned), caption=caption, comment=comment, pages=pages),
                                     emit, stopped, phone, status_event='douyin_status',
                                     results_key='douyin_results', prepared=prepared,
                                     comment_factory=comment_factory, cleanup_imported=True)
        result.update(job_directory=str(job), cleaned_video=str(cleaned))
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        result = {'ok': False, 'cancelled': isinstance(error, Cancelled), 'message': str(error),
                  'douyin_results': [dict(page, status='Skipped', detail=f'No publication started. {error}',
                                         comment_status='Skipped' if comment or comment_factory else 'Not requested',
                                         comment_detail='') for page in pages]}
        if job:
            result['job_directory'] = str(job)
    if job:
        rows = result.get('douyin_results', [])
        if rows and all(row.get('status') == 'Published' for row in rows):
            try:
                douyin_storage.remove_local_videos(JOB_ROOT, job)
                for row in rows:
                    row['cleanup_detail'] = row.get('cleanup_detail', '') + ' PC original and cleaned video removed.'
                    if row.get('cleanup_status') != 'Failed':
                        row['cleanup_status'] = 'Removed'
                emit('log', message=f'Removed published PC video copies: {job}')
            except (OSError, RuntimeError, ValueError) as error:
                for row in rows:
                    row.update(cleanup_status='Failed', cleanup_detail=row.get('cleanup_detail', '') +
                               f' PC cleanup failed: {error}')
            for row in rows:
                emit('douyin_status', **row)
            if any(row.get('cleanup_status') == 'Failed' for row in rows):
                warning = 'Media cleanup warning; publication unchanged. ' + rows[0]['cleanup_detail']
                emit('log', message=warning)
                result['message'] += ' ' + warning
        (job / 'result.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    return result


def run_publish_worker(adb, serial, request, emit, reader):
    from douyin_queue import run_session
    return run_session(adb, serial, request, emit, reader)
