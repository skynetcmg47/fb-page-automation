import json
import csv
import io
import os
from pathlib import Path
import subprocess
import shutil
import tempfile

from start_proxy import hidden_process_options


def preview_next_point(result):
    width, height = result['width'], result['height']
    if not (100 <= width <= 10000 and 200 <= height <= 10000):
        raise RuntimeError('Invalid preview screenshot dimensions.')
    anchors = {}
    for label in ('Audio', 'Edit', 'Effects', 'Text', 'Stickers', 'Next'):
        matches = [word for word in result['words'] if word['text'].casefold() == label.casefold()
                   and word['top'] >= height * 0.80]
        if len(matches) != 1:
            raise RuntimeError(f'Cannot identify unique editor toolbar label: {label}. No OCR tap made.')
        anchors[label] = matches[0]
    positions = [anchors[label]['left'] for label in anchors]
    baselines = [anchors[label]['top'] for label in anchors]
    if positions != sorted(set(positions)) or max(baselines) - min(baselines) > height * 0.03:
        raise RuntimeError('Editor toolbar layout does not match expected order. No OCR tap made.')
    target = anchors['Next']
    if (target['left'] < width * 0.75 or target['width'] <= 0 or target['height'] <= 0
            or target['left'] + target['width'] > width or target['top'] + target['height'] > height):
        raise RuntimeError('Next label is outside expected editor toolbar. No OCR tap made.')
    return int(target['left'] + target['width'] / 2), int(target['top'] + target['height'] / 2)


def read_preview(adb, serial):
    script = Path(__file__).with_suffix('.ps1')
    powershell = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    with tempfile.TemporaryDirectory(prefix='android-reel-preview-') as directory:
        image = Path(directory) / 'preview.png'
        with image.open('wb') as output:
            screenshot = subprocess.run([str(adb), '-s', serial, 'exec-out', 'screencap', '-p'],
                                        stdout=output, stderr=subprocess.PIPE, timeout=15,
                                        **hidden_process_options())
        if screenshot.returncode or not image.is_file() or not 32 < image.stat().st_size < 20 * 1024 * 1024:
            raise RuntimeError('Cannot capture editor preview safely.')
        if os.name != 'nt':
            return preview_next_point(read_tesseract(image))
        result = subprocess.run([str(powershell), '-NoLogo', '-NoProfile', '-NonInteractive',
                                 '-ExecutionPolicy', 'Bypass', '-File', str(script), '-ImagePath', str(image)],
                                capture_output=True, text=True, encoding='utf-8', errors='replace',
                                timeout=25, **hidden_process_options())
        if result.returncode:
            raise RuntimeError('Windows English OCR could not read editor toolbar. No fallback tap made.')
        try:
            return preview_next_point(json.loads(result.stdout))
        except (ValueError, KeyError, TypeError) as error:
            raise RuntimeError('Invalid Windows OCR result. No fallback tap made.') from error


def read_tesseract(image):
    from PIL import Image

    executable = shutil.which('tesseract')
    if not executable:
        raise RuntimeError('English OCR requires Tesseract. On macOS, run: brew install tesseract')
    with Image.open(image) as screenshot:
        width, height = screenshot.size
        top = int(height * 0.80)
        toolbar = image.with_name('toolbar.png')
        screenshot.crop((0, top, width, height)).save(toolbar)
    result = subprocess.run([executable, str(toolbar), 'stdout', '-l', 'eng', '--psm', '11', 'tsv'],
                            capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=25)
    if result.returncode:
        raise RuntimeError('English OCR could not read editor toolbar. No fallback tap made.')
    try:
        words = [{'text': row['text'].strip(), 'left': int(row['left']),
                  'top': int(row['top']) + top, 'width': int(row['width']), 'height': int(row['height'])}
                 for row in csv.DictReader(io.StringIO(result.stdout), delimiter='\t')
                 if row['level'] == '5' and row['text'].strip()]
        return {'width': width, 'height': height, 'words': words}
    except (ValueError, KeyError, TypeError) as error:
        raise RuntimeError('Invalid OCR result. No fallback tap made.') from error
