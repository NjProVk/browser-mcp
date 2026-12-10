"""BrowserToolsServer entry point. Use stdio by default or --transport streamable-http."""

import argparse
import asyncio
from contextlib import asynccontextmanager
from functools import wraps

from browser_mcp import actions, control, files, inspection, site, state, traffic
from browser_mcp.session import Session
from mcp.server.fastmcp import FastMCP


@asynccontextmanager
async def lifespan(_server):
    session = Session()
    try:
        yield session
    finally:
        await session.close()


def create_server(host="127.0.0.1", port=8000):
    mcp = FastMCP(
        "BrowserToolsServer",
        host=host,
        port=port,
        lifespan=lifespan,
        streamable_http_path="/sse",
        json_response=True,
    )

    class CurrentSession:
        def __getattr__(self, key):
            return getattr(mcp.get_context().request_context.lifespan_context, key)

    session = CurrentSession()
    lifecycle = {"browser_init", "browser_close"}

    def dialog_safe(name, arguments):
        """Whether a call may run while a dialog is open: what answers it, and looking at
        the tabs or closing one."""
        return (
            name in lifecycle
            or name == "browser_dialog"
            or (name == "browser_tabs" and arguments.get("action", "list") in ("list", "close"))
        )

    def tabless(name, arguments):
        """Whether a call needs no live tab: it reads files, the capture, or pages through a
        hidden Chrome of its own (fetch, the site tools, extract when given an address)."""
        return (
            name in {
                "browser_check_changes",
                "browser_crawl_site",
                "browser_fetch_page",
                "browser_list_downloads",
                "browser_list_site_urls",
            }
            or (name == "browser_network" and arguments.get("action") in ("get", "clear"))
            or (name == "browser_extract_data" and bool(arguments.get("url")))
        )

    def tool(function):
        @wraps(function)
        async def dispatch(*args, **kwargs):
            name = function.__name__
            try:
                async with session.lock:
                    if tabless(name, kwargs):
                        return await function(*args, **kwargs)
                    if name not in lifecycle:
                        await session.ensure()
                    if dialog_safe(name, kwargs):
                        return await function(*args, **kwargs)
                    event = session.active_dialog
                    if event.is_set():
                        raise ValueError("A dialog is open. Use browser_dialog to continue.")
                    # A page can reach a local file on its own (a popup, a frame, a script), which
                    # navigate() never sees: checked before the tool reads anything, and again
                    # before its answer goes out.
                    await session.check_files()
                    # A synchronous prompt pauses even Runtime.evaluate and mouse release.
                    # Yield control to the client so it can inspect and answer the dialog.
                    command = asyncio.create_task(function(*args, **kwargs))
                    opened = asyncio.create_task(event.wait())
                    try:
                        await asyncio.wait((command, opened), return_when=asyncio.FIRST_COMPLETED)
                        if command.done():
                            result = await command
                            await session.check_files()
                            return result
                        return {
                            "status": "dialog",
                            "message": "Use browser_dialog to continue.",
                        }
                    finally:
                        for task in (command, opened):
                            task.cancel()
                        await asyncio.gather(command, opened, return_exceptions=True)
            except Exception as exc:
                if function.__annotations__.get("return") is str:
                    raise
                return {"error": str(exc) or type(exc).__name__}

        mcp.tool()(dispatch)
        return function

    for module in (control, actions, inspection, traffic, files, site, state):
        module.register(tool, session)
    return mcp


def main(default_transport="stdio"):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--transport", choices=["stdio", "streamable-http"], default=default_transport
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    create_server(args.host, args.port).run(transport=args.transport)


if __name__ == "__main__":
    main()
