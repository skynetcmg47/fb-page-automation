import http.client
import json
import os
from pathlib import Path
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request

ORIGIN = 'https://short.dudutools.store'
SHORTLINK_HOST = 'short.dudutools.store'
CREDENTIALS_PATH = Path(__file__).resolve().with_name('.shortlink-credentials.json')
MAX_RESPONSE_BYTES = 64 * 1024
ERROR_MESSAGES = {
    1: 'Auto Link request failed; no comment submitted.',
    2: 'Set WORKERLINKS_SECRET or configure .shortlink-credentials.json in Android Tools.',
    3: 'Auto Link access denied (HTTP 401/403). Check WORKERLINKS_SECRET and Cloudflare access rules; no comment submitted.',
    4: 'Auto Link request timed out; no comment submitted.',
    5: 'Auto Link connection failed; no comment submitted.',
    6: 'Auto Link returned an invalid response; no comment submitted.',
    7: 'Auto Link refused an HTTP redirect; no comment submitted.',
    8: 'Auto Link rate limit reached (HTTP 429); no comment submitted.',
    9: 'Auto Link service returned an HTTP error; no comment submitted.',
    10: 'Auto Link requires an absolute HTTP(S) destination outside the short-link origin, without credentials.',
}


class ShortlinkError(RuntimeError):
    def __init__(self, code, message=None):
        super().__init__(message or ERROR_MESSAGES.get(code, ERROR_MESSAGES[1]))
        self.code = code


def validate_secret(secret):
    if (not isinstance(secret, str) or not secret.strip()
            or any(not 32 <= ord(character) < 127 for character in secret)):
        raise ShortlinkError(2, 'Invalid WORKERLINKS_SECRET. Use a nonempty printable ASCII secret without control characters.')
    return secret


def load_secret():
    secret = os.environ.get('WORKERLINKS_SECRET')
    if secret:
        return validate_secret(secret)
    try:
        with CREDENTIALS_PATH.open('rb') as source:
            data = source.read(16385)
        if len(data) > 16384:
            raise ValueError()
        config = json.loads(data)
        if not isinstance(config, dict):
            raise ValueError()
    except FileNotFoundError:
        raise ShortlinkError(2) from None
    except (OSError, ValueError, UnicodeError, RecursionError):
        raise ShortlinkError(2, 'Cannot read .shortlink-credentials.json. Restore valid JSON containing WORKERLINKS_SECRET.') from None
    return validate_secret(config.get('WORKERLINKS_SECRET'))


def validate_destination(destination):
    try:
        if not isinstance(destination, str) or not destination or any(
                not 32 < ord(character) < 127 for character in destination):
            raise ValueError()
        parsed = urllib.parse.urlsplit(destination)
        port = parsed.port
        if (parsed.scheme not in ('http', 'https') or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or (parsed.scheme == 'https' and parsed.hostname == SHORTLINK_HOST and port in (None, 443))):
            raise ValueError()
    except ValueError:
        raise ShortlinkError(10) from None
    return destination


def valid_short_url(value):
    if not isinstance(value, str) or not value or any(
            not 32 < ord(character) < 127 for character in value):
        return False
    try:
        parsed = urllib.parse.urlsplit(value)
        return (parsed.scheme == 'https' and parsed.hostname == SHORTLINK_HOST
                and parsed.port in (None, 443) and parsed.username is None and parsed.password is None
                and parsed.path not in ('', '/') and not parsed.query and not parsed.fragment)
    except ValueError:
        return False


class RejectRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        raise ShortlinkError(7)


def create_link(destination, secret=None, timeout=15):
    destination = validate_destination(destination)
    secret = load_secret() if secret is None else validate_secret(secret)
    request = urllib.request.Request(ORIGIN + '/api/links',
        data=json.dumps({'url': destination, 'count': 1}).encode('utf-8'),
        headers={'Authorization': 'Bearer ' + secret, 'Content-Type': 'application/json',
                 'Accept': 'application/json', 'User-Agent': 'AndroidTools/1.0'}, method='POST')
    opener = urllib.request.build_opener(RejectRedirects())
    try:
        with opener.open(request, timeout=timeout) as response:
            data = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as error:
        status = error.code
        error.close()
        code = 3 if status in (401, 403) else 8 if status == 429 else 7 if 300 <= status < 400 else 9
        raise ShortlinkError(code) from None
    except urllib.error.URLError as error:
        code = 4 if isinstance(error.reason, (TimeoutError, socket.timeout)) else 5
        raise ShortlinkError(code) from None
    except (TimeoutError, socket.timeout):
        raise ShortlinkError(4) from None
    except (OSError, http.client.HTTPException):
        raise ShortlinkError(5) from None
    if len(data) > MAX_RESPONSE_BYTES:
        raise ShortlinkError(6)
    try:
        result = json.loads(data)
    except (ValueError, UnicodeError, RecursionError):
        raise ShortlinkError(6) from None
    links = result.get('links') if isinstance(result, dict) else None
    if not isinstance(links, list) or len(links) != 1 or not valid_short_url(links[0]):
        raise ShortlinkError(6)
    return links[0]


def main(argv=None):
    arguments = sys.argv[1:] if argv is None else argv
    if len(arguments) != 1:
        print('Usage: python shortlink_client.py <destination-url>', file=sys.stderr)
        return 10
    try:
        print(create_link(arguments[0]))
    except ShortlinkError as error:
        print(str(error), file=sys.stderr)
        return error.code
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
