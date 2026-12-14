import asyncio
from unittest.mock import AsyncMock

import pytest

from app import main
from app.services import artist_catalog as catalog


def test_native_references_and_structured_credits():
    track = {
        "title": "Featuring fixture", "artist": "Band, Inc. & Friend", "album": "Release",
        "url": "https://www.deezer.com/track/32",
        "raw": {
            "album": {"id": 13, "title": "Release"},
            "contributors": [{"id": 11, "name": "Band, Inc."}, {"id": 12, "name": "Friend"}],
        },
    }
    nav = catalog.navigation(track, "track", main._is_artwork_url)
    assert nav["ref"] == {"catalog": "deezer", "id": "32"}
    assert nav["album"]["navigation"]["ref"] == {"catalog": "deezer", "id": "13"}
    assert [(a["name"], a["id"]) for a in nav["artists"]] == [("Band, Inc.", "11"), ("Friend", "12")]
    track.pop("raw")
    [credit] = catalog.navigation(track, "track", main._is_artwork_url)["artists"]
    assert credit["name"] == "Band, Inc. & Friend" and "id" not in credit
    assert not catalog.reference("https://www.deezer.com.other.example/track/32", "track")


def test_only_verified_editions_cross_catalogues():
    base = {"title": "Song", "artist": "Artist", "album": "Release", "isrc": "USUM72113423", "duration_ms": 244000}
    assert catalog.same_publication(base, {**base, "duration_ms": 244200}, "track")
    assert not catalog.same_publication(base, {**base, "album": "Release Deluxe"}, "track")
    assert not catalog.same_publication(base, {**base, "title": "Song (Live)"}, "track")
    assert not catalog.same_publication(base, {**base, "isrc": "USUM72105922"}, "track")
    assert not catalog.same_publication(base, base, "album")
    assert catalog.same_publication(
        {**base, "barcode": "196872232387"}, {**base, "barcode": "196872232387"}, "album")


def test_cache_coalesces_artist_lookups_and_keeps_homonyms(monkeypatch):
    catalog._cache.clear()
    rows = [{"id": 11, "name": "Artist"}, {"id": 12, "name": "Artist"}, {"id": 13, "name": "Artist 2"}]
    fetch = AsyncMock(return_value={"data": rows})
    monkeypatch.setattr(catalog, "_fetch", fetch)

    async def resolve():
        left, right = await asyncio.gather(*(catalog.resolve_artist("Artist", main._is_artwork_url) for _ in range(2)))
        assert [row["id"] for row in left] == ["11", "12"]
        assert left == right

    asyncio.run(resolve())
    fetch.assert_awaited_once()
    catalog._cache.clear()


def test_discography_pagination_keeps_native_editions_and_complete_dates(monkeypatch):
    responses = AsyncMock(side_effect=[
        {"id": 11, "name": "Artist"},
        {"next": "https://api.deezer.com/artist/11/albums?index=20", "data": [
            {"id": 1, "title": "Release", "release_date": "2024-01-19", "record_type": "album"},
            {"id": 2, "title": "Release Deluxe", "release_date": "2025", "record_type": "album"},
        ]},
    ])
    monkeypatch.setattr(catalog, "_read", responses)
    data = asyncio.run(main.artist_section("deezer", "11", "releases", 0))
    assert data["next_page"] == 1
    assert [row["navigation"]["ref"]["id"] for row in data["items"]] == ["1", "2"]
    assert [row["release_date"] for row in data["items"]] == ["2024-01-19", ""]
    assert [row["artist"] for row in data["items"]] == ["Artist", "Artist"]


def test_collaborations_require_native_performer_credits(monkeypatch):
    artist = {"id": 11, "name": "Artist"}
    track = {"id": 32, "title": "Song (feat. Friend)", "artist": artist}
    metadata = {**track, "contributors": [
        {**artist, "role": "Main"}, {"id": 12, "name": "Friend", "role": "Featured"},
    ]}
    read = AsyncMock(side_effect=[{"data": [track, {**track, "id": 33}]}, metadata,
                                  {**track, "id": 33, "contributors": [{**artist, "role": "Main"}]}])
    monkeypatch.setattr(catalog, "_read", read)
    items = asyncio.run(catalog.collaborations("11", main._is_artwork_url))
    assert [item["raw"]["id"] for item in items] == [32]


def test_catalogue_resolution_verifies_deezer_and_issues_a_standard_candidate(monkeypatch):
    monkeypatch.setattr(main, "_read_settings", lambda: {"service": "proxi-mornye"})
    monkeypatch.setattr(main, "_card_matches", lambda entries: [{"status": "missing"}] * len(entries))
    item = catalog.deezer_item({"id": 11, "title": "Native album", "artist": {"id": 12, "name": "Artist"}},
                               "album", main._is_artwork_url)
    fetch = AsyncMock(return_value=item)
    monkeypatch.setattr(catalog, "native_deezer", fetch)
    result = asyncio.run(main._resolve_catalog_item(main.CatalogResolveRequest(
        kind="album", catalog="deezer", native="11",
    )))
    assert result["navigation"]["ref"] == {"catalog": "deezer", "id": "11"}
    assert main._candidates.pop(result["id"])["item"]["url"] == "https://www.deezer.com/album/11"
    with pytest.raises(main.HTTPException) as error:
        asyncio.run(main._resolve_catalog_item(main.CatalogResolveRequest(
            kind="album", catalog="deezer", native="../search",
        )))
    assert error.value.status_code == 422
    fetch.assert_awaited_once()
