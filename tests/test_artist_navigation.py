"""Mobile SPA integration with local fixtures and real HTML/CSS/JavaScript."""

import asyncio
import io
import json
import wave
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright import async_api


STATIC = Path(__file__).resolve().parents[1] / "app" / "static"
ARTIST = {"name": "Artista Uno", "catalog": "deezer", "id": "41",
          "picture_url": "https://e-cdns-images.dzcdn.net/fixture"}
OTHER = {"name": "Artista Due", "catalog": "deezer", "id": "42", "picture_url": ""}
ALBUM = {
    "kind": "album", "title": "Disco Uno", "artist": ARTIST["name"], "album": "Disco Uno",
    "release_type": "album", "release_date": "2025-03-20", "artwork_url": ARTIST["picture_url"],
    "navigation": {"ref": {"catalog": "deezer", "id": "61"}, "artists": [ARTIST]},
}
TRACK = {
    "kind": "track", "title": "Brano Uno", "artist": ARTIST["name"], "album": "Disco Uno",
    "artwork_url": ARTIST["picture_url"],
    "navigation": {"ref": {"catalog": "deezer", "id": "62"}, "artists": [ARTIST], "album": ALBUM},
}
SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="600" height="600"><rect width="600" height="600" fill="#b82772"/></svg>'


def silent_preview():
    output = io.BytesIO()
    with wave.open(output, "wb") as audio:
        audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        audio.writeframes(bytes(8000 * 2 * 18))
    return output.getvalue()


def test_artist_navigation_and_edge_to_edge_panels():
    async def run():
        async with async_api.async_playwright() as pw:
            browser = await pw.chromium.launch(args=["--no-sandbox"])
            page = await browser.new_page(viewport={"width": 402, "height": 874}, is_mobile=True,
                                          has_touch=True, reduced_motion="reduce")
            await page.add_init_script("""localStorage.setItem("proxi-device-profile", JSON.stringify({
                deviceId: "00000000-0000-4000-8000-000000000001", name: "", introduced: true
            }));""")
            page.set_default_timeout(6500)
            failures, media_requests = [], []
            release_probe = asyncio.Event()
            page.on("pageerror", lambda error: failures.append(str(error)))

            async def routes(route):
                url = urlsplit(route.request.url)
                path, query = url.path, parse_qs(url.query)
                if url.hostname != "proxi.test":
                    return await route.abort()
                if path == "/":
                    return await route.fulfill(path=STATIC / "index.html", content_type="text/html")
                if path.startswith("/static/"):
                    return await route.fulfill(path=STATIC / path.removeprefix("/static/"))
                if path == "/api/artwork":
                    return await route.fulfill(body=SVG, content_type="image/svg+xml")
                if path == "/api/settings":
                    payload = {"service": "proxi-mornye", "music_folder": "", "music_root": "/music",
                               "music_directory": "/music"}
                elif path == "/api/catalog/resolve":
                    native = route.request.post_data_json["native"]
                    payload = {"id": native, **(ALBUM if native == "61" else TRACK)}
                elif path.startswith("/api/candidates/") and path.endswith("/preview"):
                    native = path.split("/")[3]
                    item = ALBUM if native == "61" else TRACK
                    payload = {"id": native, **item, "available_count": 1, "dolby_atmos": True,
                               "tracks": [{**TRACK, "number": 1, "available": True}]}
                    if native == "61":
                        payload.update(atmos_pending=True, dolby_atmos=False)
                elif path == "/api/candidates/61/atmos":
                    await release_probe.wait()
                    payload = {"id": "61", "dolby_atmos": True, "atmos_status": "available", "hinted_tracks": [1]}
                elif path == "/api/search":
                    payload = {"results": [{"id": "62", **TRACK}], "query": "Brano"}
                elif path == "/api/artists/resolve":
                    name = query.get("name", [""])[0]
                    if name == "Artista Uno":
                        payload = {"artists": [{**ARTIST, "album_count": 3}]}
                    elif name == "Omonimo":
                        payload = {"artists": [{**item, "name": name} for item in (ARTIST, OTHER)]}
                    else:
                        payload = {"artists": []}
                elif path.startswith("/api/artists/deezer/"):
                    suffix = path.split("/")[-1]
                    if suffix == "releases":
                        payload = {"items": [ALBUM], "next_page": None}
                    elif suffix == "top":
                        payload = {"items": [TRACK]}
                    elif suffix == "collaborations":
                        payload = {"items": [{**TRACK, "navigation": {**TRACK["navigation"], "artists": [ARTIST, OTHER]}}]}
                    elif suffix == "related":
                        payload = {"items": [OTHER]}
                    else:
                        payload = ARTIST if suffix == "41" else OTHER
                elif path == "/api/library/ownership":
                    payload = {"ownership": [{"status": "present", "formats": ["atmos"]}
                                               for item in route.request.post_data_json]}
                elif path == "/api/preview-audio/stream":
                    media_requests.append(query)
                    return await route.fulfill(body=silent_preview(), content_type="audio/wav")
                elif path.startswith("/api/store/"):
                    payload = {"artists": [ARTIST, OTHER], "artist": ARTIST["name"], "lucida_ready": True,
                               "library_stats": {}, "random_tracks": [], "recommended": [], "releases": []}
                else:
                    payload = {"ready": True, "sources": [], "items": [], "downloads": [],
                               "server_time": 1, "library_revision": 1}
                await route.fulfill(body=json.dumps(payload), content_type="application/json")

            await page.route("**/*", routes)
            await page.goto("https://proxi.test/")
            assert await page.evaluate("getComputedStyle(document.documentElement).backgroundColor") == "rgb(245, 245, 247)"
            await page.emulate_media(color_scheme="dark")
            await page.wait_for_function('getComputedStyle(document.documentElement).backgroundColor === "rgb(5, 5, 6)"')
            await page.emulate_media(color_scheme="light")
            await page.locator("#artistStage [data-artist-index='1']").evaluate("(node) => node.click()")
            assert await page.locator("body").get_attribute("data-screen") == "home"
            assert await page.locator("#artistStage [data-pos='active']").get_attribute("data-artist-index") == "1"
            await page.locator("#artistStage [data-pos='active']").evaluate("(node) => node.click()")
            await page.locator("#artist-page h1").get_by_text("Artista Due").wait_for()
            await page.locator("[data-artist-back]").click()
            await page.locator("#home").wait_for(state="visible")
            await page.locator("#artistStage [data-artist-index='0']").evaluate("(node) => node.click()")
            await page.locator("#artistStage [data-pos='active']").evaluate("(node) => node.click()")
            shelf = page.locator('[data-artist-section="featured"]')
            await shelf.get_by_role("button", name="Disco Uno", exact=True).click()
            await page.locator("#confirmTitle").get_by_text("Disco Uno").wait_for()
            dialog = page.locator("#confirmDialog")
            assert await page.evaluate("""() => {
                const html = document.documentElement;
                return getComputedStyle(html).backgroundColor === "rgb(245, 245, 247)"
                    && getComputedStyle(document.body).position !== "fixed"
                    && html.scrollWidth === innerWidth;
            }""")
            bounds = await dialog.bounding_box()
            assert (bounds["x"], bounds["y"], bounds["width"], bounds["height"]) == (0, 0, 402, 874)
            assert await page.locator('meta[name="viewport"]').get_attribute("content") == (
                "width=device-width, initial-scale=1, viewport-fit=cover")
            await dialog.locator("#confirmSubtitle").get_by_text("Verifica Atmos", exact=False).wait_for()
            assert await dialog.locator("#confirmAtmosBadge").inner_text() == "Atmos non verificato"
            await dialog.locator('[data-choose-format="atmos"]').click()
            warning = await dialog.locator("#formatConfirmText").inner_text()
            assert "potrebbe fallire" in warning and "JOC verificato" in warning and "alcune tracce" in warning
            await dialog.locator("#formatConfirmNo").click()
            assert await dialog.locator("#acceptDownload").is_enabled()
            await dialog.locator(".sheet-track button[data-music-panel]").click()
            await page.locator("#confirmTitle").get_by_text("Brano Uno").wait_for()
            release_probe.set()
            await dialog.locator("#confirmSubtitle button").get_by_text("Disco Uno").wait_for()
            await page.keyboard.press("Escape")
            await page.locator("#confirmTitle").get_by_text("Disco Uno").wait_for()
            await page.locator("#rejectDownload").click()
            await dialog.wait_for(state="hidden")
            assert await page.locator("body").get_attribute("data-screen") == "artist-page"
            assert await page.evaluate("""() => {
                const html = document.documentElement;
                return getComputedStyle(html).backgroundColor === "rgb(245, 245, 247)"
                    && document.querySelector("#artist-page").getBoundingClientRect().width === innerWidth;
            }""")
            await page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
            await page.locator("#artist-page.artist-compact").wait_for()
            before = await page.evaluate("window.scrollY")
            assert before > 0
            await page.locator('[data-artist-section="related"] [data-music-artist]').click()
            await page.locator("#artist-page h1").get_by_text("Artista Due").wait_for()
            await page.go_back()
            await page.locator("#artist-page h1").get_by_text("Artista Uno").wait_for()
            await page.wait_for_function("(position) => Math.abs(window.scrollY - position) < 3", arg=before)
            assert not media_requests
            await page.locator('[data-artist-section="top"] [data-artist-play]').click()
            await page.locator("#miniPlayer").wait_for()
            await page.wait_for_function("() => { const audio = document.querySelector('#previewAudio'); return !audio.paused && audio.readyState >= 2; }")
            assert media_requests[-1]["deezer_id"] == ["62"]
            source = await page.locator("#previewAudio").get_attribute("src")
            await page.locator('.dock a[href="#search"]').click()
            await page.evaluate("() => searchMusic('Brano')")
            await page.locator(".result-row .preview-button").click()
            await page.locator("#confirmTitle").get_by_text("Brano Uno").wait_for()
            await dialog.locator("#confirmSubtitle button").click()
            await page.locator("#confirmTitle").get_by_text("Disco Uno").wait_for()
            await dialog.locator(".sheet-artist button").click()
            await page.locator("#artist-page h1").get_by_text("Artista Uno").wait_for()
            assert await page.locator("#previewAudio").get_attribute("src") == source
            await page.go_back()
            await page.locator("#confirmTitle").get_by_text("Disco Uno").wait_for()
            await dialog.locator("#confirmAtmosBadge").get_by_text("Atmos rilevato").wait_for()
            assert await dialog.locator("#downloadStorage").count() == 0
            await dialog.locator('[data-choose-format="atmos"]').click()
            await dialog.locator("#formatSheetOverlay").wait_for()
            overlay = await dialog.locator("#formatSheetOverlay").bounding_box()
            assert (overlay["x"], overlay["y"], overlay["width"], overlay["height"]) == (0, 0, 402, 874)
            await page.emulate_media(reduced_motion="no-preference")
            await page.goto("https://proxi.test/")
            await page.evaluate("() => searchMusic('Artista Uno')")
            hit = page.locator("#artistSearchResults").get_by_role("button", name="Artista Uno 3 album nel catalogo")
            await hit.wait_for()
            await page.locator("#resultList .result-row").wait_for()
            active_animations = await hit.evaluate("(node) => { node.click(); return artistEntrance.length; }")
            assert active_animations == 3
            await page.locator("#artist-page h1").get_by_text("Artista Uno").wait_for()
            await page.locator("[data-artist-back]").click()
            await hit.wait_for()
            await page.evaluate("() => openMusicArtist({ name: 'Omonimo' })")
            picker = page.get_by_role("dialog", name="Scegli un artista")
            await picker.wait_for()
            assert await picker.locator("[data-picker-artist]").count() == 2
            assert await page.locator("#artist-page h1").text_content() == "Omonimo"
            await picker.locator("[data-picker-artist]").nth(1).click()
            await picker.wait_for(state="hidden")
            await page.locator("#artist-page h1").get_by_text("Artista Due").wait_for()
            await page.evaluate("""() => {
                navigate("downloads", true);
                const job = {id:"fixture", title:"Album", artist:"Test", kind:"album", format:"flac",
                  status:"downloading", track_numbers:[1,2], tracks:{
                    1:{title:"One",phase:"downloading",attempt:1,progress:62,bytes_per_second:1048576,eta_seconds:11},
                    2:{title:"Two",phase:"downloading",attempt:1,progress:15}}};
                applyQueue({revision:101,jobs:[job]});
                job.tracks[1].progress = 3;
                applyQueue({revision:100,jobs:[job]});
            }""")
            await page.locator(".download-tracks summary").click()
            bars = page.locator(".download-tracks progress")
            assert await bars.evaluate_all("nodes => nodes.map(n => n.value)") == [62, 15]
            assert "0:11" in await page.locator(".download-tracks").inner_text()
            await page.set_viewport_size({"width": 402, "height": 794})
            await page.evaluate("""() => applyQueue({revision:102,jobs:[{
                id:"fixture", title:"Album", kind:"album", status:"downloading", tracks:{
                  1:{phase:"validated"}, 2:{phase:"downloading",attempt:2,progress:null}
                }}]})""")
            assert await bars.nth(1).get_attribute("value") is None
            assert await page.locator(".album-progress progress").get_attribute("value") == "50"
            assert await page.evaluate("document.documentElement.scrollWidth === innerWidth")
            assert not failures
            await browser.close()

    asyncio.run(run())


def test_store_refresh_and_artist_hero_mobile_and_desktop():
    async def run():
        async with async_api.async_playwright() as pw:
            browser = await pw.chromium.launch(args=["--no-sandbox"])
            for width, height, inset in ((402, 874, 59), (1440, 900, 0)):
                page = await browser.new_page(viewport={"width": width, "height": height},
                                              is_mobile=bool(inset), reduced_motion="reduce")
                await page.add_init_script("""localStorage.setItem("proxi-device-profile", JSON.stringify({
                    deviceId: "00000000-0000-4000-8000-000000000001", name: "", introduced: true
                }));""")
                picture = asyncio.Event()
                calls = []

                async def routes(route):
                    url = urlsplit(route.request.url)
                    path, query = url.path, parse_qs(url.query)
                    if url.hostname != "proxi.test":
                        return await route.abort()
                    if path == "/":
                        return await route.fulfill(path=STATIC / "index.html")
                    if path == "/static/artist.css":
                        css = (STATIC / "artist.css").read_text().replace("env(safe-area-inset-top)", f"{inset}px")
                        return await route.fulfill(body=css, content_type="text/css")
                    if path.startswith("/static/"):
                        return await route.fulfill(path=STATIC / path.removeprefix("/static/"))
                    if path == "/api/artwork":
                        await picture.wait()
                        return await route.fulfill(body=SVG, content_type="image/svg+xml")
                    if path == "/api/settings":
                        payload = {"service": "proxi-mornye"}
                    elif path.endswith("/discover"):
                        section = query["section"][0]
                        refreshed = query["refresh"] == ["true"]
                        calls.append((section, refreshed))
                        payload = {"artists": [OTHER] if refreshed else [ARTIST],
                                   "recommended": [], "random_tracks": [], "lucida_ready": True}
                    elif path.endswith("/artist-releases"):
                        name = query["artist"][0]
                        calls.append(("latest", name))
                        payload = {"artist": name, "releases": []}
                    elif path == "/api/artists/deezer/41":
                        payload = ARTIST
                    else:
                        payload = {"items": [], "jobs": [], "ownership": [], "ready": True}
                    await route.fulfill(json=payload)

                await page.route("**/*", routes)
                await page.goto("https://proxi.test/", wait_until="domcontentloaded")
                await page.locator("#artistStage [data-artist-index]").first.wait_for()
                await page.locator("#refreshStoreBtn").click()
                await page.locator("#latestReleasesGrid").scroll_into_view_if_needed()
                await page.wait_for_function("document.querySelector('#latestArtistName').textContent === 'Artista Due'")
                assert ("artists", True) in calls and ("recommended", True) in calls
                await page.wait_for_timeout(50)
                assert ("latest", OTHER["name"]) in calls
                await page.evaluate("artist => showArtist(artist)", ARTIST)
                hero = page.locator(".artist-hero")
                before = await hero.bounding_box()
                back = await page.locator(".artist-back").bounding_box()
                heading = await hero.locator("h1").bounding_box()
                assert (before["x"], before["y"], before["width"]) == (0, 0, width)
                assert height * .54 < before["height"] < height * .66
                assert back["y"] >= inset
                assert heading["y"] > before["height"] * .70
                picture.set()
                await page.wait_for_function("document.querySelector('.artist-portrait')?.naturalWidth > 0")
                assert await hero.bounding_box() == before
                await page.evaluate("artist => setArtistProfile(artist)", OTHER)
                await hero.locator(".artist-portrait-fallback").wait_for()
                assert await hero.bounding_box() == before
                await page.close()
            await browser.close()

    asyncio.run(run())
