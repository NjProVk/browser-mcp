"""Black-box compatibility and Chromium tests against the production stdio entry point."""

import ast
import asyncio
import base64
import json
import os
import struct
import sys
import threading
import warnings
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
async def connected(data_dir):
    server = StdioServerParameters(
        command=sys.executable,
        args=[str(PROJECT / "server.py")],
        env={**os.environ, "BROWSER_MCP_DATA_DIR": str(data_dir), "PYTHONUTF8": "1"},
        cwd=data_dir,
    )
    async with stdio_client(server) as streams, ClientSession(*streams) as client:
        server_info = (await client.initialize()).serverInfo
        assert server_info.name == "BrowserToolsServer"
        yield client


def legacy_tools():
    # Inspect both source registries without importing DrissionPage or starting the old browser.
    registry = {}
    for name in ("server.py", "web_server.py"):
        source = PROJECT.parent / "OldMCPBrowser" / name
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            tree = ast.parse(source.read_text(encoding="utf-8"))
        for f in tree.body:
            if not isinstance(f, ast.FunctionDef) or not any(
                isinstance(d, ast.Call) and ast.unparse(d.func) == "mcp.tool"
                for d in f.decorator_list
            ):
                continue
            props = registry.setdefault(f.name, {})
            defaults = [None] * (
                len(f.args.args) - len(f.args.defaults)
            ) + f.args.defaults
            for arg, default in zip(f.args.args, defaults, strict=True):
                props.setdefault(arg.arg, (ast.unparse(arg.annotation), default))
    return registry


@pytest.mark.skipif(not (PROJECT.parent / "OldMCPBrowser").is_dir(),
                    reason="compares with the old server, kept only beside the original working copy")
async def test_legacy_schemas(tmp_path):
    types = {
        "str": "string",
        "int": "integer",
        "float": "number",
        "bool": "boolean",
        "list": "array",
    }
    async with connected(tmp_path) as client:
        available = {
            tool.name: tool.inputSchema for tool in (await client.list_tools()).tools
        }
    legacy = legacy_tools()
    assert len(legacy) == 41
    assert legacy.keys() <= available.keys()
    for tool_name, params in legacy.items():
        schema = available[tool_name]
        assert set(schema.get("required", [])) == {
            n for n, (_, d) in params.items() if d is None
        }
        for name, (annotation, default) in params.items():
            prop = schema["properties"][name]
            schemas = prop.get("anyOf", [prop])
            if annotation.startswith("Optional["):
                assert any(item.get("type") == "null" for item in schemas), (
                    tool_name,
                    name,
                )
                annotation = annotation[len("Optional[") : -1]
            tags = {item.get("type") for item in schemas}
            assert types.get(annotation, "array") in tags, (
                tool_name,
                name,
                annotation,
                tags,
            )
            if default is not None:
                assert prop["default"] == ast.literal_eval(default), (tool_name, name)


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
        network = await call(c, "browser_network_list", wait=0)
        req = next(
            row for row in network["requests"] if row["url"].endswith("/sample.json")
        )
        detail = await call(
            c, "browser_network_get", request_id=req["id"], include_headers=True
        )
        assert json.loads(detail["body"]) == {"message": "captured"}
        assert "response_headers" in detail
        await call(c, "browser_network_clear")
        assert not (await call(c, "browser_network_list", wait=0))["requests"]
        scan = await call(c, "browser_get_interactive_elements")
        selector = next(
            row["selector"]
            for row in scan["interactive_elements"]
            if row["label"] == "Search here"
        )
        await call(c, "browser_type", selector=selector, text="one")
        await call(c, "browser_type", selector=selector, text="two", clear=False)
        await call(c, "browser_get_interactive_elements", url=site + "/")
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
        assert (await call(c, "browser_select_option", selector="#pick", index=1))[
            "value"
        ] == "a"
        await call(c, "browser_hover", selector="#increment")
        await call(
            c,
            "browser_click_coordinates",
            selector="#increment",
            offset_x=4,
            offset_y=4,
        )
        assert await js(c, "[increment.dataset.hover, increment.dataset.count]") == [
            "yes",
            "1",
        ]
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
        assert info["url"] == site + "/"
        for kind in ("local", "session", "cookies"):
            await call(
                c, "browser_set_storage", storage_type=kind, key="sample", value="kept"
            )
            read = await call(c, "browser_get_storage", storage_type=kind)
            assert read["data"]["sample"] == "kept"
        links = await call(
            c, "extract_specific_elements", element_type="links", label_regex="popup"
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
        download = await call(
            c, "browser_download_file", selector="#download", save_name="saved.txt"
        )
        assert Path(download["file_path"]).read_bytes() == b"file bytes"
        image = await call(
            c,
            "browser_save_image",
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
        root = (await call(c, "browser_list_tabs"))["current_tab_id"]
        frames = (await call(c, "browser_list_frames"))["frames"]
        inner = next(row for row in frames if row.get("id") == "inner")
        assert inner["cross_origin"] and len(inner["path"]) == 2
        await call(c, "browser_switch_frame", frame_path=inner["path"])
        assert (await call(c, "browser_get_context"))["url"].endswith("/inner.html")
        await call(c, "browser_click", selector="#child")
        assert await js(c, "child.textContent") == "Clicked"
        frame_shot = await call(c, "get_page_screenshot")
        width = struct.unpack(">I", Path(frame_shot["file_path"]).read_bytes()[16:20])[
            0
        ]
        assert width == await js(c, "innerWidth")
        new = await call(c, "browser_new_tab", url=site + "/next.html")
        await call(c, "browser_switch_tab", tab_id=root)
        assert (await call(c, "browser_get_context"))["frame_path"] == inner["path"]
        await call(c, "browser_switch_frame", frame_selector="parent")
        assert await js(c, "document.title") == "Outer"
        scan = await call(c, "browser_get_interactive_elements", url=site + "/")
        assert scan["context"]["frame_path"] == [] and scan["title"] == "MCP fixture"
        popup = await call(c, "browser_click", selector="#popup", open_new_tab=True)
        assert popup["new_tab_id"] not in (root, new["tab_id"])
        assert len((await call(c, "browser_list_tabs"))["tabs"]) == 3
        await call(c, "browser_close_tab")
        await call(c, "browser_switch_tab", tab_id=root)
        await call(c, "browser_navigate", url=site + "/next.html")
        await call(c, "browser_page_history", action="back")
        assert await js(c, "document.title") == "MCP fixture"
        await call(c, "browser_set_dialog_policy", policy="manual")
        await call(c, "browser_click", selector="#ask")
        assert (await call(c, "browser_dialog_status"))["text"] == "Your answer?"
        await call(c, "browser_handle_alert", accept=True, text_to_send="approved")
        assert await js(c, "window.answer") == "approved"
        await call(c, "browser_console_logs", action="start")
        await js(c, "console.log('fixture console')")
        logs = (await call(c, "browser_console_logs"))["logs"]
        assert any("fixture console" in row["text"] for row in logs)
    # This session deliberately ends at stdin EOF while the browser is still open.
    await wait_closed(pid)
