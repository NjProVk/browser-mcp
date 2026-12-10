# browser-mcp

An MCP server that drives an installed Chrome, Chromium, or Edge over the DevTools protocol. It has 37 tools for pages, elements, forms, frames, screenshots, PDF, the network log, downloads, saved sign-ins, and for reading sites without a window. Under it is [leanpage](https://github.com/NjProVk/leanpage), installed from PyPI with its `full` extra.

## Connect over stdio

You need Python 3.11 or later, `uv`, and an installed copy of Chrome, Chromium, or Edge. Install the dependencies from the repository folder.

```powershell
uv sync
```

For an MCP client that uses JSON configuration, add an entry to `mcpServers`. Replace `C:/tools/browser-mcp` with the folder that holds the repository.

```json
{
  "mcpServers": {
    "browser": {
      "command": "C:/tools/browser-mcp/.venv/Scripts/python.exe",
      "args": ["C:/tools/browser-mcp/server.py"]
    }
  }
}
```

To check the connection, call `browser_init(headless=true)`, then `browser_navigate(url="https://example.org")` and `browser_outline()`. You can pass the refs from the response (`@e1`) directly to `browser_click` and `browser_type`; `browser_find_elements()` gives XPath selectors instead. If you skip the explicit `browser_init` call, the first page tool opens a visible browser window.

## Connect over HTTP

Start the web server from the repository folder.

```powershell
uv run python web_server.py
```

In the client, choose **Streamable HTTP** and enter `http://127.0.0.1:8000/sse`. Set the port with `--port`. Each client gets its own browser session and temporary profile. Calling `browser_close` or disconnecting the MCP client normally shuts down the browser processes. If Chromium crashes, the next call opens a clean profile with the previous settings.

## Tools

| Group | Tools |
| --- | --- |
| Browser and tabs | `browser_init`, `browser_close`, `browser_navigate`, `browser_page_history`, `browser_tabs`, `browser_get_page_info` |
| Frames and dialogs | `browser_frames`, `browser_dialog` |
| Finding elements | `browser_outline`, `browser_find_elements` |
| Acting on a page | `browser_click`, `browser_type`, `browser_fill_form`, `browser_press_key`, `browser_hover`, `browser_scroll`, `browser_drag_and_drop`, `browser_wait_for`, `browser_interact_shadow_dom`, `browser_upload_file`, `browser_execute_js` |
| Reading a page | `browser_get_page_content`, `browser_extract_data`, `browser_get_page_data`, `get_page_screenshot`, `browser_console_logs` |
| Reading without a window | `browser_fetch_page`, `browser_crawl_site`, `browser_list_site_urls`, `browser_check_changes` |
| Network | `browser_network`, `browser_route_requests` |
| Files | `browser_save`, `browser_list_downloads` |
| Storage and device | `browser_storage`, `browser_storage_state`, `browser_emulate` |

Several tools do a family of things and take an `action` that says which: `browser_tabs` (`list`, `new`, `switch`, `close`), `browser_frames` (`list`, `switch`), `browser_dialog` (`status`, `accept`, `dismiss`, `policy`), `browser_network` (`list`, `get`, `clear`), `browser_storage` (`get`, `set`, `clear`), `browser_storage_state` (`save`, `load`, `list`), `browser_page_history` and `browser_console_logs`; `browser_save` takes `what` (`file`, `image`, `pdf`) and `browser_find_elements` takes `element_type`. The first value is the default, so `browser_tabs()` lists the tabs.

Every tool's schema is sent to the model with each request: all 37 take about 4,900 tokens. A client that lets you switch tools off can leave out the groups a task does not need.

## Browser and files

- `browser_init` accepts a proxy, a timeout in seconds, comma-separated paths to unpacked extensions, `load_mode` (`normal`, `eager`, `settled`, `none`), URL blocking patterns in `load_filter`, and `humanize`. `settled` waits until the HTML is parsed and nothing in the document changed for half a second, for pages a script builds. With `humanize=true` the mouse travels to what it clicks along a slightly bent path, a button stays down for a moment and text is typed key by key with an uneven rhythm, as leanpage's `humanize` does it; clicks and typing take longer, and `browser_fetch_page` looks around a page for a second or two before it reads it. Chromium supports HTTP(S) proxies with optional authentication and SOCKS5 proxies without authentication.
- `browser_outline` lists what a person can use in the selected frame, one element a line under the page's headings, with elements inside open shadow roots: `@e4 button "Sign in"`. A ref such as `@e4` is a selector for every tool that takes one, until the next outline of that page or until the page is replaced. The refs are kept in a JavaScript world of the server's own, which the page's scripts cannot see. For a model the outline is several times shorter than the JSON of `browser_find_elements`, which lists the visible controls, or the inputs, buttons, links or images, with XPath selectors.
- Two tools read a page as Markdown, and both leave out text a visitor would not see (hidden, `display: none`, transparent, `aria-hidden`, off the page), judged from the page's own styles, so a page cannot hide instructions for a model in it. `browser_get_page_content` reads the active tab's selected frame as it is now. `browser_fetch_page(url)` reads an `http` or `https` address in one call with leanpage's `get`: a hidden Chrome of its own loads it with the proxy, timeout, load mode, URL blocks and fingerprint protection that `browser_init` set, but with its own cookies, so pages behind a sign-in in the browser window are not seen; it opens no window, and it says the status, redirects and a page that was still loading at the timeout. Both keep the page's main content (`main=false` keeps navigation, header and footer too), cut long pages at `max_chars` (20,000 by default) between blocks and sentences, and with `query` return only the parts about it. `browser_fetch_page` also reads a PDF: its text, page by page. To read sooner, start the browser with `load_mode="eager"`: pages are then read at `DOMContentLoaded`, once their stylesheets are in (three seconds at most), so what a stylesheet hides still stays out. leanpage's `fast` and `http` modes are not offered for reading: the first loads no stylesheets and the second renders nothing, and then hidden text cannot be told from visible text.
- `browser_extract_data(spec)` picks fields from a page as JSON with leanpage's extract rules: `{"title": "h1", "rows": [{"_": "tr.row", "name": "td.name", "link": "a@href"}]}`. It reads what a visitor sees of the selected frame, or of an address (`url`) without the tabs. `browser_get_page_data` reads what a page carries for programs: its `meta` tags, `json_ld`, `tables`, and `app_data` (the JSON its own scripts start from, such as Next.js data). `meta`, `json_ld` and `app_data` are not shown to visitors, so treat their text as the page's own claims.
- Three more tools read through the same hidden Chrome as `browser_fetch_page`, with its settings and its own cookies. `browser_list_site_urls(url)` lists a site's addresses from its sitemaps and the start page's links, without opening them. `browser_crawl_site(url)` follows a site's links and returns up to `max_pages` pages (10 by default, 50 at most) as Markdown in one answer of at most `max_chars`; with `query`, only the parts about it. It keeps the site's robots.txt and answers within 90 seconds with what it has read. `browser_check_changes(url)` tells whether a page changed since it last looked, with the lines that went and came; what it saw is kept in `watch.json` in the data directory. All three return only what a visitor sees.
- `browser_save` writes into the downloads directory: a file downloaded by clicking a control or fetched from a URL (`what="file"`), an image's original bytes or a PNG of how it is rendered (`what="image"`), or the active tab's page printed to a PDF (`what="pdf"`).
- `browser_click` clicks an element, a point at an offset from its top-left corner (`offset_x`, `offset_y`), or viewport coordinates (`x`, `y`), with the left, right or middle button. `browser_fill_form` fills text fields, ticks checkboxes and chooses options of a native select, by label, value or 1-based `index`.
- `browser_storage_state` keeps sign-ins between browser sessions, which otherwise start with a clean profile: `save` writes the browser's cookies and the local storage of the open pages to `states/<name>.json` in the data directory, `load` puts them back. Cookies return at once; local storage returns into a page that is open, so for a site that keeps its sign-in there, open it and load again. The file holds the sign-ins themselves, as good as the passwords: no page can show it and `browser_upload_file` does not take it, but anyone who can read the data directory can.
- `browser_storage` reads, writes and clears a site's local storage, session storage and cookies; `action="clear"` with `storage_type="all"` clears all of a site's data. `browser_emulate` shows the active tab's pages as on a phone (`device="mobile"`: screen, touch and user agent of Chrome on Android), at a window size, or at a place (`latitude`, `longitude`, for which it lets pages ask for the location); `device="desktop"` undoes all of it.
- `browser_route_requests(pattern, action)` decides about the active tab's requests before they leave, with leanpage's `route`: `block` refuses those whose address fits the pattern, `mock` answers them with a status and a body of yours (with `Access-Control-Allow-Origin: *`, so that a page can read an answer from another site), `remove` lets them through again. The rules hold while the tab is open.
- leanpage locates the browser automatically. To select a specific build, set `LEANPAGE_EXECUTABLE` to the full path to its executable. Loading unpacked extensions was tested with an installed copy of Chrome 156.
- Pages open with leanpage's fingerprint protection (`privacy=True`): one consistent profile (user agent, languages, time zone, CPU, memory, WebGL) for a page, its workers and its iframes. See [profiles and fingerprint protection](docs/PRIVACY.md) for what it does and does not do. `BROWSER_MCP_PRIVACY` changes it for the server: `standard` (the default), `extended` (Canvas, audio and WebGL readbacks too), or `off`.
- Enable network logging for the main document before navigation with `browser_navigate(use_network=true)`. To monitor subsequent actions, call `browser_network`. Use an `id` from it with `browser_network(action="get", request_id=...)` to retrieve request details and the response body.
- The tools accept CSS, XPath, and shorthand selectors such as `text=Sign in`, `tag:input@name=email`, and `@id=submit`; refs from `browser_outline` (`@e4`); and ARIA roles with an accessible name, `role=button[name="Save"]`. Use the `css:` or `xpath:` prefix to select a syntax explicitly.
- To work in an iframe, select a path from `browser_frames` with `browser_frames(action="switch", frame_path=...)`. An empty path returns to the main page. `browser_get_page_info` says which tab and frame are selected. `get_page_screenshot(full_page=true)` captures the entire document at the top level and only the visible area when an iframe is selected.
- If a `alert`, `confirm`, or `prompt` opens and requires a manual response, the current call may return `status="dialog"`. Read the dialog text with `browser_dialog` and respond with `browser_dialog(action="accept")` or `action="dismiss"`. Set the automatic handling policy separately for each tab with `action="policy"`.
- The tools return absolute file paths. Screenshots go to `screenshots` and downloads go to the shared `downloads` directory in the repository folder. Use `BROWSER_MCP_DATA_DIR` to set a different base directory.
- Local files (`file://`) open only from the project folder an MCP client names in `MCP_FILES_BASE_DIR`, the folders listed in `BROWSER_MCP_FILE_ROOTS` (separated as in `PATH`), and the server's own downloads and screenshots folders. Folders are not listed. A local page cannot reach other files on the computer: its links, frames, images, scripts and styles that point outside those folders fail with `ERR_ACCESS_DENIED`, and a popup that gets there before the server attaches it is closed before any tool reads it. Downloads are off while a local page is open. `browser_upload_file` takes files from the same folders only. Without `MCP_FILES_BASE_DIR` and `BROWSER_MCP_FILE_ROOTS`, only the server's own folders are open.

## Verification

```powershell
uv run pytest tests -q
```

The tests start the server and call its tools through the MCP SDK against local pages in headless Chromium. They check changes to the DOM, the contents of downloaded files, network responses, dialogs, HTTP session isolation, browser process cleanup, which local files a page can reach, that text a visitor would not see stays out of what the reading tools return, and each of the outline, data, site, PDF, sign-in, device and routing tools. leanpage has its own tests in its repository.
