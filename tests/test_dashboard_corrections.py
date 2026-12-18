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
