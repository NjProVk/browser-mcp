"""Black-box tests through the stdio entry point, against a real Chromium."""

import asyncio
import base64
import json
import os
import struct
import sys
import threading
from contextlib import asynccontextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psutil
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

PROJECT = Path(__file__).resolve().parents[1]
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a+1sAAAAASUVORK5CYII="
)


@asynccontextmanager
async def connected(data_dir, extra=None):
    # The environment an MCP client gives: the SDK's short default (no PROGRAMFILES on Windows)
    # plus what the configuration sets, here the test's own import path and its project folder.
    own = {name: os.environ[name] for name in ("PYTHONPATH",) if name in os.environ}
    server = StdioServerParameters(
        command=sys.executable,
        args=[str(PROJECT / "server.py")],
        env={**own, "BROWSER_MCP_DATA_DIR": str(data_dir), "MCP_FILES_BASE_DIR": str(data_dir),
             "PYTHONUTF8": "1", **(extra or {})},
        cwd=data_dir,
    )
    async with stdio_client(server) as streams, ClientSession(*streams) as client:
        server_info = (await client.initialize()).serverInfo
        assert server_info.name == "BrowserToolsServer"
        yield client


async def test_the_server_lists_its_tools(tmp_path):
    async with connected(tmp_path) as client:
        tools = {tool.name: tool.inputSchema for tool in (await client.list_tools()).tools}
    assert sorted(tools) == sorted(TOOLS)
    assert all(schema.get("type") == "object" for schema in tools.values())


# Every tool the server has. A name that goes or comes is a change for every client.
TOOLS = """browser_init browser_close browser_navigate browser_page_history browser_tabs
browser_frames browser_get_page_info browser_execute_js browser_dialog browser_console_logs
browser_click browser_type browser_press_key browser_fill_form browser_hover browser_scroll
browser_wait_for browser_upload_file browser_drag_and_drop browser_interact_shadow_dom
browser_outline browser_find_elements browser_get_page_content browser_fetch_page
browser_extract_data browser_get_page_data get_page_screenshot browser_storage
browser_network browser_route_requests browser_save browser_list_downloads
browser_list_site_urls browser_crawl_site browser_check_changes browser_storage_state
browser_emulate""".split()


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass


@pytest.fixture
def site(tmp_path):
    www = tmp_path / "www"
    www.mkdir()
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(QuietHandler, directory=str(www))
    )
    port = server.server_port
    root = f"http://127.0.0.1:{port}"
    (www / "index.html").write_text(
        """<!doctype html><meta charset=utf-8><title>MCP fixture</title>
    <h1>Readable heading</h1><pre>preserved code</pre><footer>footer omitted</footer>
    <label for=q>Search here</label><input id=q><input type=checkbox id=check>
    <select id=pick><option value=a>Alpha<option value=b>Beta</select>
    <button id=increment onclick="this.dataset.count=1+(+this.dataset.count||0)"
        onmouseenter="this.dataset.hover='yes'">Increment</button>
    <input id=file type=file><a id=popup href="/next.html" target="_blank">Popup</a>
    <button id=ask onclick="window.answer=prompt('Your answer?')">Ask</button>
    <span id=component></span><span id=drag draggable=true>Drag me</span>
    <button id=drop ondragover="event.preventDefault()" ondrop="this.dataset.ok='yes'">Drop</button>
    <img id=photo src="/pixel.png" alt="Photo" style="width:12px;height:12px">
    <a id=download download="payload.txt" href="/payload.txt">Download</a>
    <iframe id=outer src="/outer.html"></iframe><div style="height:1800px"></div>
    <script>component.attachShadow({mode:'open'}).innerHTML='<button>In shadow</button>';
    fetch('/sample.json').then(r=>r.json()).then(x=>window.sample=x);</script>""",
        encoding="utf-8",
    )
    (www / "outer.html").write_text(
        f'<title>Outer</title><iframe id="inner" src="http://localhost:{port}/inner.html"></iframe>',
        encoding="utf-8",
    )
    (www / "inner.html").write_text(
        '<title>Deep frame</title><button id="child" onclick="this.textContent=\'Clicked\'">Nested</button>',
        encoding="utf-8",
    )
    (www / "next.html").write_text(
        "<title>Next</title><p>Second page", encoding="utf-8"
    )
    (www / "sample.json").write_bytes(b'{"message":"captured"}')
    (www / "pixel.png").write_bytes(PNG)
    (www / "payload.txt").write_bytes(b"file bytes")
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield root
    finally:
        server.shutdown()
        server.server_close()
        worker.join()


async def call(client, name, **kwargs):
    reply = await asyncio.wait_for(client.call_tool(name, kwargs), timeout=40)
    assert not reply.isError, (name, reply.content)
    text = reply.content[0].text
    if name == "browser_get_page_content":
        return text
    value = json.loads(text)
    assert "error" not in value, (name, value)
    return value


async def js(c, code):
    return (await call(c, "browser_execute_js", js_code=code))["result"]


async def wait_closed(pid):
    async with asyncio.timeout(8):
        while psutil.pid_exists(pid):
            await asyncio.sleep(0.1)


async def test_interactions_storage_and_files(tmp_path, site):
    async with connected(tmp_path) as c:
        init = await call(c, "browser_init", headless=True)
        nav = await call(c, "browser_navigate", url=site + "/", use_network=True)
        assert nav["title"] == "MCP fixture"
        network = await call(c, "browser_network", wait=0)
        req = next(
            row for row in network["requests"] if row["url"].endswith("/sample.json")
        )
        detail = await call(
            c, "browser_network", action="get", request_id=req["id"], include_headers=True
        )
        assert json.loads(detail["body"]) == {"message": "captured"}
        assert "response_headers" in detail
        await call(c, "browser_network", action="clear")
        assert not (await call(c, "browser_network", wait=0))["requests"]
        scan = await call(c, "browser_find_elements")
        assert scan["element_type"] == "interactive"
        selector = next(
            row["selector"] for row in scan["elements"] if row["label"] == "Search here"
        )
        labelled = await call(c, "browser_find_elements", label_regex="search here")
        assert [row["selector"] for row in labelled["elements"]] == [selector]
        await call(c, "browser_type", selector=selector, text="one")
        await call(c, "browser_type", selector=selector, text="two", clear=False)
        await call(c, "browser_find_elements", url=site + "/")
        assert await js(c, "q.value") == "onetwo"
        await call(c, "browser_press_key", key_name="Ctrl+A")
        await call(c, "browser_press_key", key_name="Backspace")
        assert await js(c, "q.value") == ""
        result = await call(
            c,
            "browser_fill_form",
            fields=[
                {"selector": "#q", "value": "form"},
                {"selector": "#check", "type": "checkbox", "value": True},
                {"selector": "#pick", "type": "select", "value": "Beta"},
            ],
        )
        assert result["successful"] == 3
        assert await js(c, "[q.value,check.checked,pick.value]") == ["form", True, "b"]
        # A select is also chosen by its 1-based index.
        first = await call(
            c, "browser_fill_form", fields=[{"selector": "#pick", "type": "select", "index": 1}]
        )
        assert first["results"][0]["value"] == "a" and await js(c, "pick.value") == "a"
        await call(c, "browser_hover", selector="#increment")
        # A click at an offset from the element's corner, then one at viewport coordinates.
        offset = await call(c, "browser_click", selector="#increment", offset_x=4, offset_y=4)
        assert offset["clicked_element"] == "#increment" and offset["button"] == "left"
        assert await js(c, "[increment.dataset.hover, increment.dataset.count]") == [
            "yes",
            "1",
        ]
        left, top = await js(
            c, "(r => [Math.round(r.left) + 5, Math.round(r.top) + 5])"
               "(increment.getBoundingClientRect())"
        )
        point = await call(c, "browser_click", x=left, y=top)
        assert point["clicked_absolute_coordinates"] == {"x": left, "y": top}
        assert await js(c, "increment.dataset.count") == "2"
        assert "selector, or both x and y" in json.loads(await text_of(c, "browser_click"))["error"]
        await call(
            c, "browser_drag_and_drop", source_selector="#drag", target_selector="#drop"
        )
        assert await js(c, "drop.dataset.ok") == "yes"
        await call(c, "browser_scroll", direction="down", amount=3)
        assert await js(c, "scrollY > 0")
        wait = await call(c, "browser_wait_for", selector="#q", timeout=0.5)
        assert wait["condition_met"] == "displayed"
        text = await call(
            c,
            "browser_interact_shadow_dom",
            host_selector="#component",
            inner_css_selector="button",
            action="get_text",
        )
        assert text["text"] == "In shadow"
        upload = tmp_path / "upload.txt"
        upload.write_bytes(b"sample")
        await call(c, "browser_upload_file", selector="#file", file_path=str(upload))
        assert await js(c, "file.files[0].name") == "upload.txt"
        info = await call(c, "browser_get_page_info")
        assert info["url"] == info["top_url"] == site + "/" and info["frame_path"] == []
        assert info["title"] == "MCP fixture" and info["tab_id"]
        for kind in ("local", "session", "cookies"):
            await call(
                c, "browser_storage", action="set", storage_type=kind, key="sample", value="kept"
            )
            read = await call(c, "browser_storage", storage_type=kind)
            assert read["data"]["sample"] == "kept"
            one = await call(c, "browser_storage", storage_type=kind, key="sample")
            assert one["data"] == "kept"
        links = await call(
            c, "browser_find_elements", element_type="links", label_regex="popup"
        )
        assert (
            links["count"] == 1 and links["elements"][0]["href"] == site + "/next.html"
        )
        md = await call(c, "browser_get_page_content")
        assert (
            "Readable heading" in md
            and "preserved code" in md
            and "footer omitted" not in md
        )
        full = await call(c, "get_page_screenshot", full_page=True)
        png = Path(full["file_path"]).read_bytes()
        assert png.startswith(PNG[:8]) and struct.unpack(">I", png[20:24])[0] > 1800
        download = await call(c, "browser_save", selector="#download", save_name="saved.txt")
        assert Path(download["file_path"]).read_bytes() == b"file bytes"
        image = await call(
            c,
            "browser_save",
            what="image",
            selector="#photo",
            quality="original",
            save_name="saved.png",
        )
        assert Path(image["file_path"]).read_bytes() == PNG
        assert (await call(c, "browser_list_downloads"))["file_count"] == 2
        await call(c, "browser_close")
        assert (await call(c, "browser_close"))["status"] == "info"
        await wait_closed(init["pid"])


async def test_frames_popups_history_and_dialogs(tmp_path, site):
    async with connected(tmp_path) as c:
        pid = (await call(c, "browser_init", headless=True))["pid"]
        await call(c, "browser_navigate", url=site + "/")
        root = (await call(c, "browser_tabs"))["current_tab_id"]
        frames = (await call(c, "browser_frames"))["frames"]
        inner = next(row for row in frames if row.get("id") == "inner")
        assert inner["cross_origin"] and len(inner["path"]) == 2
        await call(c, "browser_frames", action="switch", frame_path=inner["path"])
        assert (await call(c, "browser_get_page_info"))["url"].endswith("/inner.html")
        await call(c, "browser_click", selector="#child")
        assert await js(c, "child.textContent") == "Clicked"
        frame_shot = await call(c, "get_page_screenshot")
        width = struct.unpack(">I", Path(frame_shot["file_path"]).read_bytes()[16:20])[
            0
        ]
        assert width == await js(c, "innerWidth")
        new = await call(c, "browser_tabs", action="new", url=site + "/next.html")
        await call(c, "browser_tabs", action="switch", tab_id=root)
        assert (await call(c, "browser_get_page_info"))["frame_path"] == inner["path"]
        await call(c, "browser_frames", action="switch", frame_selector="parent")
        assert await js(c, "document.title") == "Outer"
        scan = await call(c, "browser_find_elements", url=site + "/")
        assert scan["context"]["frame_path"] == [] and scan["title"] == "MCP fixture"
        popup = await call(c, "browser_click", selector="#popup", open_new_tab=True)
        assert popup["new_tab_id"] not in (root, new["tab_id"])
        assert len((await call(c, "browser_tabs"))["tabs"]) == 3
        await call(c, "browser_tabs", action="close")
        await call(c, "browser_tabs", action="switch", tab_id=root)
        assert "needs tab_id" in json.loads(await text_of(c, "browser_tabs", action="switch"))["error"]
        await call(c, "browser_navigate", url=site + "/next.html")
        await call(c, "browser_page_history", action="back")
        assert await js(c, "document.title") == "MCP fixture"
        await call(c, "browser_dialog", action="policy", policy="manual")
        await call(c, "browser_click", selector="#ask")
        assert (await call(c, "browser_dialog"))["text"] == "Your answer?"
        # While it is open the tabs can be looked at, and a page tool says what to do.
        assert (await call(c, "browser_tabs"))["current_tab_id"] == root
        assert "Use browser_dialog" in await text_of(c, "browser_get_page_info")
        await call(c, "browser_dialog", action="accept", text="approved")
        assert await js(c, "window.answer") == "approved"
        await call(c, "browser_click", selector="#ask")
        assert (await call(c, "browser_dialog", action="dismiss"))["action_taken"] == "dismissed"
        assert await js(c, "window.answer === null") is True  # a dismissed prompt gives null
        assert (await call(c, "browser_dialog", action="accept", timeout=0.2))["status"] == "info"
        # The tab's policy answers, not leanpage's own default (it would accept every dialog).
        await call(c, "browser_dialog", action="policy", policy="dismiss")
        assert await js(c, "confirm('Sure?')") is False
        await call(c, "browser_dialog", action="policy", policy="accept")
        assert await js(c, "confirm('Sure?')") is True
        assert await js(c, "document.title") == "MCP fixture"
        await call(c, "browser_console_logs", action="start")
        await js(c, "console.log('fixture console')")
        logs = (await call(c, "browser_console_logs"))["logs"]
        assert any("fixture console" in row["text"] for row in logs)
    # This session deliberately ends at stdin EOF while the browser is still open.
    await wait_closed(pid)


async def text_of(client, name, **kwargs):
    reply = await asyncio.wait_for(client.call_tool(name, kwargs), timeout=40)
    return reply.content[0].text if reply.content else ""




async def test_local_files_outside_the_project_stay_out_of_reach(tmp_path):
    """file:// opens only inside the project and the server's own folders, and a local page
    cannot lead it elsewhere: not by link, frame, image, popup or download; uploads likewise."""
    project, private, data = tmp_path / "project", tmp_path / "private", tmp_path / "data"
    for folder in (project, private, data):
        folder.mkdir()
    (private / "secret.txt").write_text("TOP-SECRET-KEY", encoding="utf-8")
    (private / "wallet.bin").write_bytes(b"\x00\x01\x02 wallet " * 64)
    (private / "photo.png").write_bytes(PNG)
    (project / "photo.png").write_bytes(PNG)
    (project / "notes.txt").write_text("project notes", encoding="utf-8")
    secret, wallet = (private / "secret.txt").as_uri(), (private / "wallet.bin").as_uri()
    (project / "page.html").write_text(
        f"<title>Local</title><h1>Project page</h1><iframe src='{secret}'></iframe>"
        f"<img src=photo.png><img src='{(private / 'photo.png').as_uri()}'>"
        f"<a id=link href='{secret}'>secret</a> <a id=popup target=_blank href='{secret}'>popup</a>"
        f"<a id=wallet target=_blank href='{wallet}'>wallet</a><input id=up type=file>",
        encoding="utf-8",
    )
    page = (project / "page.html").as_uri()
    replies = {}
    async with connected(data, {"MCP_FILES_BASE_DIR": str(project)}) as c:
        await call(c, "browser_init", headless=True)
        replies["outside"] = await text_of(c, "browser_navigate", url=secret)
        replies["folder"] = await text_of(c, "browser_navigate", url=project.as_uri() + "/")
        replies["page"] = await text_of(c, "browser_navigate", url=page)
        replies["content"] = await text_of(c, "browser_get_page_content")
        replies["images"] = await js(c, "[...document.images].map(image => image.naturalWidth)")
        await text_of(c, "browser_click", selector="#link")
        replies["after_link"] = await text_of(c, "browser_get_page_content")
        await call(c, "browser_navigate", url=page)
        # A popup is not filtered as it loads (the server has not attached it yet): it is
        # closed before any tool reads a page, and one that would download a file copies
        # nothing while a local page is open.
        await text_of(c, "browser_click", selector="#popup")
        await asyncio.sleep(1)
        replies["context"] = await text_of(c, "browser_get_page_info")
        replies["tabs"] = await text_of(c, "browser_tabs")
        await text_of(c, "browser_click", selector="#wallet")
        await asyncio.sleep(1.5)
        replies["download"] = await text_of(c, "browser_save", selector="#wallet")
        replies["upload_outside"] = await text_of(
            c, "browser_upload_file", file_path=str(private / "secret.txt"), selector="#up"
        )
        replies["upload_project"] = await text_of(
            c, "browser_upload_file", file_path=str(project / "notes.txt"), selector="#up"
        )
        await call(c, "browser_close")
    assert "outside the folders local files open from" in replies["outside"]
    assert "is a folder" in replies["folder"]
    # The project's page opens; its frame and image from outside the project do not load.
    assert json.loads(replies["page"])["title"] == "Local", replies["page"]
    assert "Project page" in replies["content"]
    assert replies["images"] == [1, 0]
    for key in ("content", "after_link", "context", "tabs", "upload_outside"):
        assert "TOP-SECRET-KEY" not in replies[key], key
    assert "ERR_ACCESS_DENIED" in replies["after_link"], replies["after_link"]
    assert json.loads(replies["tabs"])["total_tabs"] == 1, replies["tabs"]
    assert "Downloads are off while a local (file://) page is open" in replies["download"]
    assert "outside the folders files upload from" in replies["upload_outside"]
    assert json.loads(replies["upload_project"])["status"] == "success"
    downloads = data / "downloads"
    assert not downloads.exists() or not any(downloads.iterdir())


def test_file_addresses_are_checked_against_the_folders(tmp_path, monkeypatch):
    from browser_mcp.session import Session

    project, shared = tmp_path / "project", tmp_path / "shared"
    (project / "docs").mkdir(parents=True)
    shared.mkdir()
    monkeypatch.setenv("BROWSER_MCP_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MCP_FILES_BASE_DIR", str(project))
    monkeypatch.setenv("BROWSER_MCP_FILE_ROOTS", os.pathsep.join([str(shared), ""]))
    session = Session()
    assert session.file_problem("https://example.com/") is None
    assert session.file_problem((project / "page.html").as_uri()) is None
    assert session.file_problem((shared / "page.html").as_uri()) is None
    assert session.file_problem((session.download_dir / "report.pdf").as_uri()) is None
    assert "is a folder" in session.file_problem((project / "docs").as_uri())
    assert "outside" in session.file_problem((tmp_path / "other.html").as_uri())
    # ".." is resolved before the check: it cannot climb out of the project.
    assert "outside" in session.file_problem(project.as_uri() + "/docs/../../other.html")
    assert session.file_problem("file:relative.html") is not None
