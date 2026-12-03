# EasyBrowser

A lightweight Python library for scraping. It provides a native HTTP client and starts a full Chromium
browser only for pages that need JavaScript. It offers synchronous and asynchronous APIs, CSS selectors,
HTTP/SOCKS proxies, isolated sessions, and a `privacy=True` option.

Version 0.5.0 adds explicit save and restore for the state of open origins, navigation and network idle
waits that use already enabled CDP events, and HTTP downloads that write directly to a file. These features
run on demand and require no new dependencies, fingerprint overrides, or persistent listeners.

In 0.4.2, the Turnstile handler waits passively to let the challenge complete naturally. Internal reads
no longer trigger user activation. This release fixes cleanup after a browser or tab is closed manually
and releases pool contexts after an external closure.

Version 0.4.1 fixes fingerprint profiles for out-of-process iframes and their workers, including nested
frames. When `turnstile_timeout` expires, the call now returns an open page with status `timeout`. An intermediate
blank document during a reload does not count as a successful challenge.

Version 0.4.0 adds `auto_turnstile=True/False`, challenge status, a bounded wait for the Cloudflare checkbox, and cleanup of
the browser's own process tree when the transport fails.

Version 0.3.0 makes the profile consistent across dedicated, module, nested, shared, and service workers.
Standard and extended modes were tested on `deviceandbrowserinfo.com/are_you_a_bot`. The results were `isBot=false` and `hasInconsistentWorkerValues=false`, with the other displayed
flags showing `false`. A separate run loaded the specified DataDome article with HTTP 200 after waiting
for its title. The exact cause of the earlier intermediate 403 remains unknown.
`privacy="extended"` covers Canvas, Audio, and WebGL. Math is enabled separately.
See [profiles and fingerprint protection](../docs/PRIVACY.md) for the details and the limits.

The HTTP transport uses `curl_cffi`, a Python binding for native curl. `selectolax` parses HTML with native Lexbor.
Rendering uses a built-in CDP client over WebSocket and an installed copy of Chrome, Chromium, or Edge.
It requires neither WebDriver nor a separate browser download. JavaScript and CSS are handled by the browser.

**Browser automation can be detected, and Google CAPTCHA can still block requests.**
In version 0.2.0, a test Google search with `headless=True` on October 21, 2026 returned HTTP 200 and 9 result titles.
That was a single test. These checks also consider IP addresses, proxy reputation, session history, TLS,
and behavior.

A reproducible Pixelscan `IsDevtoolOpen` signal was fixed by removing the unnecessary use of `Runtime.enable`.
In tests on Chrome 155, the result changed to `Clear`. Re-enabling `Runtime.enable` restored `Detected`.
The native window size now matches the viewport. Privacy mode normalizes the User-Agent to omit
`HeadlessChrome` while Client Hints retain the real Chromium version.

## Installation

Requires Python 3.11+. Tested on Windows with Python 3.13.12 and Chrome 155.
Browser discovery also supports Linux and macOS. Tests for this release ran on Windows.

```powershell
uv sync
uv run easybrowser doctor
uv run python examples/quickstart.py
```

You can also install the package into your own environment:

```powershell
python -m pip install .
python -m easybrowser doctor
```

`uv.lock` pins tested versions. The three direct dependencies are `curl_cffi`, `selectolax`, and `websockets`.
The package excludes Chromium. HTTP mode runs without a browser. Use `executable=...` or `EASYBROWSER_EXECUTABLE` to set the browser path.

## Quick requests

```python
from easybrowser import Browser

with Browser(privacy=True, seed=42, proxy=None) as browser:
    response = browser.get("https://example.com")
    response.raise_for_status()
    print(response.status_code, response.elapsed)
    print([node.text() for node in response.css("p")])
    print(browser.browser_started)  # False: Chromium was not started
```

`get`, `post`, and `request(method, url, **kwargs)` return a `Document` with `url`, `status_code`, `headers` (lowercase keys), `content`,
`text`, `elapsed`, `mode`, `json()`, `css()`, `css_first()`, and `raise_for_status()`.
The HTML tree is built the first time a selector is used.
`css_first()` returns `None` if the element is missing.

Supported curl parameters include `params`, `headers`, `data`, `json`, `timeout`, `allow_redirects`, and `verify`.
The entire `Document` response is held in memory. The API rejects `stream=True`.
For large files, use `browser.download(url, path)` to write directly to disk without buffering the response body.
It returns a `Download` with `path`, `url`, `status_code`, `headers`, `bytes_written`, and `elapsed`.
On HTTP status >=400, network or disk error, or cancellation, the temporary file is deleted and
any existing destination file is preserved. The parent directory must already exist. The download
reuses the HTTP session, cookies, TLS, and proxy without starting Chromium. Small synchronous
writes in the curl callback limit memory use. A slow disk can delay the event loop. The API
provides neither a public chunk iterator nor browser downloads.
HTTP mode skips JavaScript execution. It returns 403/429 as ordinary responses, without automatic
retries or transport switching.

## JavaScript, forms, and screenshots

```python
from easybrowser import Browser

with Browser(privacy=True, headless=True) as browser:
    with browser.open("https://example.com") as page:
        print(page.evaluate("document.title"))
        print(page.text("body"))
        document = page.snapshot()  # A DOM snapshot with CSS selectors
        page.screenshot("page.png", full_page=True)

    # For your own site with dynamic content:
    # document = browser.render(url, wait_for=".product-card")
    # with browser.open(url) as page:
    #     page.fill("input[name=q]", "query")
    #     page.click("button[type=submit]")
    #     page.wait_for(".result", timeout=10, visible=True)
```

`open()` leaves the tab open. Use its context manager or call `page.close()`.
`render()` returns a snapshot and closes the tab. The browser is reused until exit from `with Browser(...)`.
For the best performance, navigate an already open tab with `page.goto(url)`.

By default, `goto/open` wait for `DOMContentLoaded`. Other options are `wait_until="load"`, `"commit"`, and explicit `"networkidle"` with `idle_time=0.5` and `max_inflight=0`.
`load` can spend a long time waiting for third-party resources. To tell when application data is ready,
use a specific `wait_for()`. Network idle counts observed requests in the page's CDP session, excluding WebSocket
and EventSource. Separate OOPIF and worker sessions are excluded. Listeners are registered before
navigation and removed after the wait. The default mode adds no extra tracking.
`page.wait_for_network_idle()` observes only requests that start after it is called.
Clicks return without waiting for navigation by default. If a click should navigate, use `page.click(selector, wait_navigation=True, timeout=10)` or `with page.expect_navigation(): ...`.
In the async API, use `async with page.expect_navigation(): ...`.
`fill` works with input and textarea elements and dispatches input/change events. `click` sends mouse input over CDP.

Images, media, and fonts are blocked by default. CSS and JavaScript are enabled.
For accurate screenshots, set `block_resources=()`. Blocking by resource type also works for URLs without extensions.
Some sites depend on blocked resources.

`headless=False` opens a standard browser window. The project provides an API for scraping and page control and
uses the browser's own address bar and bookmarks.

## Cloudflare Turnstile checkbox

```python
from easybrowser import Browser

with Browser(
    privacy=True, headless=True,
    auto_turnstile=True,       # False by default
    turnstile_timeout=25,      # How long to wait for a detected check, seconds
    timeout=35,               # Navigation timeout; the check wait is separate
    block_resources=(),
) as browser:
    with browser.open("https://rucaptcha.com/demo/cloudflare-turnstile-challenge") as page:
        print(page.challenge_status)
        page.screenshot("turnstile.png", full_page=True)
```

The option is available on `Browser`, `AsyncBrowser`, and `pool.session(auto_turnstile=True)`.
The handler first listens to already enabled Page and Network events for a challenge iframe URL or a
`cf-mitigated: challenge` header. Before it detects an iframe, it performs no DOM traversal or JavaScript polling.
After the iframe loads, the handler allows 3 seconds for the challenge to complete naturally.
On success, navigation completes once the document stabilizes, without a click.
If the widget remains, the handler locates the iframe
`https://challenges.cloudflare.com/cdn-cgi/challenge-platform/...`,
including through closed shadow roots, and sends a mouse click to the checkbox it finds. It accounts
for scrolling, iframe scaling, overlapping elements, and visibility. It skips checked, disabled, and
hidden elements and leaves unrelated checkboxes on the main page alone. It sends at most three clicks
per explicit `goto()` and clicks each detected checkbox at most once.

`open/goto` with standard waits also wait for a detected challenge to finish. If it is still active after `turnstile_timeout`,
the call returns an open page with `page.challenge_status.state == "timeout"`. You can read the URL, run JavaScript, or take a screenshot.
Automatic clicks stop until the next explicit `goto()`. To raise an exception on timeout, call `page.wait_for_challenge(raise_on_timeout=True)`.
It raises `NavigationError` and leaves the page open. Network errors, navigation timeouts, and task cancellation
still propagate to the caller. The total time for `goto` can include both budgets, `timeout` for navigation
followed by `turnstile_timeout` for the challenge. `wait_until="commit"` returns earlier while the handler continues in the background.
If the site adds a widget later, wait for the expected application result with `page.wait_for(...)`. `page.wait_for_challenge(timeout=...)` checks for a
widget already present. `page.challenge_status` includes `state`, `detected`, `clicks`, `reloads`, and `error`.
`reloads` counts main-document navigations during a detected challenge. The count alone cannot explain
why another challenge appeared.
Possible states are `disabled`, `idle`, `waiting`, `clicked`, `cleared`, and `timeout`.
`clicked` means the handler sent a click. `cleared` means the challenge disappeared or the page received
responses from all standard widgets. Server-side token acceptance requires a separate check. Pages
without a detected challenge use no background polling.

CDP stays connected during page load. In a local test, detaching and reloading reset the profile,
bringing back HeadlessChrome, the original CPU and RAM values, the original timezone, and the original GPU.
The 0.4.1 fix applies the profile to child processes before their scripts run and keeps the browser
under CDP control. `Runtime.enable` remains disabled.

In this environment, rucaptcha tests on 0.4.2 with `privacy=True, auto_turnstile=True` returned HTTP 200 and
“CAPTCHA passed successfully!” in both modes. From example startup to the screenshot, headless took
4.36 s and headed took 4.47 s. Both runs reported `state="cleared"`, `clicks=0`, and `reloads=1`, with no profile errors.
These times apply to those specific runs on the installed Chrome without a proxy. In 0.4.1, the same
handler repeatedly returned 403 when enabled. Disabling it let headed mode complete the challenge.
The fix removes early intervention and leaves responses, tokens, and test results untouched.

This reproducible example saves the actual result and a screenshot:

```powershell
uv run python examples/turnstile.py --output output/turnstile.json
uv run python examples/turnstile.py --native --output output/turnstile-native.json
uv run easybrowser render https://example.com --auto-turnstile --turnstile-timeout 25
```

The CLI saves the HTML and screenshot and exits with code 1 on an HTTP error or a challenge timeout.
It writes the challenge status and counters to stderr.

An additional test used a real widget with Cloudflare's official test key that forces the checkbox to
appear. It recorded one click, received the callback, and reported `state="cleared"`.
These test-key results verify interaction with the widget only. See [Cloudflare's documentation](https://developers.cloudflare.com/turnstile/troubleshooting/testing/) for the keys.
`uv run python examples/turnstile_test_widget.py` starts a localhost server, loads the real Cloudflare widget, and saves JSON and PNG files to `output/`.

## Custom JavaScript

```python
with Browser(privacy=True, init_scripts=["window.myFlag = 123;"]) as browser:
    browser.add_init_script(
        "window.onTargetSite = true;",
        url_pattern="https://example.com/*",
    )
    with browser.open("https://example.com") as page:
        title = page.evaluate("document.title")
        result = page.call(
            "async (selector, suffix) => ({text: document.querySelector(selector).textContent + suffix})",
            "title", "!",
        )
        print(title, result)
```

`evaluate(expression)` runs JavaScript immediately and waits for a Promise to settle. `call(function, *args)` passes arguments as JSON
and returns a serializable result, so you can pass values directly without interpolating them into code.
`add_init_script` runs before page scripts on subsequent navigations.
`evaluate` and `call` use `user_gesture=False` by default, so reads cause neither a click nor user activation.
For custom JavaScript that intentionally requires user activation, use `user_gesture=True`.
`url_pattern` accepts `*` and `?` and matches the full URL case-sensitively.
`page.add_init_script` returns an ID. Use `remove_init_script(id)` to remove the script.
Browser-level scripts apply to new tabs and to existing tabs on their next navigation.

## 100 independent sessions on a server

Use `AsyncBrowserPool` to run 100 isolated BrowserContext instances across a limited number of Chromium instances.
Each context has its own cookies, localStorage, network and proxy settings, and page settings.
The context is created on the first render. HTTP requests alone leave the browser stopped.

```python
import asyncio
from easybrowser import AsyncBrowserPool

async def main(url, proxies):  # proxies: a list of 100 proxy URLs, or None
    async with AsyncBrowserPool(
        processes=2, max_pages=8, max_sessions=100,
        temp_dir="/srv/easybrowser-tmp", cleanup=True, headless=True,
    ) as pool:
        sessions = [pool.session(seed=i, proxy=proxy) for i, proxy in enumerate(proxies)]

        async def job(session):
            async with await session.open(url) as page:
                return await page.call("() => ({title: document.title})")

        results = await asyncio.gather(*(job(session) for session in sessions))
        print(pool.stats)
        return results
```

`processes=2` starts two root Chromium processes, each with child renderer, network, and GPU processes.
`max_pages=8` caps the number of managed tabs open at a time. Further tab requests wait for a free slot.
Use a context manager to close pages so open pages do not exhaust the available slots.

Contexts survive tab closure and are deleted by `session.close()` or when the pool closes. Context storage
is isolated, while the Chromium binary, child services, and some memory are shared across the
100 contexts. A Chromium instance crash affects its contexts. Launch flags, `headless`, `mask_automation`, `temp_dir`,
and `cleanup` are set on the pool. Proxy, fingerprint, init scripts, and HTTP session are set for each
`pool.session(...)`. For synchronous code, use `BrowserPool` with the same options and `pool.session(...)`.

Pool contexts are off the record and have no persistent profiles on disk. `cleanup=False` keeps process
directories for diagnostics while the contexts remain temporary. For a separate process profile
per session, use separate `Browser` instances, which use more memory. `seed` makes settings reproducible.
The finite set of realistic presets can produce duplicate fingerprints among the 100 sessions.

In a benchmark against local HTML on Windows with Chrome 155, the first pass took 7.19 s with 100
contexts, 2 Chromium instances, and 8 active tabs. Peak summed RSS was about 1897 MiB. It fell to
about 1363 MiB after closing tabs and keeping 100 contexts. Summed RSS counts shared memory more
than once, so it only approximates unique RAM use. Larger real-world pages have different memory
and timing requirements.

Start with these limits on the server and use `benchmarks/scaling.py` to measure your own pages. Increasing `max_pages`
raises the active workload and memory use. `max_pages` applies to rendering. For HTTP, set `concurrency` on each
session. On Linux, `headless=True` runs without a graphical session and `headless=False` requires DISPLAY. Linux is
supported by the implementation. The current tests ran on Windows.

See `examples/pool_100.py` for a ready-to-run example. It accepts `--proxy-file` with one proxy URL per line, along with
`--sessions`, `--processes`, `--max-pages`, and `--temp-dir`.

## Temporary directory and cleanup

```python
with Browser(temp_dir=r"D:\browser-temp", cleanup=True, privacy=True) as browser:
    browser.render("https://example.com")
    print(browser.profile_path)  # D:\browser-temp\easybrowser-<random>
```

`temp_dir` is the parent directory. It is created if needed. The library creates a separate `easybrowser-*`
directory inside it for the profile, cache, log, and temporary process files. The process receives
TMP/TEMP/TMPDIR pointing to its own subdirectory. File downloads are blocked by default to keep
them out of the user's Downloads folder.

`cleanup=True` removes the generated directory after Chromium stops and is the default.
`cleanup=False` keeps it. Its path remains available through `profile_path` after closing.
Before deleting a directory recursively, the library checks its absolute path and ownership marker
to protect the parent directory and neighboring files. Large directories are cleaned up in a separate
thread. The pool exposes `pool.profile_paths`, with one directory per Chromium instance shared by its contexts.
HTTP mode creates no browser profile. If Python terminates abruptly or receives SIGKILL, final
cleanup requires an external temporary-directory cleaner.

### If the proxy stops responding

Navigation ends with a network error or when `timeout` expires. There is no fallback to a direct connection.
If the user already closed the Chrome window, tab, or context, a subsequent `close()` or exit from `with`
completes cleanup without `BrowserClosedError`. Repeated calls to `close()` are safe. Reads and navigation after closing
still report a closed-browser error.
`with Browser(...)` / `async with AsyncBrowser(...)` close Chromium on exit, including when an exception leaves the block. If the block
catches the exception, the same live browser session remains available until `close()` or block exit.

Tabs close in parallel with separate short CDP timeouts. Process termination still runs if `Browser.close` fails,
the WebSocket disconnects, or the close task is canceled. On Windows, Chromium runs in a separate
Job Object with `KILL_ON_JOB_CLOSE`. On Linux and macOS, it runs in its own process group. Cleanup is limited to
that instance's process tree and leaves other browsers running. Closing a pooled session releases its
context and tab slots. Shared processes stay alive until `pool.close()`. A proxy failure in one context leaves
neighboring sessions open.

On Windows, termination of Python closes its Job Object and stops the processes in it. Temporary
files remain on disk. On Linux and macOS, if Python receives `SIGKILL`, an external supervisor or cgroup
is required to stop the process tree. This environment was used to test Windows. The process group
implementations for the other operating systems were untested here.

## Parallel operation

```python
import asyncio
from easybrowser import AsyncBrowser

async def main():
    async with AsyncBrowser(concurrency=20, privacy=True) as browser:
        results = await browser.fetch_many(
            ["https://example.com", "https://example.org"],
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, Exception):
                print(type(result).__name__)
            else:
                print(result.status_code, result.url)

asyncio.run(main())
```

The pool creates a bounded number of tasks and returns results in URL order. It keeps the URL list
and responses in memory, so split large crawls into batches. With `return_exceptions=False`, a task error cancels the batch
and raises an `ExceptionGroup`. HTTP 4xx/5xx responses alone do not raise exceptions. For JavaScript, use `await browser.new_page()`,
`await browser.open()`, and `await page.goto()`. Different tabs operate in parallel.

Each `AsyncBrowser` is bound to one event loop. Close it after active operations complete. The synchronous `Browser`
runs its own event loop in one thread. On Windows, the default Proactor loop causes a curl warning and
starts an additional selector thread. This mode is supported. `examples/parallel.py` shows how to use a local `asyncio.Runner(loop_factory=asyncio.SelectorEventLoop)`
without changing global settings.

## Proxies

```python
Browser(proxy=None)  # Direct connection; system and environment proxies are ignored
Browser(proxy="http://127.0.0.1:8080")
Browser(proxy="http://user:password@host:8080")
Browser(proxy="https://user:password@host:8443")
Browser(proxy="socks5h://host:1080")
```

A proxy is set per session and applies to HTTP and rendering. Proxy failures never fall back to a
direct connection. HTTP mode supports password-authenticated SOCKS5. Chromium supports SOCKS5 without
authentication and HTTP/HTTPS with password authentication. An authenticated SOCKS proxy for rendering
is rejected before Chromium starts. `socks5h` delegates DNS resolution to the proxy. SOCKS in Chromium also
disables local resolution of destination names. Local addresses use the configured proxy too, while
the CDP control connection stays on loopback.

URL-encode usernames and passwords that contain special characters. HTTP proxy credentials are
withheld when the website itself requests authentication. For CLI use, set `EASYBROWSER_PROXY` to keep the
password out of the command arguments.

Local tests cover authenticated HTTP proxies, SOCKS5, password-authenticated SOCKS5 in HTTP mode,
and remote DNS resolution. TLS to an HTTPS proxy was untested separately.

## What privacy=True changes

A single profile persists across tabs and navigations. `seed` makes it reproducible.
Omitting the seed generates a new profile.

- Sets the JavaScript language, navigator.languages, and Accept-Language natively through CDP.
- Sets the timezone through CDP and leaves the actual UTC clock unchanged.
- Sets the viewport and screen dimensions and a scale of 1.
- Sets `navigator.hardwareConcurrency` to the logical core count, which is independent of the OS process count.
- Sets `navigator.deviceMemory` in JavaScript if the value differs and sets WebGL strings.
- Removes the HeadlessChrome marker from the User-Agent and keeps the real versions and platform in Client Hints.
- Sets `navigator.webdriver` through the Blink launch flag `AutomationControlled`.
- Restricts unproxied WebRTC UDP traffic, including when a proxy is configured.

```python
from easybrowser import Browser, Fingerprint

profile = Fingerprint(
    locale="en-GB", timezone="Europe/London",
    width=1920, height=1080, hardware_concurrency=8, device_memory=8,
)
with Browser(fingerprint=profile) as browser:
    pass
```

Some settings use native CDP overrides. Others use a script that runs before page scripts.
These JavaScript overrides are detectable. WebGL changes only the strings, leaving the GPU and
rendered output unchanged. Standard mode leaves Canvas and Audio native. Extended mode protects
supported readback methods. OS fonts, WebGPU, AudioWorklet, and windows opened automatically by the
site receive limited masking. The profile applies to out-of-process iframes and their workers.
The API covers explicitly created tabs. Full iframe and popup APIs are still unavailable.
The platform and browser version come from the installed Chromium build. On the first render, the
library uses a locally intercepted HTTPS document to read native Client Hints. It sends no external
request to that address and caches the result per Chromium instance. `mask_automation=False` in Fingerprint disables the
webdriver launch flag. In a pool, it must match the pool setting.

Pixelscan detects overriding `device_memory=8` when the actual value is 32 as a change to the JavaScript getter.
In this environment, Chrome 155 reported `IsDevtoolOpen=Clear`, `HeadlessChrome=Clear`, and `AdvancedBotDetection=Clear`, alongside `DeviceMemory=Detected`.
To use the native memory value without an override, set `Fingerprint(device_memory=None)` or `replace(Fingerprint.generate(seed), device_memory=None)`.
Pixelscan then reported `Clear` in all four categories. This exposes the native memory value.
Supported memory values also include 0.25, 0.5, 1, 2, 4, 8, 16, and 32.

HTTP mode uses curl's `impersonate="chrome"` TLS/HTTP profile and the selected language. The profile version can differ
from the installed Chromium version. The transports retain their own behavior after cookie transfer.
Set the timezone to match the proxy region yourself.

## Cookies across transports

```python
with Browser() as browser:
    with browser.open("https://example.com") as page:
        browser.sync_cookies("to_http")
        response = browser.get("https://example.com")
        # browser.sync_cookies("to_browser") goes the other way
```

Each transport starts with its own cookies. Explicit transfer preserves domain/path/secure/expires/HttpOnly/SameSite
where the data is available. Transfer merges the cookies, so deleting a cookie in one transport leaves
it in the other. Transfer skips partitioned cookies and leaves localStorage, IndexedDB, and sessionStorage
untouched. A site may bind a session to a specific client.

## Browser session state

`browser.save_storage_state(path)` atomically saves a JSON file with Chromium cookies and localStorage/sessionStorage for
**already open HTTP(S) origins**. `load_storage_state(path)` explicitly merges the data into the current context and
leaves the HTTP cookie jar unchanged. Both methods are available in the synchronous and asynchronous APIs
and require Chromium to be running. They leave page creation, navigation, init scripts, and Runtime events
to the caller.

```python
from easybrowser import Browser

with Browser(privacy=True, seed="identity-001") as browser:
    with browser.open("https://example.com") as page:
        browser.save_storage_state("state.json")
        browser.load_storage_state("state.json")
```

Exactly one tab must be open per saved origin because sessionStorage belongs to a tab. Missing or
ambiguous origins and invalid file structures are rejected before writes begin. A later CDP failure can
leave a partial restore. Finish concurrent navigations before calling this method. If the application has
already read the old state, you may need an explicit `page.goto(page.url)`. Writes can generate ordinary storage events.
Snapshots exclude IndexedDB, iframe storage, and partitioned cookies. The result counts skipped partitioned
cookies. For a cookies-only snapshot, close the pages and keep the engine running. The JSON contains
session data. Store it as a private file.

## CLI and diagnostics

```powershell
uv run easybrowser doctor
uv run easybrowser profile --seed demo
uv run easybrowser fetch https://example.com --selector p
uv run easybrowser render https://example.com --privacy --selector title
uv run easybrowser render https://example.com --extended-privacy --selector title
uv run easybrowser render https://example.com --all-resources --screenshot page.png
uv run easybrowser render https://example.com --temp-dir D:\browser-temp --keep-data
uv run python examples/google_search.py "Python official documentation"
```

The Google example runs a regular search and reports any challenge it encounters. It does not solve
CAPTCHAs automatically. Each Chromium instance uses a separate temporary directory. It never reads
your personal profile. On normal shutdown, the temporary directory is removed. If Python terminates
abruptly, the directory may remain. Chromium sandboxing and TLS certificate verification stay enabled.

## Tests and performance

```powershell
uv sync --group dev
uv run pytest -q
uv run ruff check src tests examples benchmarks
uv run python benchmarks/benchmark.py --output output/benchmark.json
uv run python benchmarks/scaling.py --sessions 100 --processes 2 --max-pages 8
uv run python benchmarks/scaling.py --sessions 100 --processes 2 --max-pages 8 --workers
uv run python benchmarks/worker_probe.py --extended --output output/worker-extended.json
uv run python benchmarks/probe_browser.py --output output/pixelscan.json
uv run python benchmarks/probe_browser.py --native-memory --output output/pixelscan-native.json
uv run python examples/turnstile.py --output output/turnstile.json
uv build
```

The tests use a local site, local proxies, and a locally served mock checkbox without sending requests
to Google or Cloudflare. The separate `examples/turnstile.py` example contacts a demo site. The tests cover proxy
disconnection and unresponsiveness, the absence of direct fallback, transport failure, root process
crashes, cancellation during shutdown, and isolation between neighboring contexts. Browser tests are
skipped if Chromium is missing. The benchmark compares direct curl, the synchronous HTTP API, a batch
of requests, and navigation in a reused tab. It measures Chromium startup separately. The benchmark
uses a small HTML page over loopback and warmed connections. On real sites, JavaScript, layout, and
downloads can take many times longer than the API calls.

`scaling.py` uses `psutil` from the development dependencies. The package does not require it at runtime.
`probe_browser.py` explicitly visits the specified site (Pixelscan by default) and saves JSON and PNG files.
`--runtime-events` is only for reproducing the difference with `Runtime.enable`. Run this diagnostic separately from the
automated tests.

## Technology references

- [curl_cffi](https://curl-cffi.readthedocs.io/en/latest/quick_start.html)
- [Chrome DevTools Protocol](https://chromedevtools.github.io/devtools-protocol/)
- [CDP Emulation](https://chromedevtools.github.io/devtools-protocol/tot/Emulation/)
- [websockets asyncio client](https://websockets.readthedocs.io/en/stable/reference/asyncio/client.html)
