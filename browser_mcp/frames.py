"""Resolve legacy selectors in the actual Chromium document, including OOPIFs."""

import asyncio
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from urllib.parse import urlsplit

from leanpage import JavaScriptError

from .locators import Private, lookup

# The server's own JavaScript world in a document: it sees the DOM, the page's scripts do not
# see it. browser_outline keeps its refs there, and pages are read for a model from there.
WORLD = "browser-mcp"


def result(reply):
    if detail := reply.get("exceptionDetails"):
        raise JavaScriptError(detail.get("exception", {}).get("description", detail["text"]))
    return reply["result"]


def value(reply):
    obj = result(reply)
    return obj.get("value", obj.get("unserializableValue"))


@dataclass(frozen=True)
class World:
    session: str
    context: str | None = None
    frame: str | None = None  # The frame's id; None for the tab's own document.


class Frames:
    def __init__(self, page, watch_session):
        self.page = page
        self.cdp = page._cdp
        self.root = World(page.session_id)
        self.path = []
        self.contexts = {}
        self.children = {}
        self.removers = {}
        self.watch_session = watch_session

    def close(self):
        for session in tuple(self.removers):
            self.forget(session)

    def forget(self, session):
        for remove in self.removers.pop(session, []):
            remove()
        self.contexts.pop(session, None)

    async def enable_runtime(self, session):
        if session in self.contexts:
            return
        contexts = {}

        def created(event):
            ctx = event["context"]
            aux = ctx.get("auxData", {})
            if aux.get("isDefault"):
                contexts[aux["frameId"]] = ctx["uniqueId"]

        def destroyed(event):
            unique = event.get("executionContextUniqueId")
            for key in [k for k, v in contexts.items() if v == unique]:
                contexts.pop(key)

        self.removers.setdefault(session, []).extend(
            [
                self.cdp.on("Runtime.executionContextCreated", created, session),
                self.cdp.on("Runtime.executionContextDestroyed", destroyed, session),
                self.cdp.on(
                    "Runtime.executionContextsCleared", lambda _: contexts.clear(), session
                ),
            ]
        )
        self.contexts[session] = contexts
        try:
            await self.cdp.send("Runtime.enable", session=session)
        except BaseException:
            self.forget(session)
            raise

    async def _private(self, world):
        """The id of the server's own world in this document. Chromium answers with the same
        world for the same name until the document is replaced; what was kept there (the
        refs of an outline) goes with the document."""
        frame = world.frame
        if frame is None:
            tree = await self.cdp.send("Page.getFrameTree", session=world.session)
            frame = tree["frameTree"]["frame"]["id"]
        made = await self.cdp.send(
            "Page.createIsolatedWorld", {"frameId": frame, "worldName": WORLD}, world.session
        )
        return made["executionContextId"]

    async def _eval(self, world, expression, by_value=True, private=False):
        params = {
            "expression": expression,
            "returnByValue": by_value,
            "awaitPromise": True,
            "userGesture": True,
        }
        if private:
            params["contextId"] = await self._private(world)
        elif world.context is not None:
            params["uniqueContextId"] = world.context
        return await self.cdp.send("Runtime.evaluate", params, world.session)

    @asynccontextmanager
    async def _node(self, world, selector, timeout, frame=False):
        expression = lookup(selector, frame)
        private = isinstance(expression, Private)
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            try:
                obj = result(await self._eval(world, expression, False, private))
            except JavaScriptError:
                if not private:
                    raise
                # No outline was taken of this document, or it listed fewer elements.
                raise LookupError(
                    f"No element {selector} here: refs come from the latest browser_outline "
                    "of this page, and a new page needs a new outline"
                ) from None
            if obj.get("subtype") == "node":
                break
            if asyncio.get_running_loop().time() >= deadline:
                raise LookupError(f"Element not found: {selector}")
            await asyncio.sleep(0.05)
        try:
            yield obj["objectId"]
        finally:
            with suppress(Exception):
                await self.cdp.send(
                    "Runtime.releaseObject", {"objectId": obj["objectId"]}, world.session, timeout=1
                )

    async def _child(self, parent, selector, measure=False):
        async with self._node(parent, selector, 1, frame=True) as node:
            desc = await self.cdp.send("DOM.describeNode", {"objectId": node}, parent.session)
            frame_id = desc["node"].get("frameId")
            if not frame_id:
                raise ValueError(f"Expected an iframe: {selector}")
            offset = (0, 0)
            if measure:
                offset = await self.call(
                    parent.session,
                    node,
                    """el => {
                    el.scrollIntoView({block:'nearest', inline:'nearest', behavior:'instant'});
                    const rect = el.getBoundingClientRect();
                    return [rect.x+el.clientLeft,rect.y+el.clientTop]
                }""",
                )
        await self.enable_runtime(parent.session)
        context = self.contexts[parent.session].get(frame_id)
        if context:
            return World(parent.session, context, frame_id), offset
        # A site-isolated iframe has its own target and main world.
        if frame_id not in self.children:
            attached = await self.cdp.send(
                "Target.attachToTarget", {"targetId": frame_id, "flatten": True}
            )
            sid = attached["sessionId"]
            self.children[frame_id] = sid

            def detached(event):
                if event.get("sessionId") == sid:
                    self.children.pop(frame_id, None)
                    self.forget(sid)

            self.removers.setdefault(sid, []).append(
                self.cdp.on("Target.detachedFromTarget", detached)
            )
            self.removers[sid].append(await self.watch_session(sid))
        return World(self.children[frame_id], None, frame_id), offset

    async def resolve(self, path=None, measure=False):
        world = self.root
        x = y = 0
        selected = self.path if path is None else path
        for selector in selected:
            world, (dx, dy) = await self._child(world, selector, measure)
            x += dx
            y += dy
        if measure and selected:
            # Chromium's hit-test surface for an OOPIF can lag its DOM geometry after
            # scrolling. Wait for a paint before sending input to the root viewport.
            await self.page.evaluate("""new Promise(done => {
                const timer=setTimeout(done,200);
                requestAnimationFrame(()=>requestAnimationFrame(()=>{clearTimeout(timer);done()}));
            })""")
        return world, (x, y)

    async def evaluate(self, expression, private=False):
        """The value of an expression in the selected document; with `private`, in the
        server's own world there, out of the page's scripts' reach."""
        if not self.path and not private:
            return await self.page.evaluate(expression, user_gesture=True)
        world, _ = await self.resolve()
        return value(await self._eval(world, expression, private=private))

    @asynccontextmanager
    async def node(self, selector, timeout=5):
        world, _ = await self.resolve()
        async with self._node(world, selector, timeout) as node:
            yield world.session, node

    async def call(self, session, node, function, *args):
        reply = await self.cdp.send(
            "Runtime.callFunctionOn",
            {
                "objectId": node,
                "functionDeclaration": f"function(...args){{return ({function})(this,...args)}}",
                "arguments": [{"value": arg} for arg in args],
                "returnByValue": True,
                "awaitPromise": True,
                "userGesture": True,
            },
            session,
        )
        return value(reply)

    async def element(self, selector, function, *args, timeout=5):
        async with self.node(selector, timeout) as (session, node):
            return await self.call(session, node, function, *args)

    async def point(self, selector):
        # Scroll the leaf first: scrollIntoView may also move ancestor frames.
        x, y = await self.element(
            selector,
            """el => {
            el.scrollIntoView({block:'center',inline:'center',behavior:'instant'});
            const r=el.getBoundingClientRect();
            if (!r.width || !r.height) throw new Error('Element is not displayed');
            return [(Math.max(0,r.left)+Math.min(innerWidth,r.right))/2,
                    (Math.max(0,r.top)+Math.min(innerHeight,r.bottom))/2]
        }""",
        )
        _, (dx, dy) = await self.resolve(measure=True)
        return x + dx, y + dy

    async def switch(self, selector, path):
        if path is None:
            if selector in ("", "main", "default"):
                path = []
            elif selector == "parent":
                path = self.path[:-1]
            else:
                path = [*self.path, selector]
        if len(path) > 10:
            raise ValueError("Frame path is limited to 10 levels")
        await self.resolve(path)
        self.path = list(path)

    async def list(self, max_depth, limit):
        if not 0 <= max_depth <= 10 or not 1 <= limit <= 200:
            raise ValueError("max_depth must be 0..10 and limit 1..200")
        rows = []
        top = urlsplit(await self.page.evaluate("location.href"))

        async def visit(parent, path):
            elements = value(
                await self._eval(
                    parent,
                    """Array.from(
                document.querySelectorAll('iframe,frame'), e=>({name:e.name||'',id:e.id||''}))""",
                )
            )
            for index, attrs in enumerate(elements, 1):
                if len(rows) >= limit:
                    break
                child_path = [*path, index]
                try:
                    child, _ = await self._child(parent, index)
                    url = value(await self._eval(child, "location.href"))
                    parts = urlsplit(url)
                    rows.append(
                        {
                            "path": child_path,
                            **attrs,
                            "url": url,
                            "cross_origin": (top.scheme, top.netloc)
                            != (parts.scheme, parts.netloc),
                        }
                    )
                except Exception as exc:
                    rows.append({"path": child_path, "error": str(exc)})
                    continue
                if len(child_path) <= max_depth and len(rows) < limit:
                    await visit(child, child_path)

        await visit(self.root, [])
        return {"frames": rows, "limit_reached": len(rows) >= limit, "current_path": self.path}
