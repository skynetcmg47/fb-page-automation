from contextlib import ExitStack
from http.client import HTTPException
from pathlib import Path
import os
import random
import sys
from urllib.request import HTTPRedirectHandler, Request, build_opener
import uuid
import warnings

MAX_IMAGE_BYTES = 20 * 1024 * 1024
DOWNLOAD_TIMEOUT = 30
MAX_COUNT = 50
IMAGE_SIZE = 1000
MAX_IMAGE_PIXELS = 20_000_000
DEFAULT_PHOTO_TYPE = 'people'
PHOTO_TYPES = {'people': 'People / avatars',
               'mixed': 'Mixed: people + scenery',
               'scenery': 'Scenery'}

def validate_count(count):
    if type(count) is not int or not 1 <= count <= MAX_COUNT:
        raise RuntimeError(f'Image count must be a whole number from 1 to {MAX_COUNT}.')
    return count

def validate_photo_type(photo_type):
    if not isinstance(photo_type, str) or photo_type not in PHOTO_TYPES:
        raise RuntimeError('Photo type must be people, mixed, or scenery.')
    return photo_type

def require_pillow():
    try:
        from PIL import Image, ImageEnhance, ImageOps
    except ImportError as error:
        prefix = '& ' if os.name == 'nt' else ''
        raise RuntimeError('Random photo editing requires Pillow. Install it with '
                           f'{prefix}"{sys.executable}" -m pip install Pillow') from error
    return Image, ImageEnhance, ImageOps

def prepare_image(path):
    Image, ImageEnhance, ImageOps = require_pillow()
    path = Path(path)
    output = path.with_name(f'{path.stem}_edited_{uuid.uuid4().hex}.jpg')
    created = False
    try:
        with warnings.catch_warnings(), ExitStack() as images:
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            source = images.enter_context(Image.open(path))
            if source.format != 'JPEG':
                raise RuntimeError('Downloaded photo is not a JPEG image.')
            if source.width * source.height > MAX_IMAGE_PIXELS:
                raise RuntimeError('Downloaded photo exceeds the 20 megapixel limit.')
            source.load()
            oriented = images.enter_context(ImageOps.exif_transpose(source))
            rgb = images.enter_context(oriented.convert('RGB'))
            cropped = images.enter_context(ImageOps.fit(
                rgb, (IMAGE_SIZE, IMAGE_SIZE), method=Image.Resampling.LANCZOS,
                bleed=random.uniform(0.01, 0.03)))
            brightened = images.enter_context(ImageEnhance.Brightness(cropped).enhance(
                random.uniform(0.96, 1.04)))
            contrasted = images.enter_context(ImageEnhance.Contrast(brightened).enhance(
                random.uniform(0.96, 1.04)))
            colored = images.enter_context(ImageEnhance.Color(contrasted).enhance(
                random.uniform(0.94, 1.06)))
            clean = images.enter_context(Image.new('RGB', colored.size))
            clean.paste(colored)
            with output.open('xb') as target:
                created = True
                clean.save(target, format='JPEG', quality=92)
            with Image.open(output) as verified:
                if (verified.format != 'JPEG' or verified.mode != 'RGB'
                        or verified.size != (IMAGE_SIZE, IMAGE_SIZE)):
                    raise RuntimeError('Edited photo failed JPEG verification.')
                verified.load()
            if output.read_bytes() == path.read_bytes():
                raise RuntimeError('Edited photo is identical to the download.')
        return output
    except Exception as error:
        if created:
            output.unlink(missing_ok=True)
        raise RuntimeError(f'Photo editing failed: {error}') from error

class HttpsRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        if not new_url.lower().startswith('https://'):
            raise RuntimeError('Image download redirected to a non-HTTPS URL.')
        return super().redirect_request(request, response, code, message, headers, new_url)

def download_image(directory, photo_type=DEFAULT_PHOTO_TYPE, index=0):
    validate_photo_type(photo_type)
    source = ('people', 'scenery')[index % 2] if photo_type == 'mixed' else photo_type
    seed = uuid.uuid4().hex
    if source == 'people':
        url = f'https://i.pravatar.cc/{IMAGE_SIZE}?u={seed}'
        prefix = 'pravatar'
    else:
        url = f'https://picsum.photos/seed/{seed}/{IMAGE_SIZE}/{IMAGE_SIZE}.jpg'
        prefix = 'picsum'
    path = Path(directory) / f'{prefix}_{seed}.jpg'
    request = Request(url,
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
