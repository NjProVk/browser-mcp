"""Browser-initiated downloads, direct transfers, image captures and pages as PDF."""

import asyncio
import base64
import contextlib
import json
import os
import re
import tempfile
import uuid
import xml.etree.ElementTree as ET
from email.message import Message
from pathlib import Path, PureWindowsPath
from urllib.parse import unquote, urlsplit

try:
    from ntpath import isreserved
except ImportError:  # Python 3.11 and 3.12

    def isreserved(name):
        return PureWindowsPath(name).is_reserved()


def _filename(name):
    if (
        not name
        or name in {".", ".."}
        or name.endswith((" ", "."))
        or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
        or isreserved(name)
    ):
        raise ValueError("save_name must be a valid filename without directories")
    return name


def _suggested_name(value, fallback="download"):
    try:
        return _filename(PureWindowsPath(value or "").name)
    except ValueError:
        return fallback


def _publish(source, folder, name):
    """Reserve a new name so concurrent sessions cannot overwrite another download."""
    path = folder / _filename(name)
    while True:
        try:
            path.touch(exist_ok=False)
            break
        except FileExistsError:
            path = folder / f"{Path(name).stem}_{uuid.uuid4().hex[:8]}{Path(name).suffix}"
    try:
        os.replace(source, path)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return {
        "status": "success",
        "file_path": str(path.resolve()),
        "filename": path.name,
        "size_bytes": path.stat().st_size,
    }


async def _transfer(s, url, destination, timeout):
    # Resolve relative URLs against the selected frame (including its <base>).
    resolved, referer = await s.evaluate(
        """(url => {
        const to = new URL(url, document.baseURI), from = new URL(location.href);
        from.hash = from.username = from.password = '';
        const source = /^https?:$/.test(from.protocol) &&
                       !(from.protocol === 'https:' && to.protocol === 'http:');
        return [to.href, source ? (from.origin === to.origin ? from.href : from.origin + '/') : ''];
    })("""
        + json.dumps(url)
        + ")"
    )
    parts = urlsplit(resolved)
    if parts.scheme in {"blob", "data"}:
        # Blob URLs only exist in their originating browser context.
        result = await s.evaluate(
            """
            (async url => {
                const response = await fetch(url);
                if (!response.ok) throw Error('HTTP ' + response.status);
                const blob = await response.blob();
                const data = await new Promise((resolve, reject) => {
                    const reader = new FileReader();
                    reader.onload = () => resolve(reader.result.split(',')[1]);
                    reader.onerror = () => reject(reader.error);
                    reader.readAsDataURL(blob);
                });
                return {data, mime:blob.type};
            })("""
            + json.dumps(resolved)
            + ")"
        )
        await asyncio.to_thread(destination.write_bytes, base64.b64decode(result["data"]))
        return "download", result["mime"]

    # Mirror Chromium's current cookie jar, including sign-outs and deletions.
    s.browser._session().cookies.clear()
    await s.browser.sync_cookies("to_http")
    transfer = await s.browser.download(
        resolved, destination, timeout=timeout, headers={"Referer": referer} if referer else {}
    )
    message = Message()
    message["Content-Disposition"] = transfer.headers.get("content-disposition", "")
    basename = unquote(urlsplit(transfer.url).path.rsplit("/", 1)[-1])
    return (
        _suggested_name(message.get_filename() or basename),
        transfer.headers.get("content-type", "").split(";", 1)[0].strip().lower(),
    )


async def _download_click(s, selector):
    page = s.page
    cdp = page._cdp
    events = asyncio.Queue()
    guid = None
    completed = False
    name = None
    folder = s.download_dir.resolve()
    x, y = await s.point(selector)
    tree = (await page.send("Page.getFrameTree"))["frameTree"]
    nodes, frames = [tree], set()
    while nodes:
        node = nodes.pop()
        frames.add(node["frame"]["id"])
        nodes.extend(node.get("childFrames", ()))
    # CDP reports an OOPIF under its own target, outside the main frame tree.
    async with s.node(selector) as (session_id, _):
        target_tree = await cdp.send("Page.getFrameTree", session=session_id)
        frames.add(target_tree["frameTree"]["frame"]["id"])

    def begin(event):
        nonlocal guid, name
        if guid is None and event["frameId"] in frames:
            guid, name = event["guid"], _suggested_name(event.get("suggestedFilename"))
        events.put_nowait(("begin", event))

    remove_begin = cdp.on("Browser.downloadWillBegin", begin)
    remove_progress = cdp.on(
        "Browser.downloadProgress", lambda e: events.put_nowait(("progress", e))
    )
    try:
        await cdp.send(
            "Browser.setDownloadBehavior",
            {"behavior": "allowAndName", "downloadPath": str(folder), "eventsEnabled": True},
        )
        for kind in ("mousePressed", "mouseReleased"):
            await page.send(
                "Input.dispatchMouseEvent",
                {"type": kind, "x": x, "y": y, "button": "left", "clickCount": 1},
            )
        while True:
            kind, event = await events.get()
            if kind == "begin" and guid is None:
                frame = event["frameId"]
                if frame not in frames:
                    # A link can open a download in a new tab.
                    try:
                        info = await cdp.send("Target.getTargetInfo", {"targetId": frame})
                    except Exception:
                        continue
                    if info["targetInfo"].get("openerId") != page.target_id:
                        continue
                guid, name = event["guid"], _suggested_name(event.get("suggestedFilename"))
            if kind == "progress" and guid and event["guid"] == guid:
                if event["state"] == "canceled":
                    raise RuntimeError("Chromium canceled the download")
                if event["state"] == "completed":
                    completed = True
                    return folder / guid, name
    finally:
        remove_begin()
        remove_progress()
        if guid and not completed:
            with contextlib.suppress(Exception):
                await cdp.send("Browser.cancelDownload", {"guid": guid}, timeout=2)
        with contextlib.suppress(Exception):
            await cdp.send(
                "Browser.setDownloadBehavior",
                {
                    "behavior": "allow" if s.downloads_allowed else "deny",
                    "downloadPath": str(folder),
                    "eventsEnabled": True,
                },
                timeout=2,
            )


async def _render_element(s, selector):
    await s.point(selector)  # Scroll the element and its containing frames into view.
    rect = await s.element(
        selector,
        """async el => {
        if (el instanceof HTMLImageElement) await el.decode();
        const r = el.getBoundingClientRect();
        return {x:r.x, y:r.y, width:r.width, height:r.height};
    }""",
    )
    dx, dy = await s.frame_offset()
    metrics = (await s.page.send("Page.getLayoutMetrics"))["cssLayoutViewport"]
    rect["x"] += dx + metrics["pageX"]
    rect["y"] += dy + metrics["pageY"]
    if rect["width"] <= 0 or rect["height"] <= 0:
        raise ValueError("Image has no rendered size")
    reply = await s.page.send(
        "Page.captureScreenshot",
        {
            "format": "png",
            "captureBeyondViewport": True,
            "clip": rect | {"scale": 1},
        },
    )
    return base64.b64decode(reply["data"])


def _image_format(path, mime):
    # Servers can return a 200 login/hotlink page, even with an image filename.
    # Recognize native bytes before publishing an original without decoding large images.
    with path.open("rb") as source:
        head = source.read(16384)
    for signature, ext in (
        (b"\x89PNG\r\n\x1a\n", "png"),
        (b"\xff\xd8\xff", "jpg"),
        (b"GIF87a", "gif"),
        (b"GIF89a", "gif"),
        (b"BM", "bmp"),
        (b"\x00\x00\x01\x00", "ico"),
        (b"II*\x00", "tif"),
        (b"MM\x00*", "tif"),
    ):
        if head.startswith(signature):
            return ext
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "webp"
    if head[4:8] == b"ftyp" and b"avif" in head[8:64]:
        return "avif"
    if mime == "image/svg+xml" or head.lstrip().startswith(b"<"):
        try:
            parser = ET.XMLPullParser(("start",))
            parser.feed(head)
            for _, root in parser.read_events():
                if root.tag in {"svg", "{http://www.w3.org/2000/svg}svg"}:
                    return "svg"
                break
        except ET.ParseError:
            pass
    raise ValueError(f"Response is not a recognized image ({mime or 'unknown content type'})")


def _image_name(basename, extension):
    suffix = "." + extension
    return basename if basename.lower().endswith(suffix) else basename + suffix


def register(tool, s):
    async def download(selector, url, save_name, timeout):
        """A file, by clicking a control or fetching a URL."""
        if not selector and not url:
            return {"error": "Provide either selector or url"}
        if save_name:
            _filename(save_name)
        if selector and not s.downloads_allowed:
            # A control on a local page can point at any file on the computer.
            raise PermissionError(
                "Downloads are off while a local (file://) page is open; close it or download by url"
            )
        s.download_dir.mkdir(parents=True, exist_ok=True)
        try:
            with tempfile.TemporaryDirectory(dir=s.download_dir) as temp:
                stage = Path(temp).resolve()
                async with asyncio.timeout(timeout):
                    if selector:
                        source, name = await _download_click(s, selector)
                    else:
                        source = stage / "payload"
                        name, _ = await _transfer(s, url, source, timeout)
                return _publish(source, s.download_dir, save_name or name)
        except TimeoutError:
            return {"status": "timeout", "message": f"Download did not complete within {timeout}s"}

    async def save_image(selector, url, save_name, quality):
        """An image's original bytes, or a PNG of the rendered element or image URL."""
        if not selector and not url:
            return {"error": "Provide either selector or url"}
        if quality not in {"original", "rendered"}:
            return {"error": "quality must be 'original' or 'rendered'"}
        basename = _filename(save_name or f"img_{uuid.uuid4().hex[:8]}")
        s.download_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=s.download_dir) as temp:
            source = Path(temp) / "image"
            if quality == "original":
                src = (
                    await s.element(selector, "el => el.currentSrc || el.src || ''")
                    if selector
                    else url
                )
                if src:
                    try:
                        _, mime = await _transfer(s, src, source, s.browser.timeout)
                        ext = await asyncio.to_thread(_image_format, source, mime)
                    except Exception:
                        pass  # A rendered image may remain available after its URL expires.
                    else:
                        return _publish(source, s.download_dir, _image_name(basename, ext)) | {
                            "method": "original"
                        }
            if selector:
                image = await _render_element(s, selector)
                method = "element_screenshot"
            else:
                resolved = await s.evaluate(f"new URL({json.dumps(url)},document.baseURI).href")
                async with await s.browser.open(resolved, wait_until="load") as image_page:
                    rendered = await image_page.evaluate("""
                        document.contentType.startsWith('image/') &&
                        (document.documentElement.localName === 'svg' || !!document.images[0]?.naturalWidth)
                    """)
                    if not rendered:
                        raise ValueError("URL did not return a renderable image")
                    image = await image_page.screenshot(full_page=True)
                method = "tab_screenshot"
            await asyncio.to_thread(source.write_bytes, image)
            return _publish(source, s.download_dir, _image_name(basename, "png")) | {
                "method": method
            }

    async def save_pdf(save_name, paper, landscape):
        """The active tab's page, as the browser prints it."""
        name = _filename(save_name or f"page_{uuid.uuid4().hex[:8]}")
        if not name.lower().endswith(".pdf"):
            name += ".pdf"
        options = {"landscape": landscape} | ({"format": paper} if paper else {})
        s.download_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=s.download_dir) as temp:
            source = Path(temp) / "page.pdf"
            await s.page.pdf(source, **options)
            return _publish(source, s.download_dir, name) | {
                "url": await s.page.evaluate("location.href")
            }

    @tool
    async def browser_save(
        what: str = "file",
        selector: str = "",
        url: str = "",
        save_name: str = "",
        timeout: float = 30.0,
        quality: str = "original",
        paper: str = "A4",
        landscape: bool = False,
    ) -> dict:
        """Save into the downloads directory. what=file: download by clicking selector or
        fetching url, within timeout seconds. image: its original bytes, or quality=rendered
        for a PNG of the element or image URL. pdf: the tab's page as printed (paper: A4,
        Letter and the like, empty for the page's own size; landscape)."""
        if what == "file":
            return await download(selector, url, save_name, timeout)
        if what == "image":
            return await save_image(selector, url, save_name, quality)
        if what == "pdf":
            return await save_pdf(save_name, paper, landscape)
        raise ValueError("what must be file, image or pdf")

    @tool
    async def browser_list_downloads() -> dict:
        """List completed files, sizes and absolute paths in the downloads directory."""
        s.download_dir.mkdir(parents=True, exist_ok=True)
        files = [
            {"filename": p.name, "size_bytes": p.stat().st_size, "path": str(p.resolve())}
            for p in sorted(s.download_dir.iterdir())
            if p.is_file() and p.suffix.lower() not in {".part", ".crdownload"}
        ]
        return {
            "status": "success",
            "download_dir": str(s.download_dir.resolve()),
            "file_count": len(files),
            "files": files,
        }
