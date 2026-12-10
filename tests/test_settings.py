"""Exercise launch settings against a local website in a real Chromium process."""

import asyncio
import json
import threading
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from browser_mcp import files, traffic
from browser_mcp.session import Session
from leanpage import BrowserNotFoundError
from leanpage.chromium import find_browser


@pytest.fixture
def settings_site(tmp_path, monkeypatch):
    try:
        find_browser()
    except BrowserNotFoundError as exc:
        pytest.skip(str(exc))
    monkeypatch.setenv("BROWSER_MCP_DATA_DIR", str(tmp_path))
    hits = []

    class Site(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            if self.path == "/":
                body = (
                    b'<body><script src="/blocked.js"></script><script src="/allowed.js"></script>'
                )
                mime = "text/html"
            elif self.path == "/frame-host":
                frame = f"http://localhost:{self.server.server_port}/frame"
                body = f'<iframe id="child" src="{frame}"></iframe>'.encode()
                mime = "text/html"
            elif self.path == "/frame":
                body, mime = b"<body>child</body>", "text/html"
            elif self.path == "/large.json":
                body, mime = json.dumps({"test": "x" * 140000}).encode(), "application/json"
            elif self.path == "/images":
                body = b'<img id="protected" src="/protected.svg"><img id="expired" src="/expired.svg">'
                mime = "text/html"
            elif self.path in {"/protected.svg", "/expired.svg", "/login.png"}:
                referer = (self.headers.get("Referer") or "").endswith("/images")
                image_request = self.headers.get("Sec-Fetch-Dest") == "image"
                if referer and (
                    self.path == "/protected.svg" or (self.path == "/expired.svg" and image_request)
                ):
                    body = b'<svg xmlns="http://www.w3.org/2000/svg" width="3" height="3"/>'
                    mime = "image/svg+xml"
                else:
                    body, mime = b"<html>Please log in</html>", "text/html"
            else:
                body = b"document.body.dataset.loaded = 'yes';"
                mime = "application/javascript"
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    http = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{http.server_port}/", hits
    finally:
        http.shutdown()
        http.server_close()
        thread.join()


async def test_load_filter_applies_to_first_request_on_each_managed_tab(settings_site):
    url, hits = settings_site
    session = Session()
    try:
        await session.initialize(headless=True, load_filter="*blocked.js,*.woff2")
        await session.navigate(url)
        assert await session.evaluate("document.body.dataset.loaded") == "yes"
        await session.use(await session.browser.new_page())
        await session.navigate(url)
        assert await session.evaluate("document.body.dataset.loaded") == "yes"
        assert hits.count("/allowed.js") == 2
        assert "/blocked.js" not in hits
    finally:
        await session.close()


async def test_unpacked_extension_runs_on_first_navigation(settings_site, tmp_path):
    extension = tmp_path / "extension"
    extension.mkdir()
    manifest = {
        "manifest_version": 3,
        "version": "1",
        "name": "MCP settings test",
        "content_scripts": [{"matches": ["http://*/*"], "js": ["content.js"]}],
    }
    (extension / "manifest.json").write_text(json.dumps(manifest))
    (extension / "content.js").write_text("document.body.dataset.extensionId = chrome.runtime.id;")
    session = Session()
    try:
        await session.initialize(headless=True, extensions_paths=str(extension))
        await session.navigate(settings_site[0])
        async with asyncio.timeout(5):
            while not (extension_id := await session.evaluate("document.body.dataset.extensionId")):
                await asyncio.sleep(0.05)
        assert len(extension_id) == 32
    finally:
        await session.close()


async def test_capture_and_read_body_inside_cross_site_frame(settings_site):
    session = Session()
    tools = {}
    traffic.register(lambda f: tools.setdefault(f.__name__, f), session)
    try:
        await session.initialize(headless=True)
        await session.navigate(settings_site[0] + "frame-host")
        await session.tab.frames.switch("#child", None)
        assert await session.frame_session() != session.page.session_id
        await tools["browser_network"](single_domain=True, wait=0)
        await session.evaluate("fetch('/large.json').then(r=>r.text()).then(t=>t.length)")
        listing = await tools["browser_network"]()
        assert "localhost" in listing["current_url"]
        row = next(row for row in listing["requests"] if row["url"].endswith("/large.json"))
        result = await tools["browser_network"]("get", row["id"], max_chars=40)
        assert result["http_status"] == 200 and result["truncated"] and '"test"' in result["body"]
    finally:
        await session.close()


async def test_image_referer_and_html_login_response(settings_site):
    session = Session()
    tools = {}
    files.register(lambda f: tools.setdefault(f.__name__, f), session)
    save = partial(tools["browser_save"], "image")
    try:
        await session.initialize(headless=True)
        await session.navigate(settings_site[0] + "images")
        original = await save(selector="#protected", save_name="asset.svg")
        assert original["method"] == "original" and original["filename"] == "asset.svg"
        fallback = await save(selector="#expired", save_name="asset.png")
        assert fallback["method"] == "element_screenshot" and fallback["filename"] == "asset.png"
        with pytest.raises(ValueError, match="renderable image"):
            await save(url="/login.png", save_name="login")
        assert not (session.download_dir / "login.png").exists()
    finally:
        await session.close()


async def test_no_browser_path_is_built_in(tmp_path, monkeypatch):
    """leanpage finds Chrome, Edge or Chromium on the machine (or takes LEANPAGE_EXECUTABLE)."""
    from browser_mcp import session as session_module

    made = []

    def recorder(**options):
        made.append(options)
        raise RuntimeError("recorded")

    monkeypatch.setattr(session_module, "AsyncBrowser", recorder)
    monkeypatch.setenv("BROWSER_MCP_DATA_DIR", str(tmp_path))
    with pytest.raises(RuntimeError, match="recorded"):
        await Session().initialize(headless=True)
    assert made and made[0].get("executable") is None


def test_the_browser_is_found_without_the_program_files_variables(monkeypatch):
    """MCP clients start servers without PROGRAMFILES on Windows; the browser is still found."""
    try:
        find_browser()
    except BrowserNotFoundError as exc:
        pytest.skip(str(exc))
    for name in ("PROGRAMFILES", "PROGRAMFILES(X86)", "ProgramW6432", "LEANPAGE_EXECUTABLE"):
        monkeypatch.delenv(name, raising=False)
    assert Path(find_browser()).is_file()


@pytest.mark.parametrize("value, expected", [(None, True), ("standard", True), ("extended", "extended"),
                                             ("off", False), ("OFF", False), ("0", False)])
async def test_fingerprint_protection_is_on_unless_switched_off(tmp_path, monkeypatch, value, expected):
    from browser_mcp import session as session_module

    made = []

    def recorder(**options):
        made.append(options)
        raise RuntimeError("recorded")

    monkeypatch.setattr(session_module, "AsyncBrowser", recorder)
    monkeypatch.setenv("BROWSER_MCP_DATA_DIR", str(tmp_path))
    if value is None:
        monkeypatch.delenv("BROWSER_MCP_PRIVACY", raising=False)
    else:
        monkeypatch.setenv("BROWSER_MCP_PRIVACY", value)
    with pytest.raises(RuntimeError, match="recorded"):
        await Session().initialize(headless=True)
    assert made[0]["privacy"] == expected


async def test_an_unknown_privacy_value_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("BROWSER_MCP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BROWSER_MCP_PRIVACY", "maybe")
    with pytest.raises(ValueError, match="standard, extended or off"):
        await Session().initialize(headless=True)
