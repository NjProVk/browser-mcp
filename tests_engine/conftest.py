import base64
import contextlib
import http.client
import json
import select
import socket
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import pytest

PAGE = b"""<!doctype html><html><head><title>EasyBrowser fixture</title></head>
<body><h1>Static page</h1><div id="result"></div><textarea id="query"></textarea>
<button id="submit" onclick="document.querySelector('#result').textContent =
document.querySelector('#query').value">Go</button>
<img src="/image.php"><script>
window.early = {cpu:navigator.hardwareConcurrency, memory:navigator.deviceMemory,
lang:navigator.language, zone:Intl.DateTimeFormat().resolvedOptions().timeZone};
setTimeout(() => {let e=document.createElement('p');e.id='ready';
e.textContent='JavaScript works';document.body.append(e)}, 80);
</script></body></html>"""

WORKER_SNAPSHOT = """async function snapshot() {
 const n=navigator, canvas=new OffscreenCanvas(16,16), gl=canvas.getContext('webgl');
 const ext=gl?.getExtension('WEBGL_debug_renderer_info');
 return {cpu:n.hardwareConcurrency,memory:n.deviceMemory,language:n.language,
 languages:[...n.languages],ua:n.userAgent,platform:n.platform,
 locale:Intl.NumberFormat().resolvedOptions().locale,
 zone:Intl.DateTimeFormat().resolvedOptions().timeZone,
 gpu:ext?[gl.getParameter(ext.UNMASKED_VENDOR_WEBGL),gl.getParameter(ext.UNMASKED_RENDERER_WEBGL)]:null};
}
"""


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def respond(self, body, status=200, headers=None, content_type="text/html; charset=utf-8"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        with contextlib.suppress(BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.wfile.write(body)

    def do_GET(self):
        path = urlsplit(self.path).path
        self.server.hits[path] += 1
        if path == "/redirect":
            self.respond(b"", 302, {"Location": "/"})
        elif path == "/cookie":
            self.respond(PAGE, headers={"Set-Cookie": "session=local-test; HttpOnly; Path=/"})
        elif path == "/echo":
            self.respond(json.dumps(dict(self.headers)).encode())
        elif path == "/delay":
            time.sleep(0.35)
            self.respond(PAGE)
        elif path == "/not-found":
            self.respond(b"missing", 404)
        elif path == "/client-redirect":
            self.respond(b"<script>location.replace('/')</script>")
        elif path in {"/pending-challenge", "/transient-challenge", "/natural-challenge"}:
            body = "<h1>Pending</h1>"
            if path == "/transient-challenge":
                body += """<script>
                setTimeout(()=>{
                  document.body.innerHTML='';
                  setTimeout(()=>document.body.innerHTML='<h1>Pending</h1>',700);
                },200);
                </script>"""
            elif path == "/natural-challenge":
                body += "<script>setTimeout(()=>location.replace('/'),300)</script>"
            self.respond(body.encode(), headers={"cf-mitigated": "challenge"})
        elif path == "/auth":
            self.respond(b"origin auth", 401, {"WWW-Authenticate": 'Basic realm="origin"'})
        elif path == "/image.php":
            self.respond(b"not a real image")
        elif path == "/frame-parent":
            self.respond(
                f"""<!doctype html><script>
                window.frameSnapshots={{}};
                addEventListener('message', e=>{{
                  if(e.data.fixtureFrame) frameSnapshots[e.data.fixtureFrame]=e.data;
                }});
                </script><iframe src="http://localhost:{self.server.server_port}/frame-outer">
                </iframe>""".encode()
            )
        elif path in {"/frame-outer", "/frame-nested"}:
            # Read identity in the first script, before DOMContentLoaded, and start
            # a worker immediately. The nested document crosses sites once more.
            source = (
                "<!doctype html><script>"
                + WORKER_SNAPSHOT
                + f"""
                const early=snapshot(), worker=new Worker('/worker.js');
                worker.onmessage=async e=>{{
                  top.postMessage({{fixtureFrame:{json.dumps(path)},
                    frame:await early,worker:e.data}},'*');
                  worker.terminate();
                }};
                </script>"""
            )
            if path == "/frame-outer":
                source += (
                    f'<iframe src="http://127.0.0.1:{self.server.server_port}/frame-nested">'
                    "</iframe>"
                )
            self.respond(source.encode())
        elif path in {"/worker.js", "/module-worker.js", "/shared-worker.js", "/service-worker.js"}:
            if path == "/shared-worker.js":
                source = (
                    WORKER_SNAPSHOT + "onconnect=async e=>e.ports[0].postMessage(await snapshot());"
                )
            elif path == "/service-worker.js":
                source = (
                    WORKER_SNAPSHOT
                    + """
                  oninstall=e=>e.waitUntil(skipWaiting());
                  onactivate=e=>e.waitUntil(clients.claim());
                  onmessage=async e=>e.source.postMessage(await snapshot());
                """
                )
            else:
                source = WORKER_SNAPSHOT + "snapshot().then(value=>postMessage(value));"
            self.respond(source.encode(), content_type="text/javascript")
        else:
            self.respond(PAGE)

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.respond(body)


def tunnel(left, right):
    try:
        while True:
            ready, _, _ = select.select([left, right], [], [], 3)
            if not ready:
                return
            for source in ready:
                data = source.recv(65536)
                if not data:
                    return
                (right if source is left else left).sendall(data)
    except OSError:
        pass


class ProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def authenticate(self):
        credentials = getattr(self.server, "credentials", ("tester", "secret"))
        expected = "Basic " + base64.b64encode(":".join(credentials).encode()).decode()
        actual = self.headers.get("Proxy-Authorization")
        self.server.auth_headers.append(actual)
        if self.server.auth and actual != expected:
            self.send_response(407)
            self.send_header("Proxy-Authenticate", 'Basic realm="local-proxy"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return False
        return True

    def do_CONNECT(self):
        if not self.authenticate():
            return
        host, port = self.path.rsplit(":", 1)
        with socket.create_connection((host.strip("[]"), int(port)), timeout=3) as upstream:
            self.send_response(200)
            self.end_headers()
            tunnel(self.connection, upstream)
        self.close_connection = True

    def do_GET(self):
        if not self.authenticate():
            return
        target = urlsplit(self.path)
        self.server.targets.append(self.path)
        conn = http.client.HTTPConnection(target.hostname, target.port, timeout=3)
        headers = {
            k: v
            for k, v in self.headers.items()
            if k.lower() not in {"proxy-authorization", "proxy-connection", "connection"}
        }
        try:
            conn.request(
                "GET", target.path + ("?" + target.query if target.query else ""), headers=headers
            )
            response = conn.getresponse()
            body = response.read()
            self.send_response(response.status)
            for key, value in response.getheaders():
                if key.lower() not in {"content-length", "connection", "transfer-encoding"}:
                    self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            self.close_connection = True
        finally:
            conn.close()


@pytest.fixture(scope="session")
def site():
    server = Server(("127.0.0.1", 0), Handler)
    server.hits = Counter()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}", server
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture
def proxy_factory():
    servers = []

    def create(username="tester", password="secret"):
        server = Server(("127.0.0.1", 0), ProxyHandler)
        server.auth = True
        server.credentials = (username, password)
        server.auth_headers = []
        server.targets = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        servers.append((server, thread))
        return f"http://{username}:{password}@127.0.0.1:{server.server_port}", server

    yield create
    for server, thread in servers:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.fixture
def proxy_server(proxy_factory):
    return proxy_factory()


@pytest.fixture(scope="session")
def chromium():
    from easybrowser.chromium import find_browser
    from easybrowser.errors import BrowserNotFoundError

    try:
        return find_browser()
    except BrowserNotFoundError:
        pytest.skip("Chrome/Chromium/Edge not installed")
