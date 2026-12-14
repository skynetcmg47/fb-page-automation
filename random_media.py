from http.client import HTTPException
from pathlib import Path
from urllib.request import HTTPRedirectHandler, Request, build_opener
import uuid

MAX_IMAGE_BYTES = 20 * 1024 * 1024
DOWNLOAD_TIMEOUT = 30
MAX_COUNT = 50

def validate_count(count):
    if type(count) is not int or not 1 <= count <= MAX_COUNT:
        raise RuntimeError(f'Image count must be a whole number from 1 to {MAX_COUNT}.')
    return count

class HttpsRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        if not new_url.lower().startswith('https://'):
            raise RuntimeError('Image download redirected to a non-HTTPS URL.')
        return super().redirect_request(request, response, code, message, headers, new_url)

def download_image(directory):
    seed = uuid.uuid4().hex
    path = Path(directory) / f'picsum_{seed}.jpg'
    request = Request(f'https://picsum.photos/seed/{seed}/1080/1920.jpg',
                      headers={'Accept': 'image/jpeg', 'User-Agent': 'AndroidTools/1.0'})
    opener = build_opener(HttpsRedirectHandler())
    try:
        with opener.open(request, timeout=DOWNLOAD_TIMEOUT) as response:
            if response.headers.get_content_type() != 'image/jpeg':
                raise RuntimeError('Image source did not return a JPEG image.')
            length_header = response.headers.get('Content-Length')
            expected_size = None
            if length_header is not None:
                try:
                    expected_size = int(length_header)
                except ValueError as error:
                    raise RuntimeError('Image source returned an invalid Content-Length.') from error
                if expected_size < 0 or expected_size > MAX_IMAGE_BYTES:
                    raise RuntimeError('Image download exceeds the 20 MB limit or has an invalid size.')
            size = 0
            with path.open('xb') as output:
                while True:
                    chunk = response.read(min(64 * 1024, MAX_IMAGE_BYTES - size + 1))
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > MAX_IMAGE_BYTES:
                        raise RuntimeError('Image download exceeds the 20 MB limit.')
                    output.write(chunk)
            if size == 0:
                raise RuntimeError('Image source returned an empty image.')
            if expected_size is not None and size != expected_size:
                raise RuntimeError('Image download was incomplete (size mismatch).')
        with path.open('rb') as image:
            signature = image.read(3)
            if size >= 2:
                image.seek(-2, 2)
            else:
                image.seek(0)
            ending = image.read(2)
        if signature != b'\xff\xd8\xff' or ending != b'\xff\xd9':
            raise RuntimeError('Image source returned an invalid or incomplete JPEG image.')
        return path
    except HTTPException as error:
        path.unlink(missing_ok=True)
        raise RuntimeError(f'Image download failed: {error}') from error
    except Exception:
        path.unlink(missing_ok=True)
        raise
