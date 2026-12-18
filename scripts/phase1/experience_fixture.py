"""Offline Chromium smoke for Download, Web Push and Artist Follow."""

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone
from ipaddress import ip_address

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

import httpx
import uvicorn
from playwright.async_api import async_playwright, expect

from app import main
from app.services import artist_follow, notifications

ORIGIN = "https://127.0.0.1:16067"
ARTIST = {"name": "Artista fixture", "catalog": "deezer", "id": "41", "picture_url": ""}
ALBUM = {"kind": "album", "title": "Nuova uscita", "artist": ARTIST["name"], "album": "Nuova uscita",
         "url": "https://www.deezer.com/album/42", "artwork_url": "", "release_date": artist_follow.day(time.time()),
         "release_type": "album"}
PREVIEW = {"id": "preview", "title": ALBUM["title"], "artist": ARTIST["name"], "album": ALBUM["title"],
           "tracks": [{"number": 1, "title": "Traccia fixture", "artist": ARTIST["name"], "available": True}],
           "available_count": 1, "dolby_atmos": False}


async def fixtures(page):
    await page.route("**/api/store/**", lambda route: route.fulfill(json={"lucida_ready": False}))
    await page.route("**/api/access", lambda route: route.fulfill(json={}))
    await page.route("**/api/catalog/resolve", lambda route: route.fulfill(json={"id": "preview"}))
    await page.route("**/api/candidates/preview/preview", lambda route: route.fulfill(json=PREVIEW))



async def assert_canvas(page, dialog=False):
    dimensions = await page.evaluate("""() => {
      const rect = document.querySelector('#confirmDialog').getBoundingClientRect();
      return { vw: innerWidth, vh: innerHeight, root: document.documentElement.scrollWidth,
               body: getComputedStyle(document.body).position, rect: [rect.x, rect.y, rect.width, rect.height] };
    }""")
    assert dimensions["body"] != "fixed", dimensions
    assert dimensions["root"] <= dimensions["vw"] + 1, dimensions
    if dialog:
        assert all(abs(a - b) <= 1 for a, b in zip(
            dimensions["rect"], [0, 0, dimensions["vw"], dimensions["vh"]],
        )), dimensions


async def browsers():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel="chromium", args=["--no-sandbox", "--ignore-certificate-errors"])
        try:
            mobile = await browser.new_context(**playwright.devices["iPhone 13"], ignore_https_errors=True)
            await mobile.grant_permissions(["notifications"], origin=ORIGIN)
            page = await mobile.new_page()
            await fixtures(page)
            await page.goto(ORIGIN, wait_until="domcontentloaded")
            await page.locator("#splashOverlay").wait_for(state="hidden")
            await assert_canvas(page)

            await page.locator('a[href="#downloads"]').click()
            await expect(page.locator("#activeJobList [data-job=a]")).to_be_visible()
            await page.locator("[data-job=a] .download-tracks summary").click()
            await expect(page.locator("[data-job=a] .download-tracks progress").first).to_have_attribute("value", "35")
            await expect(page.locator("[data-job=a] .download-tracks")).to_contain_text("Amazon Music")
            await expect(page.locator("[data-job=a] .download-tracks")).to_contain_text("MiB/s")
            await page.locator("[data-job=c] [data-job-action=up]").press("Enter")
            await expect(page.locator("#jobList .job-row").first).to_have_attribute("data-job", "c")
            await assert_canvas(page)

            desktop = await browser.new_page(viewport={"width": 1280, "height": 900}, reduced_motion="reduce", ignore_https_errors=True)
            await desktop.add_init_script("window.EventSource = undefined")
            await fixtures(desktop)
            await desktop.goto(ORIGIN + "/#downloads?job=c")
            await expect(desktop.locator("#jobList .job-row").first).to_have_attribute("data-job", "c")
            await expect(desktop.locator("[data-job=c]")).to_be_focused()
            desktop.on("dialog", lambda dialog: dialog.accept())
            await desktop.locator("[data-job=c] [data-job-action=cancel]").click()
            await expect(page.locator("[data-job=c]")).to_have_attribute("data-finished", "")

            await page.evaluate("(artist) => openMusicArtist(artist)", ARTIST)
            follow = page.locator("[data-follow-artist]")
            await expect(follow).to_be_enabled()
            await follow.tap()
            await expect(follow).to_have_attribute("aria-pressed", "true")
            await assert_canvas(page)

            store = artist_follow.ArtistFollow(main.DATABASE_FILE)
            native, _, followed_at, _ = store.due(time.time() + artist_follow.INTERVAL + 1)[0]
            store.record(native, followed_at, [], time.time())
            store.record(native, followed_at, [("42", "", main._public_artist_release(ALBUM))], time.time())
            await page.locator('a[href="#home"]').click()
            await page.evaluate("loadFollowedReleases(true)")
            await expect(page.locator("#followedReleases")).to_contain_text(ALBUM["title"])
            await page.locator("#followedReleases .music-link").tap()
            await expect(page.locator("#confirmDialog")).to_be_visible()
            await expect(page.locator("#confirmTracks")).to_contain_text("Traccia fixture")
            await page.wait_for_timeout(450)
            await assert_canvas(page, dialog=True)
            await page.locator("#rejectDownload").tap()
            await expect(page.locator("#confirmDialog")).to_be_hidden()
            await assert_canvas(page)
            await desktop.goto(ORIGIN + "/#release?artist=41&album=42")
            await expect(desktop.locator("#confirmDialog")).to_be_visible()
            await expect(desktop.locator("#confirmTitle")).to_have_text(ALBUM["title"])

            await desktop.context.grant_permissions(["notifications"], origin=ORIGIN)
            await desktop.goto(ORIGIN)
            await desktop.locator("#settingsOpen").click()
            client = await desktop.context.new_cdp_session(desktop)
            info = await client.send("Target.getTargetInfo")
            await client.send("Browser.setPermission", {
                "origin": ORIGIN, "browserContextId": info["targetInfo"]["browserContextId"],
                "permission": {"name": "notifications"}, "setting": "granted",
            })
            await desktop.evaluate("prepareNotifications()")
            try:
                await expect(desktop.locator("#pushEnable")).to_be_enabled()
            except AssertionError:
                print(await desktop.evaluate("""() => ({secure: window.isSecureContext, origin: location.origin,
                    push: typeof PushManager, worker: typeof navigator.serviceWorker,
                    permission: Notification.permission, status: document.querySelector("#pushStatus").textContent})"""))
                raise
            registration = asyncio.get_running_loop().create_future()

            def registered(event):
                for entry in event.get("registrations", []):
                    if entry["scopeURL"] == ORIGIN + "/" and not registration.done():
                        registration.set_result(entry["registrationId"])

            client.on("ServiceWorker.workerRegistrationUpdated", registered)
            await client.send("ServiceWorker.enable")
            registration_id = await asyncio.wait_for(registration, 5)
            await mobile.close()
            await desktop.goto("about:blank")
            await client.send("ServiceWorker.deliverPushMessage", {
                "origin": ORIGIN, "registrationId": registration_id,
                "data": json.dumps({"id": "fixture-push", "title": "Fixture", "url": "/#downloads?job=a"}),
            })
            await desktop.goto(ORIGIN)
            await desktop.wait_for_function("""async () =>
                (await (await navigator.serviceWorker.ready).getNotifications({tag: "fixture-push"})).length === 1""")
            print("Chromium: coda SSE e polling, riordino da tastiera, annullamento, Follow, Home, link e push CDP senza schede dell’app aperte.")
            print("Viewport emulata: Home, Download, Artista e conferma a tutta altezza dopo gli aggiornamenti.")
        finally:
            await browser.close()


def certificates():
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip_address("127.0.0.1"))]), critical=False)
            .sign(key, hashes.SHA256()))
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    key_path = main.DATA_DIR / "fixture-key.pem"
    cert_path = main.DATA_DIR / "fixture-cert.pem"
    key_path.write_bytes(pem)
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    main._push_origin = ORIGIN
    main._push_transport = notifications.VapidTransport(pem, "mailto:fixture@example.test")
    return str(key_path), str(cert_path)


async def run():
    main._ensure_storage()
    main.app.router.on_startup.remove(main._startup_checks)
    main.app.router.on_startup.remove(main._start_artist_follow)
    main.app.router.on_startup.remove(main._start_push)
    key, cert = certificates()

    async def download(job, candidate, control):
        job["tracks"]["1"].update(phase="downloading", progress=35, title="Prima traccia",
                                 status="Download in corso", provider="ext:amazon", bytes_per_second=1048576)
        await asyncio.Event().wait()

    async def catalog(native, part, page, artwork_ok, artist=None):
        if part == "profile":
            return ARTIST
        return ([ALBUM] if part == "releases" else []), None

    main._run_download_serial = download
    main.artist_catalog.artist_part = catalog
    server = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=16067, log_level="warning", ssl_keyfile=key, ssl_certfile=cert))
    task = asyncio.create_task(server.serve())
    try:
        async with httpx.AsyncClient(base_url=ORIGIN, verify=False) as http:
            for _ in range(100):
                try:
                    if (await http.get("/api/jobs")).is_success:
                        break
                except httpx.ConnectError:
                    pass
                await asyncio.sleep(.02)
            else:
                raise RuntimeError("Server non pronto")
        for job_id in ["a", "b", "c"]:
            main._download_queue().submit({"id": job_id, "status": "queued", "format": "flac", "selection": job_id,
                                           "kind": "album", "title": f"Album {job_id}", "artist": ARTIST["name"],
                                           "tracks": {"1": {"phase": "queued", "label": "01. Prima traccia"},
                                                      "2": {"phase": "queued", "label": "02. Seconda traccia"}},
                                           "logs": [], "files": []}, {}, {}, job_id)
        main._queue_wakeup.set()
        await browsers()
    finally:
        server.should_exit = True
        await task


if __name__ == "__main__":
    asyncio.run(run())
