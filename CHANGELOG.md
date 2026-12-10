# Changelog

## 0.3.1

- **leanpage 0.10.** The server needs `leanpage[full,pdf]` 0.10.0 or later (below 0.11).
- **What a visitor sees is read by leanpage itself.** The reading tools (`browser_fetch_page`,
  `browser_get_page_content`, `browser_crawl_site`, `browser_check_changes`,
  `browser_extract_data`) take it from leanpage's `visible=True` and `page.visible_html()`; the
  copy of leanpage's script this server kept is gone. A fetched page is now judged in a
  JavaScript world of leanpage's own as well, where the page's scripts cannot change what is
  asked: before, only pages of the browser's tabs were.
- `browser_storage_state(action="load")` loads with leanpage's `missing="skip"` instead of a
  temporary file; what it answers is the same.

## 0.3.0

- **leanpage 0.8.** The server needs `leanpage[full,pdf]` 0.8.0 or later (below 0.9); html2text is
  no longer a dependency, and pypdfium2 comes with the `pdf` extra.
- **Tools merged: 37 instead of 41, with more in them.** Tools that did parts of one thing are
  one tool that takes an `action`; every argument came along, so nothing a tool could do is
  gone, but the old names are. A client that calls a tool by name must use the new one:

  | Before | Now |
  | --- | --- |
  | `browser_list_tabs`, `browser_new_tab`, `browser_switch_tab`, `browser_close_tab` | `browser_tabs(action="list" \| "new" \| "switch" \| "close", tab_id, url)` |
  | `browser_list_frames`, `browser_switch_frame` | `browser_frames(action="list" \| "switch", frame_selector, frame_path, max_depth, limit)` |
  | `browser_dialog_status`, `browser_handle_alert`, `browser_set_dialog_policy` | `browser_dialog(action="status" \| "accept" \| "dismiss" \| "policy", text, policy, timeout)`; `text` was `text_to_send` |
  | `browser_get_context` | `browser_get_page_info`, which now also gives the tab ID, the frame path and the top URL |
  | `browser_click_coordinates` | `browser_click(selector, offset_x, offset_y, button)` or `browser_click(x, y, button)` |
  | `browser_select_option` | `browser_fill_form(fields=[{"selector": ..., "type": "select", "value": ...}])`; `"index": 2` chooses by 1-based index |
  | `browser_get_interactive_elements`, `extract_specific_elements` | `browser_find_elements(element_type="interactive" \| "inputs" \| "buttons" \| "links" \| "images", limit, label_regex, url)`; the list is under `elements` (was `interactive_elements`), and `label_regex` works for controls too |
  | `browser_network_list`, `browser_network_get`, `browser_network_clear` | `browser_network(action="list" \| "get" \| "clear", request_id, ...)` |
  | `browser_get_storage`, `browser_set_storage` | `browser_storage(action="get" \| "set" \| "clear", storage_type, key, value, domain)`; `key` was `item_key`, and also picks one cookie |
  | `browser_download_file`, `browser_save_image` | `browser_save(what="file" \| "image" \| "pdf", selector, url, save_name, timeout, quality, paper, landscape)` |

  The schemas of all 37 take about 4,900 tokens of every request (3,650 for the 41 of 0.2.0).
- **New in those tools and beside them:**
  - `browser_outline`: what can be clicked or filled in, one line each under the page's
    headings, with refs (`@e4`) that every tool takes as a selector until the next outline or
    page. Built on the script behind leanpage's `outline()`; the refs live in a JavaScript world
    the page's scripts cannot see. It sees inside open shadow roots and works in a selected
    frame.
  - `browser_extract_data`: fields picked from a page as JSON by a spec of CSS rules (leanpage's
    extract), from the selected frame or from an address without the tabs.
  - `browser_get_page_data`: a page's meta tags, JSON-LD, tables, and the JSON its own scripts
    start from.
  - `browser_list_site_urls`: a site's addresses from its sitemaps and the start page's links.
  - `browser_crawl_site`: several pages of a site as Markdown in one answer, with robots.txt
    kept, a limit of 50 pages and 90 seconds, and `query` for only the parts about something.
  - `browser_check_changes`: whether a page changed since the last look, with the lines that
    went and came (leanpage's `ChangeWatch`); remembered in `watch.json` in the data directory.
  - `browser_save(what="pdf")`: the page printed to a PDF in the downloads directory.
  - `browser_storage_state`: cookies and local storage saved to `states/<name>.json` in the data
    directory and loaded into a later browser session. No page can show these files and
    `browser_upload_file` refuses them.
  - `browser_storage(action="clear")`: local storage, session storage, cookies, or with
    `storage_type="all"` all of a site's data.
  - `browser_emulate`: a phone's screen, touch and user agent, a window size, a place for the
    location requests; `device="desktop"` undoes it.
  - `browser_route_requests`: the tab's requests blocked or answered here by address pattern
    (leanpage's `route`).
- **`browser_init(humanize=true)`**: the mouse travels to what it clicks, buttons and keys stay
  down for a moment and typing has a rhythm, as leanpage's `humanize` does it. Off by default.
- **Selectors**: `@e4` (a ref from `browser_outline`) and `role=button[name="Save"]` work in
  every tool that takes a selector. A selector of exactly `@e` and digits used to mean "an
  element with an attribute of that name".
- **`browser_fetch_page` reads PDFs**: their text, page by page, cut and searched like a page.
- `browser_get_page_content` judges what is hidden in a JavaScript world of the server's own,
  where a page's scripts cannot change the functions it asks.
- The reading tools wait for a page's stylesheets (until `load`, three seconds at most) before
  they judge what is hidden. With `load_mode="eager"` a page is read at `DOMContentLoaded`,
  when a stylesheet may still be on its way, and what it hides would have counted as seen.
- **`browser_fetch_page(url)`**: an `http` or `https` page as Markdown in one call, read with
  leanpage's `get` in a hidden Chrome of its own, without the browser window: no window opens for
  it. It takes the proxy, timeout, load mode, URL blocks and fingerprint protection `browser_init`
  set, and keeps its own cookies. It says the status, the address it was redirected from, and a
  page that was still loading at the timeout (or whose `wait_for` selector never came), and reads
  what had arrived. A timeout, a dropped connection, a 429 or a 5xx is tried once more. JSON and
  plain text come as they were sent.
- **`browser_get_page_content` reads only what a visitor sees**, with leanpage's Markdown
  converter instead of html2text. Text that is hidden, `display: none`, transparent,
  `aria-hidden`, off the page or clipped to a pixel is left out, judged from the page's own
  styles, so a page cannot slip a model instructions its visitors never see. A heading gives the
  address and the title. By default only the main content is kept (`main=false` keeps
  navigation, header and footer too); before, navigation and footers were dropped and headers
  kept. `<pre>` blocks stay where they are, as fenced code, instead of a list at the end. Long
  pages are cut at `max_chars` (20,000, as before) between blocks and sentences with a note that
  says so, instead of mid-word; `query` returns only the parts about it. `browser_fetch_page`
  answers in the same form.
- **`load_mode="settled"`** for `browser_init`: a page counts as loaded once its HTML is parsed and
  nothing in the document changed for half a second, for pages a script builds after `load`.

## 0.2.0

- **leanpage instead of the bundled engine.** The server now runs on
  [leanpage](https://pypi.org/project/leanpage/) (`leanpage[full]` 0.4.1 or later), the successor of
  easybrowser, installed from PyPI. The `easybrowser` package, its `easybrowser` command and its tests
  (`tests_engine`) are gone from this repository. To pick a browser build, set `LEANPAGE_EXECUTABLE` instead
  of `EASYBROWSER_EXECUTABLE`. Dialogs are still answered by each tab's policy (`manual` by default): the
  server starts leanpage with `dialogs=None`, so leanpage's own default, which accepts every dialog, does not
  apply.
- **Local files stay inside the project.** `file://` pages open only from the folder in `MCP_FILES_BASE_DIR`,
  the folders in `BROWSER_MCP_FILE_ROOTS` (separated as in `PATH`), and the server's own downloads and
  screenshots folders. Folders are not listed. Every `file://` request of a page goes through leanpage's
  `file_filter`: links, frames, images, scripts and styles that point outside those folders fail with
  `ERR_ACCESS_DENIED`. A popup that reaches such a file before the server attaches it, or a tab or frame that
  gets there another way, is closed before any tool reads it, and the call reports it. Downloads are off
  while a local page is open: a control on such a page can point at any file on the computer.
  `browser_upload_file` takes files from the same folders only. Before, every local file could be opened,
  framed, downloaded or uploaded. A client that opens local pages now needs to name its project in
  `MCP_FILES_BASE_DIR`.
