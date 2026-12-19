import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.services import mornye_service as ms, tidal_edition as tidal


@pytest.mark.parametrize("title,album,isrc,native_isrc,identifier,duration,accepted", [
    ("Getting Older", "Happier Than Ever", "USUM72113423", "USUM72113423", "192569889", 244000, True),
    ("Bad Boy", "Bad Boy", "ITM382400152", "ITM382400167", "376129981", 161000, False),
    ("Moneylove", "Le cose cambiano", "ITRWL2300067", "ITRWL2300084", "335030019", 176000, False),
    ("CERTE COSE (Jam)", "LOCURA (Jam)", "ITUM72500297", "ITUM72401104", "388485258", 208000, False),
])
def test_catalogue_evidence(title, album, isrc, native_isrc, identifier, duration, accepted):
    source = dict(title=title, artist="Artist", album=album, isrc=isrc, duration_ms=duration,
                  disc_number=1, track_number=1, explicit=False)
    native = {**source, "id": f"tidal:{identifier}", "isrc": native_isrc, "audio_modes": "DOLBY_ATMOS"}
    if title.endswith("(Jam)"):
        native.update(title="CERTE COSE", album="LOCURA", duration_ms=219000)
    assert tidal._matches(source, native) is accepted
    # A shared barcode and identical track position provide independent release evidence.
    source["upc"] = native["upc"] = "196872232387"
    assert tidal._matches(source, native) is (not title.endswith("(Jam)"))
    native["explicit"] = True
    assert not tidal._matches(source, native)


def test_tidal_502_and_rate_limit_are_distinct():
    assert "servizio remoto" in ms._tidal_failure("Dolby Atmos is unavailable (HTTP 502 Bad Gateway)")
    assert "limite temporaneo" in ms._tidal_failure("HTTP 429 for /tickets")
    assert "non disponibile" in ms._tidal_failure("ATMOS_UNAVAILABLE")


@pytest.mark.parametrize("effective_id,suspended,count", [
    ("192569889", False, 2), ("192576406", False, 1), ("", True, 1),
])
def test_partial_album_tidal_native_id_end_to_end(monkeypatch, tmp_path, effective_id, suspended, count):
    tracks = [
        {"number": index, "title": title, "artist": "Billie Eilish", "url": f"https://open.spotify.com/track/{index:022}",
         "isrc": isrc, "disc_number": 1, "track_number": index, "duration_ms": 244000}
        for index, title, isrc in [(1, "Other track", "USUM72105923"), (2, "Getting Older", "USUM72113423")]
    ]
    album = "Happier Than Ever"
    original = "https://open.spotify.com/album/0000000000000000000001"
    candidate = {"kind": "album", "item": {"album_url": original},
                 "preview": {"title": album, "album": album, "artist": "Billie Eilish", "tracks": tracks},
                 "album_edition": {"tags": {"ALBUM": album}, "tracks": {}},
                 "atmos_evidence": {}}
    provider = MagicMock()
    provider.custom_search.side_effect = lambda _, options: (
        [{"id": "tidal:192569884", "name": album}] if options["filter"] == "album" else [])
    provider.get_album.return_value = {"id": "tidal:192569884", "name": album, "tracks": [
        {**tracks[1], "id": "tidal:192569889", "audio_modes": "DOLBY_ATMOS"},
    ]}
    monkeypatch.setitem(sys.modules, "mornye.extensions.provider",
                        SimpleNamespace(JSExtensionProvider=lambda *a, **k: provider))
    monkeypatch.setattr(ms, "_ensure_valid_registry_settings", lambda: None)
    monkeypatch.setattr(ms, "_tidal_is_suspended", lambda: suspended)
    monkeypatch.setattr(ms, "suspended_sources", lambda _: {"sources": [], "installed": ms.ATMOS_SERVICES})

    async def no_resolution(*args, **kwargs):
        return ""

    monkeypatch.setattr(ms, "_resolve_apple_music_url", no_resolution)
    seen = []

    async def download(**kwargs):
        name = kwargs["services"][0]
        seen.append((name, kwargs["urls"]))
        if name == "ext:apple-music":
            candidate["atmos_evidence"] = {"observations": []}
            return SimpleNamespace(succeeded=[], failed=[]), []
        path = kwargs["tmp_path"] / ("1.m4a" if name == "ext:amazon" else "2.m4a")
        path.write_text(name)
        if name == "ext:tidal-web":
            kwargs["tidal_paths"][path.resolve()] = effective_id
            assert kwargs["allow_fallback"] is False
            assert kwargs["selected_tracks"] == [tracks[1]]
        return SimpleNamespace(succeeded=[SimpleNamespace(file_path=path)], failed=[]), [path]

    def tagged(path):
        track = tracks[int(path.stem) - 1]
        return SimpleNamespace(tags={"title": [track["title"]], "artist": [track["artist"]],
                                     "isrc": [track["isrc"]]})

    monkeypatch.setattr(ms, "_run_mornye_download_request", download)
    monkeypatch.setattr(ms, "_finalize_atmos_track", lambda path, *args: path)
    monkeypatch.setattr("app.services.album_tags.mutagen.File", tagged)
    reporter = MagicMock()
    reporter.mornye_verification_paused.return_value = False
    if suspended:
        with pytest.raises(ms.VerificationPaused) as pause:
            asyncio.run(ms.download_mornye(candidate, [1, 2], tmp_path, "atmos", reporter))
        assert pause.value.providers == ["ext:tidal-web"]
        saved = list(tmp_path.rglob("*.m4a"))
    else:
        saved = asyncio.run(ms.download_mornye(candidate, [1, 2], tmp_path, "atmos", reporter))
    assert len(saved) == count
    assert seen[:2] == [("ext:amazon", [original]), ("ext:apple-music", [original])]
    if suspended:
        assert len(seen) == 2
    else:
        assert seen[2] == ("ext:tidal-web", [tidal.track_url("192569889")])


def test_effective_id_is_bound_to_the_actual_finished_file(monkeypatch, tmp_path):
    import logging

    observer = logging.getLogger(ms._AMAZON_TRACE_PROVIDER)
    selected = tmp_path / "reassembled.m4a"
    scope = {
        "output_path": tmp_path / "initial.m4a", "actual_path": str(selected),
        "track_id": "192569889", "dl_result": {"success": True}, "self": object(),
    }
    monkeypatch.delenv(ms._TIDAL_TRACE_ENV, raising=False)
    monkeypatch.setattr(ms, "_amazon_trace_frame", lambda *_: scope)
    observed = {}
    with ms._observe_apple_atmos(tmp_path, [], True, tidal=True, tidal_paths=observed):
        observer.info("[%s] Download finished: '%s'", "ext:tidal-web", "Getting Older")
        scope["output_path"] = tmp_path.parent / "other-job.m4a"
        scope["track_id"] = "192576406"
        observer.info("[%s] Download finished: '%s'", "ext:tidal-web", "Getting Older")
    assert observed == {selected: "192569889"}
