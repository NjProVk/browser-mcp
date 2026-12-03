import asyncio
import contextlib
import json
from dataclasses import replace

import pytest

from easybrowser import AsyncBrowserPool, BrowserClosedError, BrowserPool, Fingerprint

pytestmark = pytest.mark.browser


async def test_context_cookies_storage_fingerprints_and_cookie_bridge(site, chromium, tmp_path):
    url, _ = site
    async with AsyncBrowserPool(
        processes=1, max_pages=3, executable=chromium, temp_dir=tmp_path
    ) as pool:
        first = pool.session(fingerprint=Fingerprint(hardware_concurrency=4))
        second = pool.session(fingerprint=Fingerprint(locale="en-GB", hardware_concurrency=12))
        async with await first.open(url) as a, await second.open(url) as b:
            assert first.context_id != second.context_id
            assert first._engine is second._engine
            await a.evaluate(
                "document.cookie='identity=first; Path=/'; localStorage.setItem('key','first')"
            )
            assert await b.evaluate("document.cookie") == ""
            assert await b.evaluate("localStorage.getItem('key')") is None
            await b.evaluate(
                "document.cookie='identity=second; Path=/'; localStorage.setItem('key','second')"
            )
            assert await a.evaluate("localStorage.getItem('key')") == "first"
            assert await a.evaluate("navigator.hardwareConcurrency") == 4
            assert await b.evaluate("navigator.hardwareConcurrency") == 12
            assert await a.evaluate("navigator.language") == "en-US"
            assert await b.evaluate("navigator.language") == "en-GB"
            assert "HeadlessChrome" not in await a.evaluate("navigator.userAgent")
            assert await first.sync_cookies() == 1
            assert await second.sync_cookies() == 1
            assert (await first.get(url + "/echo")).json()["Cookie"] == "identity=first"
            assert (await second.get(url + "/echo")).json()["Cookie"] == "identity=second"
            assert pool.stats == {"sessions": 2, "browser_processes": 1, "contexts": 2, "pages": 2}
        process = first._engine.process
        profiles = pool.profile_paths
        await first.close()
        assert process.poll() is None
        third = pool.session()
        async with await third.open(url) as page:
            assert await page.evaluate("document.cookie") == ""
            assert await page.evaluate("localStorage.getItem('key')") is None
    assert all(not path.exists() for path in profiles)
    assert process.poll() is not None


async def test_proxy_routes_and_auth_are_per_context(site, chromium, proxy_factory):
    url, _ = site
    proxy_a, server_a = proxy_factory("alice", "first")
    proxy_b, server_b = proxy_factory("bob", "second")
    async with AsyncBrowserPool(processes=1, max_pages=3, executable=chromium) as pool:
        a = pool.session(proxy=proxy_a)
        b = pool.session(proxy=proxy_b)
        direct = pool.session(proxy=None)
        results = await asyncio.gather(
            a.render(url + "/echo?context=a"),
            b.render(url + "/echo?context=b"),
            direct.render(url + "/echo?context=direct"),
        )
        assert all(result.status_code == 200 for result in results)
        assert all(
            "Proxy-Authorization" not in json.loads(r.css_first("body").text()) for r in results
        )
        assert url + "/echo?context=a" in server_a.targets
        assert url + "/echo?context=b" not in server_a.targets
        assert url + "/echo?context=b" in server_b.targets
        assert url + "/echo?context=a" not in server_b.targets
        assert not any("context=direct" in target for target in server_a.targets + server_b.targets)


async def test_page_bound_cancellation_and_failed_init_release_slot(site, chromium):
    async with AsyncBrowserPool(processes=1, max_pages=1, executable=chromium) as pool:
        a, b = pool.session(), pool.session()
        page = await a.open(site[0])
        waiting = asyncio.create_task(b.open(site[0]))
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(waiting), 0.1)
        assert pool.stats["pages"] == 1
        waiting.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await waiting
        await page.close()
        bad = pool.session(fingerprint=replace(Fingerprint(), timezone="invalid-zone"))
        with pytest.raises(Exception, match="timezone"):
            await bad.new_page()
        async with await b.open(site[0]) as page:
            assert await page.text("h1") == "Static page"
        assert pool.stats["pages"] == 0
        assert pool._page_slots._value == 1


async def test_process_bound_and_session_limit(site, chromium):
    async with AsyncBrowserPool(
        processes=2, max_pages=2, max_sessions=6, executable=chromium
    ) as pool:
        sessions = [pool.session(seed=index) for index in range(6)]
        assert not pool.profile_paths
        with pytest.raises(ValueError, match="max_sessions"):
            pool.session()
        results = await asyncio.gather(*(session.render(site[0]) for session in sessions))
        assert all(r.status_code == 200 for r in results)
        assert pool.stats["browser_processes"] == 2
        assert pool.stats["contexts"] == 6
        await sessions[0].close()
        replacement = pool.session()
        assert not replacement.browser_started
    with pytest.raises(BrowserClosedError):
        pool.session()


def test_sync_pool_shared_runner_and_session_close(site, chromium):
    with BrowserPool(processes=1, max_pages=2, executable=chromium) as pool:
        with pool.session(seed=1) as first, pool.session(seed=2) as second:
            with first.open(site[0]) as a, second.open(site[0]) as b:
                assert a.call("value => value + 1", 5) == 6
                assert b.text("h1") == "Static page"
                assert pool.stats["browser_processes"] == 1
        assert pool.stats["sessions"] == 0
        with pool.session() as third:
            assert third.render(site[0]).status_code == 200
