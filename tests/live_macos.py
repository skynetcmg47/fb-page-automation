import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import shutil
import signal
import socket
import sys
import tempfile
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import android_tools
import copy_media
import douyin
import random_media
import reel_ocr
import start_proxy
from video_processor.core import clean_file
from video_processor.tools import Tools, run


def main():
    parser = argparse.ArgumentParser(description='Opt-in non-publishing Mac acceptance against an authorized Android phone.')
    parser.add_argument('--serial', required=True)
    arguments = parser.parse_args()
    root = Path(__file__).resolve().parent.parent
    folder = Path(tempfile.mkdtemp(prefix='android-macos-acceptance-'))
    adb = start_proxy.find_adb()
    serial = start_proxy.select_device(adb, arguments.serial, timeout=0)
    results = []
    imported = []
    token = 'AndroidToolsMacTest_' + uuid.uuid4().hex
    phone = start_proxy.Phone(adb, serial)

    def test(name, action):
        try:
            action()
            results.append({'name': name, 'status': 'PASS'})
            print('PASS ' + name, flush=True)
        except Exception as error:
            results.append({'name': name, 'status': 'FAIL', 'error': str(error)})
            print('FAIL ' + name + ': ' + str(error), flush=True)

    def discover():
        devices = android_tools.discover_devices(adb)
        assert any(device['serial'] == serial and device['state'] == 'device' for device in devices)
        process = subprocess.run([sys.executable, str(root / 'android_tools.py'), '--worker'],
                                 input=json.dumps({'action': 'discover', 'adb': adb}) + '\n',
                                 capture_output=True, text=True, timeout=30)
        assert process.returncode == 0, process.stderr
        events = [json.loads(line) for line in process.stdout.splitlines()]
        assert any(event.get('type') == 'done' and event.get('ok') is True for event in events), events

    def gui():
        import tkinter as tk

        window = tk.Tk()
        app = android_tools.AndroidToolsApp(window)
        try:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                window.update()
                if app.adb and not app.process:
                    break
                time.sleep(0.05)
            assert app.adb, 'GUI device discovery failed'
            assert any(device['serial'] == serial for device in app.devices), 'Phone absent from GUI'
        finally:
            app.close()
            deadline = time.monotonic() + 15
            while not app.closed and time.monotonic() < deadline:
                window.update()
                time.sleep(0.05)
            assert app.closed, 'GUI did not close cleanly'

    def media():
        from PIL import Image

        tools = Tools.resolve(None, None)
        source = folder / 'Mac test image with spaces.jpg'
        Image.new('RGB', (320, 240), (36, 112, 164)).save(source)
        photo = random_media.prepare_image(source)
        video = folder / 'Mac video with spaces.mp4'
        run([tools.ffmpeg, '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=96x64:rate=12:duration=1',
             '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=44100:duration=1',
             '-c:v', 'libx264', '-c:a', 'aac', '-metadata', 'comment=Mac acceptance fixture', str(video)])
        douyin.check_cleaner()
        cleaned = folder / 'Mac cleaned video.mp4'
        report = clean_file(video, cleaned, tools, False, False, False)
        assert report['ok'], report['verification']['failures']
        for source in (photo, cleaned):
            collection = 'Pictures' if source == photo else 'Movies'
            directory = '/sdcard/' + collection + '/' + token
            destination = copy_media.copy_file(adb, serial, source, 30, directory)
            imported.append(destination)
            copied = subprocess.check_output([adb, '-s', serial, 'exec-out', 'cat', destination], timeout=30)
            assert hashlib.sha256(copied).digest() == hashlib.sha256(source.read_bytes()).digest()

    def screenshot():
        if not phone.shell('pm', 'path', 'local.androidtools.macroverify').startswith('package:'):
            raise RuntimeError('Install the dedicated offline macro verifier before screenshot acceptance.')
        phone.shell('am', 'start', '-W', '-n', 'local.androidtools.macroverify/.VerifyActivity')
        window = phone.window()
        assert window.tag == 'hierarchy'
        image = folder / 'phone.png'
        image.write_bytes(subprocess.check_output([adb, '-s', serial, 'exec-out', 'screencap', '-p'], timeout=20))
        from PIL import Image
        with Image.open(image) as captured:
            captured.verify()
        try:
            reel_ocr.read_preview(adb, serial)
        except RuntimeError as error:
            assert 'Cannot identify unique editor toolbar label' in str(error), error
        else:
            raise AssertionError('Offline verifier must not be recognized as a Reel editor')

    def mirror():
        model = phone.shell('getprop', 'ro.product.model')
        process, log = android_tools.launch_scrcpy(adb, {'serial': serial, 'model': model})
        (folder / 'scrcpy.pid').write_text(str(process.pid))
        try:
            time.sleep(7)
            assert process.poll() is None, log.read_text(errors='replace')
            content = log.read_text(errors='replace')
            assert 'Device:' in content, content
            (folder / 'scrcpy.log').write_text(content)
        finally:
            if process.poll() is None:
                process.send_signal(signal.SIGINT)
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
                print('Test mirror required forced process cleanup after SIGINT timeout.', flush=True)
        recording = folder / 'scrcpy-recording.mp4'
        result = subprocess.run([shutil.which('scrcpy'), '--serial', serial, '--no-window', '--no-audio',
                                 '--no-control', '--record', str(recording), '--time-limit=3'],
                                env=dict(os.environ, ADB=adb), capture_output=True, text=True, timeout=45)
        assert result.returncode == 0, result.stdout + result.stderr
        tools = Tools.resolve(None, None)
        probe = tools.probe(recording)
        assert any(stream['codec_type'] == 'video' for stream in probe['streams']), probe
        decoded = tools.decode(recording)
        assert decoded['ok'], decoded

    def keychain():
        keyring = start_proxy.macos_keychain()
        service = 'fb-page-automation.acceptance.' + uuid.uuid4().hex
        try:
            keyring.set_password(service, 'test', 'disposable-test-value')
            assert keyring.get_password(service, 'test') == 'disposable-test-value'
        finally:
            keyring.delete_password(service, 'test')
        assert keyring.get_password(service, 'test') is None

    def usb_relay():
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            port = listener.getsockname()[1]
        endpoint = f'tcp:{port}'
        if any(endpoint in line.split()[1:] for line in phone.run('reverse', '--list').splitlines()):
            raise RuntimeError('Test relay port already forwarded. No forwarding changed; retry the test.')
        process = subprocess.Popen([sys.executable, str(root / 'proxy-relay.py'), '--port', str(port),
                                    '--log', str(folder / 'relay.log')], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        reverse_added = False
        try:
            process.stdin.write(json.dumps({'host': '127.0.0.1', 'port': 9,
                                            'username': 'test', 'password': 'test'}) + '\n')
            process.stdin.close()
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                assert process.poll() is None, 'Local test relay exited'
                try:
                    with socket.create_connection(('127.0.0.1', port), timeout=1):
                        break
                except OSError:
                    time.sleep(0.1)
            phone.run('reverse', endpoint, endpoint)
            reverse_added = True
            response = phone.shell('curl', '-fsS', '--max-time', '10', '--noproxy', '*',
                                   f'http://127.0.0.1:{port}/health')
            assert json.loads(response)['pid'] == process.pid, response
        finally:
            if reverse_added:
                phone.run('reverse', '--remove', endpoint)
            process.terminate()
            process.wait(timeout=10)
            process.stdout.close()
            process.stderr.close()

    try:
        test('Authorized phone discovery through ADB and JSON worker', discover)
        test('Real Tk desktop discovers phone and closes cleanly', gui)
        test('Image editing, video cleanup, media import, gallery index, and byte hashes', media)
        test('Real screenshot, UI hierarchy, and fail-closed Mac OCR', screenshot)
        test('Native scrcpy mirror starts, captures decodable video, and releases test process', mirror)
        test('Real macOS Keychain roundtrip and test-secret removal', keychain)
        test('Phone reaches real local relay through temporary USB reverse forwarding', usb_relay)
    finally:
        for destination in imported:
            try:
                phone.shell('content', 'delete', '--uri', 'content://media/external/file',
                            '--where', "_data='" + destination.replace('/sdcard', '/storage/emulated/0', 1) + "'")
                phone.shell('rm', '-f', '--', destination)
                assert phone.shell('sh', '-c', 'test ! -e ' + destination + '; echo $?').strip() == '0'
            except Exception as error:
                results.append({'name': 'Test media cleanup', 'status': 'FAIL', 'error': str(error)})
        for collection in ('Pictures', 'Movies'):
            directory = '/sdcard/' + collection + '/' + token
            phone.shell('sh', '-c', 'rmdir ' + directory + ' 2>/dev/null || true')
            indexed_directory = directory.replace('/sdcard', '/storage/emulated/0', 1)
            phone.shell('content', 'delete', '--uri', 'content://media/external/file',
                        '--where', "_data='" + indexed_directory + "'")
        (folder / 'results.json').write_text(json.dumps({'results': results}, indent=2))
    print('RESULTS ' + str(folder))
    print(f'SUMMARY {sum(result["status"] == "PASS" for result in results)}/{len(results)}')
    return 1 if any(result['status'] == 'FAIL' for result in results) else 0


if __name__ == '__main__':
    raise SystemExit(main())
