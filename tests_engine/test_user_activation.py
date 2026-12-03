import pytest

from easybrowser import AsyncBrowser, Browser

pytestmark = pytest.mark.browser

ACTIVATION = """({
  active:navigator.userActivation.isActive,
  ever:navigator.userActivation.hasBeenActive
})"""


@pytest.mark.parametrize("headless", [True, False])
async def test_navigation_and_reading_do_not_create_user_activation(site, chromium, headless):
    async with AsyncBrowser(executable=chromium, headless=headless) as browser:
        for method in ("evaluate", "call"):
            async with await browser.open(site[0]) as page:
                assert await page.evaluate(ACTIVATION) == {"active": False, "ever": False}
                assert await page.text("h1") == "Static page"
                assert "Static page" in await page.content()
                assert (await page.snapshot()).status_code == 200
                assert await page.call("() => " + ACTIVATION) == {
                    "active": False,
                    "ever": False,
                }
                if method == "evaluate":
                    actual = await page.evaluate(ACTIVATION, user_gesture=True)
                else:
                    actual = await page.call("() => " + ACTIVATION, user_gesture=True)
                assert actual["active"] is True


def test_sync_javascript_requires_explicit_user_gesture(site, chromium):
    with Browser(executable=chromium) as browser:
        with browser.open(site[0]) as page:
            assert page.evaluate(ACTIVATION) == {"active": False, "ever": False}
            assert page.call("() => " + ACTIVATION)["active"] is False
            assert page.call("() => " + ACTIVATION, user_gesture=True)["active"] is True


@pytest.mark.parametrize("headless", [True, False])
async def test_auto_turnstile_does_not_probe_or_activate_an_ordinary_page(chromium, headless):
    from urllib.parse import quote

    # Instrument what the page can observe. Ordinary frames, including one added
    # later, must not cause private-property reads or selector calls by the browser.
    source = """<!doctype html><script>
      window.probe={reads:0,queries:0,activation:false};
      Object.defineProperty(window,'_cf_chl_opt',{
        configurable:true,get(){probe.reads++;return undefined}
      });
      const query=Document.prototype.querySelectorAll;
      Document.prototype.querySelectorAll=function(...args){
        probe.queries++;return Reflect.apply(query,this,args)
      };
      setInterval(()=>{probe.activation ||= navigator.userActivation.isActive},20);
      setTimeout(()=>{
        const frame=document.createElement('iframe');
        frame.srcdoc='<h1>Ordinary late frame</h1>';
        document.body.append(frame);
      },150);
    </script><h1>Ordinary page</h1><iframe srcdoc="Ordinary frame"></iframe>"""
    async with AsyncBrowser(
        executable=chromium, headless=headless, auto_turnstile=True, turnstile_timeout=1
    ) as browser:
        async with await browser.open("data:text/html," + quote(source)) as page:
            await page.evaluate("new Promise(resolve=>setTimeout(resolve,800))")
            assert await page.evaluate("probe") == {
                "reads": 0,
                "queries": 0,
                "activation": False,
            }
