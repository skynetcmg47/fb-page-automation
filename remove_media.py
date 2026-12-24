from pathlib import PurePosixPath
import re
import subprocess

from copy_media import device_shell, IMAGE_EXTENSIONS, VIDEO_EXTENSIONS

MEDIA_URI = 'content://media/external/file'
REEL_ALBUM = re.compile(r'AndroidToolsReel_[0-9a-f]{32}')


def sql_string(value):
    return "'" + value.replace("'", "''") + "'"


def imported_path(value, root):
    if value.startswith('/sdcard/'):
        value = root + value[len('/sdcard'):]
    path = PurePosixPath(value)
    if str(path) != value or '..' in path.parts:
        return None
    if path.suffix.lower() not in IMAGE_EXTENSIONS | VIDEO_EXTENSIONS:
        return None
    parent = path.parent
    if parent == PurePosixPath(root, 'Pictures', 'Imports'):
        return str(path)
    if parent.parent == PurePosixPath(root, 'Movies') and (
            parent.name == 'Imports' or REEL_ALBUM.fullmatch(parent.name)):
        return str(path)
    return None


def check_path(adb, serial, path):
    resolved = device_shell(
        adb, serial, 'sh', '-c',
        'if [ -L "$1" ]; then exit 1; '
        'elif [ -e "$1" ]; then readlink -f "$1"; '
        'else printf "%s" "$1"; fi', 'android-tools', path)
    if resolved != path:
        raise RuntimeError(f'Unsafe media path; no deletion allowed: {path}')


def query_imports(adb, serial, root):
    prefixes = [base + suffix for base in (root, '/sdcard') for suffix in (
        '/Pictures/Imports/', '/Movies/Imports/', '/Movies/AndroidToolsReel_')]
    scope = ' OR '.join(f'substr(_data,1,{len(prefix)})={sql_string(prefix)}'
                        for prefix in prefixes)
    output = device_shell(
        adb, serial, 'content', 'query', '--uri', MEDIA_URI,
        '--projection', '_id:_data', '--where', f'media_type IN (1,3) AND ({scope})')
    entries = {}
    if output.strip() == 'No result found.':
        return entries
    if not output:
        raise RuntimeError('Media library query returned no verifiable response; nothing removed.')
    for line in output.splitlines():
        match = re.fullmatch(r'Row: \d+ _id=(\d+), _data=(.+)', line)
        if not match:
            raise RuntimeError(f'Cannot safely read media library response: {line[:200]}')
        row_id, original = match.groups()
        path = imported_path(original, root)
        if path:
            entries.setdefault(path, []).append((row_id, original))
    return entries


def remove_imported_media(adb, serial, emit):
    root = device_shell(adb, serial, 'readlink', '-f', '/sdcard')
    if not re.fullmatch(r'/storage/(?:emulated/\d+|[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4})', root):
        raise RuntimeError(f'Cannot safely resolve phone shared storage: {root!r}')
    entries = snapshot_imports(adb, serial, root)
    total = len(entries)
    failures = 0
    for index, (path, rows) in enumerate(sorted(entries.items()), 1):
        emit('progress', current=index - 1, total=total,
             message=f'Removing imported media {index}/{total}: {PurePosixPath(path).name}')
        try:
            check_path(adb, serial, str(PurePosixPath(path).parent))
            check_path(adb, serial, path)
            for row_id, original in rows:
                output = device_shell(
                    adb, serial, 'content', 'delete', '--uri', MEDIA_URI,
                    '--where', f'_id={row_id} AND _data={sql_string(original)}')
                if not re.fullmatch(r'Deleted \d+ rows\.', output.strip()):
                    raise RuntimeError(f'Media library deletion not verified: {output[:200]}')
            check_path(adb, serial, path)
            device_shell(adb, serial, 'rm', '-f', '--', path)
            device_shell(adb, serial, 'sh', '-c',
                         'if [ -e "$1" ] || [ -L "$1" ]; then exit 1; fi',
                         'android-tools', path)
            emit('log', message=f'Removed imported media: {path}')
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            failures += 1
            emit('log', message=f'FAILED: {path}: {error}')
        emit('progress', current=index, total=total,
             message=f'Processed {index}/{total} imported media files')
    summary = f'{total - failures}/{total} imported photos/videos removed from phone and library.'
    try:
        remaining = snapshot_imports(adb, serial, root)
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        return {'ok': False, 'message': f'{summary} Final verification failed: {error}'}
    if remaining or failures:
        return {'ok': False, 'message': f'{summary} {failures} failed; '
                f'{len(remaining)} imported files/library entries remain. See Progress for details.'}
    return {'ok': True, 'message': summary + ' No imported media remain. '
            'Camera photos, other albums, and PC originals kept.'}


def remove_reel_import(adb, serial, destination):
    root = device_shell(adb, serial, 'readlink', '-f', '/sdcard')
    if not re.fullmatch(r'/storage/(?:emulated/\d+|[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4})', root):
        raise RuntimeError(f'Cannot safely resolve phone shared storage: {root!r}')
    path = imported_path(destination, root)
    if not path or not REEL_ALBUM.fullmatch(PurePosixPath(path).parent.name):
        raise RuntimeError('Cleanup requires an exact generated Reel import path.')
    album = str(PurePosixPath(path).parent)
    for target in (root + '/Movies', album, path):
        check_path(adb, serial, target)
    for row_id, original in query_imports(adb, serial, root).get(path, []):
        output = device_shell(adb, serial, 'content', 'delete', '--uri', MEDIA_URI,
                              '--where', f'_id={row_id} AND _data={sql_string(original)}')
        if not re.fullmatch(r'Deleted \d+ rows\.', output.strip()):
            raise RuntimeError(f'Media library deletion not verified: {output[:200]}')
    check_path(adb, serial, path)
    device_shell(adb, serial, 'rm', '-f', '--', path)
    device_shell(adb, serial, 'sh', '-c',
                 'if [ -e "$1" ] || [ -L "$1" ]; then exit 1; fi', 'android-tools', path)
    if path in query_imports(adb, serial, root):
        raise RuntimeError(f'Gallery entry remains after deletion: {path}')
    check_path(adb, serial, album)
    device_shell(adb, serial, 'sh', '-c',
                 'if [ -d "$1" ]; then '
                 'if [ -z "$(find "$1" -mindepth 1 -maxdepth 1 -print -quit)" ]; then '
                 'rmdir -- "$1" || exit 1; fi; fi', 'android-tools', album)
    return f'Removed phone video and gallery entry: {path}; empty import album removed when applicable.'

def snapshot_imports(adb, serial, root):
    entries = query_imports(adb, serial, root)
    for folder in ('Pictures', 'Movies'):
        base = root + '/' + folder
        check_path(adb, serial, base)
        output = device_shell(
            adb, serial, 'sh', '-c',
            'if [ -d "$1" ]; then '
            'find "$1" -mindepth 1 -maxdepth 1 -type d -print0; fi',
            'android-tools', base)
        for album in filter(None, output.split('\0')):
            if not imported_path(album + '/probe.jpg', root):
                continue
            check_path(adb, serial, album)
            files = device_shell(adb, serial, 'find', album, '-mindepth', '1',
                                 '-maxdepth', '1', '-type', 'f', '-print0')
            for filename in filter(None, files.split('\0')):
                path = imported_path(filename, root)
                if not path or str(PurePosixPath(path).parent) != album:
                    continue
                entries.setdefault(path, [])
    for path in entries:
        check_path(adb, serial, str(PurePosixPath(path).parent))
        check_path(adb, serial, path)
    return entries
