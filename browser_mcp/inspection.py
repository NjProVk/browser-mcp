"""Page inspection, Markdown extraction, screenshots and origin-scoped storage."""

import asyncio
import base64
import json
import re
from pathlib import Path
from uuid import uuid4

from html2text import HTML2Text


_INSPECT = Path(__file__).with_name("inspect_dom.js").read_text(encoding="utf-8")
_FILTER_FIELDS = {
    "inputs": ("label_text", "placeholder"),
    "buttons": ("text",),
    "links": ("text",),
    "images": ("alt", "src"),
}
_STORES = {"local": "localStorage", "session": "sessionStorage"}
_INVALID_STORE = "Invalid storage_type. Use 'local', 'session', or 'cookies'."

# Work on an inert copy so extraction cannot change the user's live DOM.
_CLEAN_CONTENT = """(() => {
    const doc = document.implementation.createHTMLDocument('');
    const body = doc.importNode(document.body || document.documentElement, true);
    for (const el of body.querySelectorAll('script,style,nav,footer,iframe,noscript,svg,canvas,dialog,input[type="hidden"]')) el.remove();
    for (const img of body.querySelectorAll('img')) {
        const src = img.getAttribute('src') || '';
        const lazy = img.getAttribute('data-src') || '';
        if ((!src && !lazy) || src.startsWith('data:image') || lazy.startsWith('data:image')) img.remove();
        else if (!src) img.setAttribute('src', lazy);
    }
    for (const a of body.querySelectorAll('a[href^="javascript:" i]')) a.replaceWith(...a.childNodes);
    const pre = [];
    for (const el of Array.from(body.querySelectorAll('pre')).slice(0, 15)) {
        const code = el.textContent.replace(/^\\n+|\\n+$/g, '');
        if (code) pre.push(code.length > 3000 ? code.slice(0, 3000) + '\\n... [truncated]' : code);
        el.remove();
    }
    return {html: body.outerHTML, pre, url: location.href, base: document.baseURI};
})()"""


def _markdown(content: dict) -> str:
    converter = HTML2Text()
    converter.ignore_links = False
    converter.ignore_images = False
    converter.ignore_tables = False
    converter.body_width = 0
    converter.baseurl = content["base"]
    text = re.sub(r"\n{3,}", "\n\n", converter.handle(content["html"])).strip()
    if content["pre"]:
        blocks = (f"### PRE block\n```text\n{code}\n```" for code in content["pre"])
        text += "\n\n## Extracted PRE blocks\n\n" + "\n\n".join(blocks)
    if len(text) > 20_000:
        text = text[:20_000] + "\n\n[... truncated ...]"
    return f"URL: {content['url']}\n\n{text.strip()}"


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

    @tool
    async def browser_get_interactive_elements(url: str | None = None) -> dict:
        """List up to 100 visible controls in the selected frame, with XPath selectors."""
        await visit(url)
        elements = await s.evaluate(f"({_INSPECT})('interactive', 100)")
        return {
            "status": "success",
            **await s.info(),
            "count": len(elements),
            "interactive_elements": elements,
            "context": await s.describe(),
            "hint": "Use browser_list_frames for nested documents; scans cover the selected frame.",
        }

    @tool
    async def extract_specific_elements(
        element_type: str,
        limit: int = 40,
        label_regex: str | None = None,
        url: str | None = None,
    ) -> dict:
        """Extract inputs, buttons, links or images. Filter labels with a Python regex."""
        if element_type not in _FILTER_FIELDS:
            return {"error": "Invalid element_type. Use 'inputs', 'buttons', 'links', or 'images'."}
        try:
            pattern = re.compile(label_regex, re.IGNORECASE) if label_regex else None
        except re.error as exc:
            return {"error": f"Invalid regex pattern: {exc}"}
        await visit(url)
        scan_limit = "Infinity" if pattern or limit < 0 else str(limit)
        elements = await s.evaluate(f"({_INSPECT})({json.dumps(element_type)}, {scan_limit})")
        if pattern:
            keys = _FILTER_FIELDS[element_type]
            elements = [el for el in elements if pattern.search(" ".join(el[key] for key in keys))]
        selected = elements[:limit]
        for el in selected:
            el["uuid"] = str(uuid4())
        return {
            "url": (await s.info())["url"],
            "element_type": element_type,
            "count": len(selected),
            "elements": selected,
        }

    @tool
    async def browser_get_page_content() -> str:
        """Read Markdown from the selected frame, including links, tables and PRE blocks."""
        return await asyncio.to_thread(_markdown, await s.evaluate(_CLEAN_CONTENT))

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
        """Return the current URL, title and count of applicable cookies."""
        return {
            "status": "success",
            **await s.info(),
            "cookies_count": len(await cookies()),
        }

    @tool
    async def browser_get_storage(storage_type: str = "local", item_key: str | None = None) -> dict:
        """Read local storage, session storage or cookies in the selected frame."""
        if storage_type == "cookies":
            data = {item["name"]: item["value"] for item in await cookies()}
        elif storage_type in _STORES:
            store = _STORES[storage_type]
            if item_key is None:
                data = await s.evaluate(f"Object.fromEntries(Object.entries({store}))")
            else:
                data = await s.evaluate(f"{store}.getItem({json.dumps(item_key)})")
        else:
            return {"error": _INVALID_STORE}
        return {"status": "success", "type": storage_type, "data": data}

    @tool
    async def browser_set_storage(
        storage_type: str, key: str, value: str, domain: str = ""
    ) -> dict:
        """Write a local/session storage item or a cookie, optionally scoping the cookie to a domain."""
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
