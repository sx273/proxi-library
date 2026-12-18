import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app import main
from app.services import mornye_service as ms


@pytest.fixture
def client(monkeypatch):
    mock = AsyncMock()
    mock.__aenter__.return_value = mock
    monkeypatch.setattr(ms, "_open_mornye", AsyncMock(return_value=mock))
    monkeypatch.setattr(ms, "_ensure_valid_registry_settings", lambda: None)

    async def inline(callback, *args):
        return callback(*args)

    monkeypatch.setattr(asyncio, "to_thread", inline)
    return mock


def test_album_evidence_is_private_and_cached(client, monkeypatch):
    url = "https://open.spotify.com/album/1xcWRxlgPGOEhzSeDUB0pS"
    item = ms._normalize_item({"name": "LOCURA (JAM)", "artists": "Lazza", "url": url}, "album")
    candidate = {"item": item, "service": "proxi-mornye", "kind": "album", "preview": None}
    monkeypatch.setattr(main, "_candidates", {"fixture": candidate})
    monkeypatch.setattr(main, "_prune_candidates", lambda: None)
    monkeypatch.setattr(main, "_coverage_tracklists", {})
    monkeypatch.setattr(main, "_track_ownership", lambda tracks: [
        {**track, "ownership": {"status": "missing", "formats": []}} for track in tracks
    ])
    client.get_playlist.return_value = ({"name": "LOCURA (JAM)", "upc": "001234"}, [{
        "title": "CERTE COSE (Jam)", "artist": "Lazza", "disc_number": 2, "track_number": 1,
        "duration_ms": 180000, "is_explicit": False, "extra_info": {"audio_modes": ["ATMOS"]},
        "external_urls": {"amazon": "https://music.amazon.it/tracks/B0FBKQ4HDX",
                          "spotify": "https://open.spotify.com/track/4kp1olvtPjAB3kMvnCK4W7"},
        "album_url": "https://music.amazon.it/albums/B0FBKPVRR8",
    }])
    probe = AsyncMock()
    monkeypatch.setattr(ms, "_probe_atmos_availability", probe)
    for _ in range(2):
        response = asyncio.run(main._load_candidate_preview("fixture"))
        assert response["dolby_atmos"] is True
        assert "atmos_evidence" not in response
    probe.assert_not_awaited()
    client.get_playlist.assert_awaited_once_with(url)
    evidence = candidate["atmos_evidence"]
    assert evidence["resolved"]["barcode"] == "001234"
    track = evidence["tracks"][1]
    assert track["explicit"] is False and track["atmos_marker"]
    assert (track["disc_number"], track["track_number"], track["duration_ms"]) == (2, 1, 180000)
    assert set(track["references"]) == {
        "amazon:track:B0FBKQ4HDX", "amazon:album:B0FBKPVRR8", "spotify:track:4kp1olvtPjAB3kMvnCK4W7",
    }


@pytest.mark.parametrize("marker", ["direct", "search", "none"])
def test_provider_resolution_is_separate_from_atmos_marker(client, monkeypatch, marker):
    calls = []

    class Provider:
        def __init__(self, ext_id, **kwargs):
            assert ext_id == "amazon"

        def check_availability(self, **kwargs):
            calls.append("checkAvailability")
            return {"available": True, "track_id": "B0HC4F69R5", "prepared_context": {"secret": "private"},
                    "quality": "ATMOS" if marker == "direct" else ""}

        def _call(self, method, *args):
            calls.append(method)
            return {"tracks": [{"id": "B0D968D6LQ", "title": "Bad Boy", "artist": "Finesse", "audio_modes": ["ATMOS"]}]} if marker == "search" else {}

        def close(self):
            pass

    monkeypatch.setitem(sys.modules, "mornye.extensions.provider", SimpleNamespace(JSExtensionProvider=Provider))
    monkeypatch.setattr(ms, "ATMOS_SERVICES", ["ext:amazon"])
    url = "https://open.spotify.com/track/2RtHstoMxzCZp3QaR5unjR"
    item = ms._normalize_item({"name": "Bad Boy", "artists": "Finesse", "url": url}, "track")
    client.get_track_metadata.return_value = {
        "title": "Bad Boy", "isrc": "ITM382400152", "duration_ms": 160591, "upc": "196872232387",
    }
    preview = asyncio.run(ms.preview_mornye(item, "track"))
    client.get_track_metadata.assert_awaited_once_with(url)
    assert preview["dolby_atmos"] == (marker != "none")
    assert calls == (["checkAvailability"] if marker == "direct" else ["checkAvailability", "customSearch"])
    evidence = preview["atmos_evidence"]
    assert evidence["resolved"]["isrc"] == "ITM382400152"
    assert "explicit" not in evidence["resolved"]
    entries = evidence["observations"]
    assert entries[0]["provider"] == "amazon" and entries[0]["available"]
    assert entries[0]["result"]["track_id"] == "B0HC4F69R5"
    assert entries[0]["atmos_marker"] == (marker == "direct")
    assert "private" not in str(evidence)
    if marker == "search":
        assert entries[1]["method"] == "customSearch" and entries[1]["result"]["id"] == "B0D968D6LQ"


def test_deferred_preview_shared_between_panels(client, monkeypatch):
    item = {"title": "Fixture", "artist": "Test", "url": "https://listen.tidal.com/album/456"}
    candidates = {key: {"item": item, "service": "proxi-mornye", "kind": "album"}
                  for key in ("first", "second")}
    monkeypatch.setattr(main, "_candidates", candidates)
    monkeypatch.setattr(main, "_metadata_cache", {})
    monkeypatch.setattr(main, "_prune_candidates", lambda: None)
    monkeypatch.setattr(main, "_track_ownership", lambda tracks: [
        {**track, "ownership": {"status": "missing", "formats": []}} for track in tracks])
    client.get_playlist.return_value = ({"name": "Fixture"}, [
        {"title": "Song", "artist": "Test", "url": "https://listen.tidal.com/track/1"}])
    probe = AsyncMock(return_value=True)
    monkeypatch.setattr(ms, "_probe_atmos_availability", probe)

    async def run():
        previews = await asyncio.gather(*(main._load_candidate_preview(k) for k in candidates))
        assert all(p["tracks"] and p["atmos_pending"] for p in previews)
        probe.assert_not_awaited()
        results = await asyncio.gather(*(main.candidate_atmos(k) for k in candidates))
        assert all(r["dolby_atmos"] for r in results)
        assert not (await main._load_candidate_preview("first"))["atmos_pending"]
        client.get_playlist.assert_awaited_once()
        probe.assert_awaited_once()

    asyncio.run(run())


@pytest.mark.parametrize("value", ["false", "0", "no", False])
def test_negative_marker(value):
    assert not ms._has_atmos_marker({"atmos": value})
    assert not ms._has_atmos_marker("NO_ATMOS")
    assert not ms._has_atmos_marker("ATMOSPHERE")
    assert ms._has_atmos_marker("EAC3_JOC")


def test_reference_albums_and_getting_older(client, monkeypatch):
    class Provider:
        def __init__(self, *args, **kwargs):
            pass

        def check_availability(self, **kwargs):
            return {"quality": "ATMOS", "title": "Original", "artist": "Lazza"}

        def _call(self, *args):
            return {"albums": [{"name": "LOCURA", "artist": "Lazza", "quality": "ATMOS"}]}

        def close(self):
            pass

    monkeypatch.setitem(sys.modules, "mornye.extensions.provider", SimpleNamespace(JSExtensionProvider=Provider))
    assert not ms._probe_extension_atmos_sync("amazon", "LOCURA (Jam)", "Lazza", "", "album")
    client.get_playlist.return_value = ({"name": "FERITE"}, [
        {"title": f"Track {n}", "artist": "Capo Plaza", "audio_modes": ["ATMOS"] if n == 1 else []}
        for n in (1, 2, 3)])
    preview = asyncio.run(ms.preview_mornye({"title": "FERITE", "artist": "Capo Plaza",
                                           "url": "https://fixture.invalid/album"}, "album"))
    assert [t["atmos_hint"] for t in preview["tracks"]] == [True, False, False]
    url = "https://music.amazon.it/tracks/B093JBJWDW"
    client.get_track_metadata.return_value = {"title": "Getting Older", "artists": "Billie Eilish",
                                            "external_url": url, "audio_modes": ["ATMOS"]}
    single = asyncio.run(ms.preview_mornye({"url": "https://open.spotify.com/track/4HOryCnbme0zBnF8LWij3f",
                                           "title": "Getting Older"}, "track"))
    assert single["dolby_atmos"] and single["tracks"][0]["external_url"] == url


@pytest.mark.parametrize(("title", "artist", "kind", "metadata"), [
    # Historical reference identifiers from REGRESSION_CASES.md and the Apple fixture.
    ("Getting Older", "Billie Eilish", "track", {"track_id": "B093JBJWDW", "atmos": ["DOLBY_ATMOS"]}),
    ("Bad Boy", "Finesse", "track", {"track_id": "B0D968D6LQ", "has_atmos": "Dolby Atmos"}),
    ("The Dark Side of the Moon", "Pink Floyd", "album", {"audio_modes": ["DOLBY_ATMOS"]}),
])
def test_legacy_atmos_reference_without_optional_ids(monkeypatch, title, artist, kind, metadata):
    class Provider:
        def __init__(self, *_args, **_kwargs):
            pass

        def check_availability(self, **kwargs):
            assert not kwargs["isrc"]
            return {"available": True, **metadata}

        def _call(self, *_args):
            return {"albums": [{"name": title, "artist": artist, **metadata}]}

        def close(self):
            pass

    monkeypatch.setitem(sys.modules, "mornye.extensions.provider", SimpleNamespace(JSExtensionProvider=Provider))
    assert ms._probe_extension_atmos_sync("amazon", title, artist, "", kind)


@pytest.mark.parametrize("outcome", ["suspended", "timeout", "unknown", "unavailable"])
def test_probe_outcomes_remain_distinct(monkeypatch, outcome):
    monkeypatch.setattr(ms, "ATMOS_SERVICES", ["ext:amazon"])
    monkeypatch.setattr(ms.provider_limits, "until", lambda _: int(outcome == "suspended"))

    def probe(*args):
        if outcome == "timeout":
            raise TimeoutError
        if outcome == "unavailable":
            args[-1].append({"available": False})
        return False

    monkeypatch.setattr(ms, "_probe_extension_atmos_sync", probe)
    observations = []
    detected = asyncio.run(ms._probe_atmos_availability({"title": "Bad Boy", "artist": "Finesse"},
                                                        "track", observations))
    assert not detected
    assert ms.atmos_probe_status(detected, observations) == outcome


def test_resolved_original_album_does_not_label_jam(client):
    client.get_playlist.return_value = ({"name": "LOCURA", "quality": "ATMOS"},
                                        [{"title": "CERTE COSE", "quality": "ATMOS"}])
    preview = asyncio.run(ms.preview_mornye({"title": "LOCURA (Jam)", "artist": "Lazza",
                                           "url": "https://open.spotify.com/album/1xcWRxlgPGOEhzSeDUB0pS"},
                                          "album", defer_probe=True))
    assert not preview["dolby_atmos"]
    assert preview["pending_probe"]["title"] == "LOCURA (Jam)"
    assert not any(track["atmos_hint"] for track in preview["tracks"])


@pytest.mark.parametrize("route", ["album", "direct", "candidate"])
def test_happier_than_ever_deferred_discovery(client, monkeypatch, route):
    """Exercise the legacy album search, sample and candidate-ID paths offline."""
    title = "Happier Than Ever"
    track = "Getting Older"
    artist = "Billie Eilish"
    item = {"title": title, "artist": artist, "url": "https://listen.tidal.com/album/456"}
    candidate = {"item": item, "service": "proxi-mornye", "kind": "album"}
    monkeypatch.setattr(main, "_candidates", {"fixture": candidate})
    monkeypatch.setattr(main, "_metadata_cache", {})
    monkeypatch.setattr(main, "_prune_candidates", lambda: None)
    monkeypatch.setattr(main, "_track_ownership", lambda tracks: [
        {**row, "ownership": {"status": "missing", "formats": []}} for row in tracks])
    client.get_playlist.return_value = ({"name": title}, [
        {"title": track, "artist": artist, "url": "https://listen.tidal.com/track/123"}])
    calls = []

    class Provider:
        def __init__(self, ext_id, **kwargs):
            self.ext = ext_id

        def _call(self, method, query, options):
            calls.append((self.ext, method, query))
            if options["filter"] in {"albums", "album"}:
                if route == "album":
                    return {"albums": [{"name": title, "audioModes": ["DOLBY_ATMOS"]}]}
                return {}
            return {"tracks": [{"id": "123", "title": track}]}

        def check_availability(self, **kwargs):
            calls.append((self.ext, "checkAvailability", kwargs["options"]))
            assert kwargs["track_name"] == track
            if route == "direct" or kwargs["options"] == {"id": "123"}:
                return {"quality": {"has_atmos": True}}
            return {"available": False}

        def close(self):
            pass

    monkeypatch.setitem(sys.modules, "mornye.extensions.provider", SimpleNamespace(JSExtensionProvider=Provider))
    monkeypatch.setattr(ms.provider_limits, "until", lambda _: 0)

    async def run():
        preview = await main._load_candidate_preview("fixture")
        assert preview["atmos_pending"] and not calls
        result = await main.candidate_atmos("fixture")
        assert result["dolby_atmos"] and result["atmos_status"] == "available"
        assert result["hinted_tracks"] == ([] if route == "album" else [1])
        assert calls[0] == ("amazon", "customSearch", f"{artist} {title}")
        if route == "candidate":
            assert calls[-1] == ("amazon", "checkAvailability", {"id": "123"})
        assert (await main._load_candidate_preview("fixture"))["dolby_atmos"]
        client.get_playlist.assert_awaited_once()

    asyncio.run(run())


@pytest.mark.parametrize(("title", "result", "detected"), [
    ("Happier Than Ever", {"quality": "ATMOS"}, False),
    ("Happier Than Ever", {"title": "Happier Than Ever (Deluxe Edition)", "artist": "Billie Eilish", "quality": "ATMOS"}, True),
    ("Happier Than Ever", {"title": "Happier Than Ever (Deluxe Edition)", "artist": "Other", "quality": "ATMOS"}, False),
    ("Happier Than Ever (2015 Remastered)", {"title": "Happier Than Ever", "artist": "Billie Eilish", "quality": "ATMOS"}, True),
    ("Happier Than Ever", {"title": "Happier Than Ever (Live)", "artist": "Billie Eilish", "quality": "ATMOS"}, False),
    ("Happier Than Ever", {"title": "Happier Than Ever (Remix)", "artist": "Billie Eilish", "quality": "ATMOS"}, False),
])
def test_atmos_search_requires_recording_evidence(monkeypatch, title, result, detected):
    provider = SimpleNamespace(_call=lambda *_: {"albums": [result]}, close=lambda: None)
    monkeypatch.setitem(sys.modules, "mornye.extensions.provider", SimpleNamespace(JSExtensionProvider=lambda *a, **k: provider))
    monkeypatch.setattr(ms.provider_limits, "until", lambda _: 0)
    assert ms._probe_extension_atmos_sync("amazon", title, "Billie Eilish", "", "album") is detected


@pytest.mark.parametrize("initial", ["timeout", "suspended", "unknown"])
def test_candidate_atmos_retries_inconclusive_probe(monkeypatch, initial):
    candidate = {"item": {"title": "Getting Older"}, "service": "proxi-mornye", "kind": "track",
                 "preview": {"tracks": [{"number": 1}], "availability": {}},
                 "_pending_probe": {"title": "Getting Older"}, "atmos_evidence": {}}
    monkeypatch.setattr(main, "_candidates", {"fixture": candidate})
    monkeypatch.setattr(main, "_metadata_cache", {})
    monkeypatch.setattr(main, "_prune_candidates", lambda: None)
    calls = []

    async def probe(_item, _kind, observations):
        calls.append(None)
        if len(calls) == 1:
            observations.append({"probe_status": initial})
            return False
        return True

    monkeypatch.setattr(ms, "_probe_atmos_availability", probe)

    async def run():
        assert (await main.candidate_atmos("fixture"))["atmos_status"] == initial
        assert not main._metadata_cache
        assert (await main.candidate_atmos("fixture"))["atmos_status"] == "available"
        assert main._metadata_cache
        assert (await main.candidate_atmos("fixture"))["atmos_status"] == "available"
        assert len(calls) == 2

    asyncio.run(run())


def test_atmos_temporary_provider_error_is_not_a_negative(monkeypatch):
    provider = SimpleNamespace(
        check_availability=lambda **_: {"available": False, "statusCode": 503},
        _call=lambda *_: {},
        close=lambda: None,
    )
    monkeypatch.setitem(sys.modules, "mornye.extensions.provider", SimpleNamespace(JSExtensionProvider=lambda *a, **k: provider))
    monkeypatch.setattr(ms.provider_limits, "until", lambda _: 0)
    monkeypatch.setattr(ms, "ATMOS_SERVICES", ["ext:amazon"])
    observed = []
    detected = asyncio.run(ms._probe_atmos_availability(
        {"title": "Getting Older", "artist": "Billie Eilish"}, "track", observed))
    assert ms.atmos_probe_status(detected, observed) == "unknown"
