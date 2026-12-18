import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app import main
from app.services import mornye_service as ms


QOBUZ = "ext:qobuz-web"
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


def test_flac_fallback_waits_for_upstream_report_and_keeps_provider_order(monkeypatch, tmp_path):
    monkeypatch.setenv("MORNYE_DATA_DIR", str(tmp_path / "mornye"))
    reporter = make_reporter()
    tracks = [{"number": n, "title": f"Track {n}", "artist": "Fixture",
               "url": f"https://open.spotify.com/track/{n:022d}"} for n in range(1, 8)]
    candidate = {"kind": "album", "item": {"url": "https://open.spotify.com/album/0000000000000000000001"},
                 "preview": {"title": "Fixture", "artist": "Fixture", "tracks": tracks}}
    calls = []

    async def run():
        announced, release = asyncio.Event(), asyncio.Event()

        class Client:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                pass

            def application_config(self):
                return SimpleNamespace(download=SimpleNamespace(max_concurrent=2))

            async def download_request(self, _):
                if len(calls) == 1:
                    logging.getLogger(ms._CIRCUIT_WAIT_LOGGER).info(WAIT, 4, QOBUZ, 300)
                    announced.set()
                    await release.wait()
                    return SimpleNamespace(succeeded=[], failed=[
                        SimpleNamespace(provider=QOBUZ, reason="HTTP 503 Provider temporarily unavailable")
                    ])
                path = calls[-1][1] / "lossless.flac"
                path.write_bytes(b"fixture")
                return SimpleNamespace(succeeded=[SimpleNamespace(file_path=path)], failed=[])

        async def open_client(**options):
            calls.append((options["quality"], ms.Path(options["output_dir"]), options["services"]))
            return Client()

        monkeypatch.setattr(ms, "_open_mornye", open_client)
        monkeypatch.setattr(ms, "_ensure_valid_registry_settings", lambda: None)
        monkeypatch.setattr(ms, "_relay_mornye_progress", AsyncMock())
        monkeypatch.setattr(ms, "mornye_circuit_remaining", lambda _: 300)
        monkeypatch.setattr(ms, "suspended_sources", lambda *_: {"sources": []})
        monkeypatch.setattr(ms, "_await_flac_finalization", AsyncMock(side_effect=lambda paths, *_: {1: paths[0]}))
        task = asyncio.create_task(ms.download_mornye(candidate, list(range(1, 8)), tmp_path, "flac", reporter))
        await asyncio.wait_for(announced.wait(), timeout=2)
        assert len(calls) == 1
        assert not task.done()
        assert main._job_status_payload(reporter.job)["circuit_wait"]["waits"][0]["providers"] == (QOBUZ,)
        release.set()
        assert len(await asyncio.wait_for(task, timeout=2)) == 1
        assert "circuit_wait" not in main._job_status_payload(reporter.job)

    asyncio.run(run())
    assert [tier for tier, *_ in calls] == ["HI_RES_LOSSLESS", "LOSSLESS"]
    assert calls[0][2] == [QOBUZ, "apple", "ext:deezer", "ext:tidal-web"]
    assert calls[1][2] == ["apple", "ext:deezer", "ext:tidal-web"]
