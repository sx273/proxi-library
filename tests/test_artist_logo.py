import asyncio
import json
import struct
import zlib

import httpx
import pytest

from app.services import artist_logo


def png(alpha=0):
    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 1, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes([0, 255, 255, 255, alpha, 255, 255, 255, 255])))
            + chunk(b"IEND", b""))


def page(*artists):
    return '<script id="serialized-server-data" type="application/json">' + json.dumps(artists) + '</script>'


def artwork(host="is1-ssl.mzstatic.com"):
    return {"dictionary": {"url": f"https://{host}/image/{{w}}x{{h}}{{c}}.{{f}}", "width": 4826, "height": 1264}}


def test_embedded_logo_and_transparency():
    correct = {"id": "159260351", "type": "artists", "artistLogo": artwork()}
    other = {"id": "2", "type": "artists", "artistLogo": artwork("is2-ssl.mzstatic.com")}
    assert artist_logo.logo_url(page(other, correct), correct["id"], "Taylor Swift") == (
        "https://is1-ssl.mzstatic.com/image/1200x314bb.png")
    assert artist_logo.logo_url(page(other), correct["id"], "Taylor Swift") is None
    assert artist_logo.logo_url(page({**correct, "artistLogo": artwork("is1.mzstatic.com.example.org")}),
                                correct["id"], "Taylor Swift") is None
    assert artist_logo.transparent_png(png())
    assert not artist_logo.transparent_png(png(255))
    assert not artist_logo.transparent_png(png()[:-8])


@pytest.mark.parametrize("scenario", ["positive", "missing", "ambiguous", "limited", "timeout"])
def test_fetch_cache_and_isolation(monkeypatch, tmp_path, scenario):
    original_client = httpx.AsyncClient
    calls = []
    artist_id = "159260351"

    async def evidence():
        return {"name": "Taylor Swift"}, [{"title": "Lover", "release_date": "2019-08-23"}]

    def response(request):
        calls.append(request)
        if request.url.path == "/search":
            assert request.url.params["country"] == "IT"
            if scenario == "limited":
                return httpx.Response(429, headers={"Retry-After": "7200"})
            if scenario == "timeout":
                raise httpx.ReadTimeout("fixture")
            rows = [{"artistId": artist_id, "artistName": "Taylor Swift"}]
            if scenario == "ambiguous":
                rows.append({"artistId": "2", "artistName": "Taylor Swift"})
            return httpx.Response(200, json={"results": rows})
        if request.url.path == "/lookup":
            album = {"artistId": artist_id, "artistName": "Taylor Swift", "collectionName": "Lover",
                     "collectionType": "Album", "releaseDate": "2019-08-23T00:00:00Z"}
            rows = [album, {**album, "artistId": "2"}] if scenario == "ambiguous" else [album]
            return httpx.Response(200, json={"results": rows})
        if request.url.host == "music.apple.com":
            logo = {"artistLogo": artwork()} if scenario == "positive" else {}
            return httpx.Response(200, text=page({"id": artist_id, **logo}))
        assert request.url.host == "is1-ssl.mzstatic.com"
        return httpx.Response(200, content=png())

    monkeypatch.setattr(artist_logo.httpx, "AsyncClient",
                        lambda **opts: original_client(transport=httpx.MockTransport(response), **opts))
    path = tmp_path / "artist-logos.sqlite3"

    async def run():
        service = artist_logo.ArtistLogos(path)
        service._cache("41", save=(None, artist_logo.MISSING_TTL))
        outcome = scenario == "positive"
        assert await asyncio.gather(service.get("41", evidence), service.get("41", evidence)) == [outcome, outcome]
        assert sum(request.url.host == "music.apple.com" for request in calls) == (
            1 if scenario in {"positive", "missing"} else 0)
        after_first_open = len(calls)
        restarted = artist_logo.ArtistLogos(path)
        assert await restarted.get("41", evidence) == outcome
        assert await restarted.image("41") == (png() if outcome else None)
        if scenario == "limited":
            assert not await restarted.get("42", evidence)
            assert restarted._cache("cooldown") is not None
        assert len(calls) == after_first_open

    asyncio.run(run())


def test_logo_parallelism_and_cooldown_during_resolution(monkeypatch, tmp_path):
    async def run():
        service = artist_logo.ArtistLogos(tmp_path / "artist-logos.sqlite3")
        simultaneous = asyncio.Event()
        limited = asyncio.Event()
        entered = 0
        requests = []

        def response(request):
            requests.append(request.url)
            return httpx.Response(429, headers={"Retry-After": "7200"})

        async def find(_client, name, _releases):
            nonlocal entered
            entered += 1
            leader = entered == 1
            if entered == 3:
                simultaneous.set()
            await simultaneous.wait()
            async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
                if leader:
                    try:
                        await service._read(client, "https://itunes.apple.com/search")
                    finally:
                        limited.set()
                else:
                    await limited.wait()
                    await service._read(client, "https://music.apple.com/it/artist/fixture/1")

        monkeypatch.setattr(service, "_find", find)

        def evidence(native):
            async def load():
                return {"name": native}, []
            return load

        ids = ("41", "42", "43", "44")
        results = await asyncio.wait_for(asyncio.gather(
            *(service.get(native, evidence(native)) for native in ids)
        ), timeout=5)
        assert results == [False] * 4
        assert entered == 3 and len(requests) == 1
        await asyncio.to_thread(service._cache, "cooldown", save=(None, 0))
        recreated = artist_logo.ArtistLogos(service.path)
        assert recreated._cache("cooldown") is not None
        assert not await recreated.get("45", evidence("45"))
        assert service._cache("41") is None

    asyncio.run(run())
