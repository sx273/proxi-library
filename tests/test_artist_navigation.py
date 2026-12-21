"""Mobile SPA integration with local fixtures and real HTML/CSS/JavaScript."""

import asyncio
import io
import json
import os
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
            await page.wait_for_function('getComputedStyle(document.documentElement).backgroundColor === "rgb(245, 245, 247)"')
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
            await dialog.locator("#confirmAlbumLink button").get_by_text("Disco Uno").wait_for()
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
            await dialog.locator("#confirmAlbumLink button").click()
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
                reveal_logo = asyncio.Event()
                releases_ready = asyncio.Event()
                calls = []

                async def routes(route):
                    url = urlsplit(route.request.url)
                    path, query = url.path, parse_qs(url.query)
                    if url.hostname != "proxi.test":
                        return await route.abort()
                    if path == "/":
                        return await route.fulfill(path=STATIC / "index.html")
                    if path in {"/static/artist.css", "/static/styles.css"}:
                        css = (STATIC / Path(path).name).read_text().replace("env(safe-area-inset-top)", f"{inset}px")
                        css = css.replace("env(safe-area-inset-top, 0px)", f"{inset}px")
                        return await route.fulfill(body=css, content_type="text/css")
                    if path.startswith("/static/"):
                        return await route.fulfill(path=STATIC / path.removeprefix("/static/"))
                    if path == "/api/artwork":
                        await picture.wait()
                        return await route.fulfill(content_type="image/svg+xml", body=(
                            '<svg xmlns="http://www.w3.org/2000/svg" width="600" height="600">'
                            '<defs><linearGradient id="a" x2="0" y2="1"><stop stop-color="#213569"/>'
                            '<stop offset="1" stop-color="#db7568"/></linearGradient></defs>'
                            '<rect width="600" height="600" fill="url(#a)"/>'
                            '<circle cx="300" cy="210" r="115" fill="#c6a194"/>'
                            '<path d="M92 600v-92a208 185 0 0 1 416 0v92z" fill="#171c3a"/></svg>'))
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
                    elif path == "/api/artists/deezer/42":
                        payload = OTHER
                    elif path == "/api/artists/deezer/41/releases":
                        await releases_ready.wait()
                        payload = {"items": [ALBUM]}
                    elif path == "/api/artists/deezer/41/logo":
                        await reveal_logo.wait()
                        payload = {"url": "/api/artists/deezer/41/logo/image"}
                    elif path == "/api/artists/deezer/42/logo":
                        return await route.fulfill(status=429 if inset else 200, json={"url": None})
                    elif path == "/api/artists/deezer/41/logo/image":
                        return await route.fulfill(content_type="image/svg+xml", body=(
                            '<svg xmlns="http://www.w3.org/2000/svg" width="520" height="128">'
                            '<text x="260" y="88" text-anchor="middle" fill="white" '
                            'font-family="serif" font-size="68">Artista Uno</text></svg>'))
                    elif path == "/api/follow/artists/41" or path == "/api/follow/artists/42":
                        payload = {"following": False}
                    elif path == "/api/catalog/resolve":
                        native = route.request.post_data_json["native"]
                        payload = {"id": native, **(ALBUM if native == "61" else TRACK)}
                    elif path in {"/api/candidates/61/preview", "/api/candidates/62/preview"}:
                        native = path.split("/")[3]
                        payload = {"id": native, **(ALBUM if native == "61" else TRACK),
                                   "dolby_atmos": False, "available_count": 1,
                                   "tracks": [{**TRACK, "number": 1, "available": True}]}
                    else:
                        payload = {"items": [], "jobs": [], "downloads": [], "ownership": [], "ready": True}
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
                assert heading["y"] > before["height"] * .50
                assert abs(heading["x"] + heading["width"] / 2 - width / 2) < 1
                follow = hero.get_by_role("button", name="Segui +")
                await follow.wait_for()
                follow_before = await follow.bounding_box()
                assert abs(follow_before["x"] + follow_before["width"] / 2 - width / 2) < 1
                name = await hero.locator(".artist-name-text").bounding_box()
                assert 0 < follow_before["y"] - (name["y"] + name["height"]) <= 15
                picture.set()
                await page.wait_for_function("document.querySelector('.artist-portrait')?.naturalWidth > 0")
                assert await hero.bounding_box() == before
                assert "58%" in await hero.locator(".artist-hero-art").evaluate("(e) => getComputedStyle(e).maskImage")
                reveal_logo.set()
                await hero.locator(".artist-logo").wait_for()
                releases_ready.set()
                assert await hero.bounding_box() == before
                assert await hero.locator("h1").bounding_box() == heading
                assert await follow.bounding_box() == follow_before
                assert await hero.get_by_role("heading", name="Artista Uno").count() == 1
                assert await hero.locator(".artist-name-text").evaluate("(e) => getComputedStyle(e).opacity") == "0"
                assert await hero.locator(".artist-logo").evaluate("(e) => getComputedStyle(e).animationName") == "none"
                await page.emulate_media(reduced_motion="no-preference")
                animation = await hero.locator(".artist-logo").evaluate("""e => {
                    const effect = e.getAnimations()[0].effect;
                    return [effect.getTiming().duration, effect.getKeyframes()[0].filter];
                }""")
                assert animation[0] == 380 and "blur(7px)" in animation[1]
                await page.emulate_media(reduced_motion="reduce")
                screenshots = os.environ.get("PROXI_UI_SCREENSHOTS")
                if screenshots:
                    await page.screenshot(path=str(Path(screenshots) / f"artist-{width}.png"))
                await page.evaluate("album => openStoreAlbumModal(album)", ALBUM)
                await page.locator("#confirmTitle").get_by_text(ALBUM["title"]).wait_for()
                sheet = page.locator(".sheet-hero")
                cover = sheet.locator("img.sheet-cover").first
                await cover.evaluate("(e) => e.decode()")
                assert .55 < await sheet.evaluate("(e) => e.clientHeight / innerHeight") < .65
                assert "46%" in await cover.evaluate("(e) => getComputedStyle(e).maskImage")
                assert "38%" in await sheet.locator(".sheet-hero-fade").evaluate("(e) => getComputedStyle(e).backgroundImage")
                assert await page.get_by_role("button", name="Chiudi").evaluate(
                    "(e) => e.getBoundingClientRect().top") >= inset
                if screenshots:
                    await page.screenshot(path=str(Path(screenshots) / f"sheet-{width}.png"))
                await page.get_by_role("button", name="Chiudi").click()
                await page.locator("#confirmDialog").wait_for(state="hidden")
                await page.evaluate("track => openStoreAlbumModal(track)", TRACK)
                await page.locator("#confirmTitle").get_by_text(TRACK["title"]).wait_for()
                await page.locator("#confirmAlbumLink button").get_by_text(ALBUM["title"]).wait_for()
                await sheet.locator("img.sheet-cover").first.evaluate("(e) => e.decode()")
                assert "46%" in await sheet.locator("img.sheet-cover").first.evaluate("(e) => getComputedStyle(e).maskImage")
                if screenshots:
                    await page.screenshot(path=str(Path(screenshots) / f"sheet-track-{width}.png"))
                await page.get_by_role("button", name="Chiudi").click()
                await page.locator("#confirmDialog").wait_for(state="hidden")
                async with page.expect_response(lambda response: response.url.endswith("/42/logo")):
                    await page.evaluate("artist => showArtist(artist)", OTHER)
                await hero.locator(".artist-portrait-fallback").wait_for()
                await hero.get_by_role("heading", name=OTHER["name"]).wait_for()
                assert await hero.locator(".artist-logo").count() == 0
                name = await hero.locator(".artist-name-text").bounding_box()
                follow_fallback = await hero.get_by_role("button", name="Segui +").bounding_box()
                assert 0 < follow_fallback["y"] - (name["y"] + name["height"]) <= 15
                assert not await page.locator("#toast").evaluate("(e) => e.classList.contains('visible')")
                assert await hero.bounding_box() == before
                if screenshots:
                    await page.screenshot(path=str(Path(screenshots) / f"artist-fallback-{width}.png"))
                await page.close()
            await browser.close()

    asyncio.run(run())


def test_store_sheet_and_artist_collections():
    async def run():
        albums = [
            {**ALBUM, "title": f"Disco {i}", "album": f"Disco {i}", "release_date": f"2025-03-{20-i:02d}",
             "artwork_url": f"{ARTIST['picture_url']}/album{i}",
             "navigation": {**ALBUM["navigation"], "ref": {"catalog": "deezer", "id": str(70+i)}}}
            for i in range(8)
        ]
        singles = [
            {**item, "title": f"Singolo {i}", "release_type": "single",
             "navigation": {**item["navigation"], "ref": {"catalog": "deezer", "id": str(90+i)}}}
            for i, item in enumerate(albums)
        ]
        recommended = {"id": "store-card", **TRACK}
        async with async_api.async_playwright() as pw:
            browser = await pw.chromium.launch(args=["--no-sandbox"])
            for width, height, inset in ((402, 874, 59), (1440, 900, 0)):
                page = await browser.new_page(viewport={"width": width, "height": height}, is_mobile=bool(inset),
                                              has_touch=bool(inset))
                page.set_default_timeout(6500)
                await page.add_init_script("""Object.defineProperty(navigator, "onLine", {value: true});
                localStorage.setItem("proxi-device-profile", JSON.stringify({
                    deviceId: "00000000-0000-4000-8000-000000000001", name: "", introduced: true
                }));""")
                following = False
                requests = []
                ownership_requests = []
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))

                async def routes(route):
                    nonlocal following
                    url = urlsplit(route.request.url)
                    path = url.path
                    if url.hostname != "proxi.test":
                        return await route.abort()
                    if path == "/":
                        return await route.fulfill(path=STATIC / "index.html")
                    if path in {"/static/artist.css", "/static/styles.css"}:
                        css = (STATIC / Path(path).name).read_text().replace("env(safe-area-inset-top)", f"{inset}px")
                        return await route.fulfill(body=css, content_type="text/css")
                    if path.startswith("/static/"):
                        return await route.fulfill(path=STATIC / path.removeprefix("/static/"))
                    if path == "/api/artwork":
                        requests.append(url.query)
                        return await route.fulfill(body=SVG, content_type="image/svg+xml")
                    if path == "/api/settings":
                        payload = {"service": "proxi-mornye"}
                    elif path.endswith("/discover"):
                        payload = {"artists": [ARTIST], "recommended": [recommended], "random_tracks": [],
                                   "lucida_ready": True}
                    elif path.endswith("/artist-releases"):
                        payload = {"artist": ARTIST["name"], "releases": []}
                    elif path == "/api/artists/deezer/41":
                        payload = ARTIST
                    elif path.endswith("/releases") and path.startswith("/api/artists/"):
                        payload = {"items": albums + singles, "next_page": None}
                    elif path == "/api/follow/artists/41":
                        if route.request.method != "GET":
                            following = route.request.method == "PUT"
                        payload = {"following": following}
                    elif path == "/api/library/ownership":
                        def ownership(item):
                            state = {"Brano Uno": "present", "Disco 0": "complete", "Disco 1": "partial"}
                            return {"status": state.get(item["title"], "absent"), "formats": ["flac"]}
                        ownership_requests.extend(route.request.post_data_json)
                        payload = {"ownership": [ownership(item) for item in route.request.post_data_json]}
                    elif path == "/api/candidates/store-card/preview":
                        payload = {**TRACK, "id": "preview-card", "available_count": 1,
                                   "ownership": {"status": "present", "formats": ["flac"]},
                                   "tracks": [{**TRACK, "number": 1, "available": True}], "dolby_atmos": False}
                    else:
                        payload = {"items": [], "downloads": [], "ready": True, "library_revision": 1}
                    await route.fulfill(json=payload)

                await page.route("**/*", routes)
                await page.goto("https://proxi.test/")
                await page.locator("#splashOverlay").wait_for(state="hidden")
                await page.locator("#recommendedSection").scroll_into_view_if_needed()
                card = page.locator("#recommendedPages .store-card").first
                title = card.get_by_role("button", name="Brano Uno", exact=True)
                await title.scroll_into_view_if_needed()
                try:
                    await card.get_by_role("img", name="Già presente").wait_for()
                except async_api.TimeoutError as error:
                    state = await page.evaluate("""() => ({
                        online: navigator.onLine, libraryRevision, visible: [...visibleStoreSections], ownershipUpdating,
                        item: storeItemMap.get('store-card'), covered: !storeUncovered()
                    })""")
                    raise AssertionError((state, ownership_requests, errors)) from error
                panel = page.locator("#confirmDialog")
                initial_route = await page.evaluate("history.state.proxi.key")
                for dismiss in ("button", "backdrop", "back"):
                    await title.click()
                    await panel.locator("#confirmTitle").get_by_text("Brano Uno").wait_for()
                    await panel.locator("#confirmAlbumLink button").get_by_text("Disco Uno").wait_for()
                    assert await panel.locator("#confirmAlbumLink").evaluate("(e) => parseFloat(getComputedStyle(e).fontSize)") >= 15
                    assert await panel.locator(".sheet-hero").evaluate("(e) => e.clientHeight / innerHeight") >= .55
                    if dismiss == "button":
                        await panel.locator("#rejectDownload").click()
                    elif dismiss == "backdrop":
                        await panel.dispatch_event("click")
                    else:
                        await page.go_back()
                    if inset:
                        await page.wait_for_function("""() =>
                          confirmDialog.open && albumExit?.effect.getTiming().duration === 420 &&
                          albumExit.effect.getKeyframes().at(-1).filter === "blur(8px)" &&
                          getComputedStyle(confirmDialog, "::backdrop").animationDuration === "0.42s"
                        """)
                    await panel.wait_for(state="hidden")
                    assert await page.evaluate("history.state.proxi.key") == initial_route
                    assert not await panel.evaluate("(node) => node.open")
                    await card.get_by_role("img", name="Già presente").wait_for()

                if inset:
                    await title.click()
                    await panel.locator("#confirmTitle").get_by_text("Brano Uno").wait_for()
                    await panel.locator("#rejectDownload").click()
                    await page.wait_for_function("confirmDialog.open && albumExit")
                    await page.evaluate("""() => openStoreAlbumModal({
                      id: "other-panel", kind: "album", title: "Altro album", artist: "Altro artista"
                    }, null, { id: "other-panel", title: "Altro album", artist: "Altro artista",
                      available_count: 0, tracks: [] })""")
                    await panel.locator("#confirmTitle").get_by_text("Altro album").wait_for()
                    assert await panel.evaluate("(node) => node.open && !albumExit")
                    await panel.locator("#rejectDownload").click()
                    await panel.wait_for(state="hidden")
                    assert await page.evaluate("history.state.proxi.key") == initial_route

                home_scroll = await page.evaluate("window.scrollY")
                wave = await page.locator(".ambient-bg").evaluate("""element => {
                    const wave = getComputedStyle(element, "::before");
                    const reflection = getComputedStyle(element, "::after");
                    return [wave.animationDuration, wave.animationTimingFunction, reflection.animationDelay];
                }""")
                assert wave == ["12.8s", "linear", "-3.2s"]
                await page.evaluate("(artist) => openMusicArtist(artist)", ARTIST)
                await page.wait_for_function(
                    'getComputedStyle(document.querySelector(".ambient-bg"), "::before").animationPlayState === "paused"'
                )
                follow = page.get_by_role("button", name="Segui +", exact=True)
                await follow.click()
                followed = page.get_by_role("button", name="Segui ✓", exact=True)
                await followed.wait_for()
                assert await followed.get_attribute("aria-pressed") == "true"
                await followed.click()
                await follow.wait_for()
                assert await follow.get_attribute("aria-pressed") == "false"
                shelf = page.locator('[data-artist-section="albums"]')
                await shelf.get_by_role("img", name="Già presente", exact=True).wait_for()
                await shelf.get_by_role("img", name="Presente in parte", exact=True).wait_for()
                await shelf.scroll_into_view_if_needed()
                image = shelf.locator("article").nth(1).locator("img")
                await image.evaluate("(e) => e.decode()")
                await image.evaluate("(e) => window.originalCover = e")
                url = await image.get_attribute("src")
                encoded = url.split("?", 1)[1]
                before = requests.count(encoded)
                await shelf.get_by_role("button", name="Vedi tutto").click()
                await page.get_by_role("heading", name="Album", exact=True).wait_for()
                await page.get_by_text("Artista Uno · 8 album", exact=True).wait_for()
                grid = page.locator("#artist-page.artist-collection-mode .artist-shelf")
                assert await grid.evaluate("(e) => getComputedStyle(e).gridTemplateColumns.split(' ').length") == (2 if inset else 5)
                await grid.locator("article").nth(1).locator("img").evaluate("(e) => e.decode()")
                assert await grid.locator("article").nth(1).locator("img").evaluate("(e) => e === window.originalCover")
                assert requests.count(encoded) == before
                assert await grid.locator("article").nth(2).locator("[data-artist-ownership]").inner_text() == ""
                assert await grid.locator("article").nth(3).evaluate("(e) => getComputedStyle(e).getPropertyValue('--artist-enter-delay')") == "96ms"
                await page.get_by_role("button", name="Dal più recente").click()
                await grid.locator("article").first.get_by_role("button", name="Disco 7", exact=True).first.wait_for()
                await page.get_by_role("button", name="Dal più vecchio").wait_for()
                assert await page.locator("[data-artist-back]").evaluate("(e) => e.getBoundingClientRect().top") >= inset
                await page.get_by_role("button", name="Indietro").click()
                if inset:
                    await page.wait_for_function("""() =>
                      !artistView.classList.contains("artist-collection-mode") &&
                      artistExit?.layer.querySelector(".artist-collection-mode") &&
                      artistExit.animation.effect.getTiming().duration === 420
                    """)
                await page.locator("#artist-page:not(.artist-collection-mode)").wait_for()
                await page.go_back()
                if inset:
                    await page.wait_for_function("""() =>
                      artistView.hidden && !document.querySelector("#home").hidden &&
                      artistExit?.layer.isConnected &&
                      artistExit.animation.effect.getKeyframes().at(-1).filter === "blur(8px)"
                    """)
                    assert abs(await page.evaluate("window.scrollY") - home_scroll) < 2
                await page.locator("#artist-page").wait_for(state="hidden")
                await page.go_forward()
                await page.locator("#artist-page").wait_for()
                await page.locator(".artist-exit-layer").wait_for(state="detached")
                await page.emulate_media(reduced_motion="reduce")
                assert await page.locator(".ambient-bg").evaluate(
                    '(element) => getComputedStyle(element, "::before").animationName') == "none"
                await page.locator('[data-artist-section="singles"]').get_by_role("button", name="Vedi tutto").click()
                await page.get_by_role("heading", name="Singoli ed EP").wait_for()
                assert await page.locator(".artist-collection-mode article").first.evaluate(
                    "(e) => getComputedStyle(e).animationName") == "none"
                assert not errors
                await page.close()
            await browser.close()

    asyncio.run(run())


def test_boot_scroll_and_profile_keyboard():
    async def run():
        async with async_api.async_playwright() as pw:
            browser = await pw.chromium.launch(args=["--no-sandbox"])
            page = await browser.new_page(viewport={"width": 402, "height": 874}, is_mobile=True, has_touch=True)
            await page.add_init_script("""localStorage.setItem("proxi-device-profile", JSON.stringify({
                deviceId: "00000000-0000-4000-8000-000000000001", name: "",
                introduced: !sessionStorage.getItem("show-intro")
            }));""")

            async def routes(route):
                url = urlsplit(route.request.url)
                if url.hostname != "proxi.test":
                    return await route.abort()
                if url.path == "/":
                    html = (STATIC / "index.html").read_text().replace(
                        "</head>", "<style>body { min-height: 2200px }</style></head>")
                    return await route.fulfill(body=html, content_type="text/html")
                if url.path == "/static/styles.css":
                    css = (STATIC / "styles.css").read_text().replace("env(safe-area-inset-top)", "59px")
                    return await route.fulfill(body=css, content_type="text/css")
                if url.path.startswith("/static/"):
                    return await route.fulfill(path=STATIC / url.path.removeprefix("/static/"))
                await route.fulfill(json={"ready": True, "items": [], "downloads": [], "artists": []})

            await page.route("**/*", routes)
            await page.clock.install()
            await page.goto("https://proxi.test/")
            await page.reload()
            assert await page.evaluate("() => { scrollTo(0, 360); return window.scrollY; }") == 360
            assert await page.evaluate("history.scrollRestoration") == "manual"
            await page.clock.run_for(5800)
            await page.locator("#splashOverlay").wait_for(state="hidden")
            assert await page.evaluate("window.scrollY") == 0
            await page.evaluate('sessionStorage.setItem("show-intro", "1")')
            await page.reload()
            await page.clock.run_for(5800)
            await page.locator("#profileIntroTitle .splash-char").last.wait_for()
            await page.clock.run_for(1100)
            await page.locator("#profileIntroForm").wait_for()
            assert await page.evaluate("window.scrollY") == 0
            assert await page.locator("#profileIntroTitle").evaluate("(e) => e.getBoundingClientRect().top") < 120
            assert await page.locator("#profileIntroTitle .splash-char").last.evaluate(
                "(e) => parseFloat(e.style.animationDelay)") < 600
            await page.evaluate("""() => {
                Object.defineProperty(visualViewport, "height", {value: 350});
                visualViewport.dispatchEvent(new Event("resize"));
            }""")
            await page.locator("#profileIntroName").focus()
            assert await page.locator("#profileIntro").evaluate("(e) => e.clientHeight") == 350
            assert await page.locator("#profileSkip").evaluate("(e) => e.getBoundingClientRect().bottom") < 350
            await page.locator("#profileSkip").click()
            await page.clock.fast_forward(1000)
            await page.locator("#profileIntro").wait_for(state="hidden")
            await browser.close()

    asyncio.run(run())
