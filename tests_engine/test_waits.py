import asyncio
import contextlib
import threading
import time
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote

import pytest

from easybrowser import AsyncBrowser, BrowserClosedError
from easybrowser.page import AsyncPage
from easybrowser.waits import NetworkIdle


class FakeCDP:
    def __init__(self):
        self._closed = False
        self.listeners = defaultdict(list)

    def on(self, method, callback, session=None):
        key = (session, method)
        self.listeners[key].append(callback)

        def remove():
            self.listeners[key].remove(callback)
            if not self.listeners[key]:
                self.listeners.pop(key)

        return remove

    def emit(self, method, params):
        for callback in tuple(self.listeners.get(("session", method), ())):
            callback(params)


def fake_page():
    cdp = FakeCDP()
    page = AsyncPage(
        cdp, "target", "session", timeout=1, on_close=lambda _: None,
        block_resources=(), proxy=None,
    )
    page._frame_id = "main"
    return page, cdp


async def test_idle_counts_redirect_once_ignores_streams_and_releases_listeners():
    page, cdp = fake_page()
    assert not cdp.listeners
    idle = NetworkIdle(page, 0.03, 0)
    for event in (
        {"requestId": "normal", "type": "Fetch"},
        {"requestId": "normal", "type": "Fetch", "redirectResponse": {}},
        {"requestId": "socket", "type": "WebSocket"},
        {"requestId": "events", "type": "EventSource"},
    ):
        cdp.emit("Network.requestWillBeSent", event)
    assert idle.requests == {"normal"}
    pending = asyncio.create_task(idle.wait())
    await asyncio.sleep(0.05)
    assert not pending.done()
    cdp.emit("Network.loadingFailed", {"requestId": "normal"})
    await asyncio.wait_for(pending, 0.5)
    idle.close()
    assert not cdp.listeners
    assert not page._wait_events


async def test_idle_timeout_cancellation_close_and_validation_cleanup():
    page, cdp = fake_page()
    with pytest.raises(TimeoutError):
        await page.wait_for_network_idle(idle_time=0.1, timeout=0.01)
    assert not cdp.listeners
    pending = asyncio.create_task(page.wait_for_network_idle(idle_time=1))
    await asyncio.sleep(0)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert not cdp.listeners
    pending = asyncio.create_task(page.wait_for_network_idle(idle_time=1))
    await asyncio.sleep(0)
    page._closed = True
    for changed in tuple(page._wait_events):
        changed.set()
    with pytest.raises(BrowserClosedError):
        await asyncio.wait_for(pending, 0.1)
    assert not cdp.listeners
    page._closed = False
    for options in ({"idle_time": 0}, {"idle_time": float("nan")}, {"max_inflight": -1}):
        with pytest.raises(ValueError):
            await page.wait_for_network_idle(**options)
    assert not cdp.listeners
    cdp._reader = asyncio.get_running_loop().create_future()
    pending = asyncio.create_task(page.wait_for_network_idle(idle_time=1))
    await asyncio.sleep(0)
    cdp._closed = True
    cdp._reader.set_result(None)
    with pytest.raises(BrowserClosedError):
        await asyncio.wait_for(pending, 0.1)
    assert not cdp.listeners
    assert not page._wait_events


async def test_navigation_armed_before_action_filters_old_and_child_lifecycle():
    page, cdp = fake_page()
    async with page.expect_navigation():
        cdp.emit("Page.lifecycleEvent", {
            "frameId": "main", "loaderId": "old", "name": "DOMContentLoaded",
        })
        cdp.emit("Page.frameNavigated", {"frame": {"id": "child", "parentId": "main"}})
        cdp.emit("Page.frameNavigated", {"frame": {"id": "main", "loaderId": "new"}})
        cdp.emit("Page.lifecycleEvent", {
            "frameId": "main", "loaderId": "new", "name": "DOMContentLoaded",
        })
    assert not cdp.listeners
    with pytest.raises(RuntimeError, match="action failed"):
        async with page.expect_navigation(timeout=0.01):
            raise RuntimeError("action failed")
    assert not cdp.listeners
    with pytest.raises(TimeoutError):
        async with page.expect_navigation(timeout=0.01):
            pass
    assert not cdp.listeners
    async with page.expect_navigation():
        cdp.emit("Page.navigatedWithinDocument", {"frameId": "main", "url": "about:blank#ok"})
    assert page.url == "about:blank#ok"
    assert not cdp.listeners
    async with page.expect_navigation(timeout=0.03):
        cdp.emit("Page.navigatedWithinDocument", {
            "frameId": "main", "url": "about:blank#timely",
        })
        await asyncio.sleep(0.05)
    assert not cdp.listeners
    with pytest.raises(TimeoutError):
        async with page.expect_navigation(timeout=0.01):
            await asyncio.sleep(0.02)
            cdp.emit("Page.navigatedWithinDocument", {
                "frameId": "main", "url": "about:blank#too-late",
            })
    assert not cdp.listeners


@pytest.fixture
def wait_site():
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):
            pass

        def do_GET(self):
            if self.path == "/slow":
                time.sleep(0.25)
                body = b"done"
            elif self.path == "/pending":
                time.sleep(0.8)
                body = b"done"
            elif self.path == "/redirect-data":
                self.send_response(302)
                self.send_header("Location", "/slow")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            elif self.path == "/persistent":
                body = b"<script>fetch('/pending')</script><h1>Pending</h1>"
            else:
                body = b"""<script>
                setTimeout(()=>fetch('/redirect-data').then(r=>r.text()).then(value=>{
                    document.querySelector('h1').textContent=value;
                }),40);
                </script><h1>Loading</h1>"""
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            with contextlib.suppress(BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.mark.browser
async def test_navigation_idle_tracks_slow_ajax_and_bounded_persistent_request(chromium, wait_site):
    async with AsyncBrowser(executable=chromium, block_resources=()) as browser:
        async with await browser.open(
            wait_site, wait_until="networkidle", idle_time=0.1, timeout=3,
        ) as page:
            assert await page.text("h1") == "done"
            baseline = sum(map(len, page._cdp._listeners.values()))
            with pytest.raises(TimeoutError):
                await page.goto(
                    wait_site + "/persistent", wait_until="networkidle", idle_time=0.1,
                    timeout=0.15,
                )
            assert sum(map(len, page._cdp._listeners.values())) == baseline
            assert not page._wait_events
            await page.goto(wait_site, wait_until="networkidle", idle_time=0.1)
            assert await page.text("h1") == "done"


@pytest.mark.browser
async def test_expected_navigation_and_click_wait_are_race_safe_without_runtime_events(
    chromium, wait_site, monkeypatch,
):
    from easybrowser.cdp import CDP

    sent = []
    original = CDP.send

    async def record(self, method, *args, **kwargs):
        sent.append(method)
        return await original(self, method, *args, **kwargs)

    monkeypatch.setattr(CDP, "send", record)
    html = f'<a id="go" href="{wait_site}">Go</a>'
    async with AsyncBrowser(executable=chromium, block_resources=()) as browser:
        async with await browser.open("data:text/html," + quote(html)) as page:
            baseline = sum(map(len, page._cdp._listeners.values()))
            async with page.expect_navigation(wait_until="networkidle", idle_time=0.1, timeout=3):
                await page.click("#go")
            assert await page.text("h1") == "done"
            assert sum(map(len, page._cdp._listeners.values())) == baseline
            await page.goto("data:text/html," + quote(html))
            await page.click("#go", wait_navigation=True, wait_until="networkidle", idle_time=0.1)
            assert await page.text("h1") == "done"
            with pytest.raises(TimeoutError):
                await page.click("#missing", wait_navigation=True, timeout=0.05)
            assert not page._wait_events
            async with page.expect_navigation(timeout=1):
                await page.evaluate("location.hash = 'fragment'")
            assert page.url.endswith("#fragment")
    assert "Runtime.enable" not in sent
