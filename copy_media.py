import argparse
from datetime import datetime
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time
from urllib.parse import quote
import uuid

from start_proxy import adb_run, find_adb, hidden_process_options, select_device


IMAGE_EXTENSIONS = frozenset({
    '.jpg', '.jpeg', '.png', '.gif', '.webp', '.bmp', '.heic', '.heif',
    '.avif', '.dng',
})
VIDEO_EXTENSIONS = frozenset({
    '.mp4', '.m4v', '.mov', '.mkv', '.webm', '.avi', '.3gp', '.3gpp', '.ts',
    '.mpeg', '.mpg', '.mts', '.m2ts',
})


def pick_files():
    try:
        import tkinter
        from tkinter import filedialog
    except ImportError as error:
        raise RuntimeError('File picker requires Tkinter. Install Python with Tcl/Tk support, '
                           'or pass file paths on the command line.') from error
    root = tkinter.Tk()
    root.withdraw()
    root.attributes('-topmost', True)
    image_patterns = ' '.join('*' + extension for extension in sorted(IMAGE_EXTENSIONS))
    video_patterns = ' '.join('*' + extension for extension in sorted(VIDEO_EXTENSIONS))
    try:
        return filedialog.askopenfilenames(
            parent=root,
            title='Select photos and videos to copy to Android',
            filetypes=[
                ('Photos and videos', image_patterns + ' ' + video_patterns),
                ('Photos', image_patterns),
                ('Videos', video_patterns),
                ('All files', '*.*'),
            ],
        )
    finally:
        root.destroy()


def prepare_files(filenames):
    files = []
    seen = set()
    for filename in filenames:
        path = Path(filename).expanduser().resolve()
        if not path.is_file():
            raise RuntimeError(f'File does not exist: {path}')
        if path.suffix.lower() not in IMAGE_EXTENSIONS | VIDEO_EXTENSIONS:
            raise RuntimeError(f'Unsupported photo/video extension: {path.name}')
        if path.stat().st_size == 0:
            raise RuntimeError(f'File is empty: {path}')
        if path not in seen:
            seen.add(path)
            files.append(path)
    return files


def device_shell(adb, serial, *arguments, timeout=45):
    return adb_run(adb, '-s', serial, 'shell', shlex.join(arguments), timeout=timeout)


def media_destination(path):
    if path.suffix.lower() in IMAGE_EXTENSIONS:
        folder, collection = 'Pictures', 'images/media'
    else:
        folder, collection = 'Movies', 'video/media'
    stem = re.sub(r'[^A-Za-z0-9_-]+', '_', path.stem).strip('_')[:70] or 'media'
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    filename = f'{stem}_{timestamp}_{uuid.uuid4().hex}{path.suffix.lower()}'
    return f'/sdcard/{folder}/Imports/{filename}', collection


def verify_index(adb, serial, destination, collection, expected_size, scan_timeout):
    filename = destination.rsplit('/', 1)[-1]
    selection = f"_display_name='{filename}' AND _size={expected_size}"
    deadline = time.monotonic() + scan_timeout
    last_result = ''
    while True:
        last_result = device_shell(
            adb, serial, 'content', 'query',
            '--uri', f'content://media/external/{collection}',
            '--projection', '_id:_display_name:_size', '--where', selection,
        )
        if re.search(r'\b_id=\d+', last_result) and filename in last_result:
            return
        if time.monotonic() >= deadline:
            detail = f' Media query: {last_result[:500]}' if last_result else ''
            raise RuntimeError(
                f'File copied to {destination}, but photo-library indexing was not verified. '
                'Format may be unsupported by this device, or scanning may need more time.' + detail
            )
        time.sleep(1)


def copy_file(adb, serial, path, scan_timeout, destination_directory=None):
    destination, collection = media_destination(path)
    if destination_directory is not None:
        if not re.fullmatch(r'/sdcard/(?:Movies|Pictures)/[A-Za-z0-9_-]+', destination_directory):
            raise RuntimeError('Invalid media destination directory.')
        destination = destination_directory + '/' + destination.rsplit('/', 1)[-1]
    expected_size = path.stat().st_size
    device_shell(adb, serial, 'mkdir', '-p', destination.rsplit('/', 1)[0])
    result = subprocess.run([str(adb), '-s', serial, 'push', str(path), destination],
                            capture_output=True, text=True, encoding='utf-8', errors='replace',
                            **hidden_process_options())
    if result.stdout.strip():
        print(result.stdout.strip(), flush=True)
    if result.stderr.strip():
        print(result.stderr.strip(), file=sys.stderr, flush=True)
    if result.returncode:
        raise RuntimeError(f'ADB copy failed for {path.name}; partial file may remain at {destination}')
    actual_size = device_shell(adb, serial, 'stat', '-c', '%s', destination)
    if actual_size.strip() != str(expected_size):
        raise RuntimeError(f'Copy size mismatch at {destination}: expected {expected_size}, got {actual_size}')
    device_shell(
        adb, serial, 'am', 'broadcast',
        '-a', 'android.intent.action.MEDIA_SCANNER_SCAN_FILE',
        '-d', 'file://' + quote(destination, safe='/'),
    )
    verify_index(adb, serial, destination, collection, expected_size, scan_timeout)
    return destination


def positive_seconds(value):
    seconds = int(value)
    if seconds <= 0:
        raise argparse.ArgumentTypeError('Timeout must be greater than zero.')
    return seconds


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='Pick photos/videos and copy them into a connected Android photo library.',
    )
    parser.add_argument('files', nargs='*', help='Files to copy; opens a multi-select picker if omitted.')
    parser.add_argument('--adb', metavar='PATH', help='Path to the ADB executable.')
    parser.add_argument('--serial', help='ADB device serial; prompts when multiple devices are connected.')
    parser.add_argument('--wait', type=positive_seconds, default=120, metavar='SECONDS',
                        help='Device connection wait (default: 120).')
    parser.add_argument('--scan-timeout', type=positive_seconds, default=30, metavar='SECONDS',
                        help='Media indexing wait per file (default: 30).')
    args = parser.parse_args(argv)
    filenames = args.files or pick_files()
    if not filenames:
        print('No files selected. Nothing copied.')
        return 0
    files = prepare_files(filenames)
    adb = find_adb(args.adb)
    serial = select_device(adb, args.serial, timeout=args.wait)
    failures = []
    succeeded = 0
    for index, path in enumerate(files, 1):
        print(f'\n[{index}/{len(files)}] {path.name}', flush=True)
        try:
            destination = copy_file(adb, serial, path, args.scan_timeout)
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            failures.append((path, str(error)))
            print(f'FAILED: {error}', file=sys.stderr, flush=True)
            continue
        succeeded += 1
        print(f'Library verified: {destination}', flush=True)
    print(f'\nFinished: {succeeded}/{len(files)} files copied and indexed. Originals kept on PC.')
    if failures:
        print('Files requiring attention:', file=sys.stderr)
        for path, error in failures:
            print(f'  {path}: {error}', file=sys.stderr)
        return 1
    print('Open your phone gallery; check the Imports album or device folders. '
          'Cloud backup is not enabled by this script.')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print('\nCancelled. Completed copies remain on the device.', file=sys.stderr)
        sys.exit(130)
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        print(f'Error: {error}', file=sys.stderr)
        sys.exit(1)
