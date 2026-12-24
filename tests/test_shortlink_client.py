import contextlib
import http.client
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import urllib.error

import shortlink_client as client

DESTINATION = 'https://readmore24.online/nbwt4d'
LINK = 'https://short.dudutools.store/fresh'
SECRET = 'test-worker-secret'


class CredentialTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.config = Path(directory.name) / '.shortlink-credentials.json'
        patcher = mock.patch.object(client, 'CREDENTIALS_PATH', self.config)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.dict(os.environ, {}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_config(self, value):
        self.config.write_text(json.dumps(value), encoding='utf-8')

    def test_file_fallback_and_empty_environment(self):
        self.write_config({'WORKERLINKS_SECRET': SECRET})
        self.assertEqual(client.load_secret(), SECRET)
        with mock.patch.dict(os.environ, {'WORKERLINKS_SECRET': ''}):
            self.assertEqual(client.load_secret(), SECRET)

    def test_environment_overrides_even_malformed_file(self):
        self.config.write_text('not json', encoding='utf-8')
        with mock.patch.dict(os.environ, {'WORKERLINKS_SECRET': SECRET}):
            self.assertEqual(client.load_secret(), SECRET)

    def test_invalid_environment_does_not_fall_back(self):
        self.write_config({'WORKERLINKS_SECRET': SECRET})
        with mock.patch.dict(os.environ, {'WORKERLINKS_SECRET': 'bad\r\nsecret'}), \
                self.assertRaises(client.ShortlinkError) as raised:
            client.load_secret()
        self.assertEqual(raised.exception.code, 2)
        self.assertNotIn('bad\r\nsecret', str(raised.exception))

    def test_missing_file_has_local_setup_instructions(self):
        with self.assertRaises(client.ShortlinkError) as raised:
            client.load_secret()
        self.assertIn('WORKERLINKS_SECRET', str(raised.exception))
        self.assertIn('.shortlink-credentials.json', str(raised.exception))

    def test_malformed_unreadable_oversized_and_wrong_shape_configs(self):
        for data in ('not-json credential-value', '[]', '"credential-value"', '{' * 2000,
                     ' ' * 16385, '{}', '{"WORKERLINKS_SECRET": false}',
                     '{"WORKERLINKS_SECRET": ""}', '{"WORKERLINKS_SECRET": "bad\\ncredential-value"}'):
            self.config.write_text(data, encoding='utf-8')
            with self.subTest(data=data[:40]), self.assertRaises(client.ShortlinkError) as raised:
                client.load_secret()
            self.assertEqual(raised.exception.code, 2)
            self.assertNotIn('credential-value', str(raised.exception))
        with mock.patch.object(Path, 'open', side_effect=PermissionError('credential-value')), \
                self.assertRaises(client.ShortlinkError) as raised:
            client.load_secret()
        self.assertNotIn('credential-value', str(raised.exception))


class RequestTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch('shortlink_client.urllib.request.build_opener')
        self.build_opener = patcher.start()
        self.addCleanup(patcher.stop)
        self.opener = self.build_opener.return_value
        self.response = self.opener.open.return_value.__enter__.return_value
        self.response.read.return_value = json.dumps({'url': DESTINATION, 'links': [LINK]}).encode()

    def create(self):
        return client.create_link(DESTINATION, SECRET)

    def test_authenticated_single_link_request_and_bounded_read(self):
        self.assertEqual(self.create(), LINK)
        request = self.opener.open.call_args.args[0]
        self.assertEqual(request.full_url, client.ORIGIN + '/api/links')
        self.assertEqual(request.get_method(), 'POST')
        self.assertEqual(request.get_header('Authorization'), 'Bearer ' + SECRET)
        self.assertEqual(request.get_header('Content-type'), 'application/json')
        self.assertEqual(request.get_header('User-agent'), 'AndroidTools/1.0')
        self.assertEqual(json.loads(request.data), {'url': DESTINATION, 'count': 1})
        self.assertEqual(self.opener.open.call_args.kwargs['timeout'], 15)
        self.response.read.assert_called_once_with(64 * 1024 + 1)
        self.assertIsInstance(self.build_opener.call_args.args[0], client.RejectRedirects)

    def test_redirect_handler_rejects_without_following(self):
        for status in (301, 302, 303, 307, 308):
            with self.subTest(status=status), self.assertRaises(client.ShortlinkError) as raised:
                client.RejectRedirects().redirect_request(None, None, status, 'credential-value', {}, 'https://evil.test')
            self.assertEqual(raised.exception.code, 7)
            self.assertNotIn('credential-value', str(raised.exception))

    def test_invalid_json_and_links_rejected(self):
        bodies = [b'credential-value', b'\xff', b'{' * 2000,
                  b' ' * (client.MAX_RESPONSE_BYTES + 1)]
        bodies.extend(json.dumps(value).encode() for value in (
            [], {}, {'links': []}, {'links': [LINK, LINK]}, {'links': LINK}, {'links': [None]},
            {'links': ['https://evil.test/fresh']}, {'links': [LINK + '?credential-value']},
            {'links': ['https://credential-value@short.dudutools.store/fresh']},
            {'links': ['https://short.dudutools.store/']}, {'links': [LINK + '\n']}))
        for body in bodies:
            self.response.read.return_value = body
            with self.subTest(body=body[:80]), self.assertRaises(client.ShortlinkError) as raised:
                self.create()
            self.assertEqual(raised.exception.code, 6)
            self.assertNotIn('credential-value', str(raised.exception))

    def test_http_errors_redacted_without_read_or_retry(self):
        for status, code in ((301, 7), (401, 3), (403, 3), (429, 8), (500, 9), (503, 9)):
            body = io.BytesIO(b'credential-value')
            self.opener.open.reset_mock()
            self.opener.open.side_effect = urllib.error.HTTPError(client.ORIGIN, status, 'credential-value', {}, body)
            with self.subTest(status=status), self.assertRaises(client.ShortlinkError) as raised:
                self.create()
            self.assertEqual(raised.exception.code, code)
            self.assertNotIn('credential-value', str(raised.exception))
            self.opener.open.assert_called_once()
            self.assertTrue(body.closed)
            if status in (401, 403):
                self.assertIn('WORKERLINKS_SECRET', str(raised.exception))
                self.assertIn('Cloudflare access rules', str(raised.exception))
        self.response.read.assert_not_called()

    def test_network_and_timeout_errors_redacted_without_retry(self):
        for error, code in ((urllib.error.URLError('credential-value'), 5),
                            (urllib.error.URLError(socket.timeout('credential-value')), 4),
                            (TimeoutError('credential-value'), 4), (OSError('credential-value'), 5),
                            (http.client.IncompleteRead(b'credential-value'), 5)):
            self.opener.open.reset_mock()
            self.opener.open.side_effect = error
            with self.subTest(error=type(error).__name__), self.assertRaises(client.ShortlinkError) as raised:
                self.create()
            self.assertEqual(raised.exception.code, code)
            self.assertNotIn('credential-value', str(raised.exception))
            self.opener.open.assert_called_once()

    def test_invalid_destination_never_sends_request(self):
        for destination in ('not a URL', 'ftp://example.test/file', 'https://example.test:bad/',
                            'https://secret@example.test/', 'https://short.dudutools.store/test',
                            'https://short.dudutools.store:443/test', 'https://example.test/\n'):
            with self.subTest(destination=destination), self.assertRaises(client.ShortlinkError) as raised:
                client.create_link(destination, SECRET)
            self.assertEqual(raised.exception.code, 10)
        self.opener.open.assert_not_called()


class CliTests(unittest.TestCase):
    def invoke(self, arguments):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = client.main(arguments)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_success_prints_only_link(self):
        with mock.patch.object(client, 'create_link', return_value=LINK) as create:
            self.assertEqual(self.invoke([DESTINATION]), (0, LINK + '\n', ''))
        create.assert_called_once_with(DESTINATION)

    def test_failure_prints_only_safe_message(self):
        with mock.patch.object(client, 'create_link', side_effect=client.ShortlinkError(3)):
            code, stdout, stderr = self.invoke([DESTINATION])
        self.assertEqual(code, 3)
        self.assertEqual(stdout, '')
        self.assertEqual(stderr, client.ERROR_MESSAGES[3] + '\n')

    def test_usage_does_not_echo_arguments(self):
        code, stdout, stderr = self.invoke(['credential-value', 'extra'])
        self.assertEqual(code, 10)
        self.assertEqual(stdout, '')
        self.assertNotIn('credential-value', stderr)

    def test_standalone_copy_works_without_sibling_or_npm_from_other_cwd(self):
        with tempfile.TemporaryDirectory(prefix='standalone short-link ') as directory:
            root = Path(directory)
            project = root / 'android'
            project.mkdir()
            script = project / 'shortlink_client.py'
            shutil.copy2(client.__file__, script)
            (project / '.shortlink-credentials.json').write_text(
                json.dumps({'WORKERLINKS_SECRET': SECRET}), encoding='utf-8')
            cwd = root / 'unrelated'
            cwd.mkdir()
            bootstrap = '''
import json, runpy, sys
from unittest import mock
script = sys.argv[1]
sys.argv = [script, 'https://readmore24.online/nbwt4d']
def respond(request, timeout):
    assert request.get_header('Authorization') == 'Bearer test-worker-secret'
    assert request.get_header('User-agent') == 'AndroidTools/1.0'
    response = mock.MagicMock()
    response.__enter__.return_value.read.return_value = json.dumps({'links': ['https://short.dudutools.store/fresh']}).encode()
    return response
with mock.patch('urllib.request.build_opener') as build:
    build.return_value.open.side_effect = respond
    runpy.run_path(script, run_name='__main__')
'''
            result = subprocess.run([sys.executable, '-c', bootstrap, str(script)], cwd=cwd,
                env=dict(os.environ, PATH='', WORKERLINKS_SECRET=''), stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, LINK + '\n')
            self.assertEqual(result.stderr, '')
            self.assertFalse((root / 'shortlink').exists())


if __name__ == '__main__':
    unittest.main()
