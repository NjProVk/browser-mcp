"""A site without the tabs: its addresses, several of its pages in one call, and what changed
on a page since the last look. All read through the leanpage session browser_fetch_page
reads with, and only what a visitor sees of a page reaches the answer."""

import asyncio
from contextlib import aclosing

from leanpage import ChangeWatch
from leanpage.extract import markdown
from leanpage.response import is_html

from . import reading

MOST_PAGES = 50
MOST_URLS = 5000
# A crawl answers within this many seconds with what it has read: a site may ask for a pause
# between requests (Crawl-delay), and a tool call cannot wait for minutes.
CRAWL_SECONDS = 90
# One look at a time: the file of remembered pages is read, changed and written whole.
_WATCH = asyncio.Lock()


def _pattern(match):
    return match.strip() or None


async def site_urls(s, url, *, limit=200, match=""):
    reading.web_address(url, "browser_list_site_urls")
    most = max(1, min(int(limit), MOST_URLS))
    urls = await s.fetcher().site_urls(url, limit=most, allow=_pattern(match))
    reply = {"status": "success", "site": url, "count": len(urls), "urls": urls}
    if len(urls) >= most:
        reply["hint"] = "There may be more: raise limit, or narrow with match."
    return reply


def _page(number, address, response, room, query):
    """One page of a crawl for the answer; None when a query finds nothing on it."""
    if isinstance(response, Exception):
        return f"[{number}] URL: {address}\nError: {response or type(response).__name__}"
    head = [f"[{number}] URL: {response.url}"]
    if is_html(response.content_type):
        head.append(f"Title: {response.title or ''}")
        html = reading.seen(response)
        if query:
            body = markdown(html, response.url, True, max_chars=room, query=query)
            if not body:
                return None
        else:
            body = markdown(html, response.url, True)
            if len(body) > room:
                total = len(body)
                body = markdown(html, response.url, True, max_chars=room)
                body += (f"\n\n[Cut at {room} characters of {total}: browser_fetch_page "
                         "reads the whole page.]")
    else:
        head.append(f"Content-Type: {response.content_type}")
        body = response.text[:room]
    head += reading.notes_of(response)
    return "\n".join(head) + "\n\n" + body.strip()


def _report(start, loaded, limit, query, most, stopped):
    room = max(1000 if query else 400, limit // max(1, len(loaded)))
    parts, silent, left = [], [], []
    used = 0
    for number, (address, response) in enumerate(loaded, 1):
        if used >= limit:
            left.append(address)
            continue
        part = _page(number, address, response, room, query)
        if part is None:
            silent.append(address)
        else:
            parts.append(part)
            used += len(part)
    head = f"Read {len(loaded)} of at most {most} pages from {start}.{stopped}"
    if query:
        head += f" {len(parts)} have something about: {query}"
    tail = []
    if silent:
        tail.append("Nothing about the query on: " + ", ".join(silent))
    if left:
        tail.append("Read but not shown, for lack of room (raise max_chars): " + ", ".join(left))
    return "\n\n---\n\n".join((head, *parts, *tail))


async def crawl(s, url, *, query="", max_pages=10, max_chars=reading.DEFAULT_CHARS, match=""):
    reading.web_address(url, "browser_crawl_site")
    most = max(1, min(int(max_pages), MOST_PAGES))
    loaded, stopped = [], ""
    pages = s.fetcher().crawl(
        url,
        max_pages=most,
        # The site's robots.txt is kept: what it disallows is not read, and its pauses hold.
        robots=True,
        # Tracking parameters (utm_*, gclid, ...) do not make another page.
        ignore_params=True,
        allow=_pattern(match),
        evaluate=reading.SEEN_HTML,
    )
    try:
        async with asyncio.timeout(CRAWL_SECONDS):
            async with aclosing(pages):
                async for item in pages:
                    loaded.append(item)
    except TimeoutError:
        stopped = f" Stopped at {CRAWL_SECONDS} s with what was read."
    return await asyncio.to_thread(
        _report, url, loaded, reading._limit(max_chars), query.strip(), most, stopped
    )


def _compared(response):
    """What is remembered of a page and compared: what a visitor sees of it, as Markdown."""
    if is_html(response.content_type):
        return markdown(reading.seen(response), response.url, True)
    return response.text


async def check_changes(s, url="", forget=False):
    async with _WATCH:
        watch = await asyncio.to_thread(ChangeWatch, s.watch_file, content=_compared)
        if not url:
            watched = [
                {"url": address, "checked": kept.get("checked"), "changed": kept.get("changed")}
                for address, kept in watch.pages.items()
            ]
            return {"status": "success", "count": len(watched), "watched": watched}
        if forget:
            known = watch.pages.pop(url, None) is not None
            await asyncio.to_thread(watch.save)
            return {"status": "success", "url": url, "forgotten": known}
        reading.web_address(url, "browser_check_changes")
        # Rendered, as a visitor gets it: a page a script builds is compared as built.
        change = await watch.acheck(
            s.fetcher(), url, mode="full", evaluate=reading.SEEN_HTML
        )
        await asyncio.to_thread(watch.save)
    reply = {
        "status": "success",
        "url": url,
        "change": change.status,
        "http_status": change.response.status_code,
    }
    if change.status == "changed":
        reply["diff"] = change.diff
    elif change.status == "new":
        reply["hint"] = "First look: the page is remembered. Ask again later for what changed."
    return reply


def register(tool, s):
    @tool
    async def browser_list_site_urls(url: str, limit: int = 200, match: str = "") -> dict:
        """List a site's addresses without opening its pages: from its sitemaps, then the
        start page's links. match keeps addresses like */blog/*."""
        return await site_urls(s, url, limit=limit, match=match)

    @tool
    async def browser_crawl_site(
        url: str,
        query: str = "",
        max_pages: int = 10,
        max_chars: int = reading.DEFAULT_CHARS,
        match: str = "",
    ) -> str:
        """Read several pages of one site in one call, without the tabs: follows links from
        url (robots.txt kept) up to max_pages (50 at most) and returns each page's address,
        title and Markdown, within max_chars in all. query keeps only the parts about it;
        match follows only addresses like */docs/*."""
        return await crawl(
            s, url, query=query, max_pages=max_pages, max_chars=max_chars, match=match
        )

    @tool
    async def browser_check_changes(url: str = "", forget: bool = False) -> dict:
        """Tell whether an http(s) page changed since this tool last looked: new, unchanged,
        or changed with the lines that went (-) and came (+). Kept on disk between
        sessions. Without url: the pages it remembers; forget drops one."""
        return await check_changes(s, url, forget)
