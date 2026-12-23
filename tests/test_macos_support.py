import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import android_tools
import posts
import reel_ocr
import start_proxy
from video_processor import launcher
from video_processor.desktop import open_directory

try:
    from PIL import Image, ImageDraw
except ImportError:
    Image = None


@unittest.skipUnless(sys.platform == 'darwin', 'macOS integration')
class MacSupportTests(unittest.TestCase):
    def test_cleaner_launcher_check_and_launch(self):
        for arguments in (['--check'], []):
            with self.subTest(arguments=arguments), mock.patch.object(sys, 'argv', ['launcher', *arguments]), \
                    mock.patch.object(launcher.subprocess, 'Popen') as process, \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(launcher.main(), 0)
                if arguments:
                    process.assert_not_called()
                else:
                    self.assertEqual(process.call_args.args[0], [sys.executable, '-m', 'video_processor.gui'])
                    self.assertNotIn('creationflags', process.call_args.kwargs)

    def test_finder_uses_argument_list(self):
        with mock.patch('video_processor.desktop.subprocess.Popen') as process:
            open_directory(Path('/tmp/folder with spaces & symbols'))
        self.assertEqual(process.call_args.args[0], ['open', '/tmp/folder with spaces & symbols'])

    def test_sdk_adb_found_without_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executable = root / 'sdk/platform-tools/adb'
            executable.parent.mkdir(parents=True)
            executable.touch()
            with mock.patch.object(start_proxy.shutil, 'which', return_value=None), \
                    mock.patch.object(start_proxy, 'ROOT', root), \
                    mock.patch.dict(os.environ, {'ANDROID_HOME': str(root / 'sdk')}):
                self.assertEqual(start_proxy.find_adb(), str(executable))

    def test_windows_adb_is_not_selected_on_mac(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            windows_adb = root / 'tools/scrcpy/adb.exe'
            windows_adb.parent.mkdir(parents=True)
            windows_adb.touch()
            with mock.patch.object(start_proxy.shutil, 'which', return_value=None), \
                    mock.patch.object(start_proxy, 'ROOT', root), \
                    mock.patch.object(start_proxy.Path, 'home', return_value=root), \
                    mock.patch.dict(os.environ, {'ANDROID_HOME': str(root / 'sdk')}), \
                    mock.patch.object(start_proxy.urllib.request, 'urlopen', side_effect=RuntimeError('download')) as download:
                with self.assertRaisesRegex(RuntimeError, 'download'):
                    start_proxy.find_adb()
                self.assertIn('platform-tools-latest-darwin.zip', download.call_args.args[0])

    def test_keychain_credentials_never_written_to_marker(self):
        config = {'host': 'proxy.test', 'port': 8080, 'username': 'test-user', 'password': 'private-test-password'}
        backend = mock.Mock()
        backend.get_password.return_value = json.dumps(config)
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(start_proxy, 'CREDENTIALS', Path(directory) / 'marker'), \
                mock.patch.object(start_proxy, 'macos_keychain', return_value=backend):
            start_proxy.save_config(config)
            self.assertEqual(start_proxy.load_config(), config)
            self.assertNotIn(config['password'], start_proxy.CREDENTIALS.read_text())
            self.assertEqual(start_proxy.CREDENTIALS.stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(backend.set_password.call_args.args[2]), config)

    def test_missing_keychain_item_fails_closed(self):
        backend = mock.Mock()
        backend.get_password.return_value = None
        with mock.patch.object(start_proxy, 'macos_keychain', return_value=backend):
            with self.assertRaisesRegex(RuntimeError, 'Cannot read saved proxy credentials'):
                start_proxy.load_config()

    def test_keychain_backend_is_native_macos(self):
        from keyring.backends.macOS import Keyring

        self.assertIsInstance(start_proxy.macos_keychain(), Keyring)

    def test_locked_keychain_has_safe_actionable_error(self):
        backend = mock.Mock()
        backend.get_password.side_effect = Exception('private backend details')
        backend.set_password.side_effect = Exception('private backend details')
        with mock.patch.object(start_proxy, 'macos_keychain', return_value=backend):
            with self.assertRaisesRegex(RuntimeError, 'Unlock your login Keychain') as read:
                start_proxy.load_config()
            with self.assertRaisesRegex(RuntimeError, 'No plaintext fallback') as write:
                start_proxy.save_config({'password': 'never written'})
        self.assertNotIn('private backend details', str(read.exception))
        self.assertNotIn('private backend details', str(write.exception))

    def test_all_tabs_fit_default_window(self):
        import tkinter as tk
        from tkinter import ttk

        root = tk.Tk()
        app = android_tools.AndroidToolsApp(root, auto_refresh=False)
        try:
            for tab in app.notebook.tabs():
                app.notebook.select(tab)
                root.update()
                pending = [root]
                while pending:
                    widget = pending.pop()
                    pending.extend(widget.winfo_children())
                    if not isinstance(widget, ttk.Button) or not widget.winfo_ismapped():
                        continue
                    with self.subTest(tab=app.notebook.tab(tab, 'text'), button=widget.cget('text')):
                        left = widget.winfo_rootx() - root.winfo_rootx()
                        top = widget.winfo_rooty() - root.winfo_rooty()
                        self.assertGreaterEqual(left, 0)
                        self.assertGreaterEqual(top, 0)
                        self.assertLessEqual(left + widget.winfo_width(), root.winfo_width())
                        self.assertLessEqual(top + widget.winfo_height(), root.winfo_height())
                        self.assertGreaterEqual(widget.winfo_width(), widget.winfo_reqwidth())
        finally:
            app.close()
            while not app.closed:
                root.update()

    def test_scrcpy_uses_native_executable_and_selected_adb(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            adb = root / 'adb'
            adb.touch()
            with mock.patch.object(android_tools, 'SCRCPY_DIRECTORY', root / 'scrcpy'), \
                    mock.patch.object(android_tools.shutil, 'which', return_value='/opt/homebrew/bin/scrcpy'), \
                    mock.patch.object(android_tools.subprocess, 'Popen') as process:
                _, log = android_tools.launch_scrcpy(str(adb), {'serial': 'PHONE', 'model': 'Test Phone'})
                self.assertTrue(log.is_file())
                self.assertEqual(process.call_args.args[0][0], '/opt/homebrew/bin/scrcpy')
                self.assertEqual(process.call_args.kwargs['env']['ADB'], str(adb.resolve()))
                self.assertNotIn('creationflags', process.call_args.kwargs)

    def test_relay_does_not_kill_unrecognized_process(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'relay.pid').write_text('123')
            with mock.patch.object(start_proxy, 'ROOT', root), \
                    mock.patch.object(start_proxy.subprocess, 'run', return_value=mock.Mock(returncode=0, stdout='unrelated')), \
                    mock.patch.object(start_proxy.os, 'kill') as kill:
                with self.assertRaisesRegex(RuntimeError, 'unrecognized process'):
                    start_proxy.stop_owned_relay({'pid': 123})
                kill.assert_not_called()

    def test_relay_accepts_exact_macos_framework_reexec(self):
        with tempfile.TemporaryDirectory(prefix='relay paths with spaces ') as directory:
            root = Path(directory)
            (root / 'relay.pid').write_text('123')
            framework = root / 'Resources/Python.app/Contents/MacOS/Python'
            framework.parent.mkdir(parents=True)
            framework.touch()
            command = [str(framework.resolve()), '-u', str(root / 'proxy-relay.py'), '--log', str(root / 'relay.log')]
            with mock.patch.object(start_proxy, 'ROOT', root), \
                    mock.patch.object(sys, 'base_prefix', str(root)), \
                    mock.patch.object(start_proxy.subprocess, 'run', return_value=mock.Mock(returncode=0, stdout=' '.join(command))), \
                    mock.patch.object(start_proxy, 'health', side_effect=OSError('stopped')), \
                    mock.patch.object(start_proxy.os, 'kill') as kill:
                start_proxy.stop_owned_relay({'pid': 123})
                kill.assert_called_once_with(123, start_proxy.signal.SIGTERM)

    def test_cleaner_command_file_works_from_other_directory(self):
        root = Path(__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory(prefix='Mac launcher spaces ') as directory:
            copied = Path(directory) / 'repo with spaces & symbols'
            copied.mkdir()
            for name in ('Open Video Cleaner.command', 'macos-env.sh'):
                shutil.copy2(root / name, copied / name)
            shutil.copytree(root / 'video_processor', copied / 'video_processor',
                            ignore=shutil.ignore_patterns('__pycache__'))
            (copied / '.venv').symlink_to(root / '.venv', target_is_directory=True)
            result = subprocess.run([str(copied / 'Open Video Cleaner.command'), '--check'],
                                    cwd=directory, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn('Startup check passed', result.stdout)


@unittest.skipUnless(Image, 'Pillow required')
class ImageSafetyTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / 'review.png'
        self.rectangles = [(20, 20 + index * 60, 60, 60 + index * 60) for index in range(4)]

    def image(self, selected=(0,), outline=True):
        image = Image.new('RGB', (240, 300), 'white')
        draw = ImageDraw.Draw(image)
        for index, rectangle in enumerate(self.rectangles):
            draw.rectangle(rectangle, fill=(20, 120, 220) if index in selected else 'white',
                           outline=(180, 180, 180) if outline else None, width=3)
        image.save(self.path)

    def test_publish_now_without_boost_passes(self):
        self.image()
        posts.verify_review_pixels(self.path, self.rectangles)

    def test_any_other_selection_or_no_selection_rejected(self):
        for selected in ((), (1,), (2,), (0, 1), (0, 2), (0, 3)):
            with self.subTest(selected=selected):
                self.image(selected)
                with self.assertRaises(RuntimeError):
                    posts.verify_review_pixels(self.path, self.rectangles)

    def test_unreadable_outline_rejected(self):
        self.image(outline=False)
        with self.assertRaises(RuntimeError):
            posts.verify_review_pixels(self.path, self.rectangles)

    def test_malformed_bounds_rejected(self):
        self.image()
        for rectangles in ([], self.rectangles[:3], [(-1, 20, 60, 60)] * 4,
                           [(0, 0, 400, 400)] * 4, [(0, 0, 40.0, 40)] * 4):
            with self.subTest(rectangles=rectangles), self.assertRaises(RuntimeError):
                posts.verify_review_pixels(self.path, rectangles)

    def test_tesseract_coordinates_rebased_to_screen(self):
        Image.new('RGB', (1000, 2000), 'white').save(self.path)
        result = mock.Mock(returncode=0, stdout='level\tleft\ttop\twidth\theight\ttext\n5\t900\t100\t60\t30\tNext\n')
        with mock.patch.object(reel_ocr.shutil, 'which', return_value='/opt/homebrew/bin/tesseract'), \
                mock.patch.object(reel_ocr.subprocess, 'run', return_value=result):
            read = reel_ocr.read_tesseract(self.path)
        self.assertEqual(read['words'][0]['top'], 1700)
        self.assertEqual((read['width'], read['height']), (1000, 2000))

    def test_missing_or_failed_ocr_never_returns_tap(self):
        self.image()
        with mock.patch.object(reel_ocr.shutil, 'which', return_value=None):
            with self.assertRaisesRegex(RuntimeError, 'Tesseract'):
                reel_ocr.read_tesseract(self.path)
        with mock.patch.object(reel_ocr.shutil, 'which', return_value='tesseract'), \
                mock.patch.object(reel_ocr.subprocess, 'run', return_value=mock.Mock(returncode=1)):
            with self.assertRaisesRegex(RuntimeError, 'No fallback tap made'):
                reel_ocr.read_tesseract(self.path)

    @unittest.skipUnless(sys.platform == 'darwin' and shutil.which('tesseract'), 'macOS Tesseract required')
    def test_real_tesseract_recognizes_strict_editor_toolbar(self):
        from PIL import ImageFont

        image = Image.new('RGB', (1440, 2960), 'white')
        draw = ImageDraw.Draw(image)
        font = ImageFont.truetype('/System/Library/Fonts/Supplemental/Arial.ttf', 36)
        for label, left in zip(('Audio', 'Edit', 'Effects', 'Text', 'Stickers', 'Next'), (20, 240, 440, 660, 860, 1300)):
            draw.text((left, 2800), label, font=font, fill='black')
        image.save(self.path)
        target = reel_ocr.preview_next_point(reel_ocr.read_tesseract(self.path))
        self.assertGreater(target[0], 1300)
        self.assertTrue(2800 <= target[1] <= 2860)


if __name__ == '__main__':
    unittest.main()
