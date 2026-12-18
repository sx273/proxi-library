"""Offline HTTP smoke and one-versus-two album scheduler benchmark."""

import asyncio
import importlib.metadata
import json
import os
import statistics
import time

import httpx
import uvicorn

from app import main
from app.services import download_limits


async def wait_ready(client):
    for _ in range(100):
        try:
            if (await client.get("/api/jobs")).is_success:
                return
        except httpx.ConnectError:
            pass
        await asyncio.sleep(.02)
    raise RuntimeError("HTTP smoke did not start")


async def fixture_download(job, candidate, _control):
    async with download_limits.provider_slot("amazon"):
        await asyncio.sleep(.055)
    await download_limits.validate(time.sleep, .045)
    for track in job["tracks"].values():
        track["phase"] = "complete"
    job["status"] = "complete"


def submit(job_id, tracks):
    job = {"id": job_id, "status": "queued", "format": "flac", "selection": job_id,
           "tracks": {str(n): {"phase": "queued"} for n in range(1, tracks + 1)}, "files": [], "logs": []}
    main._download_queue().submit(job, {"preview": {"title": "Synthetic album"}}, {}, job_id)
    main._queue_wakeup.set()


async def benchmark():
    samples = {}
    queue = main._download_queue()
    for concurrency in (1, 2):
        os.environ["PROXI_DOWNLOAD_ALBUMS"] = str(concurrency)
        results = []
        for iteration in range(12):
            ids = [f"bench-{concurrency}-{iteration}-{n}" for n in range(2)]
            start = time.perf_counter()
            for job_id in ids:
                submit(job_id, 10)
            while not all(queue.get(job_id)[0]["status"] == "complete" for job_id in ids):
                await asyncio.sleep(.003)
            results.append((time.perf_counter() - start) * 1000)
            for job_id in ids:
                queue.remove(job_id)
        samples[concurrency] = {"median_ms": round(statistics.median(results), 2),
                                "p95_ms": round(sorted(results)[-1], 2)}
    print(json.dumps({"fixture": "55 ms transfer and 45 ms validation per album", "tracks_per_album": 10,
                      "albums_per_run": 2, "runs_per_config": 12, "results": samples}))


async def browser_smoke():
    from playwright.async_api import async_playwright

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(args=["--no-sandbox"])
        try:
            pages = [await browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True)
                     for _ in range(2)]
            await pages[1].add_init_script("window.EventSource = undefined")
            for page in pages:
                await page.route("**/api/store/**", lambda route: route.fulfill(json={}))
                await page.route("**/api/access", lambda route: route.fulfill(json={}))
                await page.goto("http://127.0.0.1:16067/#downloads")
                await page.locator('[data-job="smoke"]').wait_for(state="attached")
            submit("browser-sync", 2)
            for page in pages:
                await page.locator('[data-job="browser-sync"][data-finished]').wait_for(state="attached")
            await pages[0].reload()
            await pages[0].locator('[data-job="browser-sync"][data-finished]').wait_for(state="attached")
        finally:
            await browser.close()
    print("Chromium mobile emulato: SSE, fallback polling e riapertura superati.")


async def run():
    assert importlib.metadata.version("mornye") == "2.3.6"
    main._ensure_storage()
    main.app.router.on_startup.remove(main._startup_checks)
    main._run_download_serial = fixture_download
    server = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=16067, log_level="warning"))
    task = asyncio.create_task(server.serve())
    try:
        async with httpx.AsyncClient(base_url="http://127.0.0.1:16067") as client:
            await wait_ready(client)
            html = await client.get("/")
            assert html.is_success and "storageDefault" in html.text
            assert (await client.get("/static/app.js")).is_success
            assert (await client.get("/api/library/storages")).json()["storages"][0]["online"]
            async with client.stream("GET", "/api/jobs/events") as stream:
                assert stream.headers["content-type"].startswith("text/event-stream")
                lines = stream.aiter_lines()
                assert (await anext(lines)).startswith("id: ")
                first = json.loads((await anext(lines)).removeprefix("data: "))
                assert first["jobs"] == []
                submit("smoke", 3)
                async with asyncio.timeout(4):
                    async for line in lines:
                        if line.startswith("data: "):
                            current = json.loads(line.removeprefix("data: "))
                            if current["jobs"][0]["status"] == "complete":
                                assert current["revision"] > first["revision"]
                                break
                assert (await client.get("/api/jobs/smoke")).json()["summary"]["published"] == 3
            print("Smoke HTTP, storage, snapshot, SSE e revisione superati. Mornye 2.3.6.")
            await benchmark()
            await browser_smoke()
    finally:
        server.should_exit = True
        await task


if __name__ == "__main__":
    asyncio.run(run())
