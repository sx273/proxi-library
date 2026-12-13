"""Synthetic catalogue responses. No provider or media traffic."""

import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.services import mornye_service as ms


@pytest.fixture
def amazon(monkeypatch):
    provider = MagicMock()
    monkeypatch.setitem(sys.modules, "mornye.extensions.provider",
                        SimpleNamespace(JSExtensionProvider=lambda *a, **kw: provider))
    monkeypatch.setattr(ms, "suspended_sources", lambda _: {"sources": [], "blocked": False})

    async def inline(callback, *args):
        return callback(*args)

    monkeypatch.setattr(asyncio, "to_thread", inline)
    return provider


def fixture(amazon, title="Bad Boy", artist="Finesse", release="Bad Boy", count=1):
    # Album IDs and metadata in these fixtures are synthetic unless supplied in the case.
    aid = "B0FBKPVRR8" if count > 1 else "B000000001"
    tracks = []
    native = []
    for i in range(1, count + 1):
        name = title if i == 1 else f"Track {i}"
        asin = "B0D968D6LQ" if i == 1 and title == "Bad Boy" else f"B1234567{i:02}"
        track = dict(number=i, title=name, artist=artist, album=release, track_number=i, disc_number=1,
                     isrc=f"ITM382400{i:03}", duration_ms=160591, url=f"https://open.spotify.com/track/{i:022}")
        tracks.append(track)
        native.append(dict(id=asin, name=name, artists=artist, album_id=aid, track_number=i,
                           disc_number=1, duration_ms=161000, isrc=track["isrc"],
                           external_urls=f"https://music.amazon.it/tracks/{asin}"))
    album = dict(id=aid, name=release + " [Explicit]", artists=artist, tracks=native, total_tracks=count,
                 album_url=f"https://music.amazon.it/albums/{aid}")
    amazon.custom_search.return_value = [dict(id=aid, name=release, artists=artist)]
    amazon.get_album.return_value = album
    return {
        "kind": "track" if count == 1 else "album",
        "complete_tracklist": True,
        "item": {"album_url": "https://open.spotify.com/album/1xcWRxlgPGOEhzSeDUB0pS"},
        "preview": dict(album=release, title=release, artist=artist, tracks=tracks),
        "album_edition": {"tags": {}, "tracks": {t["number"]: t for t in tracks}},
        "atmos_evidence": {"source": {}, "resolved": {}, "search": {}, "tracks": {}, "observations": []},
    }


def resolve(candidate, full=False):
    return asyncio.run(ms._amazon_atmos_sources(candidate, candidate["preview"]["tracks"], ["original"], full))


def test_bad_boy_ignores_unverified_compilation_hint(amazon):
    candidate = fixture(amazon)
    track = candidate["preview"]["tracks"][0]
    track.update(title="Bad Boy (feat. Shiva, Capo Plaza)", artist="Finesse, Shiva, Capo Plaza, AVA",
                 isrc="ITM382400152")
    amazon.get_album.return_value["tracks"][0]["isrc"] = track["isrc"]
    candidate["atmos_evidence"]["observations"] = [
        {"provider": "amazon", "kind": "track", "method": "checkAvailability", "result": {"track_id": "B0HC4F69R5"}}
    ]
    assert resolve(candidate) == ["https://music.amazon.it/tracks/B0D968D6LQ"]
    assert resolve(candidate) == ["https://music.amazon.it/tracks/B0D968D6LQ"]
    amazon.custom_search.assert_called_once()
    amazon.get_album.assert_called_once()


def test_locura_verified_album_and_retry_use_original_positions(amazon):
    candidate = fixture(amazon, "CERTE COSE (Jam)", "Lazza", "LOCURA (JAM)", 7)
    candidate["atmos_evidence"]["observations"] = [
        {"kind": "album", "method": "customSearch", "provider": "amazon",
         "result": {"id": "B0FBKPVRR8", "title": "LOCURA (Jam)", "artist": "Lazza"}}
    ]
    assert resolve(candidate, True) == ["https://music.amazon.it/albums/B0FBKPVRR8"]
    tracks = candidate["preview"]["tracks"]
    urls = asyncio.run(ms._amazon_atmos_sources(candidate, [tracks[4]], ["original"], False))
    assert urls == [amazon.get_album.return_value["tracks"][4]["external_urls"]]
    amazon.custom_search.assert_not_called()
    amazon.get_album.assert_called_once_with("B0FBKPVRR8")


def test_moneylove_compilation_allowed_when_selected(amazon):
    candidate = fixture(amazon, "Moneylove", "Massimo Pericolo", "Compilation")
    assert resolve(candidate) == [amazon.get_album.return_value["tracks"][0]["external_urls"]]


def test_native_track_hint_and_album_selector_agree(amazon):
    candidate = fixture(amazon, "Getting Older", "Billie Eilish", "Happier Than Ever")
    album = amazon.get_album.return_value
    track = album["tracks"][0]
    track.update(id="B093JDNKFD", album_name="Happier Than Ever",
                 external_urls=album["album_url"] + "?trackAsin=B093JDNKFD")
    amazon.get_track.return_value = track
    candidate["atmos_evidence"]["search"]["references"] = ["amazon:track:B093JDNKFD"]
    assert resolve(candidate) == ["https://music.amazon.it/tracks/B093JDNKFD"]
    amazon.get_track.assert_called_once_with("B093JDNKFD")
    amazon.custom_search.assert_not_called()


def test_partial_selection_never_uses_album_or_reorders_tracks(amazon):
    candidate = fixture(amazon, "Moneylove", "Massimo Pericolo", "LE COSE CAMBIANO", 16)
    album = amazon.get_album.return_value
    album["tracks"].reverse()
    tracks = candidate["preview"]["tracks"]
    actual = asyncio.run(ms._amazon_atmos_sources(candidate, [tracks[0], tracks[5]], ["one", "two"], False))
    assert actual == [album["tracks"][-1]["external_urls"], album["tracks"][-6]["external_urls"]]


def test_only_amazon_attempt_receives_native_url(amazon, monkeypatch, tmp_path):
    candidate = fixture(amazon)
    original = candidate["preview"]["tracks"][0]["url"]
    requests = []

    async def download(**kwargs):
        requests.append((kwargs["services"], kwargs["urls"]))
        return SimpleNamespace(succeeded=[], failed=[]), []

    async def apple(*args, **kwargs):
        return ""

    monkeypatch.setattr(ms, "_ensure_valid_registry_settings", lambda: None)
    monkeypatch.setattr(ms, "_run_mornye_download_request", download)
    monkeypatch.setattr(ms, "_resolve_apple_music_url", apple)
    monkeypatch.setattr(ms, "_signed_session_scope", lambda _: None)
    reporter = MagicMock()
    reporter.mornye_verification_paused.return_value = False
    with pytest.raises(RuntimeError):
        asyncio.run(ms.download_mornye(candidate, [1], tmp_path, "atmos", reporter))
    assert requests == [
        (["ext:amazon"], ["https://music.amazon.it/tracks/B0D968D6LQ"]),
        (["ext:apple-music"], [original]), (["ext:tidal-web"], [original]),
    ]


@pytest.mark.parametrize("reason", ["ambiguous", "isrc", "version", "duration", "explicit", "url",
                                   "edition", "barcode", "timeout", "suspended", "incomplete"])
def test_uncertain_identity_keeps_original(amazon, monkeypatch, reason):
    candidate = fixture(amazon, "Getting Older", "Billie Eilish", "Happier Than Ever")
    album = amazon.get_album.return_value
    native = album["tracks"][0]
    if reason == "ambiguous":
        amazon.custom_search.return_value.append(dict(amazon.custom_search.return_value[0], id="B000000002"))
    elif reason == "isrc":
        native["isrc"] = "ITM382400099"
    elif reason == "version":
        native["name"] += " (Live)"
    elif reason == "duration":
        native["duration_ms"] += 5000
    elif reason == "explicit":
        candidate["atmos_evidence"]["resolved"]["explicit"] = True
        native["explicit"] = False
    elif reason == "url":
        native["external_urls"] = "https://music.amazon.it/tracks/B000000008"
    elif reason == "edition":
        album["name"] += " Deluxe"
    elif reason == "barcode":
        candidate["atmos_evidence"]["search"]["upc"] = "196872232387"
        album["upc"] = "196872232388"
    elif reason == "timeout":
        amazon.get_album.side_effect = TimeoutError
    elif reason == "suspended":
        monkeypatch.setattr(ms, "suspended_sources", lambda _: {"blocked": False, "sources": [{"provider": "ext:amazon"}]})
    else:
        native["isrc"] = ""
    assert resolve(candidate) == ["original"]
    if reason == "suspended":
        amazon.custom_search.assert_not_called()
    if reason in {"suspended", "ambiguous"}:
        amazon.get_album.assert_not_called()
