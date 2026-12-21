"""Chromium emulation of first paint, local profile and installation UI."""

import asyncio
import json
import struct
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from playwright import async_api

STATIC = Path(__file__).resolve().parents[1] / "app" / "static"


class FixtureServer(SimpleHTTPRequestHandler):
    def translate_path(self, path):
        if path.split("?")[0] == "/":
            path = "/static/index.html"
        return super().translate_path(path.removeprefix("/static"))

    def log_message(self, *_):
        pass


def test_pwa_profile_and_cold_splash():
    manifest = json.loads((STATIC / "manifest.webmanifest").read_text())
    for icon in manifest["icons"]:
        data = (STATIC / Path(icon["src"]).name).read_bytes()
        width, height = struct.unpack(">II", data[16:24])
        assert icon["sizes"] == f"{width}x{height}"
    assert {(i["sizes"], i.get("purpose", "any")) for i in manifest["icons"]} >= {
        ("192x192", "any"), ("512x512", "any"), ("512x512", "maskable"),
    }

    async def run(origin):
        async with async_api.async_playwright() as pw:
            browser = await pw.chromium.launch(args=["--no-sandbox"])
            context = await browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True,
                                                has_touch=True, color_scheme="dark")
            page = await context.new_page()
            page.set_default_timeout(6500)
            css_requested, release_css = asyncio.Event(), asyncio.Event()
            subscriptions = []

            async def routes(route):
                url = route.request.url
                if not url.startswith(origin):
                    return await route.abort()
                if "/static/styles.css?" in url:
                    css_requested.set()
                    await release_css.wait()
                if url.startswith(origin + "/api/"):
                    payload = {"ready": True, "items": [], "downloads": [], "sources": [], "results": [],
                               "service": "proxi-mornye", "music_folder": "", "music_root": "/music",
                               "music_directory": "/music"}
                    if url.endswith("/api/notifications/config"):
                        payload = {"origin": origin, "public_key": "AQID"}
                    if url.endswith("/api/notifications/subscription"):
                        subscriptions.append(route.request.post_data_json)
                        return await route.fulfill(status=204)
                    if url.endswith("/api/recent"):
                        payload["downloads"] = [{"title": "Album", "artist": "Artist", "files": [],
                                                 "created_at": 1, "requester_name": "<Marta>"}]
                    return await route.fulfill(json=payload)
                return await route.continue_()

            await context.route("**/*", routes)
            navigation = asyncio.create_task(page.goto(origin, wait_until="domcontentloaded"))
            try:
                await asyncio.wait_for(css_requested.wait(), 4)
                await page.wait_for_function("document.querySelector('.dock') !== null", timeout=3500)
                assert await page.evaluate("""() => {
                    const overlay = document.querySelector('#splashOverlay');
                    const rect = overlay.getBoundingClientRect();
                    return getComputedStyle(overlay).backgroundColor === "rgb(0, 0, 0)" &&
                        rect.width === innerWidth && rect.height === innerHeight &&
                        getComputedStyle(document.querySelector('.dock')).opacity === "0";
                }""")
                assert not await page.locator("#profileIntro").is_visible()
            finally:
                release_css.set()
            await navigation
            await page.wait_for_function("document.querySelector('#splashOverlay.is-leaving') !== null", timeout=6500)
            intro = page.locator("#profileIntro")
            await intro.wait_for()
            assert await intro.evaluate("n => getComputedStyle(n).backgroundColor") == "rgb(255, 255, 255)"
            assert await page.locator(".dock").is_hidden()
            assert await page.locator("#profileIntroForm").is_hidden()
            await page.locator("#splashOverlay").wait_for(state="detached")
            letters = page.locator("#profileIntroTitle span")
            assert await letters.count() == 13
            assert await page.locator("#profileIntroTitle").text_content() == "Come ti chiami?"
            await page.wait_for_function("getComputedStyle(document.querySelector('#profileIntroTitle span')).opacity === '1'")
            assert await letters.last.evaluate("n => getComputedStyle(n).opacity") == "0"
            assert await page.locator("#profileIntroForm").is_hidden()
            assert await page.evaluate("document.activeElement.tagName !== 'INPUT'")
            await page.locator("#profileIntroForm").wait_for()
            assert await letters.last.evaluate("n => getComputedStyle(n).opacity") == "1"
            await page.locator("#profileIntroName").fill("<Marta>")
            await page.set_viewport_size({"width": 390, "height": 460})
            await intro.get_by_role("button", name="Continua").click()
            await page.locator("body.revealing-store").wait_for()
            await intro.wait_for(state="hidden")
            assert await page.evaluate("""() => {
                const row = document.createElement('article');
                const job = { id: 'retry', kind: 'album', title: 'Album', artist: 'Artist', status: 'downloading',
                  tracks: {1: {title: 'A', phase: 'transferred'}, 2: {title: 'B', phase: 'queued'}} };
                const value = () => row.querySelector('.album-progress progress').getAttribute('value');
                renderActiveJob(row, job);
                if (value() !== '50') return false;
                job.tracks[1] = {title: 'A', phase: 'queued', transferred: true};
                renderActiveJob(row, job);
                if (value() !== '0') return false;
                job.tracks[1].phase = 'complete';
                job.tracks[2].phase = 'publishing';
                renderActiveJob(row, job);
                return value() === null;
            }""")
            initial = await page.evaluate("({ ...deviceProfile })")
            assert initial["name"] == "<Marta>"
            await page.get_by_text("Scaricato da <Marta>", exact=True).wait_for(state="attached")
            assert await page.evaluate("navigator.serviceWorker.ready.then(r => Boolean(r.active))")
            cdp = await context.new_cdp_session(page)
            assert (await cdp.send("Page.getInstallabilityErrors"))["installabilityErrors"] == []
            await page.evaluate("""() => {
                settingsDialog.showModal();
                const event = new Event("beforeinstallprompt", { cancelable: true });
                event.prompt = async () => { window.promptInvoked = true; };
                window.dispatchEvent(event);
            }""")
            await page.locator("#installApp").click()
            assert await page.evaluate("window.promptInvoked")
            await page.evaluate("""() => {
                window.dispatchEvent(new Event("appinstalled"));
                window.dispatchEvent(new Event("beforeinstallprompt", { cancelable: true }));
            }""")
            assert await page.locator("#installApp").is_hidden()
            await page.evaluate("""async () => {
                Object.defineProperty(Notification, "permission", {value: "default", configurable: true});
                const worker = await navigator.serviceWorker.ready;
                worker.pushManager.getSubscription = async () => null;
                worker.pushManager.subscribe = async options => {
                    window.pushFromGesture = navigator.userActivation.isActive && options.userVisibleOnly;
                    Object.defineProperty(Notification, "permission", {value: "granted", configurable: true});
                    return { toJSON: () => ({ endpoint: "https://fcm.googleapis.com/fcm/send/fixture",
                                            keys: {auth: "fixture", p256dh: "fixture"} }) };
                };
                await prepareNotifications();
            }""")
            assert await page.locator("#pushEnable").is_enabled(), await page.locator("#pushStatus").inner_text()
            await page.locator("#pushEnable").click()
            await page.get_by_text("Preferenze salvate.").wait_for()
            assert await page.evaluate("window.pushFromGesture")
            assert subscriptions and subscriptions[0]["downloads"]
            assert await page.evaluate("Notification.permission") == "granted"
            await page.locator("#profileSettingsName").fill("Marta nuova")
            await page.locator("#profileSaveName").click()
            assert (await page.evaluate("deviceProfile.deviceId")) == initial["deviceId"]
            await page.emulate_media(reduced_motion="reduce")
            await page.reload()
            assert not await intro.is_visible()
            assert await page.evaluate("deviceProfile.name") == "Marta nuova"
            assert await page.evaluate("deviceProfile.deviceId") == initial["deviceId"]
            await page.evaluate("localStorage.removeItem('proxi-device-profile')")
            await page.reload()
            await intro.get_by_role("button", name="Salta").click()
            await page.reload()
            assert not await intro.is_visible()
            assert await page.evaluate("deviceProfile.introduced && deviceProfile.name === ''")
            fallback = await context.new_page()
            await fallback.route("**/static/app.js?*", lambda route: route.abort())
            await fallback.clock.install()
            await fallback.goto(origin)
            await fallback.clock.fast_forward(12500)
            assert await fallback.locator("#splashOverlay").count() == 0
            assert await fallback.locator(".dock").evaluate("(node) => getComputedStyle(node).opacity") == "1"
            await browser.close()

    with ThreadingHTTPServer(("127.0.0.1", 0), partial(FixtureServer, directory=STATIC)) as server:
        server.daemon_threads = True
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            asyncio.run(run(f"http://127.0.0.1:{server.server_port}"))
        finally:
            server.shutdown()
            thread.join()


def test_startup_sound_first_tap_and_persistent_setting():
    async def run(origin):
        async with async_api.async_playwright() as pw:
            browser = await pw.chromium.launch(args=["--no-sandbox"])
            context = await browser.new_context(**pw.devices["iPhone 13"], reduced_motion="reduce")
            page = await context.new_page()
            page_errors = []
            page.on("pageerror", page_errors.append)
            settings_ready = asyncio.Event()
            settings = {
                "service": "proxi-mornye", "music_folder": "", "music_root": "/music",
                "music_directory": "/music", "storage": "music",
                "startup_sound": True, "startup_sound_available": True,
            }

            async def routes(route):
                url = route.request.url
                if not url.startswith(origin):
                    return await route.abort()
                if url == origin + "/api/settings":
                    await settings_ready.wait()
                    if route.request.method == "PUT":
                        settings.update(route.request.post_data_json)
                    return await route.fulfill(json=settings)
                if url.startswith(origin + "/api/"):
                    return await route.fulfill(json={"ready": True, "items": [], "downloads": [],
                                                     "sources": [], "results": []})
                return await route.continue_()

            await context.route("**/*", routes)
            await context.add_init_script("""(() => {
                window.startupAttempts = [];
                const NativeAudio = window.Audio;
                window.Audio = function () {
                    const audio = new NativeAudio();
                    const play = audio.play.bind(audio);
                    audio.play = () => {
                        const active = navigator.userActivation.isActive;
                        const src = new URL(audio.src);
                        startupAttempts.push({ src: src.pathname + src.search, active });
                        return active ? play() :
                            Promise.reject(new DOMException('Gesture required', 'NotAllowedError'));
                    };
                    return audio;
                };
            })()""")
            await page.goto(origin)
            await page.locator("#profileIntroForm").wait_for()
            await page.wait_for_function("startupAttempts.length === 1")
            assert not settings_ready.is_set()
            assert await page.evaluate("startupAttempts") == [{"src": "/static/startup.mp3?v=1", "active": False}]
            await page.locator("#profileIntroName").tap()
            await page.wait_for_function("startupAudio.currentTime > 0")
            assert await page.evaluate("startupAttempts.map(attempt => attempt.active)") == [False, True]
            assert 3 < await page.evaluate("startupAudio.duration") < 5
            settings_ready.set()
            await page.locator("#profileSkip").tap()
            await page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
            assert await page.evaluate("startupAttempts.length") == 2
            await page.reload()
            await page.locator("#settingsOpen").tap()
            toggle = page.get_by_role("checkbox", name="Suono di apertura")
            assert await toggle.is_checked()
            assert await page.evaluate("startupAttempts.length") == 0
            await toggle.uncheck()
            await page.locator("#settingsForm button[type=submit]").tap()
            await page.locator("#settingsDialog").wait_for(state="hidden")
            assert settings["startup_sound"] is False

            fresh = await context.new_page()
            await fresh.goto(origin)
            await fresh.locator("#settingsOpen").tap()
            assert not await fresh.get_by_role("checkbox", name="Suono di apertura").is_checked()
            assert await fresh.evaluate("startupAttempts.length") == 0
            settings.update(startup_sound=True, startup_sound_available=False)
            await fresh.reload()
            await fresh.locator("#settingsOpen").tap()
            assert await fresh.get_by_role("checkbox", name="Suono di apertura").is_checked()
            assert await fresh.evaluate("startupAttempts.length") == 0
            settings["startup_sound_available"] = True
            late = await context.new_page()
            await late.clock.install()
            await late.goto(origin)
            await late.wait_for_function("startupAttempts.length === 1")
            await late.clock.fast_forward(2600)
            await late.locator("#settingsOpen").tap()
            assert await late.evaluate("startupAttempts.length") == 1
            assert await late.evaluate("startupAudio.paused && startupAudio.preload === 'auto'")
            assert not page_errors
            await browser.close()

    with ThreadingHTTPServer(("127.0.0.1", 0), partial(FixtureServer, directory=STATIC)) as server:
        server.daemon_threads = True
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            asyncio.run(run(f"http://127.0.0.1:{server.server_port}"))
        finally:
            server.shutdown()
            thread.join()
