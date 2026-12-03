"""Legacy selector compatibility against an actual Chromium DOM."""

from urllib.parse import quote

import pytest
from browser_mcp.session import Session


async def test_legacy_and_native_locators(tmp_path, monkeypatch):
    monkeypatch.setenv("BROWSER_MCP_DATA_DIR", str(tmp_path))
    session = Session()
    html = """<!doctype html><button id="a" class="muted btn" disabled>Войти</button>
        <button id="b" class="wide btn" title="Он сказал &quot;it's ok&quot;">Открыть <b>файл</b></button>
        <input id="mail.box" name="email" data-value="Да">
        <span id="plain">Не CSS?</span><iframe name="frame with spaces" id="f"></iframe>"""
    try:
        await session.initialize(headless=True)
        await session.navigate("data:text/html;charset=utf-8," + quote(html))
        for locator, expected in (
            ("text=Войти", "a"),
            ("text:крыть", "b"),
            ("tx^Откры", "b"),
            ("text$ойти", "a"),
            ("tag:input@name=email", "mail.box"),
            ("t:input@@name^ema@@data-value=Да", "mail.box"),
            ("tag:button@@class:btn@!disabled", "b"),
            ("tag:button@|id=missing@|text():файл", "b"),
            ("tag:button@|tag()=input@|name=email", "mail.box"),
            ("@id=mail.box", "mail.box"),
            ("#mail.box", "mail.box"),
            ("#$box", "mail.box"),
            ('@title=Он сказал "it\'s ok"', "b"),
            ("@id=absent", None),
            ("Не CSS?", "plain"),
            ("файл", ""),
            ("button", "a"),
            ("button:not(:disabled)", "b"),
            ("css:input[name=email]", "mail.box"),
            ('x://button[@id="b"]', "b"),
        ):
            try:
                actual = await session.element(locator, "el => el.id", timeout=0)
            except LookupError:
                actual = None
            assert actual == expected, locator
        await session.tab.frames.switch("frame with spaces", None)
        assert session.frame_path == ["frame with spaces"]
        await session.tab.frames.switch("main", None)
        with pytest.raises(ValueError, match="Cannot mix"):
            await session.element("tag:button@@class@|disabled", "el => el.tagName")
    finally:
        await session.close()
