import asyncio
import json

import pytest
from websockets.asyncio.server import serve

from easybrowser.cdp import CDP
from easybrowser.errors import BrowserClosedError, ProtocolError


async def test_cdp_timeout_errors_and_events():
    async def handler(ws):
        async for raw in ws:
            message = json.loads(raw)
            if message["method"] == "hang":
                continue
            if message["method"] == "error":
                await ws.send(
                    json.dumps(
                        {
                            "id": message["id"],
                            "error": {
                                "code": -1,
                                "message": "fixture error",
                            },
                        }
                    )
                )
            else:
                await ws.send(
                    json.dumps({"method": "event", "sessionId": "page", "params": {"n": 1}})
                )
                await ws.send(json.dumps({"id": message["id"], "result": {"ok": True}}))

    async with serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        cdp = await CDP.open(f"ws://127.0.0.1:{port}", 1)
        events = []
        remove = cdp.on("event", events.append, "page")
        assert await cdp.send("ok") == {"ok": True}
        assert events == [{"n": 1}]
        with pytest.raises(ProtocolError):
            await cdp.send("error")
        with pytest.raises(TimeoutError):
            await cdp.send("hang", timeout=0.02)
        assert not cdp._pending
        assert await cdp.send("ok") == {"ok": True}
        remove()
        await cdp.close()
        with pytest.raises(BrowserClosedError):
            await cdp.send("ok")


async def test_disconnect_fails_pending_requests():
    async def handler(ws):
        await ws.recv()
        await ws.close()

    async with serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        cdp = await CDP.open(f"ws://127.0.0.1:{port}", 2)
        with pytest.raises(BrowserClosedError):
            await asyncio.wait_for(cdp.send("anything"), 1)
        await cdp.close()
