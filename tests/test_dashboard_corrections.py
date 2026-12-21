import asyncio

import httpx

from app import main


def test_carousel_requires_exact_native_identity():
    names = ["Emis Killa, Jake La Furia & Geolier", "Salmo feat. Noyz Narcos",
             "Earth, Wind & Fire", "Salmo"]
    infos = [{}, {"name": "Salmo", "navigation_id": "15"},
             {"name": "Earth, Wind & Fire", "navigation_id": "21"}, {"name": "Salmo", "navigation_id": "15"}]
    assert [(row["name"], row["id"]) for row in main._carousel_artist_cards(names, infos, {})] == [
        ("Earth, Wind & Fire", "21"), ("Salmo", "15"),
    ]


def test_dashboard_route_serves_local_http_and_private_https():
    async def verify():
        transport = httpx.ASGITransport(app=main.app)
        for origin in ("http://zima.local:6070", "https://zima.example.ts.net"):
            async with httpx.AsyncClient(base_url=origin, transport=transport) as client:
                response = await client.get("/")
                assert response.status_code == 200 and "<title>Proxy-Library</title>" in response.text
                assert (await client.get("/api/notifications/config")).status_code == 200
    asyncio.run(verify())


def test_startup_sound_preference_uses_existing_settings_file(tmp_path, monkeypatch):
    settings_file = tmp_path / "settings.json"
    monkeypatch.setattr(main, "SETTINGS_FILE", settings_file)
    monkeypatch.setattr(main, "APP_DIR", tmp_path)
    monkeypatch.setattr(main, "_storage_status", lambda: [])
    static = tmp_path / "static"
    static.mkdir()

    async def verify():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(base_url="http://zima.local", transport=transport) as client:
            initial = (await client.get("/api/settings")).json()
            assert initial["startup_sound"] is True
            assert initial["startup_sound_available"] is False
            (static / "startup.mp3").touch()
            body = {"service": "amazon", "music_folder": ""}
            response = await client.put("/api/settings", json={**body, "startup_sound": False})
            assert response.status_code == 200
            assert response.json()["startup_sound_available"] is True
            assert (await client.put("/api/settings", json=body)).status_code == 200
            assert (await client.get("/api/settings")).json()["startup_sound"] is False

    asyncio.run(verify())


def test_download_uses_settings_and_pins_selected_storage(tmp_path, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(main, "DATABASE_FILE", tmp_path / "dashboard.db")
    queue = main._download_queue()
    queue.initialize()
    candidate = {"kind": "track", "service": "amazon", "item": {},
                 "preview": {"title": "Fixture", "artist": "Artist", "album": "Album",
                             "tracks": [{"number": 1, "available": True, "title": "Fixture"}]}}
    monkeypatch.setattr(main, "_candidates", {"fixture": candidate})
    monkeypatch.setattr(main, "_prune_candidates", lambda: None)
    monkeypatch.setattr(main, "_track_ownership", lambda tracks: [])
    monkeypatch.setattr(main, "_browser_status", lambda: {})
    settings = {"storage": "proxy-disk", "music_folder": ""}
    monkeypatch.setattr(main, "_read_settings", lambda: settings)
    choices = []

    def destination(storage, folder, count):
        choices.append((storage, folder, count))
        return SimpleNamespace(id=storage, free=lambda: 10**12), tmp_path / storage, (1, 2)

    monkeypatch.setattr(main, "_storage_destination", destination)

    async def verify():
        # A stale frontend may still send a per-job storage override.
        result = await main.confirm_download("fixture", main.DownloadRequest.model_validate({"storage": "music"}))
        settings["storage"] = "music"
        persisted, _ = queue.get(result["id"])
        assert persisted["storage"] == "proxy-disk"
        assert persisted["destination"] == str(tmp_path / "proxy-disk")

    asyncio.run(verify())
    assert choices == [("proxy-disk", "", 1)]


def test_catalog_prefers_exact_native_group_over_first_fuzzy_hit(monkeypatch):
    monkeypatch.setattr(main, "_artist_info_cache", {})
    monkeypatch.setattr(main.provider_limits, "until", lambda _: 0)
    real_client = httpx.AsyncClient
    responses = httpx.MockTransport(lambda _: httpx.Response(200, json={"data": [
        {"id": 10, "name": "Earth Wind"}, {"id": 21, "name": "Earth, Wind & Fire"},
    ]}))
    monkeypatch.setattr(main.httpx, "AsyncClient", lambda **kwargs: real_client(transport=responses, **kwargs))
    info = asyncio.run(main._fetch_deezer_artist_info("Earth, Wind & Fire", portrait_only=True))
    assert info["navigation_id"] == "21"


def test_removed_partial_album_retains_only_visible_publication(tmp_path, monkeypatch, caplog):
    root = tmp_path / "music"
    root.mkdir()
    monkeypatch.setattr(main.logger, "propagate", True)
    monkeypatch.setattr(main, "MUSIC_ROOT", root)
    monkeypatch.setattr(main, "NAVIDROME_MUSIC_ROOT", None)
    monkeypatch.setattr(main, "DATABASE_FILE", tmp_path / "dashboard.db")
    monkeypatch.setattr(main, "_browser_status", lambda: {})
    monkeypatch.setattr(main, "_read_settings", lambda: {"storage": "music", "music_folder": "", "service": "amazon"})
    monkeypatch.setattr(main, "_prune_candidates", lambda: None)
    monkeypatch.setattr(main, "_library_index", main.intelligence.LibraryIndex(
        tmp_path / "index.sqlite", lambda: [root], lambda parts: ("", "", parts[-1]),
    ))
    preview = {"title": "10", "artist": "Drillionaire", "album": "10", "tracks": [
        {"number": number, "available": True, "title": f"Brano {number}", "artist": "Drillionaire",
         "album": "10", "isrc": f"ITABC230000{number}"} for number in (1, 2, 3, 4)
    ]}
    candidate = {"kind": "album", "item": {}, "service": "amazon", "preview": preview}
    monkeypatch.setattr(main, "_candidates", {"fixture": candidate})
    queue = main._download_queue()
    queue.initialize()
    identities = main._queue_recordings(preview, preview["tracks"])
    removed = {"id": "removed", "selection": "first", "format": "flac", "status": "queued",
               "tracks": {str(n): {"title": f"Brano {n}", "phase": "queued"} for n in range(1, 5)}}
    queue.submit(removed, candidate, identities, "original")
    published = root / "01.flac"
    published.write_bytes(b"fixture publication")
    removed["tracks"]["1"].update(phase="complete", file=str(published), file_stamp=main.publication_stamp(published))
    removed["status"] = "partial"
    queue.save(removed)
    queue.remove("removed")
    main._download_queue().initialize()

    async def verify():
        result = await main._preview_with_ownership("fixture", candidate)
        assert [track["ownership"]["status"] == "present" for track in result["tracks"]] == [True, False, False, False]
        refreshed = await main.library_ownership([{"sheet_candidate": "fixture", "sheet_track": 1}])
        assert refreshed["ownership"][0]["status"] == "present"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as client:
            response = await client.post("/api/candidates/fixture/download", json={"track_numbers": [1]})
            assert response.status_code == 409
            detail = response.json()["detail"]
            assert detail["conflict"] == {
                "job_id": "removed", "status": "partial", "visible": False,
                "track_number": 1, "track_title": "Brano 1", "selected_numbers": [1],
                "branch": "published", "format": "flac", "file_path": "library/01.flac",
            }
            assert detail["tracks"][0]["ownership"]["status"] == "present"
            response = await client.post("/api/candidates/fixture/download", json={"track_numbers": [2, 3, 4]})
            assert response.status_code == 202
            assert response.json()["job"]["track_numbers"] == [2, 3, 4]
            conflict = await client.post("/api/candidates/fixture/download", json={"track_numbers": [3]})
            assert conflict.status_code == 409
            detail = conflict.json()["detail"]["conflict"]
            assert detail["branch"] == "reserved" and detail["visible"] and detail["track_number"] == 3
            assert detail["job_id"] == response.json()["id"]
            assert "file_path" not in detail

    asyncio.run(verify())
    assert "branch=published" in caplog.text and "branch=reserved" in caplog.text
    assert str(tmp_path) not in caplog.text
