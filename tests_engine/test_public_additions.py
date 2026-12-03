import pytest

from easybrowser import Browser, NavigationError
from easybrowser.cdp import CDP


def test_sync_download_is_lazy_and_preserves_existing_target_on_http_error(site, tmp_path):
    target = tmp_path / "download.html"
    with Browser() as browser:
        result = browser.download(site[0], target)
        assert result.path == target
        assert result.status_code == 200
        assert result.bytes_written == target.stat().st_size
        assert b"EasyBrowser fixture" in target.read_bytes()
        original = target.read_bytes()
        with pytest.raises(NavigationError):
            browser.download(site[0] + "/not-found", target)
        assert target.read_bytes() == original
        assert browser.browser_started is False


@pytest.mark.browser
def test_sync_waits_and_state_use_existing_domains_without_user_activation(
    site, chromium, tmp_path, monkeypatch
):
    sent = []
    original = CDP.send

    async def record(self, method, *args, **kwargs):
        sent.append(method)
        return await original(self, method, *args, **kwargs)

    monkeypatch.setattr(CDP, "send", record)
    with Browser(executable=chromium, privacy=True, seed="public-api") as browser:
        with browser.open(site[0], wait_until="networkidle", idle_time=0.05) as page:
            assert page.evaluate("navigator.userActivation.hasBeenActive") is False
            page.call("() => {localStorage.setItem('test', 'saved');}")
            state = tmp_path / "state.json"
            browser.save_storage_state(state)
            page.call("() => localStorage.setItem('test', 'changed')")
            browser.load_storage_state(state)
            assert page.call("() => localStorage.getItem('test')") == "saved"
            assert page.evaluate("navigator.userActivation.hasBeenActive") is False
            page.wait_for_network_idle(idle_time=0.05)

            page.call(
                "url => {const a = document.createElement('a');"
                "a.id = 'next'; a.href = url; a.textContent = 'next';"
                "document.body.append(a)}",
                site[0] + "/cookie",
            )
            with page.expect_navigation():
                page.click("#next")
            assert page.url == site[0] + "/cookie"
            page.call(
                "url => {const a = document.createElement('a');"
                "a.id = 'next'; a.href = url; a.textContent = 'next';"
                "document.body.append(a)}",
                site[0] + "/",
            )
            page.click("#next", wait_navigation=True)
            assert page.url == site[0] + "/"

    assert "Runtime.enable" not in sent
    assert "DOMStorage.enable" not in sent
    assert "Page.addScriptToEvaluateOnNewDocument" in sent  # existing privacy profile
