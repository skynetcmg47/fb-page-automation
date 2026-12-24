import io
import json
from pathlib import PurePosixPath
import re
import subprocess
import tkinter as tk
import unittest
from unittest import mock

import android_tools
import remove_media

ROOT = '/storage/emulated/0'
PHOTO = ROOT + '/Pictures/Imports/photo.jpg'
VIDEO = ROOT + '/Movies/Imports/video.mp4'
REEL = ROOT + '/Movies/AndroidToolsReel_' + 'a' * 32 + '/reel.mp4'


class FakePhone:
    def __init__(self, files=(), rows=()):
        self.files = set(files)
        self.rows = dict(rows)
        self.commands = []
        self.fail_paths = set()
        self.redirects = {}
        self.delete_output = None
        self.query_output = None
        self.keep_rows = False
        self.removed_albums = []

    def shell(self, adb, serial, *arguments, **kwargs):
        if adb != 'adb' or serial != 'PHONE':
            raise AssertionError('Wrong device selected')
        self.commands.append(arguments)
        command = arguments[0]
        if arguments == ('readlink', '-f', '/sdcard'):
            return ROOT
        if arguments[:2] == ('content', 'query'):
            if self.query_output is not None:
                return self.query_output
            return '\n'.join(f'Row: {index} _id={row_id}, _data={path}'
                             for index, (row_id, path) in enumerate(self.rows.items())) or 'No result found.'
        if arguments[:2] == ('content', 'delete'):
            if self.delete_output is not None:
                return self.delete_output
            selection = arguments[-1]
            row_id = int(re.match(r'_id=(\d+) AND _data=', selection).group(1))
            original = self.rows.get(row_id)
            if original in self.fail_paths:
                raise RuntimeError('Permission denied')
            if original and not self.keep_rows:
                if selection != f'_id={row_id} AND _data={remove_media.sql_string(original)}':
                    raise AssertionError('Unsafe row selection')
                self.rows.pop(row_id)
            return 'Deleted 1 rows.'
        if command == 'rm':
            if arguments[:3] != ('rm', '-f', '--') or len(arguments) != 4:
                raise AssertionError('Removal must target exactly one file, never recurse')
            path = arguments[-1]
            if path in self.fail_paths:
                raise RuntimeError('Permission denied')
            self.files.discard(path)
            return ''
        if command == 'find':
            album = arguments[1]
            return ''.join(path + '\0' for path in sorted(self.files)
                           if str(PurePosixPath(path).parent) == album)
        if command == 'sh':
            script, path = arguments[2], arguments[-1]
            if 'readlink -f' in script:
                return self.redirects.get(path, path)
            if 'rmdir --' in script:
                if not any(str(PurePosixPath(item).parent) == path for item in self.files):
                    self.removed_albums.append(path)
                return ''
            if 'find ' in script:
                albums = {str(PurePosixPath(item).parent) for item in self.files}
                return ''.join(album + '\0' for album in sorted(albums)
                               if str(PurePosixPath(album).parent) == path)
            if '[ -e "$1" ] ||' in script:
                if path in self.files:
                    raise RuntimeError('File still exists')
                return ''
        raise AssertionError(f'Unexpected shell command: {arguments}')


class RemoveMediaTests(unittest.TestCase):
    def run_phone(self, phone):
        self.emit = mock.Mock()
        with mock.patch('remove_media.device_shell', side_effect=phone.shell):
            return remove_media.remove_imported_media('adb', 'PHONE', self.emit)

    def test_indexed_unindexed_reels_and_stale_rows_removed_other_media_kept(self):
        camera = ROOT + '/DCIM/Camera/photo.jpg'
        other = ROOT + '/Pictures/Other/photo.jpg'
        note = ROOT + '/Pictures/Imports/keep.txt'
        stale = ROOT + '/Movies/Imports/missing.mp4'
        phone = FakePhone([PHOTO, VIDEO, REEL, camera, other, note],
                          [(1, PHOTO), (2, REEL), (3, stale)])
        result = self.run_phone(phone)
        self.assertTrue(result['ok'], result)
        self.assertIn('4/4', result['message'])
        self.assertEqual(phone.files, {camera, other, note})
        self.assertEqual(phone.rows, {})
        self.assertEqual(self.emit.call_args.kwargs['current'], 4)

    def test_sdcard_aliases_deduplicated_and_sql_names_escaped(self):
        photo = ROOT + "/Pictures/Imports/O'Brien; $(touch bad).jpg"
        alias = photo.replace(ROOT, '/sdcard')
        phone = FakePhone([photo], [(1, alias), (2, photo)])
        result = self.run_phone(phone)
        self.assertTrue(result['ok'], result)
        self.assertIn('1/1', result['message'])
        removals = [command for command in phone.commands if command[0] == 'rm']
        self.assertEqual(removals, [('rm', '-f', '--', photo)])
        self.assertFalse(phone.rows)

    def test_empty_library_succeeds_without_delete_commands(self):
        phone = FakePhone()
        result = self.run_phone(phone)
        self.assertTrue(result['ok'], result)
        self.assertIn('0/0', result['message'])
        self.assertFalse(any(command[0] == 'rm' or command[:2] == ('content', 'delete')
                             for command in phone.commands))

    def test_partial_failure_continues_and_reports_remaining(self):
        phone = FakePhone([PHOTO, VIDEO], [(1, PHOTO), (2, VIDEO)])
        phone.fail_paths.add(VIDEO)
        result = self.run_phone(phone)
        self.assertFalse(result['ok'])
        self.assertIn('1/2', result['message'])
        self.assertIn('1 failed', result['message'])
        self.assertEqual(phone.files, {VIDEO})
        self.assertEqual(phone.rows, {2: VIDEO})

    def test_malformed_queries_fail_before_deletion(self):
        for output in ('', 'Error while accessing provider: Permission denied', 'Row: 0 _id=1'):
            with self.subTest(output=output):
                phone = FakePhone([PHOTO])
                phone.query_output = output
                with self.assertRaises(RuntimeError):
                    self.run_phone(phone)
                self.assertEqual(phone.files, {PHOTO})

    def test_symlink_or_redirected_paths_fail_before_deletion(self):
        for path in (ROOT + '/Pictures', ROOT + '/Pictures/Imports', PHOTO):
            with self.subTest(path=path):
                phone = FakePhone([PHOTO], [(1, PHOTO)])
                phone.redirects[path] = ROOT + '/DCIM/Camera'
                with self.assertRaisesRegex(RuntimeError, 'Unsafe media path'):
                    self.run_phone(phone)
                self.assertEqual(phone.rows, {1: PHOTO})
                self.assertEqual(phone.files, {PHOTO})

    def test_provider_failure_does_not_fallback_to_file_deletion(self):
        phone = FakePhone([PHOTO], [(1, PHOTO)])
        phone.delete_output = 'Error while accessing provider'
        result = self.run_phone(phone)
        self.assertFalse(result['ok'])
        self.assertEqual(phone.files, {PHOTO})
        self.assertFalse(any(command[0] == 'rm' for command in phone.commands))

    def test_final_library_verification_catches_silent_provider_failure(self):
        phone = FakePhone([PHOTO], [(1, PHOTO)])
        phone.keep_rows = True
        result = self.run_phone(phone)
        self.assertFalse(result['ok'])
        self.assertIn('1 imported files/library entries remain', result['message'])

    def test_unsafe_storage_roots_never_scanned(self):
        for root in ('/', '/sdcard', '/storage/emulated/0/..', 'Error: permission denied'):
            with self.subTest(root=root), mock.patch('remove_media.device_shell', return_value=root) as shell:
                with self.assertRaisesRegex(RuntimeError, 'safely resolve'):
                    remove_media.remove_imported_media('adb', 'PHONE', mock.Mock())
                self.assertEqual(shell.call_count, 1)

    def test_only_exact_import_albums_and_media_extensions_allowed(self):
        for path in (ROOT + '/DCIM/Camera/photo.jpg', ROOT + '/Pictures/ImportsOther/photo.jpg',
                     ROOT + '/Pictures/Imports/nested/photo.jpg',
                     ROOT + '/Pictures/Imports/../other.jpg',
                     ROOT + '/Movies/AndroidToolsReel_other/video.mp4',
                     ROOT + '/Movies/AndroidToolsReel_' + 'a' * 32 + 'extra/video.mp4',
                     ROOT + '/Pictures/Imports/document.pdf'):
            with self.subTest(path=path):
                self.assertIsNone(remove_media.imported_path(path, ROOT))
        for path in (PHOTO, VIDEO, REEL, PHOTO.replace('.jpg', '.HEIC')):
            self.assertEqual(remove_media.imported_path(path, ROOT), path)


class ReelImportCleanupTests(unittest.TestCase):
    def run_cleanup(self, phone, destination=REEL):
        with mock.patch('remove_media.device_shell', side_effect=phone.shell):
            return remove_media.remove_reel_import('adb', 'PHONE', destination)

    def test_exact_video_and_alias_rows_removed_other_imports_kept(self):
        phone = FakePhone([REEL, PHOTO, VIDEO], [(1, REEL), (2, REEL.replace(ROOT, '/sdcard')), (3, PHOTO)])
        self.run_cleanup(phone, REEL.replace(ROOT, '/sdcard'))
        self.assertEqual(phone.files, {PHOTO, VIDEO})
        self.assertEqual(phone.rows, {3: PHOTO})
        self.assertEqual(phone.removed_albums, [str(PurePosixPath(REEL).parent)])

    def test_nonempty_album_is_not_removed(self):
        sibling = str(PurePosixPath(REEL).parent / 'other.mp4')
        phone = FakePhone([REEL, sibling], [(1, REEL)])
        self.run_cleanup(phone)
        self.assertEqual(phone.files, {sibling})
        self.assertFalse(phone.removed_albums)

    def test_missing_file_and_stale_gallery_rows_are_idempotent(self):
        phone = FakePhone([], [(1, REEL)])
        self.run_cleanup(phone)
        self.run_cleanup(phone)
        self.assertFalse(phone.rows)

    def test_unknown_albums_are_refused_before_any_delete(self):
        for destination in (PHOTO, VIDEO, ROOT + '/DCIM/Camera/video.mp4'):
            phone = FakePhone([destination], [(1, destination)])
            with self.subTest(destination=destination), self.assertRaises(RuntimeError):
                self.run_cleanup(phone, destination)
            self.assertEqual(phone.files, {destination})

    def test_linked_album_or_file_is_refused(self):
        for target in (ROOT + '/Movies', str(PurePosixPath(REEL).parent), REEL):
            phone = FakePhone([REEL], [(1, REEL)])
            phone.redirects[target] = ROOT + '/DCIM/Camera'
            with self.subTest(target=target), self.assertRaises(RuntimeError):
                self.run_cleanup(phone)
            self.assertEqual(phone.files, {REEL})

    def test_provider_failure_preserves_file(self):
        phone = FakePhone([REEL], [(1, REEL)])
        phone.delete_output = 'Permission denied'
        with self.assertRaises(RuntimeError):
            self.run_cleanup(phone)
        self.assertEqual(phone.files, {REEL})

    def test_silent_provider_failure_is_reported(self):
        phone = FakePhone([REEL], [(1, REEL)])
        phone.keep_rows = True
        with self.assertRaisesRegex(RuntimeError, 'Gallery entry remains'):
            self.run_cleanup(phone)

    def test_file_failure_keeps_album_and_reports_error(self):
        phone = FakePhone([REEL])
        phone.fail_paths.add(REEL)
        with self.assertRaisesRegex(RuntimeError, 'Permission denied'):
            self.run_cleanup(phone)
        self.assertFalse(phone.removed_albums)

class RemoveMediaWorkerTests(unittest.TestCase):
    def run_request(self, **fields):
        request = {'action': 'remove_media', 'adb': 'adb', 'serial': 'PHONE', 'confirmed': True}
        request.update(fields)
        output = io.StringIO()
        code = android_tools.run_worker(io.StringIO(json.dumps(request) + '\n'), output)
        return code, [json.loads(line) for line in output.getvalue().splitlines()]

    def setUp(self):
        patches = [mock.patch('android_tools.proxy.find_adb', return_value='adb'),
                   mock.patch('android_tools.proxy.select_device', return_value='PHONE'),
                   mock.patch('android_tools.remove_media.remove_imported_media',
                              return_value={'ok': True, 'message': 'Media removed.'})]
        self.find_adb, self.select_device, self.remove = [patch.start() for patch in patches]
        for patch in patches:
            self.addCleanup(patch.stop)

    def test_confirmed_request_uses_selected_authorized_device(self):
        code, events = self.run_request()
        self.assertEqual(code, 0)
        self.select_device.assert_called_once_with('adb', 'PHONE', timeout=0)
        self.assertEqual(self.remove.call_args.args[:2], ('adb', 'PHONE'))
        self.assertEqual(events[-1], {'type': 'done', 'ok': True, 'message': 'Media removed.'})

    def test_confirmation_required_before_any_device_access(self):
        for confirmed in (None, False, 1, 'true'):
            with self.subTest(confirmed=confirmed):
                code, events = self.run_request(confirmed=confirmed)
                self.assertEqual(code, 1)
                self.assertIn('confirmation', events[-1]['message'])
        self.find_adb.assert_not_called()
        self.remove.assert_not_called()

    def test_missing_or_unauthorized_device_never_removes(self):
        code, events = self.run_request(serial=None)
        self.assertEqual(code, 1)
        self.assertIn('authorized device', events[-1]['message'])
        self.select_device.side_effect = RuntimeError('Device unauthorized')
        code, events = self.run_request()
        self.assertEqual(code, 1)
        self.assertIn('unauthorized', events[-1]['message'])
        self.remove.assert_not_called()

    def test_partial_failure_and_timeouts_surface_as_failed_operations(self):
        self.remove.return_value = {'ok': False, 'message': '1 imported file remains.'}
        code, events = self.run_request()
        self.assertEqual(code, 1)
        self.assertFalse(events[-1]['ok'])
        self.remove.side_effect = subprocess.TimeoutExpired('adb', 45)
        code, events = self.run_request()
        self.assertEqual(code, 1)
        self.assertIn('timed out', events[-1]['message'])


class RemoveMediaUiTests(unittest.TestCase):
    def setUp(self):
        patch = mock.patch('macro_tools.MacroTab.start')
        patch.start()
        self.addCleanup(patch.stop)
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.app = android_tools.AndroidToolsApp(self.root, auto_refresh=False)
        self.app.devices = [{'serial': 'PHONE', 'model': 'Test', 'state': 'device'}]
        self.app.device_box.configure(values=['PHONE'])
        self.app.device_box.current(0)
        self.app.adb = 'adb'
        self.app.update_controls()

    def test_confirmation_defaults_to_no_and_uses_selected_device(self):
        with mock.patch('android_tools.messagebox.askyesno', return_value=True) as confirm, \
                mock.patch.object(self.app, 'start_worker') as start:
            self.app.remove_media_button.invoke()
        self.assertIn('PHONE', confirm.call_args.args[1])
        self.assertIn('cannot be undone', confirm.call_args.args[1])
        self.assertEqual(confirm.call_args.kwargs['default'], 'no')
        self.assertEqual(start.call_args.args[0], {
            'action': 'remove_media', 'adb': 'adb', 'serial': 'PHONE', 'confirmed': True})

    def test_cancel_never_starts_worker_or_changes_local_selection(self):
        self.app.files = ['original.jpg']
        with mock.patch('android_tools.messagebox.askyesno', return_value=False), \
                mock.patch.object(self.app, 'start_worker') as start:
            self.app.remove_media_button.invoke()
        start.assert_not_called()
        self.assertEqual(self.app.files, ['original.jpg'])

    def test_disabled_when_no_authorized_device_busy_or_macro_locked(self):
        for state, busy, macro_state in (('offline', False, 'idle'),
                                         ('unauthorized', False, 'idle'),
                                         ('device', True, 'idle'),
                                         ('device', False, 'recording')):
            with self.subTest(state=state, busy=busy, macro_state=macro_state):
                self.app.devices[0]['state'] = state
                self.app.busy = busy
                self.app.macro_tab.state = macro_state
                self.app.update_controls()
                self.assertEqual(str(self.app.remove_media_button['state']), 'disabled')
                with mock.patch('android_tools.messagebox.askyesno') as confirm:
                    self.app.remove_imported_media()
                confirm.assert_not_called()
        self.app.busy = False
        self.app.macro_tab.state = 'idle'
        self.app.devices = []
        self.app.update_controls()
        self.assertEqual(str(self.app.remove_media_button['state']), 'disabled')

    def test_enabled_without_local_files_and_restored_after_operation(self):
        self.assertEqual(str(self.app.remove_media_button['state']), 'normal')
        self.app.busy = True
        self.app.update_controls()
        self.assertEqual(str(self.app.remove_media_button['state']), 'disabled')
        self.app.busy = False
        self.app.update_controls()
        self.assertEqual(str(self.app.remove_media_button['state']), 'normal')


if __name__ == '__main__':
    unittest.main()
