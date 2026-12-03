import asyncio
import contextlib
import gzip
import json
import threading
import time
import tracemalloc
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from curl_cffi.requests.exceptions import RequestException

from easybrowser import AsyncBrowser, BrowserClosedError, NavigationError
from easybrowser.downloads import download

CHUNK = bytes(range(256)) * 256
LARGE_SIZE = len(CHUNK) * 256
PAYLOAD = b"download payload"


class DownloadHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/small")
            self.send_header("Content-Length", "12")
            self.end_headers()
            with contextlib.suppress(OSError):
                self.wfile.write(b"redirectbody")
            return
        if self.path == "/large":
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(LARGE_SIZE))
            self.end_headers()
            with contextlib.suppress(OSError):
                for _ in range(256):
                    self.wfile.write(CHUNK)
            return
        if self.path in {"/slow", "/truncated"}:
            self.send_response(200)
            self.send_header("Content-Length", str(LARGE_SIZE))
            self.end_headers()
            with contextlib.suppress(OSError):
                self.wfile.write(CHUNK)
                self.wfile.flush()
                if self.path == "/slow":
                    self.server.started.set()
                    for _ in range(255):
                        time.sleep(0.02)
                        self.wfile.write(CHUNK)
            self.close_connection = True
            return
        payload = gzip.compress(PAYLOAD) if self.path == "/gzip" else PAYLOAD
        self.send_response(404 if self.path == "/missing" else 200)
        self.send_header("Content-Length", str(len(payload)))
        if self.path == "/gzip":
            self.send_header("Content-Encoding", "gzip")
        self.end_headers()
        with contextlib.suppress(OSError):
            self.wfile.write(payload)

    def do_POST(self):
        payload = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.send_response(200)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        with contextlib.suppress(OSError):
            self.wfile.write(payload)


@pytest.fixture
def download_site():
    server = ThreadingHTTPServer(("127.0.0.1", 0), DownloadHandler)
    server.daemon_threads = True
    server.started = threading.Event()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", server
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


async def test_large_download_uses_callback_without_body_buffer(
    download_site, tmp_path, monkeypatch
):
    url, _ = download_site
    target = tmp_path / "large.bin"
    async with AsyncBrowser() as browser:
        await browser.get(url + "/small")  # Warm up imports and the curl connection.
        session = browser._session()
        original_request = session.request
        responses = []

        async def record(*args, **kwargs):
            assert kwargs["stream"] is False
            assert callable(kwargs["content_callback"])
            response = await original_request(*args, **kwargs)
            responses.append(response)
            return response

        monkeypatch.setattr(session, "request", record)
        tracemalloc.start()
        try:
            result = await download(browser, url + "/large", target)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert peak < LARGE_SIZE // 4
        assert responses[0].content == b""
        assert result.path == target.absolute()
        assert result.url == url + "/large"
        assert result.status_code == 200
        assert result.headers["content-type"] == "application/octet-stream"
        assert result.bytes_written == LARGE_SIZE == target.stat().st_size
        assert result.elapsed > 0
        assert not browser.browser_started
        assert browser.profile_path is None
    with target.open("rb") as source:
        for _ in range(256):
            assert source.read(len(CHUNK)) == CHUNK
        assert source.read() == b""
    assert list(tmp_path.glob("*.part")) == []


async def test_download_redirect_gzip_and_post(download_site, tmp_path):
    url, _ = download_site
    async with AsyncBrowser() as browser:
        result = await download(browser, url + "/redirect", tmp_path / "redirect.bin")
        assert result.url == url + "/small"
        assert result.path.read_bytes() == PAYLOAD
        result = await download(browser, url + "/gzip", tmp_path / "decoded.bin")
        assert result.path.read_bytes() == PAYLOAD
        assert result.bytes_written == len(PAYLOAD)
        result = await download(
            browser, url, tmp_path / "post.json", method="POST", json={"query": "Привет"}
        )
        assert json.loads(result.path.read_text(encoding="utf-8")) == {"query": "Привет"}


@pytest.mark.parametrize(
    "endpoint, error", [("/missing", NavigationError), ("/truncated", RequestException)]
)
async def test_download_failure_preserves_destination(download_site, tmp_path, endpoint, error):
    url, _ = download_site
    target = tmp_path / "keep.bin"
    target.write_bytes(b"existing")
    async with AsyncBrowser() as browser:
        with pytest.raises(error):
            await download(browser, url + endpoint, target)
        assert (await browser.get(url + "/small")).status_code == 200
    assert target.read_bytes() == b"existing"
    assert sorted(item.name for item in tmp_path.iterdir()) == [target.name]


async def test_cancelled_download_removes_partial_and_session_is_reusable(download_site, tmp_path):
    url, server = download_site
    target = tmp_path / "keep.bin"
    target.write_bytes(b"existing")
    async with AsyncBrowser() as browser:
        operation = asyncio.create_task(download(browser, url + "/slow", target))
        async with asyncio.timeout(2):
            while not server.started.is_set():
                await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        operation.cancel()
        with pytest.raises(asyncio.CancelledError):
            await operation
        assert target.read_bytes() == b"existing"
        assert list(tmp_path.iterdir()) == [target]
        assert (await browser.get(url + "/small")).status_code == 200
        assert not browser.browser_started


async def test_download_proxy_policy_and_cookies(site, proxy_server, tmp_path, monkeypatch):
    url, _ = site
    proxy, server = proxy_server
    monkeypatch.setenv("NO_PROXY", "*")
    async with AsyncBrowser(proxy=proxy, privacy=True, seed=3) as browser:
        await browser.get(url + "/cookie")
        result = await download(browser, url + "/echo", tmp_path / "headers.json")
        headers = json.loads(result.path.read_text())
        assert "session=local-test" in headers["Cookie"]
        assert headers["Accept-Language"] == browser.fingerprint.accept_language
        assert "Proxy-Authorization" not in headers
    assert server.targets == [url + "/cookie", url + "/echo"]
    async with AsyncBrowser(proxy="http://127.0.0.1:1", timeout=1) as browser:
        with pytest.raises(RequestException):
            await download(browser, url, tmp_path / "unreachable.bin")
    assert not (tmp_path / "unreachable.bin").exists()
    assert sorted(item.name for item in tmp_path.iterdir()) == ["headers.json"]


async def test_invalid_download_options_and_parent_fail_before_network(site, tmp_path):
    url, server = site
    hits = server.hits["/"]
    async with AsyncBrowser() as browser:
        for kwargs in (
            {"proxy": None}, {"proxies": {}}, {"stream": False}, {"content_callback": None}
        ):
            with pytest.raises(ValueError):
                await download(browser, url, tmp_path / "bad.bin", **kwargs)
        with pytest.raises(ValueError):
            await download(browser, "data:text/plain,body", tmp_path / "bad.bin")
        with pytest.raises(FileNotFoundError):
            await download(browser, url, tmp_path / "missing-parent" / "bad.bin")
        with pytest.raises(IsADirectoryError):
            await download(browser, url, tmp_path)
    with pytest.raises(BrowserClosedError):
        await download(browser, url, tmp_path / "closed.bin")
    assert server.hits["/"] == hits
    assert list(tmp_path.iterdir()) == []


async def test_disk_write_error_is_propagated_and_partial_is_removed(site, tmp_path, monkeypatch):
    from easybrowser import downloads

    original = downloads.tempfile.NamedTemporaryFile

    class BrokenOutput:
        def __enter__(self):
            self._file = original(mode="wb", dir=tmp_path, delete=False)
            self.name = self._file.name
            return self

        def __exit__(self, *_):
            self._file.close()

        def write(self, _):
            raise OSError("simulated full disk")

    monkeypatch.setattr(downloads.tempfile, "NamedTemporaryFile", lambda **_: BrokenOutput())
    target = tmp_path / "keep.bin"
    target.write_bytes(b"existing")
    async with AsyncBrowser() as browser:
        with pytest.raises(OSError, match="simulated full disk"):
            await download(browser, site[0], target)
    assert target.read_bytes() == b"existing"
    assert list(tmp_path.iterdir()) == [target]
