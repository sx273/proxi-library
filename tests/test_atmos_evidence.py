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
            return {"tracks": [{"id": "B0D968D6LQ", "audio_modes": ["ATMOS"]}]} if marker == "search" else {}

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
