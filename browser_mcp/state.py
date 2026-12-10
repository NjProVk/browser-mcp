"""What a tab carries besides its pages: sign-ins kept between browser sessions, and the
device and place its pages are told they run on."""

import asyncio
import json
import os
import tempfile
from pathlib import Path

from leanpage.mobile import PHONE_SCALE, PHONE_SIZE, as_phone, geolocation_of

from .files import _filename

# Who a page is told the browser is, as it is now (the fingerprint profile included), in the
# form Emulation.setUserAgentOverride takes. Client hints exist on secure pages only.
_IDENTITY = """(async () => {
    const data = navigator.userAgentData;
    const high = data && await data.getHighEntropyValues(['architecture', 'bitness', 'model',
        'platformVersion', 'fullVersionList', 'wow64']);
    const identity = {userAgent: navigator.userAgent, platform: navigator.platform,
        acceptLanguage: navigator.languages.join(',')};
    if (high) identity.userAgentMetadata = {brands: high.brands,
        fullVersionList: high.fullVersionList, platform: high.platform,
        platformVersion: high.platformVersion, architecture: high.architecture,
        model: high.model, mobile: high.mobile, bitness: high.bitness, wow64: high.wow64};
    return identity;
})()"""


async def _origins(s):
    """The sites whose pages are open in the tabs this server drives."""
    found = set()
    for tab in s.tabs.values():
        tree = await tab.page.send("Page.getFrameTree")
        origin = tree["frameTree"]["frame"].get("securityOrigin", "")
        if origin.startswith(("http://", "https://")):
            found.add(origin)
    return found


async def save(s, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        state = await s.browser.save_storage_state(path)
    except ValueError as exc:
        raise ValueError(f"{exc}. Close the other tabs of that site and save again.") from None
    return {
        "status": "success",
        "saved": path.stem,
        "cookies": len(state["cookies"]),
        "sites_with_storage": [item["origin"] for item in state["origins"]],
        "hint": "The file holds the sign-ins themselves: whoever reads it can use them.",
    }


async def load(s, path):
    if not path.is_file():
        raise ValueError(f"No saved state named {path.stem}: action=list names them")
    saved = json.loads(await asyncio.to_thread(path.read_text, encoding="utf-8"))
    # leanpage puts storage back only into pages that are open; cookies need none.
    open_now = await _origins(s)
    kept = [item for item in saved.get("origins", ()) if item.get("origin") in open_now]
    waiting = [
        item["origin"]
        for item in saved.get("origins", ())
        if item.get("origin") not in open_now
        and (item.get("localStorage") or item.get("sessionStorage"))
    ]
    handle, name = tempfile.mkstemp(dir=path.parent, suffix=".part")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as part:
            json.dump(saved | {"origins": kept}, part)
        counts = await s.browser.load_storage_state(name)
    finally:
        Path(name).unlink(missing_ok=True)
    reply = {
        "status": "success",
        "loaded": path.stem,
        "cookies": counts["cookies"],
        "storage_restored_for": [item["origin"] for item in kept],
        "hint": "Reload the page to use the restored sign-in.",
    }
    if waiting:
        reply["storage_waiting_for"] = waiting
        reply["hint"] += (
            " Local storage goes back only into an open page: for the sites in "
            "storage_waiting_for, navigate there and load again."
        )
    return reply


def saved_states(s):
    if not s.state_dir.is_dir():
        return []
    return [
        {"name": path.stem, "size_bytes": path.stat().st_size}
        for path in sorted(s.state_dir.glob("*.json"))
    ]


async def _resize(s, width, height, mobile=False):
    await s.page.send(
        "Emulation.setDeviceMetricsOverride",
        {"width": width, "height": height, "mobile": mobile,
         "deviceScaleFactor": PHONE_SCALE if mobile else 1,
         "screenWidth": width, "screenHeight": height},
    )


async def emulate(s, device, width, height, latitude, longitude):
    if device not in ("", "mobile", "desktop"):
        raise ValueError("device must be mobile, desktop or empty")
    if (width > 0) != (height > 0):
        raise ValueError("Give both width and height, or neither")
    if (latitude is None) != (longitude is None):
        raise ValueError("Give both latitude and longitude, or neither")
    place = None if latitude is None else geolocation_of((latitude, longitude))
    tab, page = s.tab, s.page
    now = tab.emulation
    if device == "desktop":
        if "identity" in now:
            await page.send("Emulation.setUserAgentOverride", now["identity"])
        await page.send("Emulation.setTouchEmulationEnabled", {"enabled": False})
        # The window leanpage gave the tab: its fingerprint profile's size, if it has one.
        profile = s.browser.fingerprint
        if profile is None:
            await page.send("Emulation.clearDeviceMetricsOverride")
        else:
            await _resize(s, profile.width, profile.height)
        await page.send("Emulation.clearGeolocationOverride")
        if "place" in now:
            # The permission given for the pretended place must not outlive it.
            await s.browser._cdp.send("Browser.resetPermissions", s.context())
        now.clear()
    if device == "mobile" and not now.get("mobile"):
        # Chrome on an Android phone, made from the browser's own identity as leanpage
        # makes it: the same version and brands, a phone's platform, model and touch.
        identity = now.get("identity") or await page.evaluate(_IDENTITY)
        await page.send("Emulation.setUserAgentOverride", as_phone(identity))
        await page.send(
            "Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 5}
        )
        now.update(identity=identity, mobile=True)
    if device == "mobile" or width > 0:
        size = (width, height) if width > 0 else now.get("size") or PHONE_SIZE
        await _resize(s, *size, mobile=bool(now.get("mobile")))
        now["size"] = list(size)
    if place:
        await s.browser._cdp.send(
            "Browser.grantPermissions", {"permissions": ["geolocation"], **s.context()}
        )
        await page.send(
            "Emulation.setGeolocationOverride",
            {"latitude": place[0], "longitude": place[1], "accuracy": 30},
        )
        now["place"] = list(place)
    return {
        "status": "success",
        "tab_id": s.active,
        "device": "mobile" if now.get("mobile") else "desktop",
        "window_size": now.get("size"),
        "geolocation": now.get("place"),
        "hint": "Reload the page (browser_page_history) so that it loads as on this device.",
    }


def register(tool, s):
    @tool
    async def browser_storage_state(action: str = "save", name: str = "default") -> dict:
        """Keep sign-ins between browser sessions: save writes cookies and the open pages'
        local storage to a named file, load puts them back (then reload the page), list
        names the files. The file is as good as the passwords."""
        if action == "list":
            return {"status": "success", "states": saved_states(s)}
        if action not in ("save", "load"):
            raise ValueError("action must be save, load or list")
        path = s.state_dir / (_filename(name) + ".json")
        return await (save if action == "save" else load)(s, path)

    @tool
    async def browser_emulate(
        device: str = "",
        width: int = 0,
        height: int = 0,
        latitude: float | None = None,
        longitude: float | None = None,
    ) -> dict:
        """Show the active tab's pages as on another device or place: device="mobile" is a
        phone (screen, touch, user agent), "desktop" undoes all; width and height set the
        window size; latitude and longitude answer location requests. Reload the page
        afterwards."""
        return await emulate(s, device, width, height, latitude, longitude)
