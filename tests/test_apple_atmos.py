from unittest.mock import MagicMock

import pytest

from app.services import mornye_service as ms


TRACK = {
    "id": "1756487772", "name": "Bad Boy (feat. Shiva, Capo Plaza & AVA)",
    "artists": "Finesse, Shiva, Capo Plaza, AVA", "isrc": "ITM382400152",
    "album_name": "Bad Boy (feat. Shiva, Capo Plaza & AVA) - Single", "duration_ms": 160591, "audio_modes": "DOLBY_ATMOS",
    "external_urls": "https://music.apple.com/it/album/bad-boy/1756487771?i=1756487772",
}


def pick(*rows):
    return ms._pick_apple_music_url(
        rows, "Bad Boy (feat. Shiva, Capo Plaza)", "Finesse, Shiva, Capo Plaza, AVA",
        "track", album="Bad Boy (feat. Shiva, Capo Plaza)", isrc=TRACK["isrc"], duration_ms=160591,
    )


def test_apple_native_url_requires_matching_id_and_slug():
    assert pick(TRACK) == TRACK["external_urls"]
    assert pick({**TRACK, "external_urls": "https://music.apple.com/us/song/1756487772"}) == ""
    assert pick({**TRACK, "external_urls": TRACK["external_urls"].replace("?i=1756487772", "")}) == ""
    assert not pick({**TRACK, "external_urls": TRACK["external_urls"].replace("1756487772", "1756487773")})


def test_apple_rejects_unrelated_or_ambiguous_candidates():
    assert pick({**TRACK, "isrc": "USAAA0000001"}, TRACK) == TRACK["external_urls"]
    assert not pick({**TRACK, "album_name": "Compilation"})
    assert not pick({**TRACK, "name": "Bad Boy (Live)"})
    alternate = {**TRACK, "id": "1756487773", "external_urls": TRACK["external_urls"].replace("1756487772", "1756487773")}
    assert not pick(TRACK, alternate)
    assert pick({**alternate, "audio_modes": ""}, TRACK) == TRACK["external_urls"]
    assert pick({**TRACK, "audio_modes": ""}) == TRACK["external_urls"]


def test_prepared_track_keeps_original_metadata(monkeypatch):
    from mornye.extensions import provider

    fake = MagicMock()
    fake.check_availability.return_value = {"available": True, "track_id": TRACK["id"],
                                           "prepared_context": {"track": TRACK}}
    monkeypatch.setattr(provider, "JSExtensionProvider", lambda *args, **kwargs: fake)
    args = dict(title=TRACK["name"], artist=TRACK["artists"], isrc=TRACK["isrc"], album="Bad Boy", duration_ms=160591)
    assert ms._search_apple_music_extension_sync("Bad Boy Finesse", "track", **args) == [TRACK]
    fake.get_track.assert_not_called()
    fake.custom_search.assert_not_called()
    fake.close.assert_called_once()


@pytest.mark.parametrize("reason,category", [
    ("HTTP 403 SUPPORTER_REQUIRED secret", "SUPPORTER_REQUIRED"),
    ("APPLE_CODEC_UNAVAILABLE secret", "APPLE_CODEC_UNAVAILABLE"),
    ("quality_unavailable secret", "quality_unavailable"),
    ("download_failed secret", "unknown"),
])
def test_apple_trace_sanitizes_categories(reason, category):
    result = ms._apple_trace_error(reason)
    assert result["category"] == category
    assert "secret" not in repr(result)


@pytest.mark.parametrize("service,quality,expected", [
    ("ext:apple-music", "DOLBY_ATMOS", "apple"),
    ("ext:apple-music", "LOSSLESS", "apple"),
    ("ext:tidal-web", "DOLBY_ATMOS", "ext:tidal-web"),
])
def test_download_request_uses_public_alias_for_apple(
    monkeypatch, tmp_path, service, quality, expected,
):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from mornye import DownloadOptions, MornyeConfig

    client = AsyncMock()
    client.__aenter__.return_value = client
    client.application_config = MagicMock(return_value=MornyeConfig.from_legacy_options(
        DownloadOptions(output_dir=str(tmp_path), services=[expected], quality=quality),
    ))
    client.download_request.return_value = SimpleNamespace(succeeded=[], failed=[])
    opener = AsyncMock(return_value=client)
    monkeypatch.setattr(ms, "_open_mornye", opener)
    reporter = MagicMock()
    asyncio.run(ms._run_mornye_download_request(
        urls=[TRACK["external_urls"]], tmp_path=tmp_path, services=[service],
        quality=quality, allow_fallback=False, transcode_to=None,
        selected_tracks=[{"number": 1}], reporter=reporter, log_label="test",
    ))
    assert opener.call_args.kwargs["services"] == [expected]
    assert opener.call_args.kwargs["quality"] == quality
    assert client.download_request.call_args.args[0].config.download.quality == quality


def test_mornye_236_adapter_keeps_apple_alias(tmp_path):
    from importlib.metadata import version

    from mornye import DownloadOptions, DownloadRequest, MornyeConfig
    from mornye.application.legacy_download_adapter import LegacyDownloadAdapter
    from mornye.application.provider_resolver import ProviderResolver
    from mornye.extensions.catalog import extension_id

    if version("mornye") != "2.3.6":
        pytest.skip("Regression specific to the Mornye 2.3.6 adapter")
    for service, expected in (("ext:apple-music", "apple-web"), ("apple", "apple-music"),
                              ("ext:amazon", "amazon")):
        options = DownloadOptions(output_dir=str(tmp_path), services=[service], quality="DOLBY_ATMOS")
        request = DownloadRequest(sources=[TRACK["external_urls"]],
                                  config=MornyeConfig.from_legacy_options(options))
        provider, = ProviderResolver().resolve(request)
        adapter = LegacyDownloadAdapter(None, options=options)
        assert extension_id(adapter._service_name(provider)) == expected
        assert request.config.download.quality == "DOLBY_ATMOS"


@pytest.mark.parametrize("reason,category", [
    ("Bridge timeout for session.signedFetch", "bridge_timeout"),
    ("Apple Music is still preparing this song (timeout)", "still_preparing"),
    ("Apple Music download timed out", "provider_timeout"),
    ("download timeout", "transfer_timeout"),
    ("Timeout (180s) calling download", "runtime_timeout"),
    ("ReadTimeout", "gateway_timeout"),
])
def test_apple_timeout_sources(reason, category):
    assert ms._apple_trace_error(reason)["category"] == category


def test_apple_gateway_trace_is_correlated_and_sanitized(monkeypatch, tmp_path, caplog):
    import logging

    monkeypatch.setattr(ms.logger, "propagate", True)
    provider = logging.getLogger(ms._AMAZON_TRACE_PROVIDER)
    signed = logging.getLogger("mornye.core.signed_session_mobile")
    original_levels = (provider.level, signed.level)
    owner = object()
    contexts = {
        "_do_download_async": {"output_path": tmp_path / "output.m4a", "self": owner},
        "_session_signed_fetch_handler": {"path": "/dl/app/status/private-id", "self": owner},
    }
    monkeypatch.setenv("PROXI_APPLE_ATMOS_TRACE", "1")
    monkeypatch.setattr(ms, "_amazon_trace_frame", lambda _, name: contexts[name])
    with caplog.at_level(logging.INFO), ms._observe_apple_atmos(tmp_path, [TRACK["external_urls"]], True):
        provider.info("[%s] Download starting: '%s' — %s · quality=%s · track_id=%s → %s",
                      "ext:apple-music", "title", "artist", "DOLBY_ATMOS", TRACK["id"], "name")
        signed.info("[signed_session:zarz-v2] Audio source responded HTTP 200 in 0.1s")
        contexts["_session_signed_fetch_handler"]["self"] = object()
        signed.warning("[signed_session:zarz-v2] Turnstile automatico fallito private")
    events = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Apple Atmos trace")]
    assert any("stage=media_preparation" in line and "200" in line for line in events)
    assert all("private" not in line and "outcome='failed'" not in line for line in events)
    assert not any("stage=authentication" in line for line in events)
    assert (provider.level, signed.level) == original_levels


def test_tidal_trace_correlates_native_id_and_sanitizes_gateway_errors(monkeypatch, tmp_path, caplog):
    import logging

    monkeypatch.setattr(ms.logger, "propagate", True)
    provider = logging.getLogger(ms._AMAZON_TRACE_PROVIDER)
    signed = logging.getLogger("mornye.core.signed_session_mobile")
    original_levels = (provider.level, signed.level)
    owner = object()
    contexts = {
        "_do_download_async": {
            "output_path": tmp_path / "output.m4a", "self": owner,
            "avail": {"quality": {"max_quality": "LOSSLESS", "has_atmos": True}},
        },
        "_session_signed_fetch_handler": {
            "path": "https://example.test/v1/dl/alternate?token=private", "self": owner,
            "body": {"endpoint": "manifests", "formats": ["EAC3_JOC"]},
        },
    }
    monkeypatch.setenv(ms._TIDAL_TRACE_ENV, "1")
    monkeypatch.setattr(ms, "_amazon_trace_frame", lambda _, name: contexts[name])
    with caplog.at_level(logging.INFO), ms._observe_apple_atmos(
        tmp_path, ["https://tidal.com/browse/track/192569889?token=private"], True, tidal=True,
    ):
        provider.info("[%s] Download starting: '%s' — %s · quality=%s · track_id=%s → %s",
                      "ext:tidal-web", "title", "artist", "DOLBY_ATMOS", "192569889", "name")
        signed.info("[signed_session:zarz-v2] Audio source responded HTTP 502 in 0.1s")
        provider.warning("[%s] Download FAILED for '%s': %s", "ext:tidal-web", "title",
                         "HTTP 502 at https://example.test/?token=private")
        contexts["_session_signed_fetch_handler"]["self"] = object()
        signed.info("[signed_session:zarz-v2] Audio source responded HTTP 429 in 0.1s")
    events = [r.getMessage() for r in caplog.records if r.getMessage().startswith("TIDAL Atmos trace")]
    assert any("tidal:track:192569889" in line for line in events)
    assert any("'effective_id': '192569889'" in line and "'atmos_marker': True" in line for line in events)
    assert any("stage=media_preparation" in line and "502" in line for line in events)
    assert any("bad_gateway" in line for line in events)
    assert all("private" not in line and "429" not in line for line in events)
    assert (provider.level, signed.level) == original_levels


def test_historical_apple_audio_modes_alone_are_enough_for_direct_bad_boy(monkeypatch):
    from mornye.extensions import provider

    extension = MagicMock()
    extension.check_availability.return_value = {"audio_modes": TRACK["audio_modes"]}
    monkeypatch.setattr(provider, "JSExtensionProvider", lambda *_args, **_kwargs: extension)
    assert ms._probe_extension_atmos_sync("apple-music", TRACK["name"], TRACK["artists"], "", "track")
    extension._call.assert_not_called()


def test_apple_album_retry_rejects_wrong_position_and_uses_exact_isrc(monkeypatch):
    from mornye.extensions import provider

    fake = MagicMock()
    source = {"number": 4, "track_number": 4, "title": TRACK["name"], "artist": TRACK["artists"],
              "album": TRACK["album_name"], "isrc": TRACK["isrc"], "duration_ms": TRACK["duration_ms"]}
    wrong_position = {**TRACK, "track_number": 3, "audio_modes": "STEREO"}
    wrong = {**TRACK, "id": "1756487773", "isrc": "ITM382400153",
             "external_urls": TRACK["external_urls"].replace("1756487772", "1756487773")}
    correct = {**TRACK, "id": "1756487774",
               "external_urls": TRACK["external_urls"].replace("1756487772", "1756487774")}
    fake.get_album.return_value = {"id": "1756487771", "name": TRACK["album_name"], "tracks": [wrong_position]}
    fake._call.return_value = [wrong, correct]
    monkeypatch.setattr(provider, "JSExtensionProvider", lambda *args, **kwargs: fake)
    monkeypatch.setattr(ms.provider_limits, "until", lambda _: 0)
    assert ms._resolve_apple_retry_sync("1756487771", source) == correct
    fake._call.assert_called_once_with("searchTracks", TRACK["isrc"], 5)
    fake.get_album.return_value["tracks"] = [{**TRACK, "track_number": 4}]
    fake._call.reset_mock()
    resolved = ms._resolve_apple_retry_sync("1756487771", source)
    assert resolved["id"] == TRACK["id"]
    assert resolved["external_urls"] == "https://music.apple.com/it/album/release/1756487771?i=1756487772"
    fake._call.assert_not_called()


def test_fashion_rejects_featured_artist_and_resolves_native_italian_album(monkeypatch, caplog):
    import asyncio
    import logging

    from mornye.extensions import provider

    fake = MagicMock()
    fashion = {"number": 4, "track_number": 4, "title": "FASHION (feat. ANNA, Lazza, Tony Effe & Benny Benassi)",
               "artist": "Drillionaire", "album": "10", "isrc": "ITUM72301010", "duration_ms": 180000}
    artist = {"id": "1244906381", "type": "artists", "name": fashion["title"],
              "artist": "Tony Effe", "url": "https://music.apple.com/it/artist/tony-effe/1244906381"}
    assert not ms._pick_apple_music_url([artist], fashion["title"], fashion["artist"], "track", permissive=True)
    bare = {"id": artist["id"], "title": fashion["title"], "artist": fashion["artist"]}
    assert not ms._pick_apple_music_url([bare], fashion["title"], fashion["artist"], "track", permissive=True)
    fake.get_track.return_value = artist
    assert ms._apple_confirm_entity(fake, bare, "track") is None
    fake.get_track.reset_mock()
    typed = {"id": "1694363425", "type": "songs", "title": fashion["title"], "artist": fashion["artist"]}
    assert ms._pick_apple_music_url([artist, typed], fashion["title"], fashion["artist"], "track",
                                    permissive=True) == "https://music.apple.com/us/song/release/1694363425"

    fake.check_availability.return_value = {"available": True, "track_id": artist["id"],
                                          "prepared_context": {"track": artist}}
    fake._call.return_value = [artist]
    fake.get_album.return_value = {
        "id": "1694363174", "type": "albums", "name": "10",
        "url": "https://music.apple.com/it/album/10/1694363174",
        "tracks": [{**typed, "isrc": fashion["isrc"], "trackNumber": 4, "duration_ms": 198000}],
    }
    monkeypatch.setattr(provider, "JSExtensionProvider", lambda *args, **kwargs: fake)
    monkeypatch.setattr(ms.provider_limits, "until", lambda _: 0)
    monkeypatch.setattr(ms.logger, "propagate", True)
    caplog.set_level(logging.INFO, logger="proxi-library")
    result = asyncio.run(ms._resolve_apple_music_url(
        fashion["title"], fashion["artist"], "track", album=fashion["album"], isrc=fashion["isrc"],
        duration_ms=fashion["duration_ms"], metadata=fashion, apple_album_url=fake.get_album.return_value["url"],
    ))
    assert result == "https://music.apple.com/it/album/10/1694363174?i=1694363425"
    fake.get_track.assert_not_called()
    assert "id=1694363425 entity=track storefront=it" in caplog.text


@pytest.mark.parametrize("existing", ["extension", "metadata", "ambiguous", None])
def test_fashion_italian_catalogue_is_last_resort(monkeypatch, caplog, existing):
    import asyncio
    import logging
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from mornye.api_mixins import search
    from mornye.core import apple_music_metadata
    from mornye.extensions import provider

    fashion = {"number": 1, "title": "FASHION (feat. ANNA, Lazza, Tony Effe & Benny Benassi)",
               "artist": "Drillionaire, ANNA, Lazza, Tony Effe, Benny Benassi", "album": "10",
               "isrc": "ITUM72301010", "duration_ms": 180000,
               "ownership_metadata": {"track_number": 4, "album_artist": "Drillionaire"}}
    resolved = {**fashion, "id": "1694363425", "type": "track",
                "url": "https://music.apple.com/us/song/fashion/1694363425"}
    fake = MagicMock()
    fake.check_availability.return_value = {"available": False}
    fake._call.return_value = [resolved] if existing == "extension" else []
    monkeypatch.setattr(provider, "JSExtensionProvider", lambda *args, **kwargs: fake)
    generic = AsyncMock(return_value={"tracks": [resolved] if existing == "metadata" else []})
    monkeypatch.setattr(search, "search_metadata_async", generic)
    monkeypatch.setattr(ms.provider_limits, "until", lambda _: 0)
    monkeypatch.setattr(ms.logger, "propagate", True)
    caplog.set_level(logging.INFO, logger="proxi-library")

    hit = {"id": "1694363174", "name": "10", "artists": "Drillionaire",
           "external_url": "https://music.apple.com/it/album/10/1694363174"}
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.search_by_type_async.return_value = [{**hit, "id": "999", "artists": "Tony Effe"}, hit]
    if existing == "ambiguous":
        client.search_by_type_async.return_value.append({**hit, "id": "999", "external_url": "https://music.apple.com/it/album/10/999"})
    client.get_album_tracks.return_value = (
        {"id": hit["id"], "type": "albums", "attributes": {"name": "10"}},
        [SimpleNamespace(model_dump=lambda: {"id": "1694363425", "title": fashion["title"],
                                             "artists": fashion["artist"], "track_number": 4,
                                             "disc_number": 1, "duration_ms": 198000})],
    )
    constructor = MagicMock(return_value=client)
    monkeypatch.setattr(apple_music_metadata, "AppleMusicMetadataClient", constructor)

    cache = {}

    async def resolve():
        return await ms._resolve_apple_music_url(
            fashion["title"], fashion["artist"], "track", album=fashion["album"], isrc=fashion["isrc"],
            duration_ms=fashion["duration_ms"], metadata=fashion, apple_it_cache=cache,
        )

    result = asyncio.run(resolve())
    if existing in {"extension", "metadata"}:
        assert result == resolved["url"]
        constructor.assert_not_called()
        assert generic.await_count == (1 if existing == "metadata" else 0)
    else:
        assert asyncio.run(resolve()) == result
        assert generic.await_count == 2
        assert not asyncio.run(ms._resolve_apple_it_url(
            "Traccia assente", fashion["artist"], "track", "10", "", fashion, cache,
        ))
        constructor.assert_called_once_with(storefront="it")
        client.search_by_type_async.assert_awaited_once_with("10 Drillionaire", "album", limit=10, storefront="it")
        assert "stage=track_search" in caplog.text and "stage=album_default" in caplog.text
        if existing == "ambiguous":
            client.get_album_tracks.assert_not_awaited()
            assert result == "" and "stage=album_it" in caplog.text
        else:
            client.get_album_tracks.assert_awaited_once_with("1694363174", storefront="it")
            assert result == "https://music.apple.com/it/album/10/1694363174?i=1694363425"
            assert "origin=album_it id=1694363425 entity=track storefront=it" in caplog.text
