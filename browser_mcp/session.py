import asyncio
import json
import os
import uuid
from collections import deque
from contextlib import suppress
from pathlib import Path
from urllib.parse import quote, urlsplit

from easybrowser import AsyncBrowser, BrowserClosedError

from .frames import Frames
from .traffic import Traffic


def proxy_url(raw):
    value = raw.strip()
    if not value:
        return None
    if "://" not in value:
        if value.count(":") >= 3 and not value.startswith("[") and "@" not in value:
            host, port, user, password = value.split(":", 3)
            value = f"{quote(user, safe='')}:{quote(password, safe='')}@{host}:{port}"
        value = "http://" + value
    parsed = urlsplit(value)
    if parsed.port is None and parsed.scheme in ("http", "https"):
        value = parsed._replace(
            netloc=f"{parsed.netloc}:{443 if parsed.scheme == 'https' else 8080}"
        ).geturl()
    return value


class Tab:
    def __init__(self, page, filters, dialog_changed):
        self.page = page
        self.cdp = page._cdp
        self.filters = filters
        self.frames = Frames(page, self.watch)
        self.dialog = None
        self.dialog_open = asyncio.Event()
        self.policy = "manual"
        self.dialog_changed = dialog_changed
        self.logs = deque(maxlen=1000)
        self.logging = False
        self.sessions = {}

    async def watch(self, sid):
        self.sessions[sid] = []

        def unwatch():
            for remove in self.sessions.pop(sid, []):
                remove()

        def opened(event):
            self.dialog = sid, event
            if self.policy == "manual":
                self.dialog_open.set()
                self.dialog_changed()
                return None
            return self.handle(self.policy == "accept")

        def closed(_):
            self.dialog = None
            self.dialog_open.clear()
            self.dialog_changed()

        def console(event):
            if self.logging:
                parts = []
                for obj in event.get("args", []):
                    part = obj.get(
                        "value", obj.get("unserializableValue", obj.get("description", ""))
                    )
                    parts.append(
                        part if isinstance(part, str) else json.dumps(part, ensure_ascii=False)
                    )
                kind = event["type"]
                self.logs.append({"level": kind, "type": kind, "text": " ".join(parts)})

        def error(event):
            if self.logging:
                detail = event["exceptionDetails"]
                self.logs.append(
                    {
                        "level": "error",
                        "type": "exception",
                        "text": detail.get("exception", {}).get("description", detail["text"]),
                    }
                )

        for name, callback in (
            ("Page.javascriptDialogOpening", opened),
            ("Page.javascriptDialogClosed", closed),
            ("Runtime.consoleAPICalled", console),
            ("Runtime.exceptionThrown", error),
        ):
            self.sessions[sid].append(self.cdp.on(name, callback, sid))
        await self.cdp.send("Page.enable", session=sid)
        if self.filters:
            await self.cdp.send("Network.enable", session=sid)
            await self.cdp.send("Network.setBlockedURLs", {"urls": self.filters}, sid)
        if self.logging:
            await self.frames.enable_runtime(sid)
        return unwatch

    async def handle(self, accept, text=""):
        sid, event = self.dialog
        params = {"accept": accept}
        if event["type"] == "prompt" and accept:
            params["promptText"] = text
        await self.cdp.send("Page.handleJavaScriptDialog", params, sid)
        return event["message"]

    async def enable_logs(self):
        if not self.logging:
            self.logging = True
            for sid in tuple(self.sessions):
                await self.frames.enable_runtime(sid)

    def dispose(self):
        self.frames.close()
        for callbacks in self.sessions.values():
            for remove in callbacks:
                remove()
        self.sessions.clear()


PRIVACY = {"standard": True, "on": True, "true": True, "1": True, "extended": "extended",
           "off": False, "false": False, "0": False}


def privacy_setting():
    """Fingerprint protection from BROWSER_MCP_PRIVACY: standard (the default), extended, or off."""
    value = (os.getenv("BROWSER_MCP_PRIVACY") or "standard").strip().lower()
    if value not in PRIVACY:
        raise ValueError("BROWSER_MCP_PRIVACY must be standard, extended or off")
    return PRIVACY[value]


class Session:
    def __init__(self):
        self.browser = None
        self.tabs = {}
        self.active = None
        self.traffic = Traffic()
        self.lock = asyncio.Lock()
        self.active_dialog = asyncio.Event()
        self.settings = {}
        root = Path(os.getenv("BROWSER_MCP_DATA_DIR") or Path(__file__).resolve().parents[1])
        self.download_dir = (root / "downloads").resolve()
        self.screenshot_dir = (root / "screenshots" / uuid.uuid4().hex).resolve()

    @property
    def tab(self):
        return self.tabs[self.active]

    @property
    def page(self):
        return self.tab.page

    @property
    def frame_path(self):
        return self.tab.frames.path

    def _dialog_changed(self):
        tab = self.tabs.get(self.active)
        if tab and tab.dialog_open.is_set():
            self.active_dialog.set()
        else:
            self.active_dialog.clear()

    async def initialize(
        self,
        proxy_string="",
        headless=False,
        timeout=15,
        extensions_paths="",
        load_mode="normal",
        load_filter="",
    ):
        modes = {"normal": "load", "eager": "domcontentloaded", "none": "commit"}
        if load_mode not in modes:
            raise ValueError("load_mode must be normal, eager or none")
        extensions = [
            Path(p.strip()).expanduser().resolve() for p in extensions_paths.split(",") if p.strip()
        ]
        for path in extensions:
            if not (path / "manifest.json").is_file():
                raise ValueError(f"Extension manifest not found in {path}")
        browser = AsyncBrowser(
            headless=headless,
            timeout=timeout,
            proxy=proxy_url(proxy_string),
            extensions=extensions,
            privacy=privacy_setting(),
            block_resources=(),
            # No executable: easybrowser takes EASYBROWSER_EXECUTABLE, or finds Chrome, Edge or
            # Chromium on Windows, macOS and Linux.
        )
        await self.close()
        self.browser = browser
        self.settings = dict(
            proxy_string=proxy_string,
            headless=headless,
            timeout=timeout,
            extensions_paths=extensions_paths,
            load_mode=load_mode,
            load_filter=load_filter,
        )
        self.wait_until = modes[load_mode]
        self.filters = [p.strip() for p in load_filter.split(",") if p.strip()]
        try:
            self.download_dir.mkdir(exist_ok=True, parents=True)
            self.screenshot_dir.mkdir(exist_ok=True, parents=True)
            page = await browser.new_page()
            await self.use(page)
            await page._cdp.send(
                "Browser.setDownloadBehavior",
                {
                    "behavior": "allow",
                    "downloadPath": str(self.download_dir),
                    "eventsEnabled": True,
                },
            )
            # The engine starts Chromium on a blank bootstrap target before creating its first page.
            for target in await self.targets():
                if target["url"] == "about:blank" and target["targetId"] != self.active:
                    await page._cdp.send("Target.closeTarget", {"targetId": target["targetId"]})
        except BaseException:
            await self.close()
            raise
        return {
            "status": "success",
            "message": "Browser initialized with custom settings",
            "pid": browser._engine.process.pid,
            "headless": headless,
            "proxy": bool(proxy_string),
            "load_mode": load_mode,
        }

    async def ensure(self):
        if self.browser is None or not self.browser.browser_started:
            await self.initialize(**self.settings)
            return
        try:
            targets = await self.targets()
        except BrowserClosedError:
            # A manual close can race the transport's disconnect notification.
            await self.initialize(**self.settings)
            return
        live = {target["targetId"] for target in targets}
        for target_id in self.tabs.keys() - live:
            stale = self.tabs.pop(target_id)
            stale.dispose()
            with suppress(Exception):
                await stale.page.close()
        if self.active not in live:
            if targets:
                await self.switch(targets[0]["targetId"])
            else:
                await self.use(await self.browser.new_page())

    async def targets(self):
        data = await self.browser._cdp.send("Target.getTargets")
        return [t for t in data["targetInfos"] if t["type"] == "page" and not t.get("subtype")]

    async def use(self, page):
        if page.target_id not in self.tabs:
            tab = Tab(page, self.filters, self._dialog_changed)
            await tab.watch(page.session_id)
            self.tabs[page.target_id] = tab
        if self.active != page.target_id:
            self.traffic.reset()
        self.active = page.target_id
        self._dialog_changed()
        await page.send("Page.bringToFront")

    async def switch(self, target_id):
        if target_id not in {t["targetId"] for t in await self.targets()}:
            raise ValueError(f"Tab not found: {target_id}")
        await self.use(await self.browser.attach_page(target_id))

    async def popup_after(self, action):
        opener = self.active
        before = {t["targetId"] for t in await self.targets()}
        await action()
        async with asyncio.timeout(self.browser.timeout):
            while True:
                for t in await self.targets():
                    if t["targetId"] not in before and t.get("openerId") == opener:
                        await self.switch(t["targetId"])
                        info = await self.info()
                        return {
                            "status": "success",
                            "action": "clicked_and_opened_tab",
                            "new_tab_id": self.active,
                            "new_tab_url": info["url"],
                            "new_tab_title": info["title"],
                        }
                await asyncio.sleep(0.05)

    async def close(self):
        self.traffic.reset()
        for tab in self.tabs.values():
            tab.dispose()
        self.tabs.clear()
        self.active = None
        self.active_dialog.clear()
        browser, self.browser = self.browser, None
        if browser:
            await browser.close()

    async def navigate(self, url):
        self.tab.frames.path = []
        await self.page.goto(url, wait_until=self.wait_until, allow_file=True)

    async def evaluate(self, expression):
        return await self.tab.frames.evaluate(expression)

    async def info(self):
        return await self.evaluate("({url:location.href,title:document.title})")

    async def describe(self):
        return {
            "tab_id": self.active,
            "frame_path": self.frame_path,
            "url": (await self.info())["url"],
            "top_url": await self.page.evaluate("location.href"),
        }

    def node(self, selector, timeout=5):
        return self.tab.frames.node(selector, timeout)

    async def element(self, selector, function, *args, timeout=5):
        return await self.tab.frames.element(selector, function, *args, timeout=timeout)

    async def point(self, selector):
        return await self.tab.frames.point(selector)

    async def frame_offset(self):
        return (await self.tab.frames.resolve(measure=True))[1]

    async def frame_session(self):
        return (await self.tab.frames.resolve())[0].session

    async def send(self, method, params=None):
        return await self.page._cdp.send(method, params, await self.frame_session())
