"""Synthetic catalogue responses. No provider or media traffic."""

import asyncio
import json
import logging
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
    amazon.get_album.return_value["tracks"][0].update(
        isrc=track["isrc"], artists="Finesse feat. Shiva, Capo Plaza & Ava",
    )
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


def test_amazon_attempt_preserves_original_url(amazon, monkeypatch, tmp_path):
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
        (["ext:amazon"], [original]),
        (["ext:apple-music"], [original]), (["ext:tidal-web"], [original]),
    ]
    amazon.check_availability.assert_not_called()


def test_edition_trace_reports_rejection_verification_and_cache(amazon, monkeypatch, caplog):
    monkeypatch.setattr(ms.logger, "propagate", True)
    monkeypatch.setenv("PROXI_AMAZON_ATMOS_TRACE", "1")
    candidate = fixture(amazon, "CERTE COSE (Jam)", "Lazza", "LOCURA (JAM)", 7)
    original = candidate["item"]["album_url"] + "?token=private#fragment"
    tracks = candidate["preview"]["tracks"]
    native = amazon.get_album.return_value["tracks"][1]
    with caplog.at_level(logging.INFO, logger=ms.logger.name):
        asin = native["id"]
        native["id"] = "B000000008"
        assert asyncio.run(ms._amazon_atmos_sources(candidate, tracks, [original], True)) == [original]
        native["id"] = asin
        candidate.pop("_amazon_edition")
        expected = [amazon.get_album.return_value["album_url"]]
        assert asyncio.run(ms._amazon_atmos_sources(candidate, tracks, [original], True)) == expected
        assert asyncio.run(ms._amazon_atmos_sources(candidate, tracks, [original], True)) == expected

    marker = "Amazon Atmos trace resolver "
    events = [json.loads(record.message.removeprefix(marker)) for record in caplog.records
              if record.message.startswith(marker)]
    rejected, verified, cached = events
    assert rejected["reason"] == "invalid_reference"
    assert rejected["asin"] == "B0FBKPVRR8"
    assert (rejected["compared"], rejected["matched"]) == (7, 6)
    assert rejected["source"] == rejected["selected"] == ["spotify:album:1xcWRxlgPGOEhzSeDUB0pS"]
    assert verified["reason"] == "verified"
    assert verified["matched"] == 7
    assert verified["selected"] == ["amazon:album:B0FBKPVRR8"]
    assert cached["origin"] == "cache"
    assert "private" not in caplog.text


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


def test_amazon_normalizes_feature_without_losing_jam_qualifier():
    from app.services.amazon_edition import _matches_track

    source = {"title": "MEZZE VERITÀ feat. Kid Yugi (Jam)", "artist": "Lazza, Kid Yugi",
              "track_number": 6, "duration_ms": 226424}
    native = {"name": "MEZZE VERITÀ (Jam)", "artists": "Lazza & Kid Yugi",
              "track_number": 6, "duration_ms": 226000, "explicit": True}
    assert _matches_track(source, native, True)
    assert not _matches_track(source, native, False)
    for name in ("MEZZE VERITÀ", "MEZZE VERITÀ (Live)", "MEZZE VERITÀ (Remix)",
                 "MEZZE VERITÀ (Jam + Opera)"):
        assert not _matches_track(source, {**native, "name": name}, True)
    assert not _matches_track(source, {**native, "artists": "Lazza & Other"}, True)
    assert not _matches_track(source, {**native, "version": "alternate take"}, True)


def test_amazon_preserves_explicit_provenance():
    from app.services.amazon_edition import _matches_track

    raw = SimpleNamespace(is_explicit=False, model_fields_set={"is_explicit"})
    source = {"title": "Bad Boy (feat. Shiva, Capo Plaza)", "artist": "Finesse, Shiva, Capo Plaza, AVA",
              "isrc": "ITM382400152"}
    native = {"name": source["title"], "artists": "Finesse feat. Shiva, Capo Plaza & Ava",
              "isrc": source["isrc"], "explicit": True}
    assert "explicit" not in ms._catalog_evidence(raw, "track")
    assert _matches_track({**source, **ms._catalog_evidence(raw, "track")}, native, False)
    assert not _matches_track({**source, **ms._catalog_evidence({"explicit": False}, "track")}, native, False)
    assert not _matches_track({**source, "title": source["title"] + " (Clean)"}, native, False)


def test_single_track_recovers_missing_isrc_once(amazon):
    candidate = fixture(amazon)
    row = amazon.get_album.return_value["tracks"][0]
    amazon.get_track.return_value = row.copy()
    row["isrc"] = ""
    assert resolve(candidate) == [row["external_urls"]]
    assert resolve(candidate) == [row["external_urls"]]
    amazon.get_track.assert_called_once_with(row["id"])


@pytest.mark.parametrize("conflict", ["album_id", "id", "isrc", "explicit"])
def test_track_detail_rejects_conflicting_identity(amazon, conflict):
    candidate = fixture(amazon)
    row = amazon.get_album.return_value["tracks"][0]
    detail = row.copy()
    detail[conflict] = True if conflict == "explicit" else "conflict"
    candidate["atmos_evidence"]["resolved"]["explicit"] = False
    amazon.get_track.return_value = detail
    row["isrc"] = ""
    assert resolve(candidate) == ["original"]


def test_partial_edition_preserves_verified_tracks_and_source_order(amazon):
    candidate = fixture(amazon, "CERTE COSE (Jam)", "Lazza", "LOCURA (JAM)", 7)
    rows = amazon.get_album.return_value["tracks"]
    rows[2]["name"] += " (Live)"
    assert resolve(candidate, full=True) == ["original"]
    tracks = candidate["preview"]["tracks"]
    actual = asyncio.run(ms._amazon_atmos_sources(
        candidate, [tracks[3], tracks[2], tracks[0]], ["four", "three", "one"], False,
    ))
    assert actual == [rows[3]["external_urls"], "three", rows[0]["external_urls"]]
    amazon.get_track.assert_not_called()


def test_album_without_isrc_requires_complete_context(amazon):
    candidate = fixture(amazon, "CERTE COSE (Jam)", "Lazza", "LOCURA (JAM)", 7)
    album = amazon.get_album.return_value
    album["release_date"] = candidate["album_edition"]["tags"]["DATE"] = "2025-06-04"
    for row in album["tracks"]:
        row["isrc"] = ""
    assert resolve(candidate, full=True) == [album["album_url"]]
    candidate.pop("_amazon_edition")
    album["tracks"][2]["name"] += " (Live)"
    assert resolve(candidate, full=True) == ["original"]
    amazon.get_track.assert_not_called()


def test_search_model_default_does_not_reenter_amazon_as_explicit_false(amazon):
    candidate = fixture(amazon)
    model = SimpleNamespace(is_explicit=False, model_dump=lambda: {"is_explicit": False})
    normalized = ms._normalize_item(model, "track")
    assert normalized["raw"]["is_explicit"] is False
    candidate["atmos_evidence"]["search"] = normalized["atmos_search_evidence"]
    amazon.get_album.return_value["tracks"][0]["explicit"] = True
    assert resolve(candidate) == ["https://music.amazon.it/tracks/B0D968D6LQ"]


def test_full_album_can_match_native_atmos_isrc_with_independent_context(amazon):
    candidate = fixture(amazon, "Getting Older", "Billie Eilish", "Happier Than Ever", 2)
    album = amazon.get_album.return_value
    album["release_date"] = candidate["album_edition"]["tags"]["DATE"] = "2021-07-30"
    album["tracks"][0]["isrc"] = "USABC2100099"
    assert resolve(candidate, full=True) == [album["album_url"]]
    assert candidate["_amazon_edition"][1]["equivalent_isrcs"] == {1: "USABC2100099"}
    candidate.pop("_amazon_edition")
    album["tracks"][0]["duration_ms"] += 5000
    assert resolve(candidate, full=True) == ["original"]
