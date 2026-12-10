"""Page inspection, Markdown and data of pages, screenshots and origin-scoped storage."""

import asyncio
import base64
import json
import re
from pathlib import Path
from uuid import uuid4

from . import reading


_INSPECT = Path(__file__).with_name("inspect_dom.js").read_text(encoding="utf-8")
_FILTER_FIELDS = {
    "interactive": ("label", "text", "placeholder"),
    "inputs": ("label_text", "placeholder"),
    "buttons": ("text",),
    "links": ("text",),
    "images": ("alt", "src"),
}
_STORES = {"local": "localStorage", "session": "sessionStorage"}
_INVALID_STORE = "Invalid storage_type. Use 'local', 'session', or 'cookies'."
# What browser_storage(action="clear", storage_type="all") clears besides cookies and the stores.
_SITE_DATA = "indexeddb,cache_storage,service_workers,websql,file_systems,shared_storage"

def register(tool, s):
    async def visit(url):
        if url:
            # Inspecting the current URL must preserve forms and other live page state.
            if url != await s.page.evaluate("location.href"):
                await s.navigate(url)
            elif s.frame_path:
                await s.tab.frames.switch("", None)

    async def cookies():
        # Network.getCookies includes HTTP-only cookies. Limit it to the selected document.
        url = await s.evaluate("location.protocol === 'about:' ? document.baseURI : location.href")
        return (await s.page.send("Network.getCookies", {"urls": [url]}))["cookies"]

    async def read_store(storage_type, key):
        if storage_type == "cookies":
            data = {item["name"]: item["value"] for item in await cookies()}
            if key:
                data = data.get(key)
        elif storage_type in _STORES:
            store = _STORES[storage_type]
            if key:
                data = await s.evaluate(f"{store}.getItem({json.dumps(key)})")
            else:
                data = await s.evaluate(f"Object.fromEntries(Object.entries({store}))")
        else:
            return {"error": _INVALID_STORE}
        return {"status": "success", "type": storage_type, "data": data}

    async def write_store(storage_type, key, value, domain):
        if storage_type == "cookies":
            cookie = {"name": key, "value": value, "path": "/"}
            if domain:
                cookie["domain"] = domain
            else:
                cookie["url"] = await s.evaluate(
                    "location.protocol === 'about:' ? document.baseURI : location.href"
                )
            result = await s.page.send("Network.setCookie", cookie)
            if not result.get("success", False):
                return {"error": "Chromium rejected the cookie."}
        elif storage_type in _STORES:
            await s.evaluate(
                f"{_STORES[storage_type]}.setItem({json.dumps(key)}, {json.dumps(value)})"
            )
        else:
            return {"error": _INVALID_STORE}
        return {
            "status": "success",
            "message": f"Successfully set {storage_type} item",
            "key": key,
            "value": value,
        }

    async def clear_store(storage_type):
        if storage_type not in (*_STORES, "cookies", "all"):
            return {"error": "Invalid storage_type. Use 'local', 'session', 'cookies', or 'all'."}
        cleared, removed = [], 0
        if storage_type in ("cookies", "all"):
            for cookie in await cookies():
                await s.page.send(
                    "Network.deleteCookies",
                    {name: cookie[name] for name in ("name", "domain", "path")},
                )
                removed += 1
            cleared.append("cookies")
        for kind, store in _STORES.items():
            if storage_type in (kind, "all"):
                await s.evaluate(f"{store}.clear()")
                cleared.append(kind)
        if storage_type == "all":
            origin = await s.evaluate("location.origin")
            if origin and origin != "null":
                await s.send(
                    "Storage.clearDataForOrigin", {"origin": origin, "storageTypes": _SITE_DATA}
                )
                cleared.append("site data")
        return {"status": "success", "cleared": cleared, "cookies_removed": removed}

    @tool
    async def browser_outline(viewport: bool = False, limit: int = 200) -> str:
        """List what can be clicked or filled in the selected frame, a line each under the
        page's headings: `@e4 button "Sign in"`. A ref such as @e4 works as the selector in
        every tool until the next outline or page. Shorter than browser_find_elements.
        viewport: only what is on screen."""
        return await reading.outline(s, viewport=viewport, limit=limit)

    @tool
    async def browser_find_elements(
        element_type: str = "interactive",
        limit: int | None = None,
        label_regex: str = "",
        url: str = "",
    ) -> dict:
        """List elements of the selected frame with XPath selectors. element_type:
        interactive (visible controls, 100 at most), or inputs, buttons, links or images (40
        at most); limit changes the count. label_regex keeps those whose label or text
        matches a Python regex. url navigates there first."""
        if element_type not in _FILTER_FIELDS:
            return {
                "error": "Invalid element_type. Use 'interactive', 'inputs', 'buttons', "
                         "'links', or 'images'."
            }
        try:
            pattern = re.compile(label_regex, re.IGNORECASE) if label_regex else None
        except re.error as exc:
            return {"error": f"Invalid regex pattern: {exc}"}
        if limit is None:
            limit = 100 if element_type == "interactive" else 40
        await visit(url)
        scan_limit = "Infinity" if pattern or limit < 0 else str(limit)
        elements = await s.evaluate(f"({_INSPECT})({json.dumps(element_type)}, {scan_limit})")
        if pattern:
            keys = _FILTER_FIELDS[element_type]
            elements = [el for el in elements if pattern.search(" ".join(el[key] for key in keys))]
        selected = elements[:limit] if limit >= 0 else elements
        if element_type != "interactive":
            for el in selected:
                el["uuid"] = str(uuid4())
        return {
            "status": "success",
            **await s.info(),
            "element_type": element_type,
            "count": len(selected),
            "elements": selected,
            "context": await s.describe(),
            "hint": "Use browser_frames for nested documents; scans cover the selected frame.",
        }

    @tool
    async def browser_get_page_content(
        max_chars: int = reading.DEFAULT_CHARS, query: str = "", main: bool = True
    ) -> str:
        """Read the selected frame as Markdown: headings, links, tables, code. Only what a
        visitor sees; main=False keeps navigation, header and footer too. Longer content is
        cut at max_chars between blocks; query keeps only the parts about it."""
        return await reading.read_live(s, max_chars=max_chars, query=query, main=main)

    @tool
    async def browser_fetch_page(
        url: str,
        max_chars: int = reading.DEFAULT_CHARS,
        query: str = "",
        main: bool = True,
        wait_for: str = "",
    ) -> str:
        """Read an http(s) page as Markdown in one call, without the browser's tabs: a hidden
        Chrome loads it with its own cookies, so pages behind the browser's sign-ins are not
        seen. Says the status, redirects and a page cut short. Only what a visitor sees;
        query keeps only the parts about it; wait_for names a CSS selector to wait for. To
        click, fill or sign in, use browser_navigate."""
        return await reading.fetch(
            s, url, max_chars=max_chars, query=query, main=main, wait_for=wait_for
        )

    @tool
    async def browser_extract_data(spec: dict, url: str = "") -> dict:
        """Pick data from the page as JSON by a spec of field -> rule: "css" is the first
        match's text, "css@attr" an attribute, ["css"] every match, [{"_": "css", "field":
        rule}] an object per match, e.g. {"rows": [{"_": "tr", "name": "td.name", "link":
        "a@href"}]}. Reads the selected frame; with url, that http(s) page without the tabs."""
        return await reading.extract(s, spec, url)

    @tool
    async def browser_get_page_data(
        what: str = "meta", max_chars: int = reading.DEFAULT_CHARS
    ) -> dict:
        """Read the data the page carries for programs: meta (description, canonical, Open
        Graph), json_ld (schema.org products, articles, events), tables (rows of cells),
        app_data (the JSON its scripts start from, e.g. Next.js)."""
        return await reading.page_data_of(s, what, max_chars)

    @tool
    async def get_page_screenshot(url: str | None = None, full_page: bool = False) -> dict:
        """Save a PNG of the viewport or full page. In a selected frame capture its viewport."""
        await visit(url)
        info = await s.info()
        path = (s.screenshot_dir / f"screen_{uuid4().hex}.png").resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        if s.frame_path:
            x, y = await s.frame_offset()
            scroll = await s.page.evaluate("[scrollX, scrollY]")
            width, height = await s.evaluate("[innerWidth, innerHeight]")
            result = await s.page.send(
                "Page.captureScreenshot",
                {
                    "format": "png",
                    "captureBeyondViewport": True,
                    "clip": {
                        "x": x + scroll[0],
                        "y": y + scroll[1],
                        "width": width,
                        "height": height,
                        "scale": 1,
                    },
                },
            )
            size = await asyncio.to_thread(path.write_bytes, base64.b64decode(result["data"]))
        else:
            size = len(await s.page.screenshot(path, full_page=full_page))
        return {
            "url": info["url"],
            "message": "Screenshot saved.",
            "file_path": str(path),
            "full_page_used": full_page and not s.frame_path,
            "size_bytes": size,
        }

    @tool
    async def browser_get_page_info() -> dict:
        """Return where the browser is: the tab ID, the selected frame's path, URL and title,
        the top URL, and the count of cookies that apply."""
        return {
            "status": "success",
            **await s.describe(),
            **await s.info(),
            "cookies_count": len(await cookies()),
        }

    @tool
    async def browser_storage(
        action: str = "get",
        storage_type: str = "local",
        key: str = "",
        value: str = "",
        domain: str = "",
    ) -> dict:
        """What the selected frame's site keeps: storage_type local, session or cookies.
        get: every item, or the one named key. set: key and value (domain scopes a cookie).
        clear: that store, or storage_type all for all three with the site's databases and
        caches, which signs the site out."""
        if action == "get":
            return await read_store(storage_type, key)
        if action == "set":
            if not key:
                raise ValueError("action=set needs key")
            return await write_store(storage_type, key, value, domain)
        if action == "clear":
            return await clear_store(storage_type)
        raise ValueError("action must be get, set or clear")
