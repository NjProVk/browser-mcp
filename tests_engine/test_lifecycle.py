import asyncio
import contextlib
import time
from urllib.parse import urlsplit

import psutil
import pytest

from easybrowser import AsyncBrowser, AsyncBrowserPool, Browser, NavigationError
from easybrowser.errors import BrowserClosedError, ProtocolError

pytestmark = pytest.mark.browser


@pytest.fixture
async def breakable_proxy():
    mode = ["forward"]
    writers = set()
    tasks = set()

    async def handle(reader, writer):
        tasks.add(asyncio.current_task())
        writers.add(writer)
        try:
            line = await reader.readline()
            if not line:
                return
            parts = line.decode().split()
            while await reader.readline() not in (b"\r\n", b"", b"\n"):
                pass
            if mode[0] == "drop":
                return
            if mode[0] == "blackhole":
                await reader.read()
                return
            if len(parts) < 2 or parts[0] != "GET":
                writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                return
            target = urlsplit(parts[1])
            upstream, outgoing = await asyncio.open_connection(target.hostname, target.port or 80)
            try:
                path = target.path + ("?" + target.query if target.query else "")
                outgoing.write(
                    (
                        f"GET {path or '/'} HTTP/1.1\r\nHost: {target.netloc}\r\n"
                        "Connection: close\r\n\r\n"
                    ).encode()
                )
                await outgoing.drain()
                writer.write(await upstream.read())
                await writer.drain()
            finally:
                outgoing.close()
                await outgoing.wait_closed()
        except (OSError, UnicodeError):
            pass
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()
            writers.discard(writer)
            tasks.discard(asyncio.current_task())

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}", mode
    finally:
        server.close()
        await server.wait_closed()
        for writer in tuple(writers):
            writer.close()
        if tasks:
            await asyncio.gather(*tuple(tasks), return_exceptions=True)


def descendants(process):
    return psutil.Process(process.pid).children(recursive=True)


async def assert_reaped(process, children):
    assert process.poll() is not None
    async with asyncio.timeout(3):
        while any(
            child.is_running() and child.status() != psutil.STATUS_ZOMBIE for child in children
        ):
            await asyncio.sleep(0.05)


@pytest.mark.parametrize("failure", ["drop", "blackhole"])
async def test_proxy_death_is_bounded_no_direct_fallback_and_tree_reaped(
    site, chromium, breakable_proxy, tmp_path, failure
):
    proxy, mode = breakable_proxy
    browser = AsyncBrowser(executable=chromium, proxy=proxy, timeout=2, temp_dir=tmp_path)
    async with browser:
        page = await browser.open(site[0])
        process = browser._engine.process
        children = descendants(process)
        assert children
        mode[0] = failure
        hits = site[1].hits["/proxy-died"]
        started = time.monotonic()
        with pytest.raises((TimeoutError, NavigationError)):
            await page.goto(site[0] + "/proxy-died", timeout=0.6)
        assert time.monotonic() - started < 3
        assert site[1].hits["/proxy-died"] == hits
    await assert_reaped(process, children)
    assert not browser.profile_path.exists()
    assert not browser.browser_started


async def test_dead_proxy_context_does_not_kill_neighbours(site, chromium, breakable_proxy):
    proxy, mode = breakable_proxy
    async with AsyncBrowserPool(processes=1, max_pages=2, executable=chromium) as pool:
        bad, good = pool.session(proxy=proxy), pool.session(proxy=None)
        page = await bad.open(site[0])
        process = bad._engine.process
        mode[0] = "blackhole"
        with pytest.raises(TimeoutError):
            await page.goto(site[0] + "/proxy-died", timeout=0.3)
        await bad.close()
        assert (await good.render(site[0])).status_code == 200
        assert good._engine.process is process
        assert process.poll() is None
        assert pool.stats["pages"] == 0
        assert pool._page_slots._value == 2
    assert process.poll() is not None


async def test_transport_shutdown_failure_still_kills_owned_tree(site, chromium, monkeypatch):
    browser = AsyncBrowser(executable=chromium)
    await browser.open(site[0])
    process = browser._engine.process
    children = descendants(process)
    cdp = browser._cdp
    send = cdp.send

    async def failed_shutdown(method, *args, **kwargs):
        if method in {"Browser.close", "Target.closeTarget"}:
            raise OSError("transport failed")
        return await send(method, *args, **kwargs)

    async def broken_socket_close():
        raise OSError("socket shutdown failed")

    monkeypatch.setattr(cdp, "send", failed_shutdown)
    monkeypatch.setattr(cdp.websocket, "close", broken_socket_close)
    await asyncio.wait_for(browser.close(), 6)
    await assert_reaped(process, children)
    assert cdp._reader.done()
    assert not cdp._listeners
    assert not browser.profile_path.exists()


async def test_cancelled_close_waits_for_cleanup(site, chromium, monkeypatch):
    browser = AsyncBrowser(executable=chromium)
    await browser.open(site[0])
    process = browser._engine.process
    children = descendants(process)
    entered = asyncio.Event()

    async def stalled_close():
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(browser._cdp.websocket, "close", stalled_close)
    closing = asyncio.create_task(browser.close())
    await asyncio.wait_for(entered.wait(), 3)
    closing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(closing, 7)
    await assert_reaped(process, children)
    assert not browser.profile_path.exists()
    await browser.close()  # Concurrent/repeated callers join the same completed cleanup.


async def test_crashed_root_cleanup_reaps_descendants(site, chromium):
    browser = AsyncBrowser(executable=chromium)
    await browser.open(site[0])
    process = browser._engine.process
    children = descendants(process)
    process.kill()
    await asyncio.to_thread(process.wait, timeout=2)
    await asyncio.wait_for(browser.close(), 6)
    await assert_reaped(process, children)
    assert not browser.profile_path.exists()


async def test_cancelled_pool_close_reaps_all_roots(site, chromium, monkeypatch):
    pool = AsyncBrowserPool(processes=2, max_pages=2, executable=chromium)
    a, b = pool.session(), pool.session()
    await a.open(site[0])
    await b.open(site[0])
    owned = [(host.engine.process, descendants(host.engine.process)) for host in pool._hosts]
    entered = asyncio.Event()

    async def stalled_close():
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(a._cdp.websocket, "close", stalled_close)
    closing = asyncio.create_task(pool.close())
    await asyncio.wait_for(entered.wait(), 3)
    closing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(closing, 8)
    for process, children in owned:
        await assert_reaped(process, children)
    assert all(not path.exists() for path in pool.profile_paths)
    await pool.close()


@pytest.mark.parametrize("headless", [True, False])
@pytest.mark.parametrize("external_close", ["target", "browser"])
async def test_context_exit_after_external_close_is_idempotent(
    site, chromium, tmp_path, headless, external_close
):
    async with AsyncBrowser(
        executable=chromium, headless=headless, auto_turnstile=True, temp_dir=tmp_path
    ) as browser:
        process = None
        async with await browser.open(site[0]) as page:
            process = browser._engine.process
            children = descendants(process)
            cdp = browser._cdp
            if external_close == "browser":
                await cdp.send("Browser.close")
                await asyncio.wait_for(cdp._reader, 3)
                assert not browser.browser_started
            else:
                await cdp.send("Target.closeTarget", {"targetId": page.target_id})
        await page.close()
        assert not page._removers
        assert page._turnstile._task.done()
        assert not browser._pages
        if external_close == "target":
            async with await browser.open(site[0]) as other:
                assert await other.text("h1") == "Static page"
    await browser.close()
    await assert_reaped(process, children)
    assert not browser.profile_path.exists()
    assert not cdp._listeners


def test_sync_context_exit_after_external_browser_close(site, chromium, tmp_path):
    async def wait_for_disconnect(cdp):
        await asyncio.wait_for(cdp._reader, 3)

    with Browser(executable=chromium, headless=False, temp_dir=tmp_path) as browser:
        with browser.open(site[0]) as page:
            process = browser._async._engine.process
            cdp = browser._async._cdp
            browser._call(cdp.send("Browser.close"))
            browser._call(wait_for_disconnect(cdp))
            assert not browser.browser_started
        page.close()
    browser.close()
    assert process.poll() is not None
    assert not browser.profile_path.exists()


@pytest.mark.parametrize("external_close", ["target", "context", "browser"])
async def test_pool_external_close_releases_slots_and_sessions(site, chromium, external_close):
    async with AsyncBrowserPool(processes=1, max_pages=1, executable=chromium) as pool:
        browser = pool.session()
        async with browser:
            async with await browser.open(site[0]) as page:
                cdp = browser._cdp
                if external_close == "browser":
                    await cdp.send("Browser.close")
                    await asyncio.wait_for(cdp._reader, 3)
                    assert not browser.browser_started
                elif external_close == "context":
                    await cdp.send(
                        "Target.disposeBrowserContext", {"browserContextId": browser.context_id}
                    )
                else:
                    await cdp.send("Target.closeTarget", {"targetId": page.target_id})
            assert pool._page_slots._value == 1
            assert not browser._pages
        await browser.close()
        assert not pool._sessions
        assert not pool._hosts[0].clients
        if external_close != "browser":
            neighbour = pool.session()
            async with await neighbour.open(site[0]) as page:
                assert await page.text("h1") == "Static page"
            assert pool._page_slots._value == 1


async def test_page_close_does_not_hide_unexpected_protocol_errors(site, chromium, monkeypatch):
    async with AsyncBrowser(executable=chromium) as browser:
        page = await browser.open(site[0])
        send = browser._cdp.send

        async def fail(method, *args, **kwargs):
            if method == "Target.closeTarget":
                raise ProtocolError(method, {"code": -32602, "message": "Unexpected parameters"})
            return await send(method, *args, **kwargs)

        monkeypatch.setattr(browser._cdp, "send", fail)
        with pytest.raises(ProtocolError, match="Unexpected parameters"):
            await page.close()
        assert not page._removers
        assert not browser._pages


async def test_pool_close_does_not_hide_unexpected_protocol_errors(site, chromium, monkeypatch):
    async with AsyncBrowserPool(processes=1, executable=chromium) as pool:
        browser = pool.session()
        await browser.open(site[0])
        send = browser._cdp.send

        async def fail(method, *args, **kwargs):
            if method == "Target.disposeBrowserContext":
                raise ProtocolError(method, {"code": -32000, "message": "Unexpected context error"})
            return await send(method, *args, **kwargs)

        monkeypatch.setattr(browser._cdp, "send", fail)
        with pytest.raises(ProtocolError, match="Unexpected context error"):
            await browser.close()
        assert not pool._sessions
        assert not pool._hosts[0].clients


async def test_close_handles_socket_send_disconnect_race(site, chromium, monkeypatch):
    from websockets.exceptions import ConnectionClosedOK

    async with AsyncBrowser(executable=chromium) as browser:
        page = await browser.open(site[0])

        async def already_closed(_):
            raise ConnectionClosedOK(None, None)

        monkeypatch.setattr(browser._cdp.websocket, "send", already_closed)
        await page.close()
        assert not browser._pages
        assert not browser._cdp._pending


@pytest.mark.parametrize("waiting_operation", ["goto", "wait_for_challenge"])
async def test_closing_page_interrupts_pending_challenge_wait(site, chromium, waiting_operation):
    async with AsyncBrowserPool(processes=1, max_pages=1, executable=chromium) as pool:
        browser = pool.session(auto_turnstile=True, turnstile_timeout=30)
        async with browser:
            page = await browser.new_page()
            url = site[0] + "/pending-challenge"
            if waiting_operation == "goto":
                waiting = asyncio.create_task(page.goto(url))
            else:
                await page.goto(url, wait_until="commit")
                waiting = asyncio.create_task(page.wait_for_challenge())
            try:
                async with asyncio.timeout(3):
                    while not (page.challenge_status.detected and page._turnstile._document_ready):
                        await asyncio.sleep(0.01)
                assert not waiting.done()
                await asyncio.wait_for(page.close(), 1)
                with pytest.raises(BrowserClosedError, match="Page is closed"):
                    await asyncio.wait_for(waiting, 1)
            finally:
                if not waiting.done():
                    waiting.cancel()
                    await asyncio.gather(waiting, return_exceptions=True)
            assert page._turnstile._task.done()
            assert page._turnstile._finished.is_set()
            assert not page._removers
            assert not browser._pages
            assert pool._page_slots._value == 1
            async with await browser.open(site[0]) as next_page:
                assert await next_page.text("h1") == "Static page"
