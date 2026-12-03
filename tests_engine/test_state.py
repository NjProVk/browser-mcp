import asyncio
import copy
import json
import threading

import pytest

from easybrowser import AsyncBrowser, AsyncBrowserPool
from easybrowser.cdp import CDP
from easybrowser.state import _validate_state, load_storage_state, save_storage_state


def empty_state():
    return {"version": 1, "cookies": [], "origins": [], "omitted_partitioned_cookies": 0}


@pytest.mark.parametrize(
    "broken",
    [
        {"version": True},
        {"omitted_partitioned_cookies": -1},
        {"cookies": [{"name": "a", "value": "b", "domain": "x", "path": "/", "sameSite": []}]},
        {"origins": [{"origin": "data:text/plain,test", "localStorage": [], "sessionStorage": []}]},
        {
            "origins": [{
                "origin": "https://example.com", "sessionStorage": [],
                "localStorage": [["duplicate", "a"], ["duplicate", "b"]],
            }]
        },
    ],
)
def test_invalid_storage_state_is_rejected(broken):
    state = empty_state() | broken
    with pytest.raises(ValueError):
        _validate_state(state)


async def test_state_requires_initialized_browser_without_starting_it(tmp_path):
    async with AsyncBrowser() as browser:
        for operation in (save_storage_state, load_storage_state):
            with pytest.raises(RuntimeError, match="Open a browser page"):
                await operation(browser, tmp_path / "state.json")
            assert not browser.browser_started
            assert browser.profile_path is None


@pytest.mark.browser
async def test_state_roundtrip_is_context_scoped_merge_without_page_hooks(
    site, chromium, tmp_path, monkeypatch
):
    path = tmp_path / "state.json"
    async with AsyncBrowserPool(processes=1, max_pages=2, executable=chromium) as pool:
        source, target = pool.session(), pool.session()
        async with await source.open(site[0] + "/cookie") as first:
            await first.call(
                "() => {localStorage.setItem('ключ','значение');"
                "sessionStorage.setItem('tab','one')}"
            )
            sent = []
            original = CDP.send

            async def record(self, method, *args, **kwargs):
                sent.append(method)
                return await original(self, method, *args, **kwargs)

            monkeypatch.setattr(CDP, "send", record)
            saved = await save_storage_state(source, path)
            assert saved["version"] == 1
            assert saved["origins"][0]["localStorage"] == [["ключ", "значение"]]
            assert saved["origins"][0]["sessionStorage"] == [["tab", "one"]]
            assert saved["cookies"][0]["httpOnly"] is True
            assert json.loads(path.read_text(encoding="utf-8")) == saved
            assert not list(tmp_path.glob(".state.json.*.tmp"))
            assert "Runtime.enable" not in sent
            assert "Runtime.evaluate" not in sent
            assert "DOMStorage.enable" not in sent
            assert "Page.navigate" not in sent
            assert "Page.addScriptToEvaluateOnNewDocument" not in sent

        async with await target.open(site[0]) as second:
            await second.call("() => localStorage.setItem('keep','untouched')")
            await target.get(site[0] + "/echo")
            sent.clear()
            result = await load_storage_state(target, path)
            assert result == {
                "cookies": 1, "origins": 1, "storage_entries": 2,
                "omitted_partitioned_cookies": 0,
            }
            assert "Runtime.enable" not in sent
            assert "Runtime.evaluate" not in sent
            assert "DOMStorage.enable" not in sent
            assert "Page.navigate" not in sent
            assert "Page.addScriptToEvaluateOnNewDocument" not in sent
            assert await second.call("() => localStorage.getItem('ключ')") == "значение"
            assert await second.call("() => sessionStorage.getItem('tab')") == "one"
            assert await second.call("() => localStorage.getItem('keep')") == "untouched"
            assert await second.evaluate("navigator.userActivation.hasBeenActive") is False
            assert "session=" not in (await target.get(site[0] + "/echo")).json().get("Cookie", "")
            cookies = await target._cdp.send(
                "Storage.getCookies", {"browserContextId": target.context_id}
            )
            assert any(c["name"] == "session" and c["httpOnly"] for c in cookies["cookies"])


@pytest.mark.browser
async def test_missing_origin_and_bad_data_fail_before_any_write(site, chromium, tmp_path):
    path = tmp_path / "state.json"
    async with AsyncBrowser(executable=chromium) as browser:
        async with await browser.open(site[0]) as page:
            state = empty_state()
            state["cookies"] = [{
                "name": "must-not-write", "value": "yes", "domain": "127.0.0.1", "path": "/",
            }]
            state["origins"] = [{
                "origin": "https://missing.invalid", "localStorage": [], "sessionStorage": [],
            }]
            path.write_text(json.dumps(state), encoding="utf-8")
            with pytest.raises(ValueError, match="matching top-level page"):
                await load_storage_state(browser, path)
            assert await page.evaluate("document.cookie") == ""

            broken = copy.deepcopy(state)
            broken["origins"] = [{
                "origin": site[0], "localStorage": [["bad", 42]], "sessionStorage": [],
            }]
            path.write_text(json.dumps(broken), encoding="utf-8")
            with pytest.raises(ValueError, match="entry"):
                await load_storage_state(browser, path)
            assert await page.evaluate("document.cookie") == ""
            assert await page.call("() => localStorage.getItem('bad')") is None


@pytest.mark.browser
async def test_duplicate_origin_tabs_are_never_merged(site, chromium, tmp_path):
    path = tmp_path / "state.json"
    path.write_text("existing file", encoding="utf-8")
    async with AsyncBrowser(executable=chromium) as browser:
        async with await browser.open(site[0]) as first, await browser.open(site[0]) as second:
            await first.call("() => sessionStorage.setItem('identity','first')")
            await second.call("() => sessionStorage.setItem('identity','second')")
            with pytest.raises(ValueError, match="one open top-level page"):
                await save_storage_state(browser, path)
            assert path.read_text(encoding="utf-8") == "existing file"
            assert await first.call("() => sessionStorage.getItem('identity')") == "first"
            assert await second.call("() => sessionStorage.getItem('identity')") == "second"


@pytest.mark.browser
async def test_cookie_only_snapshot_with_no_open_pages(site, chromium, tmp_path):
    path = tmp_path / "cookies.json"
    async with AsyncBrowser(executable=chromium) as browser:
        async with await browser.open(site[0] + "/cookie"):
            pass
        assert browser.browser_started and not browser._pages
        state = await save_storage_state(browser, path)
        assert state["origins"] == []
        await browser._cdp.send("Storage.clearCookies")
        result = await load_storage_state(browser, path)
        assert result["cookies"] == 1
        assert result["origins"] == result["storage_entries"] == 0


async def test_partitioned_cookies_are_counted_and_never_departitioned(tmp_path):
    cookie = {"name": "regular", "value": "yes", "domain": "example.com", "path": "/"}
    writes = []

    class Transport:
        async def send(self, method, params):
            assert params.get("browserContextId") == "isolated-context"
            if method == "Storage.getCookies":
                return {"cookies": [
                    cookie, cookie | {"partitionKey": {}},
                    cookie | {"partitionKeyOpaque": True},
                ]}
            assert method == "Storage.setCookies"
            writes.extend(params["cookies"])

    class Session:
        browser_started = True
        _pages = set()
        _context_id = "isolated-context"
        _cdp = Transport()

        def _check(self):
            pass

    session = Session()
    path = tmp_path / "state.json"
    saved = await save_storage_state(session, path)
    assert saved["omitted_partitioned_cookies"] == 2
    assert saved["cookies"] == [cookie]
    result = await load_storage_state(session, path)
    assert result["omitted_partitioned_cookies"] == 2
    assert writes == [cookie]


async def test_save_cancellation_waits_for_atomic_writer(tmp_path, monkeypatch):
    from easybrowser import state as state_module

    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    original = state_module._write_state

    def blocked_writer(path, state):
        started.set()
        if not release.wait(timeout=5):
            raise TimeoutError("test did not release atomic writer")
        original(path, state)
        finished.set()

    class Transport:
        async def send(self, method, params):
            assert method == "Storage.getCookies"
            return {"cookies": []}

    class Session:
        browser_started = True
        _pages = set()
        _context_id = None
        _cdp = Transport()

        def _check(self):
            pass

    monkeypatch.setattr(state_module, "_write_state", blocked_writer)
    path = tmp_path / "state.json"
    operation = asyncio.create_task(save_storage_state(Session(), path))
    try:
        assert await asyncio.to_thread(started.wait, 2)
        operation.cancel()
        await asyncio.sleep(0.02)
        assert not operation.done()
        assert not path.exists()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await operation
    assert finished.is_set()
    assert json.loads(path.read_text(encoding="utf-8")) == empty_state()
    assert not list(tmp_path.glob(".state.json.*.tmp"))
