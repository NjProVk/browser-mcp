"""Bounded, per-tab network capture over the browser's CDP connection."""

import asyncio
import base64
import json
import time
from collections import OrderedDict
from pathlib import PurePosixPath
from urllib.parse import urlsplit


_CAPACITY = 500
_CACHE_CHARS = 128 * 1024
_IGNORED = {".woff2", ".ttf", ".eot", ".otf", ".map"}
_RESOURCE_TYPES = {
    "DOCUMENT",
    "XHR",
    "FETCH",
    "WEBSOCKET",
    "EVENTSOURCE",
    "PREFLIGHT",
    "OTHER",
    "SCRIPT",
    "STYLESHEET",
}


def _same_site(url, page_url):
    a = (urlsplit(url).hostname or "").removeprefix("www.")
    b = (urlsplit(page_url).hostname or "").removeprefix("www.")
    return bool(a and b and (a == b or a.endswith("." + b) or b.endswith("." + a)))


def _as_text(reply):
    body = reply.get("body", "")
    if reply.get("base64Encoded"):
        return None, len(base64.b64decode(body))
    return body, None


def _clip(value, limit):
    return value[:limit] + "\n... [truncated]" if limit and len(value) > limit else value


class Traffic:
    def __init__(self):
        self.page = None
        self.session_id = None
        self._removers = []
        self._tasks = set()
        self.single_domain = self.include_css = self.include_js = False
        self.ignore_extensions = set()
        self.clear()

    def clear(self):
        for task in self._tasks:
            task.cancel()
        self._pending = OrderedDict()
        self._entries = OrderedDict()
        self._seq = 0
        self._changed = time.monotonic()

    def reset(self):
        for remove in self._removers:
            remove()
        self._removers.clear()
        self.page = None
        self.session_id = None
        self.clear()

    def start(
        self,
        page,
        clear=True,
        single_domain=None,
        include_js=None,
        include_css=None,
        ignore_extensions=None,
        session_id=None,
    ):
        session_id = session_id or page.session_id
        if self.page is not page or session_id != self.session_id:
            self.reset()
            self.page = page
            self.session_id = session_id
            for method, callback in (
                ("Network.requestWillBeSent", self._request),
                ("Network.responseReceived", self._response),
                ("Network.loadingFinished", self._finish),
                ("Network.loadingFailed", self._finish),
            ):
                self._removers.append(page._cdp.on(method, callback, session_id))
        elif clear:
            self.clear()
        if single_domain is not None:
            self.single_domain = single_domain
        if include_js is not None:
            self.include_js = include_js
        if include_css is not None:
            self.include_css = include_css
        if ignore_extensions:
            items = ignore_extensions.replace(";", ",").split(",")
            self.ignore_extensions = {
                "." + ext.strip().lower().lstrip(".") for ext in items if ext.strip().lstrip(".")
            }

    def _request(self, event):
        rid = event["requestId"]
        redirect = event.get("redirectResponse")
        if redirect and rid in self._pending:
            self._pending[rid]["response"] = redirect
            self._finish({"requestId": rid}, redirect=True)
        kind = event.get("type", "Other").upper()
        if kind not in _RESOURCE_TYPES or (kind == "SCRIPT" and not self.include_js):
            return
        if kind == "STYLESHEET" and not self.include_css:
            return
        req = event["request"]
        if urlsplit(req["url"]).scheme not in {"http", "https", "ws", "wss"}:
            return
        self._pending[rid] = {"request": req, "type": event.get("type", "Other")}
        if len(self._pending) > _CAPACITY:
            self._pending.popitem(last=False)
        self._changed = time.monotonic()

    def _response(self, event):
        if item := self._pending.get(event["requestId"]):
            item.update(response=event["response"], type=event.get("type", item["type"]))

    def _finish(self, event, redirect=False):
        rid = event["requestId"]
        item = self._pending.pop(rid, None)
        if not item or item["type"].upper() not in _RESOURCE_TYPES:
            return
        self._changed = time.monotonic()
        req, res = item["request"], item.get("response", {})
        headers = {k.lower(): v for k, v in res.get("headers", {}).items()}
        length = headers.get("content-length", event.get("encodedDataLength", 0))
        self._seq += 1
        key = f"n{self._seq}"
        failed = "errorText" in event
        summary = dict(
            id=key,
            url=req["url"],
            method=req.get("method", "GET"),
            status=0 if failed else res.get("status"),
            resource_type=item["type"],
            mime_type=res.get("mimeType", ""),
            failed=failed,
            content_length=int(length) if str(length).isdigit() else 0,
        )
        item.update(
            summary=summary,
            rid=rid,
            session=self.session_id,
            error=event.get("errorText"),
            redirect=redirect,
        )
        self._entries[key] = item
        if len(self._entries) > _CAPACITY:
            self._entries.popitem(last=False)
        # Preserve small text responses across subsequent navigations. Leave large
        # responses in Chromium's network buffer until the caller requests one.
        if not failed and not redirect and summary["content_length"] <= _CACHE_CHARS:
            task = asyncio.create_task(self._cache_body(self.page, item))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    @staticmethod
    async def _cache_body(page, item):
        try:
            reply = await page._cdp.send(
                "Network.getResponseBody", {"requestId": item["rid"]}, item["session"]
            )
            body, binary_size = _as_text(reply)
            if binary_size is not None or len(body) <= _CACHE_CHARS:
                item["cached"] = body, binary_size
        except Exception:
            pass  # The caller can retry or see the CDP error via browser_network.

    async def wait_quiet(self, timeout):
        start = time.monotonic()
        deadline = start + max(0, timeout)
        while self.page:
            now = time.monotonic()
            remaining = min(deadline - now, max(start, self._changed) + 0.55 - now)
            if remaining <= 0:
                break
            await asyncio.sleep(remaining)

    def list_requests(self, page_url="", limit=80):
        if limit < 0:
            raise ValueError("limit must be nonnegative")
        visible = []
        ignored = _IGNORED | self.ignore_extensions
        for item in self._entries.values():
            row = item["summary"]
            ext = PurePosixPath(urlsplit(row["url"]).path).suffix.lower()
            kind = row["resource_type"].upper()
            if ext in ignored or (self.single_domain and not _same_site(row["url"], page_url)):
                continue
            if not self.include_js and (kind == "SCRIPT" or ext in {".js", ".mjs", ".cjs"}):
                continue
            if not self.include_css and (kind == "STYLESHEET" or ext == ".css"):
                continue
            url = row["url"]
            visible.append(row | {"url": url[:380] + "…" if len(url) > 380 else url})
        rows = visible[:limit] if limit else visible
        return dict(
            count=len(rows),
            hidden_by_filter=len(self._entries) - len(visible),
            truncated=len(rows) < len(visible),
            single_domain=self.single_domain,
            include_js=self.include_js,
            include_css=self.include_css,
            ignore_extensions=sorted(self.ignore_extensions),
            requests=rows,
            hint='Pick an id and call browser_network(action="get", request_id=...) for the response body.',
        )

    async def get(self, request_id, include_headers, max_chars):
        item = self._entries.get(request_id.strip())
        if not item:
            raise ValueError(f"Unknown request_id: {request_id}. Call browser_network first.")
        if max_chars < 0:
            raise ValueError("max_chars must be nonnegative")
        result = dict(item["summary"])
        post = item["request"].get("postData")
        if not post and item["request"].get("hasPostData") and not item["redirect"]:
            try:
                reply = await self.page._cdp.send(
                    "Network.getRequestPostData", {"requestId": item["rid"]}, item["session"]
                )
                post = reply.get("postData")
            except Exception:
                pass  # Chromium may already have evicted an upload or its target.
        if post:
            try:
                parsed = json.loads(post)
            except (ValueError, RecursionError):
                parsed = None
            result["post_data"] = (
                parsed if isinstance(parsed, (dict, list)) else _clip(post, max_chars)
            )
        if include_headers:
            result["request_headers"] = item["request"].get("headers", {})
            result["response_headers"] = item.get("response", {}).get("headers", {})
        if item["error"]:
            result["error_text"] = item["error"]
        body, size = "", None
        if not item["error"] and not item["redirect"]:
            try:
                if "cached" in item:
                    body, size = item["cached"]
                else:
                    reply = await self.page._cdp.send(
                        "Network.getResponseBody", {"requestId": item["rid"]}, item["session"]
                    )
                    body, size = _as_text(reply)
            except Exception as exc:
                return result | {"body": None, "body_error": str(exc)}
        if size is not None:
            return result | {
                "body": None,
                "binary": True,
                "content_length": size,
                "hint": "Binary response. Body is not shown.",
            }
        if "json" in result["mime_type"] and body:
            try:
                body = json.dumps(json.loads(body), ensure_ascii=False, indent=2)
            except (ValueError, RecursionError):
                pass
        return result | {
            "body": _clip(body, max_chars),
            "truncated": bool(max_chars and len(body) > max_chars),
        }


def register(tool, s):
    @tool
    async def browser_network(
        action: str = "list",
        request_id: str = "",
        include_headers: bool = False,
        max_chars: int = 20000,
        single_domain: bool | None = None,
        include_js: bool | None = None,
        include_css: bool | None = None,
        ignore_extensions: str = "",
        wait: float = 0.8,
        limit: int = 80,
    ) -> dict:
        """The tab's request log. list: captured requests with IDs; it starts the capture,
        so call it before the action of interest (single_domain, include_js, include_css and
        ignore_extensions filter; wait lets requests finish). get: the response of
        request_id (include_headers, max_chars). clear: empty the log."""
        if action == "get":
            if not request_id:
                return {"error": "request_id is required"}
            result = await s.traffic.get(request_id, include_headers, max_chars)
            return result | {"http_status": result["status"], "status": "success"}
        if action == "clear":
            s.traffic.clear()
            return {"status": "success", "message": "Network log cleared."}
        if action != "list":
            raise ValueError("action must be list, get or clear")
        session_id = await s.frame_session()
        if s.traffic.session_id != session_id and session_id != s.page.session_id:
            await s.page._cdp.send("Network.enable", session=session_id)
        s.traffic.start(
            s.page,
            clear=False,
            single_domain=single_domain,
            include_js=include_js,
            include_css=include_css,
            ignore_extensions=ignore_extensions,
            session_id=session_id,
        )
        await s.traffic.wait_quiet(wait)
        current_url = await s.evaluate("location.href")
        return {
            "status": "success",
            "current_url": current_url,
            **s.traffic.list_requests(current_url, limit),
        }

    @tool
    async def browser_route_requests(
        pattern: str = "",
        action: str = "block",
        status: int = 200,
        body: str = "",
        content_type: str = "application/json",
    ) -> dict:
        """Decide what happens to the active tab's requests whose address fits a pattern
        (* and ?): block refuses them, mock answers them here with status, body and
        content_type, remove lets them through again (empty pattern: all). For testing a
        page against answers its server does not give."""
        if action not in ("block", "mock", "remove"):
            raise ValueError("action must be block, mock or remove")
        tab, page = s.tab, s.page
        pattern = pattern.strip()
        if action == "remove":
            for old in [pattern] if pattern else list(tab.routes):
                if tab.routes.pop(old, None):
                    await page.unroute(old)
        elif not pattern:
            raise ValueError("pattern is required, such as */api/items*")
        else:
            if pattern in tab.routes:
                await page.unroute(pattern)
            if action == "block":
                def decide(route):
                    return route.abort("blockedbyclient")
            else:
                # A page reads an answer from another site only with this header.
                headers = {"Access-Control-Allow-Origin": "*"}

                def decide(route):
                    return route.fulfill(
                        status=status, body=body, content_type=content_type, headers=headers
                    )
            await page.route(pattern, decide)
            tab.routes[pattern] = action
        rules = [{"pattern": key, "action": value} for key, value in tab.routes.items()]
        return {"status": "success", "tab_id": s.active, "rules": rules}
