"""Exercise the original web entry point's /sse URL with a Streamable HTTP client."""

import asyncio
import json
import socket
from contextlib import asynccontextmanager

import psutil
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from server import create_server


@asynccontextmanager
async def client(url):
    async with streamable_http_client(url) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            yield session


async def test_http_sessions_own_their_browser(tmp_path, monkeypatch):
    async def call(session, name, args=None):
        reply = await session.call_tool(name, args or {})
        assert not reply.isError, reply.content
        data = json.loads(reply.content[0].text)
        assert "error" not in data, data
        return data

    monkeypatch.setenv("BROWSER_MCP_DATA_DIR", str(tmp_path))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        app = create_server(port=port).streamable_http_app()
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        url = f"http://127.0.0.1:{port}/sse"
        try:
            async with asyncio.timeout(8):
                while not server.started:
                    await asyncio.sleep(0.02)
            async with client(url) as a:
                assert len((await a.list_tools()).tools) == 37
                pid = (await call(a, "browser_init", {"headless": True}))["pid"]
                await call(a, "browser_navigate", {"url": "data:text/html,<title>A</title>"})
                async with client(url) as b:
                    other_pid = (await call(b, "browser_init", {"headless": True}))["pid"]
                    assert pid != other_pid
                    assert (await call(b, "browser_get_page_info"))["url"] == "about:blank"
                async with asyncio.timeout(10):
                    while psutil.pid_exists(other_pid):
                        await asyncio.sleep(0.05)
                assert (await call(a, "browser_get_page_info"))["title"] == "A"
            async with asyncio.timeout(10):
                while psutil.pid_exists(pid):
                    await asyncio.sleep(0.05)
        finally:
            server.should_exit = True
            await task
