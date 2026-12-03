import asyncio
from dataclasses import replace

import pytest

from easybrowser import AsyncBrowserPool, Browser, Fingerprint

pytestmark = pytest.mark.browser

PAGE_SNAPSHOT = """() => {
 const n=navigator, gl=document.createElement('canvas').getContext('webgl');
 const ext=gl?.getExtension('WEBGL_debug_renderer_info');
 return {cpu:n.hardwareConcurrency,memory:n.deviceMemory,language:n.language,
 languages:[...n.languages],ua:n.userAgent,platform:n.platform,
 locale:Intl.NumberFormat().resolvedOptions().locale,
 zone:Intl.DateTimeFormat().resolvedOptions().timeZone,
 gpu:ext?[gl.getParameter(ext.UNMASKED_VENDOR_WEBGL),gl.getParameter(ext.UNMASKED_RENDERER_WEBGL)]:null};
}"""

GET_WORKER = """async (url, options) => await new Promise((resolve,reject) => {
 const worker=new Worker(url,options);
 const timer=setTimeout(()=>{worker.terminate();reject(new Error('Worker timeout'))},5000);
 worker.onmessage=e=>{clearTimeout(timer);worker.terminate();resolve(e.data)};
 worker.onerror=e=>{clearTimeout(timer);worker.terminate();reject(new Error(e.message))};
})"""

GET_FRAMES = """async () => {
 const deadline=performance.now()+5000;
 while(Object.keys(frameSnapshots).length<2) {
   if(performance.now()>deadline) throw new Error('Frame snapshot timeout');
   await new Promise(resolve=>setTimeout(resolve,20));
 }
 return frameSnapshots;
}"""


@pytest.mark.parametrize("privacy", [True, "extended"])
def test_cross_site_frames_and_their_workers_match_before_page_scripts(site, chromium, privacy):
    with Browser(privacy=privacy, seed=42, executable=chromium) as browser:
        with browser.open(site[0] + "/frame-parent") as page:
            expected = page.call(PAGE_SNAPSHOT)
            for value in page.call(GET_FRAMES).values():
                assert value["frame"] == expected, value
                assert value["worker"] == expected, value
            assert browser.worker_errors == ()
            # A second navigation must reinitialize new frame processes too.
            page.goto(site[0] + "/frame-parent")
            for value in page.call(GET_FRAMES).values():
                assert value["frame"] == expected
                assert value["worker"] == expected
            assert browser.worker_errors == ()
        registry = browser._async._engine.workers
        assert registry._pages == {}
        # Service workers can outlive tabs; frame/dedicated-worker sessions cannot.
        assert all(state[2] is None for state in registry._sessions.values())


def test_worker_classic_module_nested_shared_and_service(site, chromium):
    url, _ = site
    with Browser(privacy=True, seed=42, executable=chromium) as browser:
        with browser.open(url) as page:
            expected = page.call(PAGE_SNAPSHOT)
            assert expected["languages"] == ["en-US", "en"]
            for path, options in (("/worker.js", {}), ("/module-worker.js", {"type": "module"})):
                assert page.call(GET_WORKER, url + path, options) == expected
            nested = page.call(
                """async url => {
              const source = `const child=new Worker(${JSON.stringify(url)});
                child.onmessage=e=>{child.terminate();postMessage(e.data)};`;
              const objectURL=URL.createObjectURL(new Blob([source],{type:'text/javascript'}));
              try{return await (GET_WORKER)(objectURL,{})} finally{URL.revokeObjectURL(objectURL)}
            }""".replace("GET_WORKER", GET_WORKER),
                url + "/worker.js",
            )
            assert nested == expected
            shared = page.call(
                """async url => await new Promise((resolve,reject) => {
              const worker=new SharedWorker(url);
              const timer=setTimeout(()=>{
                worker.port.close();reject(new Error('Shared timeout'))},5000);
              worker.port.onmessage=e=>{clearTimeout(timer);worker.port.close();resolve(e.data)};
              worker.port.start();
            })""",
                url + "/shared-worker.js",
            )
            assert shared == expected
            service = page.call(
                """async url => {
              const registration=await navigator.serviceWorker.register(url);
              await navigator.serviceWorker.ready;
              try{return await new Promise((resolve,reject)=>{
                const timer=setTimeout(()=>reject(new Error('Service timeout')),5000);
                navigator.serviceWorker.addEventListener('message', e=>{
                  clearTimeout(timer);resolve(e.data);
                },{once:true});
                registration.active.postMessage('collect');
              })}finally{await registration.unregister()}
            }""",
                url + "/service-worker.js",
            )
            assert service == expected
            assert browser.worker_errors == ()


async def test_pool_workers_do_not_cross_profiles(site, chromium):
    async with AsyncBrowserPool(processes=1, max_pages=2, executable=chromium) as pool:
        first = pool.session(fingerprint=Fingerprint(locale="en-GB", hardware_concurrency=4))
        second = pool.session(
            fingerprint=replace(
                Fingerprint(),
                hardware_concurrency=12,
                device_memory=16,
                locale="fr-FR",
                timezone="Asia/Tokyo",
            )
        )

        async def collect(browser):
            async with await browser.open(site[0] + "/frame-parent") as page:
                expected = await page.call(PAGE_SNAPSHOT)
                actual = await page.call(GET_WORKER, site[0] + "/worker.js", {})
                assert actual == expected
                for value in (await page.call(GET_FRAMES)).values():
                    assert value["frame"] == expected
                    assert value["worker"] == expected
                assert browser.worker_errors == ()
                return actual

        a, b = await asyncio.gather(collect(first), collect(second))
        assert a["cpu"] == 4 and b["cpu"] == 12
        assert a["memory"] == 8 and b["memory"] == 16
