import asyncio
import json
import sqlite3
from types import SimpleNamespace

import pytest

from app import main


def _job():
    return {
        "id": "test", "format": "atmos", "status": "downloading",
        "tracks": {str(n): {"title": f"Brano {n}", "phase": "queued", "progress": None} for n in range(1, 4)},
        "track_numbers": [1, 2, 3], "logs": [], "files": [],
    }


def test_atmos_progress_survives_fallback_and_ignores_late_progress(monkeypatch):
    monkeypatch.setattr(main, "_browser_status", lambda: {})
    job = _job()
    reporter = main.JobReporter(job)
    reporter.status("1", "Finalizzazione e validazione")
    reporter.status("1", "Validata")
    reporter.status("2", "Trasferimento completato")
    reporter.status("2", "Finalizzazione e validazione")
    reporter.status("2", "Validazione non riuscita")
    reporter.begin_mornye_attempt([2, 3])
    summary = lambda: main._job_status_payload(job)["summary"]
    assert summary() == {"transferred": 2, "validated": 1, "published": 0, "owned": 0, "missing": 3}
    assert job["tracks"]["1"]["phase"] == "validated"
    reporter.status("2", "Download in corso...")
    reporter.progress("2", 15, 100)
    assert job["tracks"]["2"]["progress"] == 15
    assert job["tracks"]["3"]["progress"] is None
    reporter.status("2", "Trasferimento completato")
    reporter.status("2", "Trasferimento completato")
    assert summary()["transferred"] == 2
    reporter.status("2", "Finalizzazione e validazione")
    reporter.progress("2", 20, 100)
    reporter.status("2", "Download in corso...")
    assert job["tracks"]["2"]["phase"] == "finalizing"
    assert job["tracks"]["2"]["progress"] == 15
    reporter.status("2", "Validata")
    reporter.begin_mornye_attempt([3])
    reporter.start("3", "03. Brano 3")
    assert summary()["transferred"] == 2


@pytest.mark.parametrize("outcome,count", [("complete", 3), ("partial", 2), ("paused", 0), ("error", 0)])
def test_atmos_terminal_status_follows_publication(monkeypatch, tmp_path, outcome, count):
    job = _job()
    control = main.DownloadControl()
    monkeypatch.setitem(main._job_controls, job["id"], control)
    snapshot = {"sources": [{"provider": "ext:amazon", "until": 10}], "known": True, "available": [], "blocked": True}
    monkeypatch.setattr(main, "_browser_status", lambda: {})
    monkeypatch.setattr(main, "_read_settings", lambda: {"music_folder": ""})
    monkeypatch.setattr(main, "_music_directory", lambda _: tmp_path)
    monkeypatch.setattr(main.mornye_service, "suspended_sources", lambda _: snapshot)
    indexed = []
    monkeypatch.setattr(main, "_invalidate_library_cache", indexed.extend)
    monkeypatch.setattr(main, "_save_download", lambda **_: None)

    async def download(*, reporter, **_):
        if outcome == "paused":
            raise main.mornye_service.VerificationPaused("sospensione", ["ext:amazon"])
        if outcome == "error":
            raise RuntimeError("tentativi esauriti")
        if outcome == "partial":
            reporter.note_mornye_suspension(["ext:amazon"])
        reporter.begin_publication()
        assert main._job_status_payload(job)["publishing"]
        for n in range(1, 4):
            reporter.finish(str(n), n <= count, "")
        return [f"{n}.m4a" for n in range(1, count + 1)]

    monkeypatch.setattr(main.mornye_service, "download_mornye", download)
    candidate = {
        "service": "proxi-mornye", "kind": "album", "item": {},
        "preview": {"title": "Album", "artist": "Artista", "album": "Album"},
    }
    asyncio.run(main._run_download_serial(job, candidate, control))
    payload = main._job_status_payload(job)
    assert payload["status"] == outcome, payload.get("error")
    assert payload["summary"]["published"] == count
    assert payload["summary"]["missing"] == 3 - count
    assert indexed == payload["files"]
    assert not payload["publishing"]
    if outcome == "partial":
        assert not payload["can_cancel"]
        assert payload["suspended_providers"] == ["ext:amazon"]


@pytest.mark.parametrize("audio_format", ["atmos", "flac"])
@pytest.mark.parametrize("retry_outcome", ["published", "owned", "suspended", "cancelled"])
def test_partial_retry_keeps_progress_edition_and_history(monkeypatch, tmp_path, retry_outcome, audio_format):
    job = _job()
    job.update(format=audio_format, service="proxi-mornye")
    candidate = {
        "service": "proxi-mornye", "kind": "album", "item": {},
        "preview": {"title": "Album", "artist": "Artista", "album": "Album",
                    "tracks": [{"number": n, "url": f"https://music.apple.com/it/song/brano/{n}"}
                               for n in range(1, 4)]},
    }
    db_path = tmp_path / "dashboard.sqlite"
    monkeypatch.setattr(main, "DATABASE_FILE", db_path)
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    monkeypatch.setattr(main, "MUSIC_ROOT", tmp_path)
    main._ensure_storage()
    monkeypatch.setattr(main, "_browser_status", lambda: {})
    monkeypatch.setattr(main, "_read_settings", lambda: {"music_folder": ""})
    monkeypatch.setattr(main, "_music_directory", lambda _: tmp_path / "original")
    monkeypatch.setattr(main, "_jobs", {})
    monkeypatch.setattr(main, "_job_candidates", {})
    monkeypatch.setattr(main, "_job_controls", {job["id"]: main.DownloadControl()})
    monkeypatch.setattr(main, "_job_tasks", {})
    monkeypatch.setattr(main, "_jobs_lock", asyncio.Lock())
    monkeypatch.setattr(main, "_queue_wakeup", asyncio.Event())
    queue = main._download_queue()
    queue.initialize()
    job.update(destination=str(tmp_path / "original"), status="queued", selection="test")
    queue.submit(job, candidate, {}, "test")
    async def inline(callback, *args):
        return callback(*args)

    monkeypatch.setattr(main.asyncio, "to_thread", inline)
    monkeypatch.setattr(main.mornye_service, "suspended_sources", lambda _: {"sources": [], "blocked": False, "available": [], "known": True})
    indexed = []
    checked = []
    calls = []
    monkeypatch.setattr(main, "_invalidate_library_cache", indexed.extend)

    def ownership(tracks):
        checked.extend(track["number"] for track in tracks)
        return [
            {**track, "ownership": {"status": "present" if track["number"] == 2 or retry_outcome == "owned" else "missing"}}
            for track in tracks
        ]

    async def download(*, selected_numbers, destination, reporter, individual_only, **_):
        calls.append((selected_numbers, individual_only))
        assert destination == tmp_path / "original"
        if not individual_only:
            reporter.begin_publication()
            reporter.finish("1", True, "")
            reporter.status("3", "Trasferimento completato")
            for n in ("2", "3"):
                reporter.finish(n, False, "")
            return ["1.m4a"]
        assert main._atmos_job_summary(reporter.job)["transferred"] == 1
        if retry_outcome == "suspended":
            raise main.mornye_service.VerificationPaused("sospensione", ["ext:amazon"])
        if retry_outcome == "cancelled":
            assert reporter.control.request_cancel()
            reporter.check_cancelled()
        reporter.begin_publication()
        reporter.finish("3", True, "")
        return ["3.m4a"]

    monkeypatch.setattr(main, "_track_ownership", ownership)
    monkeypatch.setattr(main.mornye_service, "download_mornye", download)

    async def run():
        main._schedule_job(job["id"], job, candidate)
        await main._job_tasks[job["id"]]
        assert queue.get(job["id"])[0]["status"] == "partial"
        monkeypatch.setattr(main, "_music_directory", lambda _: tmp_path / "changed")
        result = await main.retry_download(job["id"])
        if retry_outcome == "owned":
            assert result["job"]["status"] == "complete"
        else:
            assert result["job"]["status"] == "queued"
            assert result["job"]["summary"]["transferred"] == 1
            main._schedule_job(job["id"])
            await main._job_tasks[job["id"]]

    asyncio.run(run())
    job = queue.get(job["id"])[0]
    assert checked == [2, 3]
    assert calls == [([1, 2, 3], False)] + ([] if retry_outcome == "owned" else [([3], True)])
    assert job["status"] == {"published": "complete", "owned": "complete",
                             "suspended": "paused" if audio_format == "atmos" else "partial", "cancelled": "cancelled"}[retry_outcome]
    assert job["track_numbers"] == [1, 2, 3]
    assert job["tracks"]["1"]["phase"] == "complete"
    assert job["tracks"]["2"]["phase"] == "owned"
    expected = ["1.m4a", "3.m4a"] if retry_outcome == "published" else ["1.m4a"]
    assert indexed == job["files"] == expected
    with sqlite3.connect(db_path) as db:
        rows = db.execute("SELECT id, files FROM downloads").fetchall()
    assert [(key, json.loads(files)) for key, files in rows] == [(job["id"], expected)]


def test_flac_recovery_clears_failed_verification_and_ignores_late_logs():
    import logging

    job = _job()
    job.update(format="flac", service="proxi-mornye")
    handler = main._CloudflareLogHandler()
    record = logging.LogRecord("mornye.core.signed_session_mobile", logging.WARNING,
                               "", 0, "Turnstile automatico fallito", (), None)
    reporter = main.JobReporter(job)
    with reporter.mornye_transfer_scope():
        handler.emit(record)
        assert job["verification_status"] == "failed"
        reporter.mornye_transfer_recovered()
        handler.emit(record)
        assert "verification_status" not in job
        assert "browser_error" not in job


def test_retry_generation_discards_old_album_telemetry_and_callbacks():
    job = _job()
    previous = main.JobReporter(job)
    previous.begin_transfer("1", "ext:amazon")
    previous.progress("1", 50, 100)
    job["tracks"]["1"].update(bytes_per_second=125, eta_seconds=12, transferred=True)
    job["tracks"]["2"].update(phase="validation_failed", transferred=True)
    job.update(status="paused", verification_status="backoff", circuit_wait_active=True)
    main._reset_retry(job)
    previous.begin_transfer("1", "ext:tidal-web")
    previous.progress("1", 98, 100)
    previous.status("2", "Trasferimento completato")
    previous.finish("2", True, "late")
    assert main._atmos_job_summary(job)["transferred"] == 0
    assert all(t["phase"] == "queued" and t["progress"] is None for t in job["tracks"].values())
    assert not set(job["tracks"]["1"]).intersection(
        {"provider", "bytes_received", "bytes_total", "eta_seconds", "bytes_per_second", "attempt"})
    assert not job["circuit_wait_active"]
    current = main.JobReporter(job)
    current.begin_transfer("1", "ext:amazon")
    current.progress("1", 2, 100)
    previous.finish("1", False, "late error")
    assert job["tracks"]["1"]["progress"] == 2


def test_active_turnstile_without_namespace_uses_real_deadline(monkeypatch):
    import logging

    job = _job()
    job.update(active_provider="ext:amazon")
    monkeypatch.setattr(main, "_browser_status", lambda: {})
    monkeypatch.setattr(main.time, "time", lambda: 100)
    monkeypatch.setattr(main.mornye_service, "_signed_session_scope", lambda _: ("session", "gateway"))
    monkeypatch.setattr(main.mornye_service, "suspended_sources", lambda _: {
        "sources": [{"provider": "ext:amazon", "until": 400}], "known": True, "blocked": False,
        "available": ["ext:tidal-web"], "scopes": {"ext:amazon": "gateway"}})
    with main.JobReporter(job).mornye_transfer_scope():
        main._cloudflare_log_handler.emit(logging.LogRecord(
            "mornye", logging.WARNING, "", 0, "verification paused after a failed attempt", (), None))
        payload = main._job_status_payload(job)
    assert payload["verification_backoff"] == "session"
    assert payload["pause"]["sources"] == [
        {"provider": "ext:amazon", "reason": "verification", "scope": "gateway", "until": 400}]
    assert payload["pause"]["server_time"] == 100
    assert not payload["pause"]["can_retry"]


def test_timed_pause_reopens_and_stops_after_three_resumes(monkeypatch, tmp_path):
    queue = main.DownloadQueue(tmp_path / "jobs.db")
    queue.initialize()
    monkeypatch.setattr(main, "DATABASE_FILE", queue.path)
    clock = [1000]
    monkeypatch.setattr(main, "time", SimpleNamespace(time=lambda: clock[0]))
    provider = "ext:apple-music"
    state = {"sources": [], "available": [], "known": False, "blocked": False}
    monkeypatch.setattr(main.mornye_service, "suspended_sources", lambda _: state)
    job = _job()
    job.update(status="queued", files=["first.m4a"])
    job["tracks"]["1"]["phase"] = "complete"
    queue.submit(job, {}, {}, "three-resumes")
    for attempt in range(4):
        state["sources"] = [{"provider": provider, "until": clock[0] + 30}]
        main._pause_for_suspension(job, state, [provider], "rate_limited")
        queue.save(job)
        queue = main.DownloadQueue(queue.path)
        main._resume_due_pauses(queue)
        assert queue.get(job["id"])[0]["status"] == "paused"
        clock[0] += 31
        state["sources"] = []
        main._resume_due_pauses(queue)
        job = queue.get(job["id"])[0]
        assert job["tracks"]["1"]["phase"] == "complete" and job["files"] == ["first.m4a"]
        assert job["automatic_resume_count"] == min(attempt + 1, 3)
        assert job["status"] == ("queued" if attempt < 3 else "paused")
    assert job["resume_at"] is None
