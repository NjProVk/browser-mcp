import socket
import socketserver
import struct
import threading

import pytest
from conftest import tunnel

from easybrowser import Browser


def receive(sock, size):
    chunks = bytearray()
    while len(chunks) < size:
        chunk = sock.recv(size - len(chunks))
        if not chunk:
            raise ConnectionError("SOCKS client disconnected")
        chunks.extend(chunk)
    return bytes(chunks)


class SocksHandler(socketserver.BaseRequestHandler):
    def handle(self):
        client = self.request
        client.settimeout(5)
        try:
            version, count = receive(client, 2)
            assert version == 5
            methods = receive(client, count)
            method = 2 if self.server.auth else 0
            if method not in methods:
                client.sendall(b"\x05\xff")
                return
            client.sendall(bytes([5, method]))
            if method == 2:
                version, size = receive(client, 2)
                username = receive(client, size)
                password = receive(client, receive(client, 1)[0])
                if username != b"tester" or password != b"secret":
                    client.sendall(b"\x01\x01")
                    return
                client.sendall(b"\x01\x00")
            version, command, _, address_type = receive(client, 4)
            assert version == 5 and command == 1
            if address_type == 1:
                host = socket.inet_ntoa(receive(client, 4))
            elif address_type == 3:
                host = receive(client, receive(client, 1)[0]).decode()
            else:
                host = socket.inet_ntop(socket.AF_INET6, receive(client, 16))
            port = struct.unpack("!H", receive(client, 2))[0]
            self.server.targets.append((host, port))
            # A name resolvable only by this fake proxy proves remote DNS use.
            if host == "only-proxy.invalid":
                host = "127.0.0.1"
            with socket.create_connection((host, port), timeout=3) as upstream:
                client.sendall(b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x00")
                tunnel(client, upstream)
        except (ConnectionError, OSError):
            return


@pytest.fixture
def socks_server():
    class Server(socketserver.ThreadingTCPServer):
        daemon_threads = True

    server = Server(("127.0.0.1", 0), SocksHandler)
    server.auth = False
    server.targets = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.mark.parametrize("authenticate", [False, True])
def test_http_socks_remote_dns(site, socks_server, authenticate):
    socks_server.auth = authenticate
    auth = "tester:secret@" if authenticate else ""
    proxy = f"socks5h://{auth}127.0.0.1:{socks_server.server_address[1]}"
    url = site[0].replace("127.0.0.1", "only-proxy.invalid")
    with Browser(proxy=proxy) as browser:
        assert browser.get(url).status_code == 200
    assert socks_server.targets[0][0] == "only-proxy.invalid"


@pytest.mark.browser
def test_browser_socks_remote_dns(site, socks_server, chromium):
    proxy = f"socks5h://127.0.0.1:{socks_server.server_address[1]}"
    url = site[0].replace("127.0.0.1", "only-proxy.invalid")
    with Browser(proxy=proxy, executable=chromium) as browser:
        assert browser.render(url).status_code == 200
    assert any(host == "only-proxy.invalid" for host, _ in socks_server.targets)
