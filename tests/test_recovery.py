import asyncio

from browser_mcp.session import Session


async def test_browser_crash_recovers_with_same_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("BROWSER_MCP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MCP_FILES_BASE_DIR", str(tmp_path))  # The fixture page's project.
    session = Session()
    fixture = tmp_path / "page.html"
    fixture.write_text("<title>Local fixture</title>", encoding="utf-8")
    try:
        initial = await session.initialize(headless=True, load_mode="eager")
        await session.navigate(fixture.as_uri())
        assert (await session.info())["title"] == "Local fixture"
        profile = session.browser.profile_path
        # Kill only the browser process owned by this fixture.
        session.browser._engine.process.kill()
        async with asyncio.timeout(10):
            while session.browser.browser_started:
                await asyncio.sleep(0.05)
        await session.ensure()
        assert session.browser._engine.process.pid != initial["pid"]
        assert session.browser.headless and session.wait_until == "domcontentloaded"
        assert await session.page.evaluate("location.href") == "about:blank"
        assert not profile.exists()
    finally:
        await session.close()
