from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import android_tools


class AppInstallTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='android-app-install-')
        self.addCleanup(directory.cleanup)
        self.apps = Path(directory.name)
        directory_patch = mock.patch('android_tools.APPS_DIRECTORY', self.apps)
        directory_patch.start()
        self.addCleanup(directory_patch.stop)
        adb_patch = mock.patch('android_tools.proxy.adb_run', side_effect=[
            'Success\n', 'package:/data/app/com.facebook.pages.app/base.apk\n'])
        self.adb_run = adb_patch.start()
        self.addCleanup(adb_patch.stop)

    def bundle(self):
        directory = self.apps / 'meta-business-suite'
        directory.mkdir()
        base = directory / 'base.apk'
        split = directory / 'config.arm64_v8a.apk'
        base.touch()
        split.touch()
        return base, split

    def install(self):
        return android_tools.install_local_app('adb', 'PHONE', 'meta_business_suite')

    def test_standalone_install_and_package_verification(self):
        path = self.apps / 'meta-business-suite.apk'
        path.touch()
        self.assertEqual(self.install(), 'Meta Business Suite installed and verified on PHONE.')
        self.assertEqual(self.adb_run.call_args_list, [
            mock.call('adb', '-s', 'PHONE', 'install', '-r', str(path), timeout=180),
            mock.call('adb', '-s', 'PHONE', 'shell', 'pm', 'path', 'com.facebook.pages.app')])

    def test_facebook_standalone_install_and_package_verification(self):
        path = self.apps / 'facebook.apk'
        path.touch()
        self.adb_run.side_effect = ['Success\n', 'package:/data/app/com.facebook.katana/base.apk\n']
        self.assertEqual(android_tools.install_local_app('adb', 'PHONE', 'facebook'),
                         'Facebook installed and verified on PHONE.')
        self.assertEqual(self.adb_run.call_args_list, [
            mock.call('adb', '-s', 'PHONE', 'install', '-r', str(path), timeout=180),
            mock.call('adb', '-s', 'PHONE', 'shell', 'pm', 'path', 'com.facebook.katana')])

    def test_facebook_split_install(self):
        directory = self.apps / 'facebook'
        directory.mkdir()
        base = directory / 'base.apk'
        split = directory / 'config.arm64_v8a.apk'
        base.touch()
        split.touch()
        self.adb_run.side_effect = ['Success\n', 'package:/data/app/com.facebook.katana/base.apk\n']
        android_tools.install_local_app('adb', 'PHONE', 'facebook')
        self.assertEqual(self.adb_run.call_args_list, [
            mock.call('adb', '-s', 'PHONE', 'install-multiple', '-r',
                      str(base), str(split), timeout=180),
            mock.call('adb', '-s', 'PHONE', 'shell', 'pm', 'path', 'com.facebook.katana')])

    def test_missing_facebook_apk_reports_expected_path(self):
        with self.assertRaisesRegex(RuntimeError, 'Facebook APK not found') as error:
            android_tools.install_local_app('adb', 'PHONE', 'facebook')
        self.assertIn(str(self.apps / 'facebook.apk'), str(error.exception))
        self.adb_run.assert_not_called()

    def test_split_set_installed_together_base_first(self):
        base, split = self.bundle()
        extra = base.parent / 'config.en.apk'
        extra.touch()
        (base.parent / 'ignored.apk').mkdir()
        (base.parent / 'manifest.json').touch()
        self.install()
        self.assertEqual(self.adb_run.call_args_list[0], mock.call(
            'adb', '-s', 'PHONE', 'install-multiple', '-r',
            str(base), str(split), str(extra), timeout=180))
        self.assertEqual(self.adb_run.call_args_list[1], mock.call(
            'adb', '-s', 'PHONE', 'shell', 'pm', 'path', 'com.facebook.pages.app'))

    def test_standalone_takes_priority_over_split_folder(self):
        self.bundle()
        path = self.apps / 'meta-business-suite.apk'
        path.touch()
        self.install()
        self.assertEqual(self.adb_run.call_args_list[0], mock.call(
            'adb', '-s', 'PHONE', 'install', '-r', str(path), timeout=180))

    def test_missing_apks_report_expected_paths(self):
        with self.assertRaisesRegex(RuntimeError, 'base.apk and its configuration splits') as error:
            self.install()
        self.assertIn(str(self.apps / 'meta-business-suite.apk'), str(error.exception))
        self.adb_run.assert_not_called()

    def test_incomplete_bundle_is_not_installed(self):
        base, split = self.bundle()
        for missing, remaining in ((base, split), (split, base)):
            with self.subTest(missing=missing.name):
                missing.unlink()
                with self.assertRaises(RuntimeError):
                    self.install()
                self.adb_run.assert_not_called()
                missing.touch()
                self.assertTrue(remaining.is_file())

    def test_unknown_app_does_not_run_adb(self):
        for app_id in ('unknown', None, []):
            with self.subTest(app_id=app_id):
                with self.assertRaisesRegex(RuntimeError, 'Unknown app'):
                    android_tools.install_local_app('adb', 'PHONE', app_id)
        self.adb_run.assert_not_called()

    def test_install_failure_does_not_verify_or_uninstall(self):
        self.bundle()
        self.adb_run.side_effect = ['Failure [INSTALL_FAILED_NO_MATCHING_ABIS]']
        with self.assertRaisesRegex(RuntimeError, 'INSTALL_FAILED_NO_MATCHING_ABIS'):
            self.install()
        self.assertEqual(self.adb_run.call_count, 1)

    def test_split_install_timeout_is_reported(self):
        self.bundle()
        self.adb_run.side_effect = subprocess.TimeoutExpired('adb', 180)
        with self.assertRaisesRegex(RuntimeError, 'installation timed out after 180 seconds'):
            self.install()
        self.assertEqual(self.adb_run.call_count, 1)

    def test_success_still_requires_installed_package(self):
        self.bundle()
        self.adb_run.side_effect = ['Success\n', '']
        with self.assertRaisesRegex(RuntimeError, 'package .* was not found'):
            self.install()


if __name__ == '__main__':
    unittest.main()
