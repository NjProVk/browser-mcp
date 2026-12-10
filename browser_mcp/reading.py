"""Pages for a model: the live tab's selected frame, or an address read through leanpage's
get without the tab. Both read what a visitor sees and convert it with leanpage's Markdown
converter, so they answer in the same form. Also here: the outline of a page with refs, data
picked by a spec, and the data a page carries for programs."""

import asyncio
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

from leanpage import TRACKERS, AsyncSession
from leanpage.extract import extract_html, json_ld, markdown, meta, page_data, tables
from leanpage.locators import OUTLINE
from leanpage.response import is_html, is_pdf

# The page's HTML without what a visitor does not see (hidden, display: none, transparent,
# aria-hidden, off the page, clipped to a pixel), judged from the styles the page really has,
# shadow roots included: text a page hides from people cannot give a model orders. A copy of
# the script leanpage's own MCP server reads pages with (leanpage offers it for its own pages
# only); a test says when the two differ.
VISIBLE_HTML = Path(__file__).with_name("visible_html.js").read_text(encoding="utf-8").strip()
# The same, once the page's stylesheets are in. A page read before `load` (load_mode="eager"
# reads at DOMContentLoaded) may still be waiting for one, and what that one hides would count
# as seen. It waits for them, until `load` or three seconds at most; a loaded page waits for
# nothing.
SEEN_HTML = """(async () => {
  if (document.readyState !== 'complete') {
    const waiting = [...document.querySelectorAll('link[rel~="stylesheet" i][href]')]
      .filter(link => !link.sheet && !link.disabled);
    if (waiting.length) await Promise.race([
      Promise.all(waiting.map(link => new Promise(done => {
        link.addEventListener('load', done, {once: true});
        link.addEventListener('error', done, {once: true});
      }))),
      new Promise(done => addEventListener('load', done, {once: true})),
      new Promise(done => setTimeout(done, 3000)),
    ]);
  }
  return SCRIPT;
})()""".replace("SCRIPT", VISIBLE_HTML)

DEFAULT_CHARS = 20_000
MOST_CHARS = 200_000
# browser_init's load modes, for get: a document that has only begun to arrive has nothing to read.
WAITS = {"load": "load", "domcontentloaded": "domcontentloaded", "settled": "settled",
         "commit": "load"}
# What browser_get_page_data reads, and from which HTML: the whole document (the head and
# the scripts hold it), or what a visitor sees.
DATA = {"meta": (meta, False), "json_ld": (lambda html, url: json_ld(html), False),
        "tables": (lambda html, url: tables(html), True),
        "app_data": (lambda html, url: page_data(html), False)}


def _limit(max_chars):
    return max(100, min(int(max_chars), MOST_CHARS))


def _cut_note(shown, total):
    return (f"\n\n[Cut at {shown} characters of {total}. Ask again with a larger max_chars, "
            "or with query for the parts that matter.]")


def web_address(url, tool):
    if urlsplit(url).scheme not in ("http", "https"):
        raise ValueError(
            f"{tool} reads http and https addresses; open local files and other "
            "pages with browser_navigate, then browser_get_page_content"
        )


def render(html, url, title, notes=(), *, max_chars=DEFAULT_CHARS, query="", main=True):
    """A heading (address, title, notes) and the page as Markdown. max_chars cuts between
    blocks and sentences, not mid-word; query keeps only the parts about it (BM25)."""
    limit = _limit(max_chars)
    if query:
        body = markdown(html, url, main, max_chars=limit, query=query)
        body = body or "Nothing on the page matches the query."
    else:
        body = markdown(html, url, main)
        if len(body) > limit:
            body = markdown(html, url, main, max_chars=limit) + _cut_note(limit, len(body))
    heading = "\n".join((f"URL: {url}", f"Title: {title or ''}", *notes))
    return f"{heading}\n\n{body.strip()}"


def plain(text, url, content_type, notes=(), *, max_chars=DEFAULT_CHARS):
    """A document that is not HTML (JSON, plain text), as it was sent."""
    limit = _limit(max_chars)
    if len(text) > limit:
        text = text[:limit] + _cut_note(limit, len(text))
    heading = "\n".join((f"URL: {url}", f"Content-Type: {content_type}", *notes))
    return f"{heading}\n\n{text}"


def pdf_text(response, notes=(), *, max_chars=DEFAULT_CHARS, query=""):
    """A PDF's text, page by page with a rule between pages; needs its bytes (raw mode)."""
    limit = _limit(max_chars)
    if query:
        body = response.markdown(max_chars=limit, query=query)
        body = body or "Nothing in the document matches the query."
    else:
        body = response.markdown()
        if len(body) > limit:
            body = response.markdown(max_chars=limit) + _cut_note(limit, len(body))
    body = body or "(No text in the PDF: its pages may be scans.)"
    heading = "\n".join((f"URL: {response.url}", f"Content-Type: {response.content_type}", *notes))
    return f"{heading}\n\n{body.strip()}"


async def visible(s):
    """What a visitor sees of the selected frame, as HTML, with its address and title. Read
    in the server's own JavaScript world: the page's scripts cannot change the functions
    that judge what is hidden."""
    return await s.evaluate(
        f"(async () => ({{html: await {SEEN_HTML}, url: location.href, "
        "title: document.title}))()",
        private=True,
    )


async def read_live(s, *, max_chars=DEFAULT_CHARS, query="", main=True):
    """The selected frame of the active tab, as it is now: forms and scripts' changes kept."""
    page = await visible(s)
    return await asyncio.to_thread(
        render, page["html"], page["url"], page["title"],
        max_chars=max_chars, query=query, main=main,
    )


def session_for(*, proxy, timeout, wait_until, filters, privacy, humanize=False):
    """The leanpage session that get() reads addresses with: the proxy, timeout, load mode,
    URL blocks and fingerprint protection the live browser has; its own cookies, in a hidden
    Chrome of its own."""
    return AsyncSession(
        proxy=proxy,
        timeout=timeout,
        privacy=privacy,
        # Scripts and styles run (visibility is judged from the page's own styles); images,
        # media and fonts are not downloaded.
        mode="full",
        wait_until=WAITS.get(wait_until, "load"),
        block_urls=[*TRACKERS, *filters],
        # One more attempt after a timeout, a dropped connection, a 429 or a 5xx.
        retry=1,
        # browser_init(humanize=true): a page is looked around with the mouse before it is read.
        humanize=humanize,
    )


def seen(response):
    """The HTML of what a visitor saw of a loaded page: the value of SEEN_HTML there."""
    return response.result if isinstance(response.result, str) else response.text


def notes_of(response, wait_for=""):
    notes = []
    if response.status_code != 200:
        notes.append(f"Status: {response.status_code} {response.reason}".rstrip())
    if response.history:
        notes.append(f"Redirected from: {response.history[0].url}")
    if not response.complete:
        notes.append(
            "Note: the page was still loading at the timeout"
            + (f" and {wait_for} did not appear" if wait_for else "")
            + "; this is what had arrived."
        )
    return notes


async def fetch(s, url, *, max_chars=DEFAULT_CHARS, query="", main=True, wait_for=""):
    """An http(s) address read with leanpage's get, in one call, without the live tab."""
    web_address(url, "browser_fetch_page")
    session = s.fetcher()
    options = {"evaluate": SEEN_HTML}
    if wait_for:
        options["wait_for"] = wait_for
    response = await session.get(url, **options)
    notes = notes_of(response, wait_for)
    if is_pdf(response.content_type, response.content[:5]):
        # The browser shows a PDF in its viewer; its text is in its bytes, which only a
        # request without rendering keeps.
        document = await session.get(response.url, mode="raw")
        return await asyncio.to_thread(
            pdf_text, document, notes_of(document), max_chars=max_chars, query=query
        )
    if not is_html(response.content_type):
        return await asyncio.to_thread(
            plain, response.text, response.url, response.content_type, notes,
            max_chars=max_chars,
        )
    html = seen(response)
    if not html:
        notes.append("Note: the address gave no document (an empty answer or a download).")
    return await asyncio.to_thread(
        render, html, response.url, response.title, notes,
        max_chars=max_chars, query=query, main=main,
    )


async def outline(s, *, viewport=False, limit=200):
    """What a person can use in the selected frame, a line each, with refs (@e3) that the
    other tools take as selectors, and the headings between them."""
    limit = max(1, min(int(limit), 1000))
    text = await s.evaluate(f"{OUTLINE}({limit}, {json.dumps(bool(viewport))})", private=True)
    # leanpage's last line speaks of its own method: say what to ask this server for.
    text = re.sub(
        r"\n?… (\d+) more;[^\n]*$",
        lambda more: f"\n… {more[1]} more: ask with a larger limit, or with viewport=true "
                     "after scrolling",
        text or "",
    )
    info = await s.info()
    body = text.strip() or "(Nothing to click or fill in here.)"
    return f"URL: {info['url']}\nTitle: {info['title'] or ''}\n\n{body}"


async def extract(s, spec, url=""):
    """Fields picked from a page by a spec of CSS rules, as leanpage's extract picks them:
    from what a visitor sees of the selected frame, or of an address read without the tab."""
    if not isinstance(spec, dict) or not spec:
        raise ValueError('spec is an object of field name -> rule, such as {"title": "h1"}')
    if url:
        web_address(url, "browser_extract_data with url")
        response = await s.fetcher().get(url, evaluate=SEEN_HTML)
        html, address, notes = seen(response), response.url, notes_of(response)
    else:
        page = await visible(s)
        html, address, notes = page["html"], page["url"], []
    data = await asyncio.to_thread(extract_html, html, spec, address)
    reply = {"status": "success", "url": address, "data": data}
    if notes:
        reply["notes"] = notes
    return reply


async def page_data_of(s, what="meta", max_chars=DEFAULT_CHARS):
    """The data the selected frame's page carries for programs, parsed by leanpage."""
    if what not in DATA:
        raise ValueError(f"what must be one of: {', '.join(DATA)}")
    read, shown = DATA[what]
    if shown:
        page = await visible(s)
    else:
        page = await s.evaluate(
            "({html: document.documentElement?.outerHTML ?? '', url: location.href})"
        )
    data = await asyncio.to_thread(read, page["html"], page["url"])
    reply = {"status": "success", "url": page["url"], "what": what}
    text = json.dumps(data, ensure_ascii=False)
    limit = _limit(max_chars)
    if len(text) <= limit:
        return reply | {"data": data}
    return reply | {
        "data_json": text[:limit],
        "truncated": True,
        "hint": f"Cut at {limit} characters of {len(text)}: ask with a larger max_chars, or "
                "pick the fields with browser_extract_data.",
    }
