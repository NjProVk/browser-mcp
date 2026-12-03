import asyncio
import json
from pathlib import Path

import pytest

from easybrowser import AsyncBrowser, Browser, BrowserClosedError, Fingerprint, JavaScriptError

pytestmark = pytest.mark.browser


def test_browser_js_interaction_privacy_screenshot_cleanup(site, chromium, tmp_path):
    url, server = site
    image_requests = server.hits["/image.php"]
    fingerprint = Fingerprint.generate(42)
    with Browser(executable=chromium, fingerprint=fingerprint) as browser:
        with browser.open(url) as page:
            page.wait_for("#ready")
            assert page.text("#ready") == "JavaScript works"
            assert page.evaluate("window.early") == {
                "cpu": fingerprint.hardware_concurrency,
                "memory": fingerprint.device_memory,
                "lang": fingerprint.locale,
                "zone": fingerprint.timezone,
            }
            assert page.evaluate("[screen.width, screen.height]") == [
                fingerprint.width,
                fingerprint.height,
            ]
            assert page.evaluate("navigator.webdriver") is False
            renderer = page.evaluate("""(() => {
                const gl = document.createElement('canvas').getContext('webgl');
                if (!gl) return null;
                const ext = gl.getExtension('WEBGL_debug_renderer_info');
                return ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : null;
            })()""")
            if renderer is not None:
                assert renderer == fingerprint.webgl_renderer
            page.evaluate("document.querySelector('#query').id = 'VALUE_VISIBLE'")
            page.fill("#VALUE_VISIBLE", "VALUE SELECTOR VISIBLE")
            assert page.evaluate("document.querySelector('#VALUE_VISIBLE').value") == (
                "VALUE SELECTOR VISIBLE"
            )
            page.evaluate("document.querySelector('#VALUE_VISIBLE').id = 'query'")
            page.fill("#query", "Привет ' \\\n VALUE SELECTOR")
            page.click("#submit")
            assert page.text("#result") == "Привет ' \\\n VALUE SELECTOR"
            snapshot = page.snapshot()
            assert snapshot.status_code == 200
            assert snapshot.mode == "browser"
            assert snapshot.css_first("#ready").text() == "JavaScript works"
            assert snapshot.css_first("h1").text() == "Static page"
            png = tmp_path / "page.png"
            assert page.screenshot(png, full_page=True).startswith(b"\x89PNG\r\n\x1a\n")
            assert png.stat().st_size > 1000
            with pytest.raises(JavaScriptError, match="test-error"):
                page.evaluate("throw new Error('test-error')")
            with pytest.raises(TimeoutError):
                page.wait_for("#missing", timeout=0.1)
            profile = Path(browser._async._engine._profile.name)
            process = browser._async._engine.process
        with pytest.raises(BrowserClosedError):
            page.content()
        assert not browser._async._pages
    assert process.poll() is not None
    assert not profile.exists()
    assert server.hits["/image.php"] == image_requests


async def test_parallel_pages_navigation_timeout_and_recovery(site, chromium):
    url, _ = site
    async with AsyncBrowser(executable=chromium) as browser:
        pages = await asyncio.gather(*(browser.open(url + "/redirect") for _ in range(3)))
        assert len({page.session_id for page in pages}) == 3
        assert all(await asyncio.gather(*(page.text("h1") for page in pages)))
        with pytest.raises(TimeoutError):
            await pages[0].goto(url + "/delay", timeout=0.05)
        await pages[0].goto(url, wait_until="load")
        assert (await pages[0].snapshot()).status_code == 200
        with pytest.raises(TimeoutError):
            await pages[0].evaluate("new Promise(() => {})", timeout=0.05)
        assert await pages[0].evaluate("2 + 2") == 4
        await pages[0].goto(url + "/#fragment")
        assert pages[0].url.endswith("#fragment")
        await pages[0].goto(url + "/client-redirect", timeout=2)
        assert await pages[0].text("h1") == "Static page"
        await asyncio.gather(*(page.close() for page in pages))


def test_render_and_cookie_bridge(site, chromium):
    url, _ = site
    with Browser(executable=chromium) as browser:
        page = browser.open(url + "/cookie")
        assert browser.sync_cookies("to_http") == 1
        assert "session=local-test" in browser.get(url + "/echo").json()["Cookie"]
        browser.get(url + "/cookie")
        browser.sync_cookies("to_browser")
        page.goto(url + "/echo")
        assert "session=local-test" in json.loads(page.text("body"))["Cookie"]
        page.close()
        result = browser.render(url, wait_for="#ready")
        assert result.css_first("#ready").text() == "JavaScript works"
        assert not browser._async._pages


def test_authenticated_browser_proxy(site, chromium, proxy_server):
    url, _ = site
    proxy, server = proxy_server
    with Browser(executable=chromium, proxy=proxy, privacy=True) as browser:
        result = browser.render(url + "/echo")
        headers = json.loads(result.css_first("body").text())
        assert "Proxy-Authorization" not in headers
        assert result.status_code == 200
        result = browser.render(url + "/auth")
        assert result.status_code == 401
    assert url + "/echo" in server.targets
    assert any(server.auth_headers)


def test_bad_start_and_bad_profile_cleanup(chromium):
    with Browser(executable="/does-not-exist") as browser:
        with pytest.raises(Exception, match="executable"):
            browser.new_page()
        assert not browser.browser_started
    with Browser(executable=chromium, fingerprint=Fingerprint(timezone="invalid-zone")) as browser:
        with pytest.raises(Exception, match="timezone"):
            browser.new_page()
        assert not browser._async._pages


def test_privacy_seed_is_stable():
    assert Fingerprint.generate(4) == Fingerprint.generate(4)
    assert Fingerprint.generate(4) != Fingerprint.generate(6)
