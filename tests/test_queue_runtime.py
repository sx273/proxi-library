import asyncio

import httpx
import pytest

from app import main
from app.services import download_limits


def test_recovery_two_clients_and_album_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    monkeypatch.setattr(main, "DATABASE_FILE", tmp_path / "dashboard.sqlite")
    monkeypatch.setattr(main, "_queue_wakeup", asyncio.Event())
    monkeypatch.setattr(main, "_browser_status", lambda: {})
    monkeypatch.setenv("PROXI_DOWNLOAD_ALBUMS", "2")
    queue = main._download_queue()
    queue.initialize()
    candidate = {"service": "proxi-mornye", "preview": {"title": "Fixture"}}
    ids = ["a", "b", "c", "d"]
    for job_id in ids:
        job = {"id": job_id, "status": "queued", "format": "flac", "selection": job_id,
               "tracks": {"1": {"phase": "queued"}}, "files": [], "logs": []}
        queue.submit(job, candidate, {}, job_id)
        if job_id in {"a", "d"}:
            job["status"] = "downloading" if job_id == "a" else "cancelling"
            queue.save(job)
    started = []

    async def run():
        release = asyncio.Event()
        ready = asyncio.Event()

        async def download(job, persisted_candidate, control):
            assert persisted_candidate == candidate
            started.append(job["id"])
            if len(started) == 2:
                ready.set()
            await release.wait()
            job["tracks"]["1"]["phase"] = "complete"
            job["status"] = "complete"

        monkeypatch.setattr(main, "_run_download_serial", download)
        transport = httpx.ASGITransport(app=main.app)
        await main._start_download_queue()
        try:
            async with httpx.AsyncClient(transport=transport, base_url="http://fixture") as first, \
                       httpx.AsyncClient(transport=transport, base_url="http://fixture") as second:
                await asyncio.wait_for(ready.wait(), 2)
                assert started == ["a", "b"]
                before = (await first.get("/api/jobs")).json()
                assert {job["id"]: job["status"] for job in before["jobs"]} == {
                    "a": "downloading", "b": "downloading", "c": "queued", "d": "cancelled"
                }
                assert (await second.post("/api/jobs/c/cancel")).status_code == 202
                after = (await first.get("/api/jobs")).json()
                assert after["revision"] > before["revision"]
                assert (await second.get("/api/jobs/c")).json()["status"] == "cancelled"
                release.set()
                await asyncio.wait_for(asyncio.gather(*main._job_tasks.values()), 2)
                assert queue.pending("complete") == ["a", "b"]
                assert started == ["a", "b"]
        finally:
            release.set()
            await main._stop_download_queue()

    asyncio.run(run())


def test_native_attempts_use_one_provider_slot_and_check_backoff(monkeypatch):
    order = []

    async def run():
        entered = asyncio.Event()
        release = asyncio.Event()
        deadline = {"value": 0}

        async def fake_native(**kwargs):
            order.append(kwargs["services"][0])
            entered.set()
            await release.wait()

        monkeypatch.setattr(main.mornye_service, "_execute_mornye_download_request", fake_native)
        monkeypatch.setattr(main.provider_limits, "until", lambda _: deadline["value"])
        attempt = main.mornye_service._run_mornye_download_request
        first = asyncio.create_task(attempt(reporter=object(), services=["ext:amazon"]))
        await asyncio.wait_for(entered.wait(), 2)
        second = asyncio.create_task(attempt(reporter=object(), services=["ext:amazon"]))
        await asyncio.sleep(0)
        assert not second.done()
        deadline["value"] = 10700
        release.set()
        await first
        with pytest.raises(main.mornye_service.VerificationPaused):
            await second

    asyncio.run(run())
    assert order == ["ext:amazon"]
    monkeypatch.setenv("PROXI_DOWNLOAD_TRACKS", "3")
    monkeypatch.setenv("PROXI_DOWNLOAD_TRACKS_AMAZON", "1")
    assert download_limits.tracks("ext:amazon") == 1


def test_lucida_http_retry_obeys_recorded_retry_after(tmp_path, monkeypatch):
    monkeypatch.setenv("MORNYE_DATA_DIR", str(tmp_path))
    sent = []

    async def run():
        def respond(request):
            sent.append(request)
            return httpx.Response(429, headers={"Retry-After": "10700"})

        client = object.__new__(main.GuardedLucidaClient)
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(respond),
            event_hooks={"request": [client._wait_for_provider], "response": [client._observe_provider_response]},
        ) as http:
            assert (await http.get("https://fixture.invalid")).status_code == 429
            with pytest.raises(main.HTTPException, match="Amazon temporaneamente sospeso"):
                await http.get("https://fixture.invalid")

    asyncio.run(run())
    assert len(sent) == 1


def test_lucida_stages_validates_and_retries_only_missing_tracks(tmp_path, monkeypatch):
    import subprocess
    from pathlib import Path

    monkeypatch.setattr(main, "DATABASE_FILE", tmp_path / "dashboard.sqlite")
    monkeypatch.setattr(main, "DATA_DIR", tmp_path / "dashboard")
    monkeypatch.setenv("MORNYE_DATA_DIR", str(tmp_path / "mornye"))
    main._ensure_storage()
    destination = tmp_path / "music"
    destination.mkdir()
    track_urls = {n: f"https://music.amazon.com/tracks/B00000000{n}" for n in (1, 2)}
    tracks = [{"number": n, "title": f"Traccia {n}", "artist": "Fixture", "album": "Album",
               "url": track_urls[n]} for n in (1, 2)]
    candidate = {"service": "amazon", "kind": "album", "item": {"url": "https://music.amazon.com/albums/B000000003"},
                 "track_urls": track_urls, "preview": {"title": "Album", "artist": "Fixture", "album": "Album",
                                                       "tracks": tracks}}
    job = {"id": "lucida", "status": "downloading", "format": "flac", "files": [], "logs": [],
           "tracks": {str(n): {"label": f"Traccia {n}", "phase": "queued"} for n in (1, 2)}}
    calls = []

    class Client:
        async def aclose(self):
            pass

    async def open_client(service):
        assert service == "amazon"
        return Client(), "US"

    async def download(client, state, items, kind, service, country, output, *, track_numbers, **kwargs):
        calls.append((kind, track_numbers))
        # Simulate one successful transfer in each batch, with real synthetic FLAC bytes.
        number = int(track_numbers[0])
        path = Path(output) / f"traccia-{number}.flac"
        assert not path.is_relative_to(destination)
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=0.1",
                        "-metadata", f"title=Traccia {number}", "-metadata", "artist=Fixture",
                        "-metadata", "album=Album", "-c:a", "flac", str(path)], check=True)
        state.done[track_urls[number]] = [str(path)]

    monkeypatch.setattr(main, "_open_client", open_client)
    monkeypatch.setattr(main.downloader, "run_batch", download)
    monkeypatch.setattr(main, "_invalidate_library_cache", lambda _: None)

    async def run():
        await main._run_lucida_download(job, candidate, main.DownloadControl(), destination, [1, 2])
        assert job["status"] == "partial"
        assert job["tracks"]["1"]["phase"] == "complete"
        await main._run_lucida_download(job, candidate, main.DownloadControl(), destination, [1, 2])
        assert job["status"] == "complete"
        assert len(job["files"]) == 2

    asyncio.run(run())
    assert calls == [("album", ["1", "2"]), ("track", ["2"])]
    assert len(list(destination.rglob("*.flac"))) == 2
