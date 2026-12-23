from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile

from reels import page_key

CACHE_PATH = Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'AndroidTools' / 'douyin-pages.json'


def _read_cache():
    try:
        cache = json.loads(CACHE_PATH.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {'version': 1, 'devices': {}}
    if (not isinstance(cache, dict) or type(cache.get('version')) is not int
            or cache['version'] != 1 or not isinstance(cache.get('devices'), dict)):
        raise ValueError('Unsupported or invalid saved Pages file.')
    return cache


def _page_records(pages):
    if not isinstance(pages, list):
        raise ValueError('Saved Pages must be a list.')
    records = []
    keys = set()
    for page in pages:
        if (not isinstance(page, dict)
                or not all(isinstance(page.get(field), str) and page[field] for field in ('group', 'name'))
                or not isinstance(page.get('ambiguous'), bool)):
            raise ValueError('Invalid saved Page identity.')
        key = page_key(page['group'], page['name'])
        if page.get('key') != key or key in keys:
            raise ValueError('Invalid or repeated saved Page key.')
        keys.add(key)
        records.append({field: page[field] for field in ('key', 'group', 'name', 'ambiguous')})
    return records


def load_pages(serial):
    cache = _read_cache()
    if serial not in cache['devices']:
        return None
    entry = cache['devices'][serial]
    if not isinstance(entry, dict) or not isinstance(entry.get('loaded_at'), str):
        raise ValueError('Invalid saved Pages timestamp.')
    loaded_at = datetime.fromisoformat(entry['loaded_at'])
    if loaded_at.tzinfo is None:
        raise ValueError('Saved Pages timestamp requires a timezone.')
    try:
        loaded_at = loaded_at.astimezone(timezone.utc)
    except OverflowError as error:
        raise ValueError('Invalid saved Pages timestamp.') from error
    return {'loaded_at': loaded_at.isoformat(), 'pages': _page_records(entry.get('pages'))}


def save_pages(serial, pages):
    if not isinstance(serial, str) or not serial:
        raise ValueError('Pages require a device serial.')
    entry = {'loaded_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
             'pages': _page_records(pages)}
    try:
        cache = _read_cache()
    except ValueError:
        cache = {'version': 1, 'devices': {}}
    cache['devices'][serial] = entry
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=CACHE_PATH.parent,
                                         prefix=CACHE_PATH.name + '.', suffix='.tmp', delete=False) as output:
            temporary = Path(output.name)
            json.dump(cache, output, ensure_ascii=True, indent=2)
            output.write('\n')
        os.replace(temporary, CACHE_PATH)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return entry
