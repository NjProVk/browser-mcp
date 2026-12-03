import json

import pytest

from easybrowser import Browser, Fingerprint
from easybrowser.cdp import CDP
from easybrowser.storage import ProfileDirectory


def test_profile_owner_check_preserves_parent_and_siblings(tmp_path):
    sentinel = tmp_path / "keep.txt"
    sentinel.write_text("keep")
    owner = ProfileDirectory(tmp_path)
    marker = owner.path / ".easybrowser-owner"
    original = marker.read_text()
    marker.write_text("changed")
    with pytest.raises(RuntimeError, match="ownership"):
        owner.cleanup()
    assert owner.path.exists()
    marker.write_text(original)
    owner.cleanup()
    assert not owner.path.exists()
    assert sentinel.read_text() == "keep"


@pytest.mark.browser
@pytest.mark.parametrize("cleanup", [True, False])
def test_custom_temporary_parent_cleanup_switch(site, chromium, tmp_path, cleanup):
    root = tmp_path / "my-browser-temp"
    with Browser(temp_dir=root, cleanup=cleanup, executable=chromium) as browser:
        assert browser.profile_path is None
        browser.render(site[0])
        profile = browser.profile_path
        owner = browser._async._engine._profile
        assert profile.parent == root
        assert (profile / "tmp").is_dir()
    assert profile.exists() is (not cleanup)
    assert root.is_dir()
    if not cleanup:
        owner.cleanup()


@pytest.mark.browser
def test_scoped_init_scripts_json_calls_and_runtime_events_off(site, chromium, monkeypatch):
    sent = []
    original_send = CDP.send

    async def record(self, method, *args, **kwargs):
        sent.append(method)
        return await original_send(self, method, *args, **kwargs)

    monkeypatch.setattr(CDP, "send", record)
    url, _ = site
    with Browser(
        executable=chromium, privacy=True, init_scripts=["window.always = 'before document';"]
    ) as browser:
        browser.add_init_script("window.scoped = 42;", url_pattern=url + "/scoped*")
        with browser.open(url) as page:
            assert page.evaluate("window.always") == "before document"
            assert page.evaluate("window.scoped ?? null") is None
            page.goto(url + "/scoped")
            assert page.evaluate("window.scoped") == 42
            script_id = page.add_init_script("window.pageOnly = true;")
            page.goto(url)
            assert page.evaluate("window.pageOnly") is True
            page.remove_init_script(script_id)
            page.goto(url)
            assert page.evaluate("window.pageOnly ?? null") is None
            value = {
                "quote": "' \\\n VALUE SELECTOR",
                "unicode": "Привет",
                "array": [1, None, True],
            }
            assert page.call("async value => value", value) == value
            assert page.call("(a, b) => ({sum: a + b})", 2, 5) == {"sum": 7}
            assert page.call("() => JSON.stringify(navigator.userAgentData.toJSON())")
            assert "[native code]" in page.evaluate(
                "Object.getOwnPropertyDescriptor(Navigator.prototype,'hardwareConcurrency').get.toString()"
            )
            assert "HeadlessChrome" not in page.evaluate("navigator.userAgent")
            assert json.loads(page.call("() => JSON.stringify(navigator.userAgentData.toJSON())"))[
                "brands"
            ]
    assert "Runtime.evaluate" in sent
    assert "Runtime.enable" not in sent


@pytest.mark.browser
def test_native_memory_option_keeps_native_getter(site, chromium):
    with Browser(executable=chromium, fingerprint=Fingerprint(device_memory=None)) as browser:
        with browser.open(site[0]) as page:
            assert "[native code]" in page.evaluate(
                "Object.getOwnPropertyDescriptor(Navigator.prototype,'deviceMemory').get.toString()"
            )
            assert isinstance(page.evaluate("navigator.deviceMemory"), (int, float))
