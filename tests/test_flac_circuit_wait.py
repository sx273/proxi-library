import asyncio
import hashlib
import json
import logging
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app import main
from app.services import mornye_service as ms


QOBUZ = "ext:qobuz-web"
TIDAL = "ext:tidal-web"
SPOTIFY_TRACK = "https://open.spotify.com/track/0000000000000000000001"
FLAC_TRACK = {"number": 1, "title": "Fixture", "artist": "Fixture", "url": SPOTIFY_TRACK,
              "isrc": "ITABC2300010"}
WAIT = "[circuit] [#%d] every service is failing (%s): waiting %d s"


def make_reporter():
    return main.JobReporter({"id": "job", "format": "flac", "status": "downloading", "tracks": {}, "logs": []})


def test_observes_only_actual_wait_for_current_attempt(monkeypatch):
    engine = logging.getLogger(ms._CIRCUIT_WAIT_LOGGER)
    previous = engine.level
    engine.setLevel(logging.WARNING)
    reporter = make_reporter()
    monkeypatch.setattr(ms, "mornye_circuit_remaining", lambda _: 299.8)
    try:
        with ms._observe_flac_circuit(reporter, True):
            engine.warning("[rate-limit] Pausing all download requests after HTTP 429")
            engine.info("[circuit] Skipping %s: failing, retried in %d s", QOBUZ, 300)
            assert "_circuit_waits" not in reporter.job
            engine.info(WAIT, 2, QOBUZ, 300)
            engine.info(WAIT, 3, QOBUZ, 300)
            payload = main._job_status_payload(reporter.job)
            [wait] = payload["circuit_wait"]["waits"]
            assert wait["providers"] == (QOBUZ,)
            assert 299 < wait["until"] - payload["circuit_wait"]["server_time"] <= 300
            assert payload["status"] == "downloading" and "pause" not in payload
            # A different task or an excluded format cannot report this wait.
            token = ms._circuit_wait_owner.set(None)
            try:
                engine.info(WAIT, 4, "ext:deezer", 300)
            finally:
                ms._circuit_wait_owner.reset(token)
            assert len(reporter.job["_circuit_waits"]) == 1
            monkeypatch.setattr(ms, "mornye_circuit_remaining", lambda _: 0)
            assert "circuit_wait" not in main._job_status_payload(reporter.job)
        assert "_circuit_waits" not in reporter.job
        assert engine.level == logging.WARNING
    finally:
        engine.setLevel(previous)


def test_open_circuit_releases_native_wait_only_if_alternative_is_available(monkeypatch):
    from mornye.application import download_engine
    from mornye.core import provider_circuit

    apple = "ext:apple-music"
    suspended = set()
    monkeypatch.setattr(ms, "suspended_sources", lambda *_: {
        "sources": [{"provider": provider} for provider in suspended],
    })
    monkeypatch.setattr(provider_circuit, "_breakers", {})
    finish = ms._FlacCircuitFinish(QOBUZ, (apple,))
    native = SimpleNamespace(name=QOBUZ)
    assert not finish.is_set()
    for _ in range(3):
        provider_circuit.record_failure(QOBUZ, "HTTP 503 during catalogue resolution")
    assert finish.is_set()
    opts = SimpleNamespace(stop_event=None, finish_event=finish)
    providers, reason = asyncio.run(asyncio.wait_for(
        download_engine._wait_for_a_working_provider_async([native], opts, 1), timeout=1,
    ))
    assert providers == [] and reason == "Stopped while waiting for a failing service"
    suspended.add(apple)
    assert not finish.is_set()
    assert ms.mornye_circuit_remaining(QOBUZ) > 0


@pytest.mark.parametrize("pause_kind", ("turnstile", "rate_limited", "other_gateway", "feature_disabled"))
def test_flac_turnstile_hold_does_not_consume_automatic_resume(monkeypatch, tmp_path, pause_kind):
    now = [1000]
    monkeypatch.setattr(main, "time", SimpleNamespace(time=lambda: now[0]))
    monkeypatch.setattr(ms, "_signed_session_scope",
                        lambda _: ("different" if pause_kind == "other_gateway" else "zarz-v2", ""))
    if pause_kind == "feature_disabled":
        monkeypatch.setenv("PROXI_FLAC_MANUAL_RETRY_AFTER_TURNSTILE", "0")
    queue = main.DownloadQueue(tmp_path / "jobs.db")
    queue.initialize()
    monkeypatch.setattr(main, "DATABASE_FILE", queue.path)
    job = make_reporter().job
    job.update(status="queued", _flac_turnstile_failed="zarz-v2", automatic_resume_count=1,
               tracks={"1": {"phase": "complete"}, "2": {"phase": "queued"}}, files=["first.flac"])
    queue.submit(job, {}, {}, "turnstile")
    snapshot = {"sources": [{"provider": QOBUZ, "until": 1030}], "available": [], "known": True,
                "reasons": {QOBUZ: "rate_limited" if pause_kind == "rate_limited" else "verification"},
                "scopes": {QOBUZ: "gateway"}, "blocked": True}
    main._pause_for_suspension(job, snapshot, [QOBUZ], snapshot["reasons"][QOBUZ])
    assert job["pause"]["sources"][0]["until"] == 1030
    assert job["resume_at"] == (None if pause_kind == "turnstile" else 1030)
    queue.save(job)
    now[0] = 1031
    snapshot.update(sources=[], available=[QOBUZ], blocked=False)
    monkeypatch.setattr(ms, "suspended_sources", lambda _: snapshot)
    queue = main.DownloadQueue(queue.path)
    main._resume_due_pauses(queue)
    job = queue.get(job["id"])[0]
    assert job["status"] == ("paused" if pause_kind == "turnstile" else "queued")
    assert job["automatic_resume_count"] == (1 if pause_kind == "turnstile" else 2)
    assert job["tracks"]["1"]["phase"] == "complete" and job["files"] == ["first.flac"]
    if pause_kind == "turnstile":
        assert main._current_pause(job)["can_retry"]


def test_native_circuit_skips_deezer_after_three_503s_and_preserves_other_provider(monkeypatch):
    from mornye.application import download_engine
    from mornye.core import provider_circuit

    monkeypatch.delenv(provider_circuit.THRESHOLD_ENV, raising=False)
    monkeypatch.delenv(provider_circuit.COOLDOWN_ENV, raising=False)
    monkeypatch.setattr(provider_circuit, "_breakers", {})
    deezer, qobuz = SimpleNamespace(name="ext:deezer"), SimpleNamespace(name=QOBUZ)
    reason = "HTTP 503 during catalogue resolution"
    assert not download_engine._definitive_failure(reason)
    assert not download_engine._is_tier_miss(SimpleNamespace(quality_tier_pass=True), reason)
    providers = [deezer, qobuz]
    for attempt in range(3):
        assert provider_circuit.select(providers)[0] == providers
        provider_circuit.record_failure(deezer.name, reason)
    assert provider_circuit.select(providers)[0] == [qobuz]
    assert 0 < ms.mornye_circuit_remaining(deezer.name) <= 300
    provider_circuit.record_success(deezer.name)
    assert provider_circuit.select(providers)[0] == providers


@pytest.mark.parametrize("reason", [
    "HTTP 429 Retry-After: 150", "HTTP 503", "request timed out", "verification paused",
    "HTTP 404 Not found", "Quality below requested: 16-bit", "FLAC transferred at 16-bit",
    "No hi-res on Qobuz (max 16-bit); request timed out",
])
def test_flac_ceiling_never_uses_transient_or_inferred_evidence(reason):
    requests = ms._flac_ceiling_requests([FLAC_TRACK], [SPOTIFY_TRACK])
    failure = SimpleNamespace(provider=QOBUZ, source=SPOTIFY_TRACK, reason=reason,
                              track={"isrc": FLAC_TRACK["isrc"]})
    assert requests
    assert ms._flac_ceiling_evidence(SimpleNamespace(failed=[failure]), requests, [QOBUZ]) == set()


def test_flac_ceiling_requires_unambiguous_identity_and_ignores_hires_success(monkeypatch):
    from mornye.core.config import DownloadFailure

    requests = ms._flac_ceiling_requests([FLAC_TRACK], [SPOTIFY_TRACK])
    failure = DownloadFailure(provider=QOBUZ, source=SPOTIFY_TRACK,
                              reason="Not found on qobuz-web: Track not available: No hi-res on Qobuz (max 16-bit)")
    assert not ms._flac_ceiling_evidence(SimpleNamespace(failed=[failure]), requests, [QOBUZ])
    failure.track = {"isrc": FLAC_TRACK["isrc"]}
    assert ms._flac_ceiling_evidence(SimpleNamespace(failed=[failure]), requests, [QOBUZ]) == {
        (QOBUZ, FLAC_TRACK["isrc"], "spotify:track:0000000000000000000001")
    }
    assert not ms._flac_ceiling_requests([{**FLAC_TRACK, "isrc": ""}], [SPOTIFY_TRACK])
    assert not ms._flac_ceiling_requests(
        [FLAC_TRACK, {**FLAC_TRACK, "number": 2}], [SPOTIFY_TRACK, SPOTIFY_TRACK[:-1] + "2"],
    )
    success = SimpleNamespace(provider=QOBUZ, source=SPOTIFY_TRACK)
    assert not ms._flac_ceiling_evidence(SimpleNamespace(failed=[failure], succeeded=[success]), requests, [QOBUZ])
    failure.track = {"isrc": "ITABC2300020"}
    assert not ms._flac_ceiling_evidence(SimpleNamespace(failed=[failure]), requests, [QOBUZ])
    failure.track = {"isrc": FLAC_TRACK["isrc"]}
    failure.status_code = 503
    assert not ms._flac_ceiling_evidence(SimpleNamespace(failed=[failure]), requests, [QOBUZ])
    album_url = "https://open.spotify.com/album/0000000000000000000002"
    other_url = SPOTIFY_TRACK[:-1] + "2"
    other = {**FLAC_TRACK, "number": 2, "isrc": "ITABC2300020", "url": other_url}
    album = ms._flac_ceiling_requests([FLAC_TRACK, other], [album_url])
    assert len(album) == 2 and {release for _, release in album.values()} == {
        "spotify:album:0000000000000000000002"
    }
    monkeypatch.setenv("PROXI_FLAC_HIRES_CACHE", "0")
    assert not ms._flac_ceiling_requests([FLAC_TRACK], [SPOTIFY_TRACK])


def test_flac_ceiling_filters_each_provider_only_until_expiry_and_fails_open(monkeypatch, tmp_path):
    root = tmp_path / "mornye"
    monkeypatch.setenv("MORNYE_DATA_DIR", str(root))
    clock = [2_000_000_000]
    monkeypatch.setattr(ms.provider_limits, "time", SimpleNamespace(time=lambda: clock[0]))
    monkeypatch.setattr(ms, "_ensure_valid_registry_settings", lambda: None)
    monkeypatch.setattr(ms, "suspended_sources", lambda *_: {"sources": []})
    candidate = {"kind": "track", "item": {"url": SPOTIFY_TRACK},
                 "preview": {"title": "Fixture", "artist": "Fixture", "tracks": [FLAC_TRACK]}}
    calls = []

    async def download(**opts):
        tier, services = opts["quality"], opts["services"]
        calls.append((tier, services))
        if tier == "HI_RES_LOSSLESS":
            details = {QOBUZ: "No hi-res on Qobuz (max 16-bit)", TIDAL: "No hi-res on TIDAL"}
            reason = "; ".join(f"{p}: Track not available: {details[p]}" if p in details else f"{p}: HTTP 503"
                               for p in services)
            return SimpleNamespace(failed=[SimpleNamespace(provider="none", source=SPOTIFY_TRACK,
                                                           track={"isrc": FLAC_TRACK["isrc"]},
                                                           reason="All providers failed after 1 attempt(s) — " + reason)]), []
        path = opts["tmp_path"] / "lossless.flac"
        path.write_bytes(b"fixture")
        return SimpleNamespace(succeeded=[SimpleNamespace(file_path=path)], failed=[]), [path]

    monkeypatch.setattr(ms, "_run_mornye_download_request", download)
    monkeypatch.setattr(ms, "_await_flac_finalization", AsyncMock(side_effect=lambda paths, *_: {1: paths[0]}))
    full_order = [provider for provider in ms.flac_provider_order() if provider != "ext:deezer"]

    def run(name, expected):
        calls.clear()
        destination = tmp_path / name
        destination.mkdir()
        assert len(asyncio.run(ms.download_mornye(candidate, [1], destination, "flac", make_reporter()))) == 1
        assert calls == [("HI_RES_LOSSLESS", [provider]) for provider in expected] + [("LOSSLESS", [QOBUZ])]

    run("cold", full_order)
    run("warm", [p for p in full_order if p not in {QOBUZ, TIDAL}])
    with monkeypatch.context() as limited:
        limited.setattr(ms, "flac_provider_order", lambda *_: [QOBUZ, TIDAL])
        run("all-capped", [])
    clock[0] += 14 * 86400
    run("expired", full_order)
    (root / "flac-hires-ceilings.sqlite3").write_bytes(b"invalid sqlite")
    run("unreadable-cache", full_order)


@pytest.mark.parametrize("when", ("before", "report", "exception"))
def test_shared_gateway_backoff_stops_flac_chain_without_quality_cache(monkeypatch, tmp_path, when):
    root = tmp_path / "mornye"
    monkeypatch.setenv("MORNYE_DATA_DIR", str(root))
    monkeypatch.setattr(ms.provider_limits, "until", lambda _: 0)
    monkeypatch.setattr(ms, "mornye_circuit_remaining", lambda _: 0)
    gateway = "https://gateway.example.test"
    scope = "fixture"
    for provider in ms.FLAC_SERVICES:
        extension = root / "extensions" / provider.removeprefix("ext:")
        extension.mkdir(parents=True)
        (extension / "manifest.json").write_text(json.dumps({
            "signedSession": {"namespace": scope, "baseUrl": gateway},
        }))
    deadline = int(time.time()) + 600
    digest = hashlib.sha256(gateway.encode()).hexdigest()[:12]
    backoff = root / "signed_sessions" / f".{scope}-{digest}.auth-backoff.json"
    backoff.parent.mkdir()
    if when == "before":
        backoff.write_text(json.dumps({"not_before": deadline}))
    candidate = {"kind": "track", "item": {"url": SPOTIFY_TRACK},
                 "preview": {"title": "Fixture", "artist": "Fixture", "tracks": [FLAC_TRACK]}}
    calls = []

    async def download(**opts):
        calls.append((opts["quality"], opts["services"]))
        backoff.write_text(json.dumps({"not_before": deadline}))
        if when == "exception":
            raise RuntimeError("verification paused")
        # A report with conflicting diagnostics must never poison the quality cache.
        failure = SimpleNamespace(provider=QOBUZ, source=SPOTIFY_TRACK, track={"isrc": FLAC_TRACK["isrc"]},
                                  reason="No hi-res on Qobuz (max 16-bit)")
        return SimpleNamespace(failed=[failure]), []

    monkeypatch.setattr(ms, "_run_mornye_download_request", download)
    save_ceilings = MagicMock()
    monkeypatch.setattr(ms.provider_limits, "save_hires_ceilings", save_ceilings)
    reporter = make_reporter()
    with pytest.raises(ms.VerificationPaused) as err:
        asyncio.run(ms.download_mornye(candidate, [1], tmp_path, "flac", reporter))
    assert err.value.reason == "shared_verification"
    assert calls == ([] if when == "before" else [("HI_RES_LOSSLESS", [QOBUZ])])
    assert err.value.providers == list(ms.FLAC_SERVICES)
    save_ceilings.assert_not_called()
    main._pause_for_suspension(reporter.job, ms.suspended_sources("flac"), err.value.providers, err.value.reason)
    assert reporter.job["status"] == "paused"
    assert reporter.job["verification_status"] == "backoff"
    assert reporter.job["resume_at"] is None
    assert not reporter.job["pause"]["can_retry"]
    assert reporter.job["pause"]["reason"] == "shared_verification"
    assert {row["until"] for row in reporter.job["pause"]["sources"]} == {deadline}
