import asyncio
import json


def register(tool, s):
    @tool
    async def browser_init(
        proxy_string: str = "",
        headless: bool = False,
        timeout: int = 15,
        extensions_paths: str = "",
        load_mode: str = "normal",
        load_filter: str = "",
        humanize: bool = False,
    ) -> dict:
        """Start a fresh browser. Supply comma-separated extension directories or URL block patterns.
        Load modes: normal (load), eager (DOMContentLoaded), settled (parsed, then no change in
        the document for half a second: pages a script builds), none (commit). humanize: a
        person's mouse paths and typing rhythm (slower).
        """
        return await s.initialize(
            proxy_string, headless, timeout, extensions_paths, load_mode, load_filter, humanize
        )

    @tool
    async def browser_close() -> dict:
        """Close the browser and release its processes and temporary profile."""
        s.settings.clear()
        if s.browser is None:
            return {"status": "info", "message": "Browser was already closed."}
        await s.close()
        return {"status": "success", "message": "Browser closed and resources freed."}

    @tool
    async def browser_navigate(
        url: str,
        use_network: bool = False,
        single_domain: bool = False,
        include_js: bool = False,
        include_css: bool = False,
        ignore_extensions: str = "",
        network_idle_timeout: float = 3.0,
    ) -> dict:
        """Navigate the active tab. Optionally start network capture before the first request.
        Local files (file://) open only from the project folder and the browser's own downloads
        and screenshots; folders are not listed."""
        if use_network:
            s.traffic.start(
                s.page,
                clear=True,
                single_domain=single_domain,
                include_js=include_js,
                include_css=include_css,
                ignore_extensions=ignore_extensions,
            )
        await s.navigate(url)
        info = await s.info()
        reply = {
            "status": "success",
            "current_url": info["url"],
            "title": info["title"],
            "hint": "Use browser_outline or browser_find_elements to find controls.",
        }
        if use_network:
            await s.traffic.wait_quiet(network_idle_timeout)
            reply["network"] = s.traffic.list_requests(info["url"])
        return reply

    @tool
    async def browser_page_history(action: str = "refresh") -> dict:
        """Go back or forward, refresh the current page, or stop loading."""
        s.frame_path.clear()
        page = s.page
        if action == "stop":
            await page.send("Page.stopLoading")
        elif action == "refresh":
            async with page.expect_navigation(wait_until=s.wait_until):
                await page.send("Page.reload")
        elif action in ("back", "forward"):
            history = await page.send("Page.getNavigationHistory")
            index = history["currentIndex"] + (-1 if action == "back" else 1)
            if 0 <= index < len(history["entries"]):
                async with page.expect_navigation(wait_until=s.wait_until):
                    await page.send(
                        "Page.navigateToHistoryEntry", {"entryId": history["entries"][index]["id"]}
                    )
        else:
            raise ValueError("action must be back, forward, refresh or stop")
        info = await s.info()
        return {
            "status": "success",
            "action": action,
            "current_url": info["url"],
            "title": info["title"],
        }

    @tool
    async def browser_tabs(action: str = "list", tab_id: str = "", url: str = "") -> dict:
        """Tabs. list: the open tabs and their IDs. new: open and select one, at url if
        given. switch: select tab_id, restoring its frame. close: tab_id, or the active tab."""
        if action == "list":
            tabs = [
                {"tab_id": t["targetId"], "title": t["title"], "url": t["url"]}
                for t in await s.targets()
            ]
            return {
                "status": "success",
                "current_tab_id": s.active,
                "total_tabs": len(tabs),
                "tabs": tabs,
            }
        if action == "new":
            page = await s.browser.new_page()
            await s.use(page)
            if url:
                await s.navigate(url)
            return {"status": "success", "tab_id": s.active, **await s.info()}
        if action == "switch":
            if not tab_id:
                raise ValueError("action=switch needs tab_id: action=list gives the IDs")
            await s.switch(tab_id)
            info = await s.page.evaluate("({current_url:location.href,title:document.title})")
            return {"status": "success", "message": f"Switched to tab {tab_id}", **info}
        if action == "close":
            target = tab_id or s.active
            if target not in {t["targetId"] for t in await s.targets()}:
                raise ValueError(f"Tab not found: {target}")
            tab = s.tabs.pop(target, None)
            if tab:
                tab.dispose()
                await tab.page.close()
            else:
                await s.browser._cdp.send("Target.closeTarget", {"targetId": target})
            if target == s.active:
                s.traffic.reset()
            return {"status": "success", "message": "Tab closed successfully."}
        raise ValueError("action must be list, new, switch or close")

    @tool
    async def browser_frames(
        action: str = "list",
        frame_selector: str = "",
        frame_path: list[str | int] | None = None,
        max_depth: int = 4,
        limit: int = 60,
    ) -> dict:
        """Nested frames. list: frames with one-based absolute paths, cross-origin ones
        included. switch: select a child frame by name, id or selector, an absolute
        frame_path, 'parent', or '' for the top document."""
        if action == "list":
            return {"status": "success", **await s.tab.frames.list(max_depth, limit)}
        if action == "switch":
            await s.tab.frames.switch(frame_selector, frame_path)
            return {"status": "success", **await s.describe()}
        raise ValueError("action must be list or switch")

    @tool
    async def browser_execute_js(js_code: str) -> dict:
        """Run a JS expression or function body in the selected document's main world."""
        code = js_code.strip()
        # Parse as an expression first. Only syntax errors during parsing select body mode:
        # runtime errors must never cause a side effect to execute twice.
        wrapper = """(async src => {
            const AsyncFunction = (async function(){}).constructor;
            let run, body = 'return ('+src.replace(/;\\s*$/, '')+'\\n);';
            try { run = new AsyncFunction(body); }
            catch (e) {
                if (!(e instanceof SyntaxError)) throw e;
                body = src; run = new AsyncFunction(body);
            }
            const result = await run.call(window);
            return {result:result ?? 'undefined', executed_code:body};
        })"""
        return {"status": "success", **await s.evaluate(f"({wrapper})({json.dumps(code)})")}

    @tool
    async def browser_dialog(
        action: str = "status", text: str = "", policy: str = "manual", timeout: float = 3.0
    ) -> dict:
        """A JavaScript alert, confirm or prompt. status: read it without closing it. accept
        or dismiss: answer it (text fills a prompt), waiting up to timeout seconds for one to
        open. policy: how the tab answers later dialogs: manual, accept or dismiss."""
        tab = s.tab
        if action == "status":
            if tab.dialog:
                return {"status": "success", "open": True, "text": tab.dialog[1]["message"]}
            return {"status": "success", "open": False}
        if action in ("accept", "dismiss"):
            if not tab.dialog:
                try:
                    await asyncio.wait_for(tab.dialog_open.wait(), timeout)
                except TimeoutError:
                    return {"status": "info", "message": "No alert appeared within timeout."}
            shown = await tab.handle(action == "accept", text)
            return {
                "status": "success",
                "alert_text": shown,
                "action_taken": "accepted" if action == "accept" else "dismissed",
            }
        if action == "policy":
            if policy not in {"manual", "accept", "dismiss"}:
                raise ValueError("policy must be manual, accept or dismiss")
            tab.policy = policy
            if tab.dialog and policy != "manual":
                await tab.handle(policy == "accept")
            return {"status": "success", "policy": policy, "tab_id": s.active}
        raise ValueError("action must be status, accept, dismiss or policy")

    @tool
    async def browser_console_logs(action: str = "get") -> dict:
        """Start console capture, get and drain the captured messages, or clear the buffer."""
        if action not in ("start", "clear", "get"):
            raise ValueError("action must be start, clear or get")
        await s.tab.enable_logs()
        if action == "get":
            logs = list(s.tab.logs)
            s.tab.logs.clear()
            return {"status": "success", "count": len(logs), "logs": logs}
        if action == "clear":
            s.tab.logs.clear()
        return {
            "status": "success",
            "message": "Console monitoring started."
            if action == "start"
            else "Console logs cleared.",
        }
