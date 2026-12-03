import asyncio

import pytest
from curl_cffi.requests.exceptions import RequestException, Timeout

from easybrowser import AsyncBrowser, Browser, BrowserClosedError, NavigationError
from easybrowser.proxy import Proxy


def test_sync_http_parse_redirect_post_and_lazy_start(site):
    url, _ = site
    with Browser(privacy=True, seed=7) as browser:
        result = browser.get(url + "/redirect")
        assert result.status_code == 200
        assert result.url == url + "/"
        assert result.css_first("h1").text() == "Static page"
        assert not browser.browser_started
        assert browser.post(url, json={"value": "Привет"}).json() == {"value": "Привет"}
        browser.get(url + "/cookie")
        echoed = browser.get(url + "/echo").json()
        assert "session=local-test" in echoed["Cookie"]
        assert echoed["Accept-Language"] == browser.fingerprint.accept_language
        with pytest.raises(NavigationError):
            browser.get(url + "/not-found").raise_for_status()
    with pytest.raises(BrowserClosedError):
        browser.get(url)


async def test_concurrency_and_errors(site):
    url, _ = site
    async with AsyncBrowser(concurrency=3) as browser:
        results = await browser.fetch_many([url + "/", url + "/not-found", url + "/echo"])
        assert [r.status_code for r in results] == [200, 404, 200]
        results = await browser.fetch_many([url, "bad-url"], return_exceptions=True)
        assert results[0].status_code == 200
        assert isinstance(results[1], ValueError)
        assert not browser.browser_started
        with pytest.raises(ValueError):
            await browser.fetch_many([url], concurrency=0)
        with pytest.raises(ExceptionGroup):
            await browser.fetch_many(["bad-url", url + "/delay"])


async def test_http_timeout_and_reuse(site):
    url, _ = site
    async with AsyncBrowser() as browser:
        with pytest.raises(Timeout):
            await browser.get(url + "/delay", timeout=0.05)
        assert (await browser.get(url)).status_code == 200


def test_http_auth_proxy_no_credential_forwarding(site, proxy_server, monkeypatch):
    url, _ = site
    proxy, server = proxy_server
    monkeypatch.setenv("NO_PROXY", "*")
    with Browser(proxy=proxy) as browser:
        result = browser.get(url + "/echo")
        assert result.status_code == 200
        assert "Proxy-Authorization" not in result.json()
    assert server.targets == [url + "/echo"]
    assert any(server.auth_headers)


def test_proxy_none_ignores_environment(site, monkeypatch):
    for key in ("http_proxy", "HTTP_PROXY", "ALL_PROXY", "https_proxy"):
        monkeypatch.setenv(key, "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")
    with Browser(proxy=None) as browser:
        assert browser.get(site[0]).status_code == 200


def test_failed_proxy_never_falls_back_to_direct(site):
    with Browser(proxy="http://127.0.0.1:1", timeout=1) as browser:
        with pytest.raises(RequestException):
            browser.get(site[0])


def test_proxy_validation_and_redaction():
    proxy = Proxy.parse("http://u%40ser:s%3Aecret@[::1]:8080")
    assert proxy.username == "u@ser"
    assert proxy.password == "s:ecret"
    assert proxy.server == "http://[::1]:8080"
    assert "ecret" not in repr(proxy)
    for value in ("host:123", "http://host", "ftp://host:23", "http://host:1/path"):
        with pytest.raises(ValueError):
            Proxy.parse(value)
    with pytest.raises(ValueError, match="authenticated SOCKS"):
        Proxy.parse("socks5h://user:pass@localhost:1080").validate_browser()


def test_sync_construct_and_close_unused():
    browser = Browser()
    browser.close()
    browser.close()
    assert browser._thread is None


async def test_async_close_and_loop_guard(site):
    browser = AsyncBrowser()
    await browser.get(site[0])
    with pytest.raises(RuntimeError, match="one event loop"):
        await asyncio.to_thread(lambda: asyncio.run(browser.get(site[0])))
    await browser.close()
    await browser.close()
    with pytest.raises(BrowserClosedError):
        await browser.new_page()
