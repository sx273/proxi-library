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
            assert not await page.locator("#profileIntro").is_visible()
            intro = page.locator("#profileIntro")
            await intro.wait_for()
            assert await page.locator("#splashOverlay").count() == 0
            await page.locator("#profileIntroName").fill("<Marta>")
            await page.set_viewport_size({"width": 390, "height": 460})
            await intro.get_by_role("button", name="Continua").click()
            await intro.wait_for(state="hidden")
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
