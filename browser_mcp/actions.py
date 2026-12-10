"""Frame-aware DOM actions in the running Chromium session."""

import asyncio
import math
from pathlib import Path
from weakref import WeakKeyDictionary

from leanpage import LeanpageError

from .session import inside

_KEYS = {
    "enter": ("Enter", "Enter", 13),
    "tab": ("Tab", "Tab", 9),
    "escape": ("Escape", "Escape", 27),
    "backspace": ("Backspace", "Backspace", 8),
    "delete": ("Delete", "Delete", 46),
    "insert": ("Insert", "Insert", 45),
    "home": ("Home", "Home", 36),
    "end": ("End", "End", 35),
    "pageup": ("PageUp", "PageUp", 33),
    "pagedown": ("PageDown", "PageDown", 34),
    "arrowleft": ("ArrowLeft", "ArrowLeft", 37),
    "arrowup": ("ArrowUp", "ArrowUp", 38),
    "arrowright": ("ArrowRight", "ArrowRight", 39),
    "arrowdown": ("ArrowDown", "ArrowDown", 40),
    "space": (" ", "Space", 32),
}
_MODIFIERS = {
    "control": ("Control", "ControlLeft", 17, 2),
    "alt": ("Alt", "AltLeft", 18, 1),
    "shift": ("Shift", "ShiftLeft", 16, 8),
    "meta": ("Meta", "MetaLeft", 91, 4),
}
_ALIASES = {"ctrl": "control", "cmd": "meta", "command": "meta", "esc": "escape", "return": "enter"}


def _key(name, shift):
    if name in _KEYS:
        return _KEYS[name]
    if name in _MODIFIERS:
        return _MODIFIERS[name][:3]
    if name.startswith("f") and name[1:].isdigit() and 1 <= int(name[1:]) <= 24:
        return name.upper(), name.upper(), 111 + int(name[1:])
    if len(name) == 1:
        if name.isascii() and name.isalpha():
            return name.upper() if shift else name, "Key" + name.upper(), ord(name.upper())
        if name.isascii() and name.isdigit():
            return name, "Digit" + name, ord(name)
        return name, "", 0
    raise ValueError(f"Unsupported key: {name}")


async def _press(page, combination):
    parts = (
        [combination]
        if len(combination) == 1
        else [part.strip().lower() for part in combination.split("+")]
    )
    parts = [_ALIASES.get(part, part) for part in parts]
    modifiers = parts[:-1]
    if len(combination) == 1 and combination.isupper():
        modifiers.append("shift")
    if any(name not in _MODIFIERS for name in modifiers):
        raise ValueError(f"Unknown modifier in {combination}")
    key, code, vk = _key(parts[-1], "shift" in modifiers)
    held = []
    mask = 0

    async def send(kind, key, code, vk, **extra):
        await page.send(
            "Input.dispatchKeyEvent",
            {
                "type": kind,
                "key": key,
                "code": code,
                "windowsVirtualKeyCode": vk,
                "modifiers": mask,
                **extra,
            },
        )

    try:
        for name in dict.fromkeys(modifiers):
            mod = _MODIFIERS[name]
            mask |= mod[3]
            await send("rawKeyDown", *mod[:3])
            held.append(mod)
        printable = "\r" if key == "Enter" else key if len(key) == 1 else ""
        extra = {"text": printable} if printable and not (mask & 7) else {}
        await send("keyDown" if extra else "rawKeyDown", key, code, vk, **extra)
        await send("keyUp", key, code, vk)
    finally:
        for mod in reversed(held):
            mask &= ~mod[3]
            await send("keyUp", *mod[:3])


async def _mouse(page, kind, x, y, **extra):
    await page.send("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, **extra})


_HIT_TEST = """el => {
    if (el.matches(':disabled')) throw Error('Element is disabled');
    const r = el.getBoundingClientRect();
    const x = (Math.max(0, r.left) + Math.min(innerWidth, r.right))/2;
    const y = (Math.max(0, r.top) + Math.min(innerHeight, r.bottom))/2;
    const hit = document.elementFromPoint(x, y);
    return hit === el || el.contains(hit);
}"""

_PREPARE_INPUT = """(el, clear) => {
    if (el.matches(':disabled') || el.readOnly) throw Error('Field is read-only or disabled');
    if (!el.matches('input, textarea') && !el.isContentEditable) throw Error('Not an editable field');
    el.scrollIntoView({block:'nearest', inline:'nearest'});
    el.focus();
    if (el.getRootNode().activeElement !== el) throw Error('Field could not be focused');
    if (el.isContentEditable) {
        const range = document.createRange();
        range.selectNodeContents(el);
        if (!clear) range.collapse(false);
        const sel = getSelection();
        sel.removeAllRanges();
        sel.addRange(range);
    } else if (clear) {
        el.select();
    } else {
        try { el.setSelectionRange(el.value.length, el.value.length); } catch {}
    }
}"""

_SELECT = """(el, mode, choice) => {
    if (!(el instanceof HTMLSelectElement)) throw Error('Expected a native select');
    const options = [...el.options];
    let selected;
    if (mode === 'index') selected = options[choice - 1];
    if (mode === 'text' || mode === 'text_or_value') selected = options.find(o => o.label === choice);
    if (mode === 'value' || (mode === 'text_or_value' && !selected)) {
        selected = options.find(o => o.value === choice);
    }
    if (!selected) throw Error('Option not found: ' + choice);
    if (el.matches(':disabled') || selected.matches(':disabled')) throw Error('Option is disabled');
    el.selectedIndex = selected.index;
    for (const type of ['input', 'change']) el.dispatchEvent(new Event(type, {bubbles:true}));
    return el.value;
}"""

_STATE = """el => {
    const r = el.getBoundingClientRect(), style = getComputedStyle(el);
    const visible = Boolean(r.width && r.height && style.visibility !== 'hidden'
        && style.visibility !== 'collapse' && style.display !== 'none');
    const hit = document.elementFromPoint(r.x + r.width/2, r.y + r.height/2);
    return {visible, clickable:visible && !el.matches(':disabled') && style.pointerEvents !== 'none'
        && (hit === el || el.contains(hit)), rect:[r.x, r.y, r.width, r.height]};
}"""


def register(tool, s):
    async def move_to(x, y):
        if s.page.humanize:  # browser_init(humanize=true): along a person's path
            await s.page.mouse_move(x, y)
        else:
            await _mouse(s.page, "mouseMoved", x, y)

    async def click_at(x, y, button="left"):
        if button not in ("left", "right", "middle"):
            raise ValueError("button must be left, right or middle")
        await move_to(x, y)
        if s.page.humanize:  # the button stays down for a moment
            await s.page.mouse_down(button=button)
            await s.page.mouse_up(button=button)
            return
        await _mouse(s.page, "mousePressed", x, y, button=button, clickCount=1)
        await _mouse(s.page, "mouseReleased", x, y, button=button, clickCount=1)

    async def click(selector):
        # Fall back to DOM click for covered elements as the original tool did.
        x, y = await s.point(selector)
        if await s.element(selector, _HIT_TEST):
            await click_at(x, y)
        else:
            await s.element(selector, "el => el.click()")

    async def type_into(selector, text, clear, enter):
        await s.element(selector, _PREPARE_INPUT, clear)
        if text and s.page.humanize:  # key by key, with uneven pauses
            await s.page.type(None, text)
        elif text:
            await s.page.send("Input.insertText", {"text": text})
        elif clear:
            await _press(s.page, "Backspace")
        if enter:
            await _press(s.page, "Enter")

    @tool
    async def browser_click(
        selector: str = "",
        x: int | None = None,
        y: int | None = None,
        offset_x: int | None = None,
        offset_y: int | None = None,
        button: str = "left",
        open_new_tab: bool = False,
    ) -> dict:
        """Click an element (selector), a point offset_x, offset_y from its top-left corner,
        or viewport coordinates x, y. button: left, right or middle. open_new_tab waits for
        the tab the click opens and selects it."""
        if button not in ("left", "right", "middle"):
            raise ValueError("button must be left, right or middle")
        placed = offset_x is not None or offset_y is not None
        if selector and not placed and button == "left":
            result = {"clicked": selector}

            async def act():
                await click(selector)
        elif selector:
            result = {"clicked_element": selector, "offset": {"x": offset_x, "y": offset_y},
                      "button": button}

            async def act():
                px, py = await s.point(selector)
                if placed:
                    dx, dy = await s.frame_offset()
                    left, top = await s.element(
                        selector, "el => {const r=el.getBoundingClientRect(); return [r.left,r.top]}"
                    )
                    px = px if offset_x is None else dx + left + offset_x
                    py = py if offset_y is None else dy + top + offset_y
                await click_at(px, py, button)
        elif x is not None and y is not None:
            result = {"clicked_absolute_coordinates": {"x": x, "y": y}, "button": button}

            async def act():
                dx, dy = await s.frame_offset()
                await click_at(dx + x, dy + y, button)
        else:
            raise ValueError("Give a selector, or both x and y")
        if open_new_tab:
            return await s.popup_after(act)
        await act()
        return {"status": "success", **result}

    @tool
    async def browser_type(
        selector: str, text: str, clear: bool = True, press_enter: bool = False
    ) -> dict:
        """Replace or append text in an editable field, optionally pressing Enter."""
        await type_into(selector, text, clear, press_enter)
        return {"status": "success", "typed": text, "selector": selector}

    @tool
    async def browser_press_key(key_name: str) -> dict:
        """Press a key such as Enter, Escape or ArrowDown, or a chord such as Ctrl+A."""
        await _press(s.page, key_name)
        return {"status": "success", "key_pressed": key_name}

    @tool
    async def browser_fill_form(
        fields: list, clear: bool = True, press_enter_on_last: bool = False
    ) -> dict:
        """Fill a list of {selector, value, type?, clear?, press_enter?} fields and report
        each outcome. type: text (default); checkbox (value true or false); select (value is
        the option's label or value, or give index, 1-based, instead)."""
        if not fields:
            raise ValueError("fields must be a non-empty list")
        results = []
        for i, field in enumerate(fields):
            selector = field.get("selector") if isinstance(field, dict) else None
            try:
                if not selector:
                    raise ValueError("Missing selector")
                kind, value = str(field.get("type", "text")).lower(), str(field.get("value", ""))
                if kind == "text":
                    enter = field.get("press_enter") or (
                        press_enter_on_last and i == len(fields) - 1
                    )
                    await type_into(selector, value, field.get("clear", clear), enter)
                elif kind == "select":
                    if field.get("index") is not None:
                        value = await s.element(selector, _SELECT, "index", int(field["index"]))
                    else:
                        await s.element(selector, _SELECT, "text_or_value", value)
                elif kind == "checkbox":
                    state = await s.element(
                        selector,
                        """el => {
                        if (!el.matches('input[type=checkbox]')) throw Error('Expected a checkbox');
                        return el.checked;
                    }""",
                    )
                    if state != (value.lower() in ("true", "1", "yes", "on")):
                        await click(selector)
                else:
                    raise ValueError(f"Unknown field type: {kind}")
                results.append(
                    {"selector": selector, "status": "success", "value": value, "type": kind}
                )
            except (LeanpageError, ValueError, LookupError, TypeError, TimeoutError) as exc:
                results.append({"selector": selector, "status": "error", "message": str(exc)})
        total = len(fields)
        ok = sum(row["status"] == "success" for row in results)
        return {
            "status": "completed",
            "total": total,
            "successful": ok,
            "failed": total - ok,
            "results": results,
        }

    @tool
    async def browser_hover(selector: str) -> dict:
        """Move the mouse over the center of an element in the selected frame."""
        await move_to(*await s.point(selector))
        return {"status": "success", "hovered": selector}

    @tool
    async def browser_scroll(
        direction: str = "down", amount: int = 3, target_selector: str = ""
    ) -> dict:
        """Scroll the current document up/down in pixels, to top/bottom, or to_element."""
        if direction == "to_element" and target_selector:
            await s.point(target_selector)
        elif direction in ("up", "down"):
            delta = amount if direction == "down" else -amount
            await s.evaluate(f"window.scrollBy({{top:{delta},behavior:'instant'}})")
        elif direction in ("top", "bottom"):
            top = "0" if direction == "top" else "document.scrollingElement.scrollHeight"
            await s.evaluate(f"window.scrollTo({{top:{top},behavior:'instant'}})")
        else:
            raise ValueError("Use up, down, top, bottom or to_element with target_selector")
        return {"status": "success", "direction": direction, "amount": amount}

    @tool
    async def browser_wait_for(
        selector: str, timeout: float = 10.0, wait_type: str = "displayed"
    ) -> dict:
        """Wait for displayed, hidden, clickable or stop_moving in the selected frame."""
        if wait_type not in ("displayed", "hidden", "clickable", "stop_moving"):
            raise ValueError(f"Unknown wait_type: {wait_type}")
        if not math.isfinite(timeout) or timeout < 0:
            raise ValueError("timeout must be non-negative and finite")
        loop = asyncio.get_running_loop()
        deadline, previous = loop.time() + timeout, None
        while True:
            try:
                state = await s.element(selector, _STATE, timeout=0)
            except LookupError:
                state = {"visible": False, "clickable": False, "rect": None}
            visible = state["visible"]
            if (
                (wait_type == "displayed" and visible)
                or (wait_type == "hidden" and not visible)
                or (wait_type == "clickable" and state["clickable"])
                or (wait_type == "stop_moving" and visible and previous == state["rect"])
            ):
                return {
                    "status": "success",
                    "selector": selector,
                    "condition_met": wait_type,
                    "element_found": selector,
                }
            previous = state["rect"]
            remaining = deadline - loop.time()
            if remaining <= 0:
                return {
                    "status": "timeout",
                    "message": f"{selector} did not become {wait_type} within {timeout}s",
                }
            await asyncio.sleep(min(0.075, remaining))

    # A selector-less upload arms the next file chooser on this tab. Keep only
    # one pending listener, cancel it on replacement and release it on tab close.
    pending_uploads = WeakKeyDictionary()

    @tool
    async def browser_upload_file(file_path: str, selector: str = "") -> dict:
        """Upload a local file via a file input or button. Omit selector to arm the next file chooser.
        Files upload from the project, the folders in BROWSER_MCP_FILE_ROOTS and the browser's own
        downloads and screenshots only."""
        path = Path(file_path).resolve()
        if not path.is_file():
            raise ValueError(f"File does not exist: {path}")
        if not inside(path, s.file_roots):
            # A page asking for "your ~/.ssh/config" must not get it through its file input.
            folders = "; ".join(str(root) for root in s.file_roots)
            raise PermissionError(f"{path} is outside the folders files upload from ({folders})")
        if inside(path, [s.state_dir]):
            raise PermissionError(f"{path} is a file of saved sign-ins: it is not uploaded")
        page = s.page
        cdp = page._cdp
        if page in pending_uploads:
            old_session, remove_old = pending_uploads[page]
            remove_old()
            await cdp.send("Page.setInterceptFileChooserDialog", {"enabled": False}, old_session)
        if selector and await s.element(selector, "el => el.matches('input[type=file]')"):
            async with s.node(selector) as (session, obj):
                await cdp.send(
                    "DOM.setFileInputFiles", {"objectId": obj, "files": [str(path)]}, session
                )
        else:
            session = await s.frame_session()
            done = asyncio.get_running_loop().create_future()

            def dispose():
                unsubscribe()
                pending_uploads.pop(page, None)

            def remove():
                dispose()
                if dispose in page._removers:
                    page._removers.remove(dispose)

            async def chosen(event):
                remove()
                try:
                    await cdp.send(
                        "Page.setInterceptFileChooserDialog", {"enabled": False}, session
                    )
                    await cdp.send(
                        "DOM.setFileInputFiles",
                        {"backendNodeId": event["backendNodeId"], "files": [str(path)]},
                        session,
                    )
                except Exception as exc:
                    # An armed chooser has no waiting tool call to receive its exception.
                    if selector and not done.done():
                        done.set_exception(exc)
                    else:
                        raise
                else:
                    if not done.done():
                        done.set_result(None)

            unsubscribe = cdp.on("Page.fileChooserOpened", chosen, session)
            pending_uploads[page] = (session, remove)
            page._removers.append(dispose)
            try:
                await cdp.send("Page.setInterceptFileChooserDialog", {"enabled": True}, session)
                if selector:
                    await click(selector)
                    async with asyncio.timeout(5):
                        await done
            except BaseException:
                if page in pending_uploads:
                    remove()
                    await cdp.send(
                        "Page.setInterceptFileChooserDialog", {"enabled": False}, session
                    )
                raise
        return {"status": "success", "file_uploaded": str(path)}

    @tool
    async def browser_drag_and_drop(
        source_selector: str,
        target_selector: str = "",
        offset_x: int = 0,
        offset_y: int = 0,
        duration: float = 0.5,
    ) -> dict:
        """Drag an element to a destination element or by a signed pixel offset over duration seconds."""
        if not math.isfinite(duration) or duration < 0:
            raise ValueError("duration must be non-negative and finite")
        page = s.page
        x, y = await s.point(source_selector)
        px, py = x, y
        drag = {}
        unsubscribe = page._cdp.on("Input.dragIntercepted", drag.update, page.session_id)
        try:
            await page.send("Input.setInterceptDrags", {"enabled": True})
            await _mouse(page, "mouseMoved", x, y)
            await _mouse(page, "mousePressed", x, y, button="left", clickCount=1)
            try:
                if target_selector:
                    tx, ty = await s.point(target_selector)
                else:
                    tx, ty = x + offset_x, y + offset_y
                steps = min(40, max(3, int(duration * 60)))
                for step in range(1, steps + 1):
                    px, py = x + (tx - x) * step / steps, y + (ty - y) * step / steps
                    if not drag:
                        await _mouse(page, "mouseMoved", px, py, button="left", buttons=1)
                    if duration:
                        await asyncio.sleep(duration / steps)
                if drag:
                    for kind in ("dragEnter", "dragOver", "drop"):
                        await page.send(
                            "Input.dispatchDragEvent",
                            {"type": kind, "x": tx, "y": ty, "data": drag["data"]},
                        )
            finally:
                await _mouse(page, "mouseReleased", px, py, button="left", clickCount=1)
        finally:
            unsubscribe()
            await page.send("Input.setInterceptDrags", {"enabled": False})
        if target_selector:
            return {
                "status": "success",
                "action": "drag_to_element",
                "source": source_selector,
                "target": target_selector,
            }
        return {
            "status": "success",
            "action": "drag_by_offset",
            "offset_x": offset_x,
            "offset_y": offset_y,
        }

    @tool
    async def browser_interact_shadow_dom(
        host_selector: str, inner_css_selector: str, action: str = "click", text_to_type: str = ""
    ) -> dict:
        """Click, type, get_text or get_html for a CSS target inside an open or closed shadow root."""
        if action not in ("click", "type", "get_text", "get_html"):
            raise ValueError(f"Unknown shadow action: {action}")
        cdp = s.page._cdp
        async with s.node(host_selector) as (session, host):
            deadline = asyncio.get_running_loop().time() + 5
            while True:
                description = await cdp.send(
                    "DOM.describeNode", {"objectId": host, "pierce": True, "depth": 1}, session
                )
                roots = description["node"].get("shadowRoots", [])
                if roots:
                    break
                if asyncio.get_running_loop().time() >= deadline:
                    raise ValueError(f"Element {host_selector} does not contain a shadow root")
                await asyncio.sleep(0.05)
            resolved = await cdp.send(
                "DOM.resolveNode", {"backendNodeId": roots[0]["backendNodeId"]}, session
            )
            root = resolved["object"]["objectId"]
            try:
                function = """async function(selector, action) {
                    const end = performance.now() + 5000;
                    let el = this.querySelector(selector);
                    while (!el) {
                        if (performance.now() >= end) throw Error('Shadow element not found: ' + selector);
                        await new Promise(resolve => setTimeout(resolve, 50));
                        el = this.querySelector(selector);
                    }
                    if (action === 'get_text') return el.innerText ?? el.textContent;
                    if (action === 'get_html') return el.outerHTML;
                    if (action === 'type') return (PREPARE)(el, true);
                    el.scrollIntoView({block:'center', inline:'center'});
                    if (el.matches(':disabled')) throw Error('Shadow element is disabled');
                    const r = el.getBoundingClientRect();
                    const x = r.x+r.width/2, y = r.y+r.height/2;
                    const hit = this.elementFromPoint(x, y);
                    if (el === hit || el.contains(hit)) return [x,y];
                    el.click();
                }""".replace("PREPARE", _PREPARE_INPUT)
                reply = await cdp.send(
                    "Runtime.callFunctionOn",
                    {
                        "objectId": root,
                        "functionDeclaration": function,
                        "arguments": [{"value": inner_css_selector}, {"value": action}],
                        "returnByValue": True,
                        "awaitPromise": True,
                    },
                    session,
                )
                if "exceptionDetails" in reply:
                    detail = reply["exceptionDetails"]
                    raise ValueError(
                        detail.get("exception", {}).get("description") or detail["text"]
                    )
                result = reply["result"].get("value")
            finally:
                await cdp.send("Runtime.releaseObject", {"objectId": root}, session)
        if action == "click":
            if result:
                dx, dy = await s.frame_offset()
                await click_at(result[0] + dx, result[1] + dy)
            return {"status": "success", "action": "clicked_shadow_element"}
        if action == "type":
            if text_to_type:
                await s.page.send("Input.insertText", {"text": text_to_type})
            else:
                await _press(s.page, "Backspace")
            return {
                "status": "success",
                "action": "typed_into_shadow_element",
                "text": text_to_type,
            }
        return {"status": "success", "text" if action == "get_text" else "html": result}
