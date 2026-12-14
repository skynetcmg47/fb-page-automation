import argparse
import base64
import json
import logging
import os
import re
import select
import socket
import socketserver
import sys
import threading


class Relay(socketserver.StreamRequestHandler):
    def handle(self):
        upstream = None
        tunnel_started = False
        try:
            self.connection.settimeout(20)
            request = self.rfile.readline(8193)
            if len(request) > 8192:
                return
            parts = request.decode('ascii').strip().split()
            if len(parts) != 3:
                return
            method, target, version = parts
            header_size = 0
            while True:
                header = self.rfile.readline(8193)
                header_size += len(header)
                if header_size > 65536 or len(header) > 8192:
                    return
                if header in (b'\r\n', b'\n', b''):
                    break
            if method == 'GET' and target == '/health':
                with self.server.counter_lock:
                    body = json.dumps({'pid': os.getpid(), 'upstream': self.server.endpoint,
                                       'tunnels': self.server.tunnels}).encode()
                self.connection.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n'
                                        + f'Content-Length: {len(body)}\r\nConnection: close\r\n\r\n'.encode() + body)
                return
            if method != 'CONNECT' or not re.fullmatch(r'(?:[A-Za-z0-9.-]+|\[[0-9a-fA-F:]+\]):[0-9]{1,5}', target):
                self.connection.sendall(b'HTTP/1.1 405 Method Not Allowed\r\nContent-Length: 0\r\n\r\n')
                return
            if not 1 <= int(target.rsplit(':', 1)[1]) <= 65535:
                return
            upstream = socket.create_connection((self.server.proxy_host, self.server.proxy_port), timeout=20)
            upstream.sendall((f'CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n'
                              f'Proxy-Authorization: Basic {self.server.authorization}\r\n'
                              'Proxy-Connection: keep-alive\r\n\r\n').encode('ascii'))
            response = bytearray()
            while b'\r\n\r\n' not in response:
                chunk = upstream.recv(4096)
                if not chunk or len(response) + len(chunk) > 65536:
                    raise OSError('Invalid upstream response')
                response.extend(chunk)
            headers, extra = bytes(response).split(b'\r\n\r\n', 1)
            status = headers.split(b'\r\n', 1)[0].split()
            if len(status) < 2 or status[1] != b'200':
                raise OSError('Upstream CONNECT rejected')
            self.connection.sendall(b'HTTP/1.1 200 Connection Established\r\n\r\n' + extra)
            tunnel_started = True
            with self.server.counter_lock:
                self.server.tunnels += 1
            self.connection.settimeout(30)
            upstream.settimeout(30)
            sockets = (self.connection, upstream)
            while True:
                readable, _, _ = select.select(sockets, (), (), 600)
                if not readable:
                    return
                for source in readable:
                    data = source.recv(65536)
                    if not data:
                        return
                    destination = upstream if source is self.connection else self.connection
                    destination.sendall(data)
        except (OSError, ValueError, UnicodeError) as error:
            logging.warning('%s', type(error).__name__)
            if not tunnel_started:
                try:
                    self.connection.sendall(b'HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n')
                except OSError:
                    pass
        finally:
            if upstream is not None:
                upstream.close()


class Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=18080)
    parser.add_argument('--log', required=True)
    args = parser.parse_args()
    logging.basicConfig(filename=args.log, level=logging.WARNING,
                        format='%(asctime)s %(levelname)s %(message)s')
    config = json.loads(sys.stdin.readline())
    authorization = base64.b64encode(f"{config['username']}:{config['password']}".encode()).decode('ascii')
    with Server(('127.0.0.1', args.port), Relay) as server:
        server.proxy_host = config['host']
        server.proxy_port = int(config['port'])
        server.endpoint = f'{server.proxy_host}:{server.proxy_port}'
        server.authorization = authorization
        server.tunnels = 0
        server.counter_lock = threading.Lock()
        config.clear()
        server.serve_forever()


if __name__ == '__main__':
    main()
