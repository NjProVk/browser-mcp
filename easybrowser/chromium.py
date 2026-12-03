import asyncio
import base64
import contextlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

from .cdp import CDP
from .errors import BrowserNotFoundError, EasyBrowserError, ProtocolError
from .fonts import FontPreferences
from .processes import ProcessTree
from .proxy import Proxy
from .storage import ProfileDirectory
from .workers import Workers


def registered_browsers() -> list[Path]:
    """Where Windows says Chrome and Edge are installed (their App Paths entries)."""
    import winreg

    found = []
    for name in ("chrome.exe", "msedge.exe"):
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            key = f"SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths\\{name}"
            try:
                with winreg.OpenKey(hive, key) as entry:
                    found.append(Path(winreg.QueryValue(entry, None).strip('"')))
            except OSError:
                pass
    return found


def find_browser(executable: str | Path | None = None) -> str:
    explicit = executable or os.environ.get("EASYBROWSER_EXECUTABLE")
    if explicit:
        path = Path(explicit).expanduser()
        found = str(path.resolve()) if path.is_file() else shutil.which(str(explicit))
        if found:
            return found
        raise BrowserNotFoundError("Configured Chromium executable does not exist")
    candidates: list[Path] = []
    if sys.platform == "win32":
        # MCP clients start servers with a short environment that has no PROGRAMFILES, so the
        # standard folders are tried by name too, and then the paths browsers register.
        drive = os.environ.get("SYSTEMDRIVE", "C:")
        roots = (
            os.environ.get("PROGRAMFILES"),
            os.environ.get("PROGRAMFILES(X86)"),
            os.environ.get("LOCALAPPDATA"),
            f"{drive}\\Program Files",
            f"{drive}\\Program Files (x86)",
        )
        for root in dict.fromkeys(root for root in roots if root):
            candidates.extend(
                Path(root) / suffix
                for suffix in (
                    "Google/Chrome/Application/chrome.exe",
                    "Microsoft/Edge/Application/msedge.exe",
                    "Chromium/Application/chrome.exe",
                )
            )
        candidates.extend(registered_browsers())
    elif sys.platform == "darwin":
        candidates.extend(
            Path(p)
            for p in (
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                "/Applications/Chromium.app/Contents/MacOS/Chromium",
                "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            )
        )
    for path in candidates:
        if path.is_file():
            return str(path)
    for name in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge"):
        if found := shutil.which(name):
            return found
    raise BrowserNotFoundError(
        "Install Chrome/Chromium/Edge or set executable=... / EASYBROWSER_EXECUTABLE. "
        "HTTP mode works without a browser."
    )


class Chromium:
    def __init__(
        self,
        *,
        executable=None,
        headless=True,
        proxy: Proxy | None = None,
        privacy=False,
        mask_automation=False,
        timeout=30.0,
        temp_dir: str | Path | None = None,
        cleanup: bool = True,
        window_size: tuple[int, int] | None = None,
        font_preferences: FontPreferences | None = None,
        extensions: tuple = (),
    ):
        self.executable = executable
        self.headless = headless
        self.proxy = proxy
        self.privacy = privacy
        self.mask_automation = mask_automation
        self.timeout = timeout
        self.temp_dir = temp_dir
        self.cleanup = cleanup
        self.window_size = window_size
        self.font_preferences = font_preferences
        self.extensions = tuple(Path(path).expanduser().resolve() for path in extensions)
        self.profile_path: Path | None = None
        self.process: subprocess.Popen | None = None
        self.cdp: CDP | None = None
        self._profile: ProfileDirectory | None = None
        self._stderr = None
        self._user_agent_profile = None
        self._identity_lock = asyncio.Lock()
        self.workers: Workers | None = None
        self._tree: ProcessTree | None = None
        self._close_task: asyncio.Task | None = None

    async def native_user_agent(self) -> dict:
        """Read real UA-CH once from a locally fulfilled secure page; no external request."""
        async with self._identity_lock:
            if self._user_agent_profile is not None:
                return self._user_agent_profile
            cdp = self.cdp
            target = await cdp.send("Target.createTarget", {"url": "about:blank"})
            target_id = target["targetId"]
            removers = []
            navigation = None
            try:
                attached = await cdp.send(
                    "Target.attachToTarget",
                    {
                        "targetId": target_id,
                        "flatten": True,
                    },
                )
                session = attached["sessionId"]
                requests: asyncio.Queue = asyncio.Queue()
                loaded = asyncio.Event()
                removers.append(cdp.on("Fetch.requestPaused", requests.put_nowait, session))
                removers.append(cdp.on("Page.loadEventFired", lambda _: loaded.set(), session))
                await cdp.send("Page.enable", session=session)
                await cdp.send("Fetch.enable", {"patterns": [{"urlPattern": "*"}]}, session)
                async with asyncio.timeout(self.timeout):
                    navigation = asyncio.create_task(
                        cdp.send(
                            "Page.navigate",
                            {
                                "url": "https://easybrowser.invalid/",
                            },
                            session,
                        )
                    )
                    request = await requests.get()
                    await cdp.send(
                        "Fetch.fulfillRequest",
                        {
                            "requestId": request["requestId"],
                            "responseCode": 200,
                            "responseHeaders": [{"name": "Content-Type", "value": "text/html"}],
                            "body": base64.b64encode(
                                b"<!doctype html><title>Bootstrap</title>"
                            ).decode(),
                        },
                        session,
                    )
                    await navigation
                    await loaded.wait()
                    result = await cdp.send(
                        "Runtime.evaluate",
                        {
                            "expression": """(async () => ({
                          userAgent: navigator.userAgent, platform: navigator.platform,
                          metadata: await navigator.userAgentData.getHighEntropyValues([
                            'architecture', 'bitness', 'model', 'platformVersion',
                            'uaFullVersion', 'fullVersionList', 'wow64'])
                        }))()""",
                            "awaitPromise": True,
                            "returnByValue": True,
                        },
                        session,
                    )
                    if "exceptionDetails" in result:
                        raise EasyBrowserError("Cannot read native User-Agent metadata")
                    identity = result["result"]["value"]
                    metadata = identity.pop("metadata")
                    metadata["fullVersion"] = metadata.pop("uaFullVersion")
                    identity["userAgentMetadata"] = metadata
                    identity["userAgent"] = identity["userAgent"].replace(
                        "HeadlessChrome/", "Chrome/"
                    )
                    self._user_agent_profile = identity
                    return identity
            finally:
                for remove in removers:
                    remove()
                if navigation and not navigation.done():
                    navigation.cancel()
                    await asyncio.gather(navigation, return_exceptions=True)
                with contextlib.suppress(Exception):
                    await cdp.send("Target.closeTarget", {"targetId": target_id}, timeout=2)

    async def _load_extensions(self) -> None:
        """Prefer a confirmed CDP install; older unbranded builds load via their CLI."""
        for path in self.extensions:
            try:
                await self.cdp.send("Extensions.loadUnpacked", {"path": str(path)})
            except ProtocolError as exc:
                # Chromiums with a port-only debugging session may only implement
                # --load-extension. Branded builds can silently ignore that switch.
                loaded = await self._command_line_extensions()
                missing = [str(p) for p in self.extensions if p not in loaded]
                if missing:
                    raise EasyBrowserError(
                        f"Cannot load unpacked extension(s): {', '.join(missing)}. "
                        f"{exc}. Use a Chrome with Extensions.loadUnpacked support or "
                        "set EASYBROWSER_EXECUTABLE to Chromium / Chrome for Testing."
                    ) from exc
                return

    async def _command_line_extensions(self) -> set[Path]:
        """Read enabled unpacked paths from the temporary profile's own extensions page."""
        cdp = self.cdp
        target = await cdp.send("Target.createTarget", {"url": "chrome://extensions/"})
        target_id = target["targetId"]
        try:
            attached = await cdp.send(
                "Target.attachToTarget", {"targetId": target_id, "flatten": True}
            )
            while True:
                data = await cdp.send(
                    "Runtime.evaluate",
                    {
                        "expression": """
                        globalThis.chrome?.developerPrivate?.getExtensionsInfo({includeDisabled:true})
                            .then(items => items.filter(e => e.state === 'ENABLED' && e.path)
                                                .map(e => e.path))""",
                        "returnByValue": True,
                        "awaitPromise": True,
                    },
                    attached["sessionId"],
                )
                paths = data.get("result", {}).get("value")
                if paths is not None:
                    return {Path(path) for path in paths}
                # The target may still be about:blank immediately after creation.
                frame = await cdp.send("Page.getFrameTree", session=attached["sessionId"])
                if frame["frameTree"]["frame"]["url"].startswith("chrome://extensions/"):
                    return set()
                await asyncio.sleep(0.05)
        finally:
            with contextlib.suppress(Exception):
                await cdp.send("Target.closeTarget", {"targetId": target_id}, timeout=2)

    async def start(self) -> CDP:
        executable = find_browser(self.executable)
        if self.font_preferences:
            self.font_preferences.validate()
        if self.proxy:
            self.proxy.validate_browser()
        self._profile = ProfileDirectory(self.temp_dir)
        profile = Path(self._profile.name)
        self.profile_path = profile
        (profile / "tmp").mkdir()
        args = [
            executable,
            f"--user-data-dir={profile}",
            "--remote-debugging-port=0",
            "--remote-debugging-address=127.0.0.1",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
            "--disable-component-update",
            "--disable-sync",
            "--disable-default-apps",
            "--metrics-recording-only",
            "--password-store=basic",
            "--use-mock-keychain",
            f"--disk-cache-dir={profile / 'cache'}",
            f"--crash-dumps-dir={profile / 'crashes'}",
        ]
        if self.window_size:
            args.append(f"--window-size={self.window_size[0]},{self.window_size[1]}")
        if self.headless:
            args.extend(["--headless=new", "--mute-audio"])
        if self.extensions:
            args.append("--load-extension=" + ",".join(str(path) for path in self.extensions))
        if self.mask_automation:
            args.append("--disable-blink-features=AutomationControlled")
        if self.proxy:
            args.extend(
                [
                    f"--proxy-server={self.proxy.server}",
                    "--proxy-bypass-list=<-loopback>",
                    "--disable-quic",
                ]
            )
            if self.proxy.scheme.startswith("socks"):
                args.append(f"--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE {self.proxy.host}")
        else:
            # Explicit proxy=None means direct, regardless of OS proxy configuration.
            args.append("--no-proxy-server")
        if self.privacy or self.proxy:
            args.append("--force-webrtc-ip-handling-policy=disable_non_proxied_udp")
        args.append("about:blank")
        try:
            environment = os.environ | {
                "TMP": str(profile / "tmp"),
                "TEMP": str(profile / "tmp"),
                "TMPDIR": str(profile / "tmp"),
            }
            if self.font_preferences:
                environment.update(self.font_preferences.environment(profile))
            self._stderr = (profile / "browser.log").open("wb")
            self._tree = ProcessTree()
            # Popen only spawns; wait() is offloaded below. Keeping spawn atomic
            # avoids leaking a process if cancellation races a to_thread launch.
            self.process = subprocess.Popen(  # noqa: ASYNC220
                args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=self._stderr,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
                start_new_session=sys.platform != "win32",
                env=environment,
            )
            self._tree.attach(self.process)
            async with asyncio.timeout(self.timeout):
                port_file = profile / "DevToolsActivePort"
                while True:
                    if self.process.poll() is not None:
                        raise EasyBrowserError(
                            f"Chromium exited during startup (code {self.process.returncode})"
                        )
                    with contextlib.suppress(OSError, ValueError):
                        lines = port_file.read_text().splitlines()
                        if len(lines) >= 2 and lines[0].isdigit() and lines[1].startswith("/"):
                            self.cdp = await CDP.open(
                                f"ws://127.0.0.1:{int(lines[0])}{lines[1]}", self.timeout
                            )
                            await self.cdp.send("Browser.setDownloadBehavior", {"behavior": "deny"})
                            if self.extensions:
                                await self._load_extensions()
                            self.workers = Workers(self.cdp)
                            return self.cdp
                    await asyncio.sleep(0.05)
        except BaseException:
            await self.close()
            raise

    async def close(self) -> None:
        if self._close_task is None:
            self._close_task = asyncio.create_task(
                self._close(), name="easybrowser-process-cleanup"
            )
        try:
            await asyncio.shield(self._close_task)
        except asyncio.CancelledError:
            await asyncio.shield(self._close_task)
            raise

    async def _close(self) -> None:
        try:
            if self.workers:
                with contextlib.suppress(Exception):
                    async with asyncio.timeout(2.5):
                        await self.workers.close()
                self.workers = None
            if self.cdp:
                with contextlib.suppress(Exception):
                    await self.cdp.send("Browser.close", timeout=2)
                with contextlib.suppress(Exception):
                    await self.cdp.close()
                self.cdp = None
            if self.process:
                with contextlib.suppress(subprocess.TimeoutExpired):
                    await asyncio.to_thread(self.process.wait, timeout=2)
        finally:
            # This runs even if CDP/worker shutdown fails or the root already died.
            if self._tree:
                self._tree.kill()
                self._tree = None
            if self.process:
                if self.process.poll() is None:
                    self.process.kill()
                await asyncio.to_thread(self.process.wait, timeout=3)
                self.process = None
        await self._clean_profile()

    async def _clean_profile(self) -> None:
        if self._stderr:
            self._stderr.close()
            self._stderr = None
        if self._profile and self.cleanup:
            # Only this instance's verified generated directory is ever removed.
            for attempt in range(5):
                try:
                    await asyncio.to_thread(self._profile.cleanup)
                    break
                except PermissionError:
                    if attempt == 4:
                        raise
                    await asyncio.sleep(0.1)
        self._profile = None
