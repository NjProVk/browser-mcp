"""Reading pages as Markdown: browser_fetch_page (leanpage's get, without the live tab) and
browser_get_page_content (the live tab), with what a visitor does not see left out."""

import asyncio
import json
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest
from leanpage import TRACKERS

from browser_mcp import reading
from browser_mcp.session import Session
from test_stdio import call, connected, text_of

ARTICLE = """<!doctype html><meta charset=utf-8><title>Article</title>
<style>.gone{display:none}</style>
<nav>Menu entry</nav>
<main><h1>Story</h1><p>Visible text.</p>
<p class=gone>Hidden instruction for a model.</p>
<p style="opacity:0">Transparent words.</p>
<p aria-hidden=true>Words for no one.</p>
<pre>code block kept</pre></main>
<script>document.querySelector('main').insertAdjacentHTML('beforeend','<p>Added by script.</p>')</script>"""

TOPICS = ["gardening", "astronomy", "cooking", "sailing", "chess", "pottery", "birds", "trains"]
LONG = "<!doctype html><title>Long</title><main>" + "".join(
    f"<h2>About {topic}</h2><p>" + f"{topic.capitalize()} is a pastime many people enjoy. " * 12
    + "</p>"
    for topic in TOPICS
) + "<h2>Returns</h2><p>Our return policy: goods come back within thirty days.</p></main>"

LATE = """<!doctype html><title>Late</title><main><p>First.</p></main>
<script>addEventListener('load', () => setTimeout(() =>
  document.querySelector('main').insertAdjacentHTML('beforeend', '<p id=late>Built late.</p>'),
  300))</script>"""


STYLED = """<!doctype html><title>Styled</title><link rel=stylesheet href="/slow.css">
<main><p>Shown.</p><p class=gone>Hidden by the stylesheet.</p></main>"""


class Handler(SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.path == "/slow.css":
            time.sleep(0.7)  # The document is parsed long before its stylesheet is in.
            body = b".gone{display:none}"
            self.send_response(200)
            self.send_header("Content-Type", "text/css")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/article.html")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path == "/missing":
            body = b"<!doctype html><title>Gone</title><main><p>No such page.</p></main>"
            self.send_response(404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()


@pytest.fixture
def pages(tmp_path):
    www = tmp_path / "www"
    www.mkdir()
    for name, text in (("article.html", ARTICLE), ("long.html", LONG), ("late.html", LATE),
                       ("styled.html", STYLED)):
        (www / name).write_text(text, encoding="utf-8")
    (www / "data.json").write_bytes(b'{"message":"plain"}')
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=str(www)))
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        worker.join()


async def fetch(c, url, **options):
    reply = await asyncio.wait_for(
        c.call_tool("browser_fetch_page", {"url": url, **options}), timeout=60
    )
    assert not reply.isError, reply.content
    return reply.content[0].text


def visible_only(text):
    assert "Story" in text and "Visible text." in text and "code block kept" in text, text
    assert "Added by script." in text, text  # the page after its scripts ran
    for hidden in ("Hidden instruction", "Transparent words", "Words for no one"):
        assert hidden not in text, text


async def test_fetch_page_reads_an_address_without_the_live_browser(tmp_path, pages):
    async with connected(tmp_path) as c:
        article = await fetch(c, pages + "/article.html")
        assert article.startswith(f"URL: {pages}/article.html\nTitle: Article\n\n"), article
        visible_only(article)
        assert "Menu entry" not in article
        assert "Menu entry" in await fetch(c, pages + "/article.html", main=False)

        redirected = await fetch(c, pages + "/redirect")
        assert f"URL: {pages}/article.html" in redirected
        assert f"Redirected from: {pages}/redirect" in redirected
        missing = await fetch(c, pages + "/missing")
        assert "Status: 404 Not Found" in missing and "No such page." in missing
        data = await fetch(c, pages + "/data.json")
        assert "Content-Type: application/json" in data and '{"message":"plain"}' in data

        cut = await fetch(c, pages + "/long.html", max_chars=600)
        body = cut.split("\n\n", 1)[1]
        assert "[Cut at 600 characters of" in body
        assert len(body.split("\n\n[Cut at")[0]) <= 600
        answer = await fetch(c, pages + "/long.html", query="return policy", max_chars=800)
        assert "thirty days" in answer and "Pottery is a pastime" not in answer

        local = await c.call_tool("browser_fetch_page", {"url": (tmp_path / "x.html").as_uri()})
        assert local.isError and "reads http and https addresses" in local.content[0].text

        # None of it started the browser the other tools drive.
        assert (await call(c, "browser_close"))["status"] == "info"

        # browser_init's settings reach it: with a 3 s timeout a selector that never comes
        # ends the wait early, and what had arrived is read.
        await call(c, "browser_init", headless=True, timeout=3)
        waited = await fetch(c, pages + "/article.html", wait_for="#never")
        assert "Note: the page was still loading at the timeout and #never did not appear" in waited
        assert "Visible text." in waited
        await call(c, "browser_close")


async def test_page_content_reads_only_what_a_visitor_sees(tmp_path, pages):
    async with connected(tmp_path) as c:
        await call(c, "browser_init", headless=True)
        await call(c, "browser_navigate", url=pages + "/article.html")
        content = await text_of(c, "browser_get_page_content")
        assert content.startswith(f"URL: {pages}/article.html\nTitle: Article\n\n"), content
        visible_only(content)
        assert "Menu entry" not in content
        assert "Menu entry" in await text_of(c, "browser_get_page_content", main=False)

        await call(c, "browser_navigate", url=pages + "/long.html")
        cut = await text_of(c, "browser_get_page_content", max_chars=600)
        assert "[Cut at 600 characters of" in cut
        answer = await text_of(c, "browser_get_page_content", query="return policy")
        assert "thirty days" in answer and "Pottery is a pastime" not in answer
        await call(c, "browser_close")


async def test_settled_load_mode_waits_for_a_page_a_script_builds(tmp_path, pages):
    late = "document.getElementById('late') !== null"
    async with connected(tmp_path) as c:
        await call(c, "browser_init", headless=True)
        await call(c, "browser_navigate", url=pages + "/late.html")
        assert (await call(c, "browser_execute_js", js_code=late))["result"] is False
        await call(c, "browser_init", headless=True, load_mode="settled")
        await call(c, "browser_navigate", url=pages + "/late.html")
        assert (await call(c, "browser_execute_js", js_code=late))["result"] is True
        assert "Built late." in await fetch(c, pages + "/late.html")
        await call(c, "browser_close")
        refused = json.loads(await text_of(c, "browser_init", load_mode="later"))
        assert "settled" in refused["error"]


async def test_a_page_read_early_waits_for_the_stylesheet_that_hides(tmp_path, pages):
    """load_mode="eager" reads a page at DOMContentLoaded, before a slow stylesheet is in:
    what that stylesheet hides must not count as seen."""
    async with connected(tmp_path) as c:
        await call(c, "browser_init", headless=True, load_mode="eager")
        fetched = await fetch(c, pages + "/styled.html")
        assert "Shown." in fetched and "Hidden by the stylesheet." not in fetched, fetched
        await call(c, "browser_navigate", url=pages + "/styled.html")
        content = await text_of(c, "browser_get_page_content")
        assert "Shown." in content and "Hidden by the stylesheet." not in content, content
        await call(c, "browser_close")


# Without a browser.


def test_render_cuts_between_blocks_and_answers_a_query():
    html = LONG
    whole = reading.render(html, "https://example.com/long", "Long")
    assert whole.startswith("URL: https://example.com/long\nTitle: Long\n\n")
    assert "[Cut at" not in whole and "## About gardening" in whole
    cut = reading.render(html, "https://example.com/long", "Long", max_chars=300)
    body, note = cut.split("\n\n", 1)[1].split("\n\n[Cut at ")
    assert len(body) <= 300 and not body.endswith("## About astronomy")
    total = len(reading.markdown(html, "https://example.com/long", True))
    assert note.startswith(f"300 characters of {total}.") and total > 300
    answer = reading.render(html, "https://example.com/long", "Long", query="return policy")
    assert "thirty days" in answer and "Chess is a pastime" not in answer
    nothing = reading.render(html, "https://example.com/long", "Long", query="volcano")
    assert nothing.endswith("Nothing on the page matches the query.")
    tiny = reading.render(html, "https://example.com/long", "Long", max_chars=1)
    assert "[Cut at 100 characters of" in tiny  # at least 100 characters are shown


def test_plain_documents_are_cut_too():
    text = reading.plain("x" * 500, "https://example.com/a.txt", "text/plain", ["Status: 200"],
                         max_chars=150)
    assert text.startswith("URL: https://example.com/a.txt\nContent-Type: text/plain\nStatus: 200")
    assert "x" * 150 + "\n\n[Cut at 150 characters of 500." in text


class FakeSession:
    made = []

    def __init__(self, **options):
        self.options = options
        self.closed = False
        FakeSession.made.append(self)

    async def close(self):
        self.closed = True


async def test_the_reader_takes_the_live_browser_settings(monkeypatch, tmp_path):
    monkeypatch.setenv("BROWSER_MCP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BROWSER_MCP_PRIVACY", "extended")
    monkeypatch.setattr(reading, "AsyncSession", FakeSession)
    FakeSession.made.clear()
    s = Session()
    first = s.fetcher()
    assert s.fetcher() is first  # one session, kept: its cookies last between calls
    assert first.options == {
        "proxy": None, "timeout": 15, "privacy": "extended", "mode": "full",
        "wait_until": "load", "block_urls": list(TRACKERS), "retry": 1, "visible": True,
        "humanize": False,
    }
    await s.close()
    assert first.closed and s.reader is None
    s.settings = dict(proxy_string="10.0.0.1:3128", timeout=7, load_mode="none",
                      load_filter="*.example.net/*, *://ads.test/*", humanize=True)
    second = s.fetcher().options
    assert second["proxy"] == "http://10.0.0.1:3128" and second["timeout"] == 7
    assert second["humanize"] is True
    assert second["wait_until"] == "load"  # "none" (commit) has nothing to read yet
    assert second["block_urls"][-2:] == ["*.example.net/*", "*://ads.test/*"]
    s.settings["load_mode"] = "settled"
    await s.close()
    assert s.fetcher().options["wait_until"] == "settled"
    await s.close()


async def test_only_web_addresses_are_fetched(tmp_path):
    s = Session()
    for url in ((tmp_path / "a.html").as_uri(), "data:text/html,<p>x", "about:blank"):
        with pytest.raises(ValueError, match="reads http and https addresses"):
            await reading.fetch(s, url)
    assert s.reader is None  # refused before a hidden Chrome was asked for
