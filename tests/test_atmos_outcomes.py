import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.services import atmos_outcomes, mornye_service as ms


@pytest.mark.parametrize("reason,code", [
    ("no_atmos_stream", "confirmed_unavailable"),
    ("ATMOS_UNAVAILABLE", "confirmed_unavailable"),
    ("HTTP 404 for /dl/amazeamazeamaze", "media_not_found"),
    ("HTTP 404", "not_found"),
    ("Dolby Atmos is unavailable (HTTP 502 Bad Gateway)", "temporary_gateway"),
    ("HTTP 503 for /dl/tid2", "temporary_gateway"),
    ("HTTP 429 verification failed", "rate_limited"),
    ("HTTP 428 VERIFY_REQUIRED", "verification"),
    ("verification paused after a failed attempt", "suspended"),
    ("HTTP 401", "authentication"),
    ("Turnstile automatico fallito", "verification"),
    ("SUPPORTER_REQUIRED HTTP 403", "access_required"),
    ("Bridge timeout for session.signedFetch", "timeout"),
    ("quality_unavailable", "quality_unknown"),
    ("TIDAL API did not report EAC3_JOC for this track", "quality_unknown"),
    ("No verified TIDAL track match found", "resolution"),
    ("download_failed", "delivery_failed"),
])
def test_classification(reason, code):
    assert atmos_outcomes.classify(reason)["code"] == code


@pytest.mark.parametrize("exceptional,code", [
    (None, "confirmed_unavailable"),
    ("HTTP 404 for /dl/amaze", "media_not_found"),
    ("HTTP 404", "apple_unavailable"),
    ("quality_unavailable", "quality_unknown"),
    ("HTTP 503", "temporary_gateway"),
])
def test_only_scoped_unanimous_denials_confirm_unavailability(monkeypatch, tmp_path, exceptional, code):
    url = "https://music.amazon.it/tracks/B093JDNKFD"
    track = {"number": 1, "title": "Track", "url": url}
    candidate = {"kind": "track", "item": {"url": url},
                 "preview": {"title": "Track", "artist": "Artist", "tracks": [track]}}
    monkeypatch.setattr(ms, "_ensure_valid_registry_settings", lambda: None)
    monkeypatch.setattr(ms, "_signed_session_scope", lambda _: None)
    monkeypatch.setattr(ms, "_tidal_is_suspended", lambda: False)
    monkeypatch.setattr(ms, "suspended_sources", lambda _: {"sources": [], "installed": ms.ATMOS_SERVICES})

    candidate["atmos_evidence"] = {"observations": []}

    async def apple(*args, **kwargs):
        return "https://music.apple.com/it/song/fixture/1234"

    async def tidal(*args, **kwargs):
        return {1: ("192569889", "USUM72113423")}

    async def download(**kwargs):
        provider = kwargs["services"][0]
        reason = exceptional if provider == "ext:amazon" and exceptional else "no_atmos_stream"
        failure = SimpleNamespace(provider=provider, reason=reason, source=kwargs["urls"][0])
        return SimpleNamespace(failed=[failure], succeeded=[]), []

    monkeypatch.setattr(ms, "_resolve_apple_music_url", apple)
    monkeypatch.setattr(ms, "_resolve_tidal_tracks", tidal)
    monkeypatch.setattr(ms, "_run_mornye_download_request", download)
    reporter = MagicMock()
    with pytest.raises(RuntimeError):
        asyncio.run(ms.download_mornye(candidate, [1], tmp_path, "atmos", reporter))
    outcome = reporter.note_atmos_outcome.call_args.args[0]
    assert outcome["code"] == code
    assert [attempt["provider"] for attempt in outcome["attempts"]] == ms.ATMOS_SERVICES


def test_album_or_suspended_provider_does_not_confirm_unavailability():
    attempts = [{"provider": "one", "confirmed": True, "issues": [{"code": "confirmed_unavailable"}]}]
    assert atmos_outcomes.aggregate(attempts, ["one"], single=False)["code"] == "unknown"
    assert atmos_outcomes.aggregate(attempts, ["one", "two"], single=True)["code"] == "unknown"


def test_album_failures_are_attributed_only_to_correlated_tracks(monkeypatch, tmp_path):
    album = "https://open.spotify.com/album/1xcWRxlgPGOEhzSeDUB0pS"
    tracks = [{"number": n, "title": f"Track {n}", "url": f"https://open.spotify.com/track/{n:022d}"}
              for n in range(1, 5)]
    candidate = {"kind": "album", "item": {"album_url": album},
                 "preview": {"title": "Album", "artist": "Artist", "tracks": tracks}}
    monkeypatch.setattr(ms, "_ensure_valid_registry_settings", lambda: None)
    monkeypatch.setattr(ms, "_signed_session_scope", lambda _: None)
    source_issues = ["HTTP 404", "HTTP 428 VERIFY_REQUIRED", "HTTP 429"]
    calls = []
    monkeypatch.setattr(ms, "suspended_sources", lambda _: {
        "sources": [{"provider": "ext:amazon", "until": ms.time() + 60}] if calls else []
    })

    async def no_apple_match(*args, **kwargs):
        return None

    async def download(**kwargs):
        provider = kwargs["services"][0]
        calls.append(provider)
        failures = [SimpleNamespace(source=t["url"], reason=reason)
                    for t, reason in zip(tracks, source_issues)] if provider == "ext:amazon" else []
        return SimpleNamespace(failed=failures, succeeded=[]), []

    monkeypatch.setattr(ms, "_resolve_apple_music_url", no_apple_match)
    monkeypatch.setattr(ms, "_run_mornye_download_request", download)
    reporter = MagicMock()
    with pytest.raises(ms.VerificationPaused):
        asyncio.run(ms.download_mornye(candidate, [1, 2, 3, 4], tmp_path, "atmos", reporter))
    assert calls == ms.ATMOS_SERVICES
    results = reporter.note_atmos_outcome.call_args.args[0]["attempts"][0]["tracks"]
    assert {number: result["code"] for number, result in results.items()} == {
        1: "not_found", 2: "verification", 3: "rate_limited", 4: "unknown"}


def test_invalid_joc_has_its_own_category(monkeypatch, tmp_path):
    def invalid(*args):
        raise ValueError("E-AC-3 Dolby Digital Plus senza JOC rilevato")

    monkeypatch.setattr(ms, "_finalize_atmos_track", invalid)
    issues = []
    result = asyncio.run(ms._finalize_atmos_files(
        None, {tmp_path / "sample.m4a": {"number": 1}}, "ext:amazon", MagicMock(), issues=issues,
    ))
    assert not result
    assert issues == [{"code": "invalid_joc", "http": None}]
