import asyncio
import base64
import json
from urllib.parse import quote

import pytest

from easybrowser import AsyncBrowser, Browser, NavigationError
from easybrowser.turnstile import _is_turnstile

WIDGET = "https://challenges.cloudflare.com/cdn-cgi/challenge-platform/local-fixture"


async def fixture_page(
    browser, *, hidden=False, disabled=False, complete=True, delayed=False, overlay=False
):
    """Fulfill an entirely local checkbox fixture; no Cloudflare code or requests."""
    page = await browser.new_page()
    source = """<!doctype html><body><div id=host></div><script>
      const root=document.querySelector('#host').attachShadow({mode:'closed'});
      root.innerHTML='<label><input type="checkbox" DISABLED>Verify fixture</label>';
      const input=root.querySelector('input');
      input.style.cssText='width:24px;height:24px;HIDDEN';
      input.addEventListener('click',e=>parent.postMessage({fixture:true,trusted:e.isTrusted},'*'));
    </script>""".replace("DISABLED", "disabled" if disabled else "").replace(
        "HIDDEN", "visibility:hidden" if hidden else ""
    )

    async def fulfill(event):
        await page.send(
            "Fetch.fulfillRequest",
            {
                "requestId": event["requestId"],
                "responseCode": 200,
                "responseHeaders": [{"name": "Content-Type", "value": "text/html"}],
                "body": base64.b64encode(source.encode()).decode(),
            },
        )

    page._on("Fetch.requestPaused", fulfill)
    await page.send("Fetch.enable", {"patterns": [{"urlPattern": WIDGET + "*"}]})
    parent = (
        """<!doctype html><body style="margin:0">
      <input id=ordinary type=checkbox><input type=hidden name=cf-turnstile-response>
      OVERLAY
      <div style="height:1400px"></div><div id=host style="margin-left:150px"></div>
      <script>
      window.clicks=[];
      const root=document.querySelector('#host').attachShadow({mode:'closed'});
      function add() {
        root.innerHTML='<iframe src="WIDGET" style="width:300px;height:100px;border:0;'+
          'transform:scale(.8);transform-origin:top left"></iframe>';
      }
      ADD
      addEventListener('message', e=>{
        if(e.origin!=='https://challenges.cloudflare.com'||!e.data.fixture)return;
        clicks.push(e.data.trusted);
        COMPLETE
      });
      </script>""".replace("WIDGET", WIDGET)
        .replace("ADD", "setTimeout(add,350);" if delayed else "add();")
        .replace(
            "COMPLETE",
            "document.querySelector('input[name=cf-turnstile-response]').value='local-fixture';"
            if complete
            else "add();",
        )
    )
    parent = parent.replace(
        "OVERLAY",
        '<div style="position:fixed;inset:0;z-index:9999">Overlay</div>' if overlay else "",
    )
    return page, "data:text/html," + quote(parent)


@pytest.mark.browser
async def test_checkbox_cross_origin_closed_shadow_scaled_scrolled_and_trusted(chromium):
    async with AsyncBrowser(
        executable=chromium,
        privacy=True,
        auto_turnstile=True,
        timeout=8,
        turnstile_timeout=5,
        block_resources=(),
    ) as browser:
        page, url = await fixture_page(browser)
        await page.goto(url)
        assert await page.evaluate("clicks") == [True]
        assert await page.evaluate("document.querySelector('#ordinary').checked") is False
        assert page.challenge_status.detected
        assert page.challenge_status.clicks == 1
        assert page.challenge_status.state == "cleared"
        assert not page._turnstile._task.done()
        await page.close()
        assert page._turnstile._task.done()


@pytest.mark.browser
async def test_late_widget_and_disabled_by_default(chromium):
    async with AsyncBrowser(executable=chromium, block_resources=()) as browser:
        page, url = await fixture_page(browser)
        await page.goto(url)
        await asyncio.sleep(0.25)
        assert await page.evaluate("clicks") == []
        assert page.challenge_status.state == "disabled"
    async with AsyncBrowser(
        executable=chromium, auto_turnstile=True, turnstile_timeout=6, block_resources=()
    ) as browser:
        page, url = await fixture_page(browser, delayed=True)
        await page.goto(url)
        async with asyncio.timeout(5):
            while page.challenge_status.clicks == 0:
                await asyncio.sleep(0.05)
        await page.wait_for_challenge()
        assert await page.evaluate("clicks") == [True]


@pytest.mark.browser
@pytest.mark.parametrize("options", [{"hidden": True}, {"disabled": True}, {"overlay": True}])
async def test_hidden_or_disabled_checkbox_is_never_clicked(chromium, options):
    async with AsyncBrowser(
        executable=chromium,
        auto_turnstile=True,
        turnstile_timeout=0.8,
        timeout=4,
        block_resources=(),
    ) as browser:
        page, url = await fixture_page(browser, **options)
        assert await page.goto(url) is page
        assert page.challenge_status.state == "timeout"
        assert browser.browser_started
        assert not page._closed
        assert await page.evaluate("clicks") == []
        assert page.challenge_status.clicks == 0


@pytest.mark.browser
async def test_click_budget_and_navigation_reset(chromium):
    async with AsyncBrowser(
        executable=chromium,
        auto_turnstile=True,
        turnstile_timeout=11,
        timeout=6,
        block_resources=(),
    ) as browser:
        page, url = await fixture_page(browser, complete=False)
        assert await page.goto(url) is page
        assert page.challenge_status.state == "timeout"
        assert await page.evaluate("clicks") == [True, True, True]
        assert page.challenge_status.clicks == 3
        with pytest.raises(NavigationError, match="page remains open"):
            await page.wait_for_challenge(raise_on_timeout=True)
        assert not page._closed
        await page.goto("data:text/html," + quote("<h1>Next page</h1>"))
        assert page.challenge_status.state == "idle"
        assert page.challenge_status.clicks == 0


@pytest.mark.browser
def test_open_returns_live_page_when_challenge_timeout_exceeds_navigation_budget(
    chromium, tmp_path, site
):
    # Local interstitial with no checkbox, no external code or network requests.
    url = site[0] + "/pending-challenge"
    with Browser(
        executable=chromium,
        auto_turnstile=True,
        turnstile_timeout=1.5,
        timeout=0.8,
        temp_dir=tmp_path,
    ) as browser:
        with browser.open(url) as page:
            assert page.challenge_status.state == "timeout"
            assert page.challenge_status.detected
            assert page.evaluate("document.querySelector('h1').textContent") == "Pending"
            page.screenshot(tmp_path / "pending.png")
            assert browser.browser_started
            with pytest.raises(NavigationError, match="page remains open") as error:
                page.wait_for_challenge(raise_on_timeout=True)
            assert error.value.__cause__ is None
            assert page.evaluate("1+1") == 2
        with browser.open("about:blank") as next_page:
            assert next_page.challenge_status.state == "idle"


@pytest.mark.browser
async def test_challenge_wait_preserves_cancellation_and_network_timeout(chromium, site):
    async with AsyncBrowser(
        executable=chromium, auto_turnstile=True, turnstile_timeout=10
    ) as browser:
        page = await browser.new_page()
        url = site[0] + "/pending-challenge"
        task = asyncio.create_task(page.goto(url))
        async with asyncio.timeout(3):
            while not page.challenge_status.detected:
                await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert page._turnstile._suspended
        assert not page._closed
        with pytest.raises(TimeoutError):
            await page.goto(site[0] + "/delay", timeout=0.1)
        await page.goto(site[0])
        assert await page.text("h1") == "Static page"


@pytest.mark.browser
async def test_transient_empty_document_does_not_report_challenge_success(chromium, site):
    async with AsyncBrowser(
        executable=chromium, auto_turnstile=True, turnstile_timeout=1.6
    ) as browser:
        async with await browser.open(site[0] + "/transient-challenge") as page:
            assert page.challenge_status.state == "timeout"
            assert await page.text("h1") == "Pending"


@pytest.mark.browser
def test_cli_saves_page_but_reports_challenge_timeout(
    chromium, monkeypatch, tmp_path, capsys, site
):
    from easybrowser.cli import main

    url = site[0] + "/pending-challenge"
    output = tmp_path / "pending.html"
    monkeypatch.setattr(
        "sys.argv",
        [
            "easybrowser",
            "render",
            url,
            "--auto-turnstile",
            "--turnstile-timeout",
            "0.4",
            "--output",
            str(output),
        ],
    )
    assert main() == 1
    assert "<h1>Pending</h1>" in output.read_text(encoding="utf-8")
    assert "challenge: timeout" in capsys.readouterr().err


@pytest.mark.browser
async def test_natural_challenge_finishes_without_dom_inspection(site, chromium, monkeypatch):
    async with AsyncBrowser(executable=chromium, auto_turnstile=True) as browser:
        page = await browser.new_page()
        send = page._cdp.send
        methods = []

        async def record(method, *args, **kwargs):
            methods.append(method)
            return await send(method, *args, **kwargs)

        monkeypatch.setattr(page._cdp, "send", record)
        await page.goto(site[0] + "/natural-challenge")
        assert page.challenge_status.state == "cleared"
        assert page.challenge_status.clicks == 0
        assert page.challenge_status.reloads == 1
        assert "DOM.getDocument" not in methods
        assert await page.text("h1") == "Static page"


def test_only_cloudflare_challenge_urls_are_eligible():
    assert _is_turnstile(WIDGET)
    for url in (
        "http://challenges.cloudflare.com/cdn-cgi/challenge-platform/test",
        "https://challenges.cloudflare.com.evil.invalid/cdn-cgi/challenge-platform/",
        "https://challenges.cloudflare.com@evil.invalid/cdn-cgi/challenge-platform/",
        "https://other.invalid/cdn-cgi/challenge-platform/",
        "https://challenges.cloudflare.com/unrelated",
    ):
        assert not _is_turnstile(url), json.dumps(url)
