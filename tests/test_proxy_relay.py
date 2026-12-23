import base64
import importlib.util
import json
from pathlib import Path
import socket
import socketserver
import threading
import unittest


spec = importlib.util.spec_from_file_location('proxy_relay', Path(__file__).resolve().parent.parent / 'proxy-relay.py')
proxy_relay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proxy_relay)


class EchoProxy(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(5)
        headers = []
        while True:
            line = self.rfile.readline()
            if line == b'\r\n':
                break
            if not line:
                return
            headers.append(line)
        self.server.headers = b''.join(headers)
        self.connection.sendall(b'HTTP/1.1 200 Connection Established\r\n\r\n')
        while True:
            data = self.connection.recv(65536)
            if not data:
                return
            self.connection.sendall(data)


class ProxyRelayTests(unittest.TestCase):
    def setUp(self):
        self.upstream = socketserver.ThreadingTCPServer(('127.0.0.1', 0), EchoProxy)
        self.upstream.daemon_threads = True
        self.relay = proxy_relay.Server(('127.0.0.1', 0), proxy_relay.Relay)
        self.relay.proxy_host, self.relay.proxy_port = self.upstream.server_address
        self.relay.endpoint = f'{self.relay.proxy_host}:{self.relay.proxy_port}'
        self.relay.authorization = base64.b64encode(b'test-user:test-password').decode('ascii')
        self.relay.counter_lock = threading.Lock()
        self.relay.tunnels = 0
        for server in (self.upstream, self.relay):
            thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
            thread.start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)

    def test_health_is_local_and_contains_no_credentials(self):
        with socket.create_connection(self.relay.server_address, timeout=5) as connection:
            connection.sendall(b'GET /health HTTP/1.1\r\nHost: localhost\r\n\r\n')
            response = connection.makefile('rb').read()
        headers, body = response.split(b'\r\n\r\n', 1)
        self.assertIn(b'200 OK', headers)
        self.assertEqual(json.loads(body)['tunnels'], 0)
        self.assertNotIn(b'test-password', response)

    def test_connect_authentication_and_bidirectional_bytes(self):
        with socket.create_connection(self.relay.server_address, timeout=5) as connection:
            connection.settimeout(5)
            connection.sendall(b'CONNECT example.test:443 HTTP/1.1\r\nHost: example.test:443\r\n\r\n')
            response = connection.makefile('rb', buffering=0)
            self.assertEqual(response.readline(), b'HTTP/1.1 200 Connection Established\r\n')
            self.assertEqual(response.readline(), b'\r\n')
            payload = b'\x00macOS proxy tunnel\xff'
            connection.sendall(payload)
            self.assertEqual(response.read(len(payload)), payload)
        self.assertIn(('Proxy-Authorization: Basic ' + self.relay.authorization).encode(), self.upstream.headers)
        self.assertEqual(self.relay.tunnels, 1)

    def test_non_connect_requests_are_rejected(self):
        with socket.create_connection(self.relay.server_address, timeout=5) as connection:
            connection.sendall(b'GET http://example.test/ HTTP/1.1\r\n\r\n')
            self.assertIn(b'405 Method Not Allowed', connection.makefile('rb').read())
