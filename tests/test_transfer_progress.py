import asyncio
import json
from types import SimpleNamespace

from app import main
from app.services import mornye_service as ms
from app.services.download_queue import DownloadQueue


def job(name):
    return {"id": name, "status": "downloading", "format": "flac", "logs": [],
            "tracks": {str(i): {"phase": "queued", "progress": None} for i in (1, 2)}}


def test_parallel_provider_callbacks_fallback_and_late_events(monkeypatch):
    from mornye.extensions.provider import JSExtensionProvider
    from mornye.application.download_engine import _TransferActivity

    owner = object.__new__(JSExtensionProvider)
    owner.name = "ext:qobuz-web"
    tracks = [{"number": i, "artist": "Fixture", "title": "Same",
               "url": f"https://listen.tidal.com/track/{i}"} for i in (1, 2)]
    callbacks = {}
    seen = []
    first = job("A")
    second = job("B")

    async def download(self, metadata, *args, **kwargs):
        callbacks[metadata.id] = self._progress_cb
        await release.wait()
        return SimpleNamespace(success=True)

    monkeypatch.setattr(JSExtensionProvider, "download_track_async", download)
    original = JSExtensionProvider.set_progress_callback

    async def worker(i):
        owner.set_progress_callback(_TransferActivity(lambda current, total: seen.append((i, current))))
        await asyncio.sleep(0)
        metadata = SimpleNamespace(id=str(i), title="Same", artists="Fixture")
        return await asyncio.create_task(owner.download_track_async(metadata, "/tmp"))

    async def run():
        nonlocal release
        release = asyncio.Event()
        with ms._relay_mornye_progress(main.JobReporter(first), tracks):
            tasks = [asyncio.create_task(worker(i)) for i in (1, 2)]
            while len(callbacks) < 2:
                await asyncio.sleep(0.001)
                for task in tasks:
                    if task.done():
                        task.result()
            old = callbacks["1"]
            await asyncio.to_thread(old, 80, 100)
            callbacks["2"](12, 100)
            callbacks["1"](50, 100)
            await asyncio.sleep(0)
            assert [t["progress"] for t in first["tracks"].values()] == [80, 12]
            assert seen[:2] == [(1, 80), (2, 12)]
            release.set()
            await asyncio.gather(*tasks)
            release.clear()
            callbacks.clear()
            retry = asyncio.create_task(worker(1))
            while not callbacks:
                await asyncio.sleep(0.001)
            callbacks["1"](4, 100)
            old(99, 100)
            await asyncio.sleep(0)
            assert first["tracks"]["1"]["progress"] == 4
            assert first["tracks"]["1"]["attempt"] == 2
            callbacks["1"](100, 100)
            await asyncio.sleep(0)
            assert first["tracks"]["1"]["progress"] is None
            release.set()
            await retry
        with ms._relay_mornye_progress(main.JobReporter(second), tracks):
            old(90, 100)
            await asyncio.sleep(0)
            assert second["tracks"]["1"]["progress"] is None
        assert JSExtensionProvider.set_progress_callback is original
        assert JSExtensionProvider.download_track_async is download
        assert ms._progress_key(SimpleNamespace(id="", title="Same", artists="Fixture"), tracks) is None

    release = None
    asyncio.run(asyncio.wait_for(run(), 3))


def test_transfer_measurements_and_final_publication(monkeypatch):
    item = job("A")
    reporter = main.JobReporter(item)
    track = item["tracks"]["1"]
    now = [0]
    monkeypatch.setattr(main.time, "monotonic", lambda: now[0])
    reporter.progress("1", 10, 0)
    assert track["progress"] is None
    now[0] += 1
    reporter.progress("1", 40, 100)
    assert track["progress"] == 40 and track["bytes_per_second"] == 30 and track["eta_seconds"] == 2
    reporter.progress("1", 50, 200)
    assert track["progress"] is None
    reporter.begin_transfer("1", "ext:apple-music")
    reporter.progress("1", 5, 50)
    assert track["progress"] == 10 and "bytes_per_second" not in track
    reporter.status("1", "Finalizzazione e validazione")
    reporter.progress("1", 40, 50)
    assert track["phase"] == "finalizing" and track["progress"] == 10
    reporter.status("1", "Pubblicazione")
    reporter.finish("1", True, "ok")
    reporter.progress("1", 1, 50)
    assert track["phase"] == "complete" and track["progress"] == 100


def test_sse_reconnect_and_poll_share_committed_revision(tmp_path, monkeypatch):
    queue = DownloadQueue(tmp_path / "events.db")
    queue.initialize()
    monkeypatch.setattr(main, "_download_queue", lambda: queue)
    monkeypatch.setattr(main, "_browser_status", lambda: {})
    a, b = job("A"), job("B")
    monkeypatch.setattr(main, "_jobs", {"A": a, "B": b})
    for item in (a, b):
        queue.submit(item, {}, {}, item["id"])
    ra, rb = main.JobReporter(a), main.JobReporter(b)

    async def connected():
        return False

    async def event(revision):
        request = SimpleNamespace(headers={"last-event-id": str(revision)}, is_disconnected=connected)
        iterator = (await main.job_events(request)).body_iterator
        try:
            return await anext(iterator)
        finally:
            await iterator.aclose()

    async def run():
        rev = queue.revision()
        ra.progress("1", 70, 100)
        queue.save(a)
        rb.progress("1", 10, 100)
        poll = await main.list_jobs()
        assert poll["jobs"][1]["tracks"]["1"]["progress"] is None
        assert json.loads((await event(rev)).split("data: ")[1]) == poll
        assert await event(poll["revision"]) == ": keepalive\n\n"
        queue.save(b)
        snapshot = json.loads((await event(poll["revision"])).split("data: ")[1])
        assert snapshot["revision"] > poll["revision"]
        assert [j["tracks"]["1"]["progress"] for j in snapshot["jobs"]] == [70, 10]

    asyncio.run(run())


def test_real_mornye_quality_ladder_with_offline_provider(tmp_path, monkeypatch):
    from mornye.application.download_engine import DownloadOptions, download_one_async
    from mornye.core.models import DownloadResult, TrackMetadata
    from mornye.extensions.provider import JSExtensionProvider

    owner = object.__new__(JSExtensionProvider)
    owner.name = "ext:fixture"
    owner._ext = SimpleNamespace(manifest={}, name="fixture")
    owner._timeout_s = 10
    owner._stop_event = None
    item = job("native")
    tracks = [{"number": i, "title": f"Track {i}", "artist": "Fixture"} for i in (1, 2)]
    events = {1: [], 2: []}

    async def offline(self, metadata, *args, **kwargs):
        i = metadata.track_number
        await asyncio.sleep(0.005)
        self._progress_cb(i * 20, 100)
        await asyncio.sleep(0)
        events[i].append((kwargs["quality"], item["tracks"][str(i)]["progress"]))
        return DownloadResult.fail(self.name, "Track not available")

    monkeypatch.setattr(JSExtensionProvider, "download_track_async", offline)

    async def run():
        opts = DownloadOptions(output_dir=str(tmp_path), services=[owner.name],
                               quality="HI_RES_LOSSLESS", allow_fallback=True)
        with ms._relay_mornye_progress(main.JobReporter(item), tracks):
            results = await asyncio.gather(*(download_one_async(
                TrackMetadata(id=str(i), title=f"Track {i}", track_number=i,
                              artists="Fixture", album_artist="Fixture", album="Album"),
                str(tmp_path), [owner], opts, position=i, is_album=True,
            ) for i in (1, 2)))
            assert not any(result.success for result in results)
        for i in (1, 2):
            assert events[i] == [("HI_RES_LOSSLESS", i * 20), ("LOSSLESS", i * 20)]
            assert item["tracks"][str(i)]["attempt"] == 2

    asyncio.run(asyncio.wait_for(run(), 5))
