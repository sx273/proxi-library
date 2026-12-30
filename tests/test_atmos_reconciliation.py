"""Offline production queue -> native request -> actual files -> receipts.

Synthetic silence is NOT JOC. Only MediaInfo's positive JOC/complexity
fields are simulated. Negative controls use the real tool output.
"""

import asyncio
import hashlib
import json
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from mutagen.mp4 import MP4

from app import main
from app.services import atmos_container, atmos_validation, audio_publication


TITLES = ["Getting Older", "I Didn't Change My Number", "Billie Bossa Nova", "my future",
          "Oxytocin", "GOLDWING", "Lost Cause", "Halley's Comet", "Not My Responsibility",
          "OverHeated", "Everybody Dies", "Your Power", "NDA", "Therefore I Am",
          "Happier Than Ever", "Male Fantasy"]


@pytest.mark.parametrize("case", ["full", "partial", "invalid", "pause", "exhausted", "publication",
                                  "apple_paused", "tidal_last", "global"])
def test_atmos_reconciliation(monkeypatch, tmp_path, case):
    from mornye import AsyncMornye
    from mornye.application.download_engine import MornyeDownloader
    from mornye.application.metadata_service import MetadataService
    from mornye.core.config import DownloadRequest, MornyeConfig
    from mornye.extensions.manager import ExtensionManager
    from mornye.core.config import DownloadReport, DownloadFailure, DownloadSkip
    from mornye.core.models import DownloadResult

    monkeypatch.setattr(ExtensionManager, "fetch_registry", lambda *args, **kwargs: [])
    root = tmp_path / "engine"
    utilities = Path("/phase1/extensions/utilities")
    if utilities.is_dir():
        shutil.copytree(utilities, root / "extensions/utilities")
    else:
        # Without the optional Mornye utilities, supply the empty session
        # listing. The actual gateway deadline still comes from disk.
        import sys
        from types import SimpleNamespace
        monkeypatch.setitem(sys.modules, "mornye.core.signed_session_status",
                            SimpleNamespace(list_signed_sessions=lambda **kwargs: []))
    data = tmp_path / "data"
    library = tmp_path / "music"
    library.mkdir()
    monkeypatch.setenv("MORNYE_DATA_DIR", str(root))
    monkeypatch.setenv("DASHBOARD_DATA", str(data))
    monkeypatch.setattr(main, "DATABASE_FILE", data / "jobs.db")
    monkeypatch.setattr(main, "DATA_DIR", data)
    monkeypatch.setattr(main, "MUSIC_ROOT", library)
    monkeypatch.setattr(main, "_library_index", main.intelligence.LibraryIndex(
        data / "library-intelligence.sqlite3", lambda: [library], main._parse_audio_path,
    ))
    monkeypatch.setattr(main, "_queue_wakeup", asyncio.Event())
    main._ensure_storage()
    queue = main._download_queue()
    queue.initialize()
    gateway = "https://example.test"
    manifest = root / "extensions/amazon/manifest.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({"signedSession": {"namespace": "fixture", "baseUrl": gateway}}))
    digest = hashlib.sha256(gateway.encode()).hexdigest()[:12]
    backoff = root / "signed_sessions" / f".fixture-{digest}.auth-backoff.json"
    backoff.parent.mkdir(exist_ok=True)
    now = time.time()
    diagnostics = []
    if case == "global":
        main.provider_limits.observe("global", "HTTP 429 Retry-After: 50212")
    if case in {"partial", "invalid", "tidal_last"}:
        apple = root / "extensions/apple-music"
        apple.mkdir()
        (apple / "manifest.json").write_text("{}")
    if case in {"full", "partial", "tidal_last"}:
        tidal = root / "extensions/tidal-web"
        tidal.mkdir()
        (tidal / "manifest.json").write_text("{}")
    if case == "apple_paused":
        logger = main.mornye_service.logger
        log_info = logger.info

        def capture(message, *args, **kwargs):
            diagnostics.append(message % args)
            log_info(message, *args, **kwargs)

        monkeypatch.setattr(logger, "info", capture)
        for provider in ("apple-music", "tidal-web"):
            extension = root / "extensions" / provider
            extension.mkdir()
            (extension / "manifest.json").write_text("{}")
        main.provider_limits.observe("apple-music", "HTTP 429 Retry-After: 50212")
    album = "Happier Than Ever"
    tracks = [{"number": n, "title": title, "artist": "Billie Eilish", "duration_ms": 400,
               "isrc": f"USABC21000{n:02}", "url": f"https://music.apple.com/it/song/test/{100000+n}"}
              for n, title in enumerate(TITLES, 1)]
    candidate = {"service": "proxi-mornye", "kind": "album",
                 "item": {"album_url": "https://open.spotify.com/album/1xcWRxlgPGOEhzSeDUB0pS"},
                 "preview": {"title": album, "album": album, "artist": "Billie Eilish", "tracks": tracks},
                 "album_edition": {"tags": {"ALBUM": album}, "tracks": {}}}
    if case == "apple_paused":
        candidate["mornye_sources"] = {str(track["number"]): {"external_url": track["url"]} for track in tracks}
        for track in tracks:
            track["url"] = candidate["item"]["album_url"]
        candidate["atmos_evidence"] = {"tracks": {}}
        candidate["complete_tracklist"] = True

        async def unexpected_amazon_resolution(*args, **kwargs):
            pytest.fail("L'album deve restare sulla sorgente Spotify nativa")

        async def no_tidal_resolution(*args, **kwargs):
            return {}

        monkeypatch.setattr(main.mornye_service, "_amazon_atmos_sources", unexpected_amazon_resolution)
        monkeypatch.setattr(main.mornye_service, "_resolve_tidal_tracks", no_tidal_resolution)
    numbers = list(range(1, 17))
    job = {"id": case, "format": "atmos", "service": "proxi-mornye", "status": "queued",
           "track_numbers": numbers, "selection": case, "destination": str(library),
           "tracks": {str(n): {"title": TITLES[n-1], "phase": "queued"} for n in numbers},
           "files": [], "logs": []}
    if case == "exhausted":
        job["automatic_resume_count"] = 2
    queue.submit(job, candidate, {}, case)
    plain = tmp_path / "plain.m4a"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=5.1",
                    "-t", "0.4", "-c:a", "eac3", "-f", "mp4", str(plain)], check=True)
    real_run = atmos_validation._run
    negative = set()

    def synthetic_joc(*args):
        result = real_run(*args)
        if args[0] != "mediainfo" or Path(args[-1]) in negative:
            return result
        info = json.loads(result)
        stream = next(t for t in info["media"]["track"] if t.get("@type") == "Audio")
        stream.update(Format_AdditionalFeatures="JOC", ComplexityIndex="16")
        return json.dumps(info)

    monkeypatch.setattr(atmos_validation, "_run", synthetic_joc)
    monkeypatch.setattr(atmos_container, "_run", synthetic_joc)
    calls = []
    faults = []
    install = audio_publication._install

    def flaky(src, dst):
        if case == "publication" and len(faults) < 2:
            faults.append(dst)
            raise OSError("Temporary local failure")
        install(src, dst)

    monkeypatch.setattr(audio_publication, "_install", flaky)
    missing = {"invalid": [3, 10, 15], "apple_paused": [1, 2, 7, 10, 13, 15]}.get(case, [15, 16])

    async def apple_album(*args, **kwargs):
        return "https://music.apple.com/it/album/test/1234"

    monkeypatch.setattr(main.mornye_service, "_resolve_apple_music_url", apple_album)

    async def external(self, request, **kwargs):
        config = request.config
        provider = config.download.services[0]
        numbers_requested = numbers if len(request.sources) == 1 and "album/" in request.sources[0] else [
            int(source.rsplit("/", 1)[-1]) - 100000 for source in request.sources]
        calls.append((provider, numbers_requested))
        results, failed, skipped = [], [], []
        first = len(calls) == 1
        suspend = case in {"pause", "exhausted"} and (first or case == "exhausted")
        if suspend:
            backoff.write_text(json.dumps({"not_before": time.time() + 300}))
        if first:
            failed.append(DownloadFailure(provider=provider, reason="verification paused" if suspend else "postprocessing"))
        elif suspend:
            failed.append(DownloadFailure(provider=provider, reason="verification paused"))
        else:
            assert len(list(library.rglob("*.m4a"))) >= 16 - len(missing)

        async def deliver(n):
            await asyncio.sleep(0)
            no_delivery = (case == "tidal_last" and provider in {"ext:amazon", "apple"}
                           or case == "apple_paused" and provider == "ext:amazon")
            if (suspend or no_delivery or (provider == "ext:amazon" and case == "partial")) and n in missing:
                return
            path = config.output.directory / f"{n:02} - {TITLES[n-1].replace(' ', '_')}.m4a"
            shutil.copyfile(plain, path)
            if n in (1, 3, 15):
                audio = MP4(path)
                audio["©nam"] = [TITLES[n-1] + (" (Live)" if case == "invalid" and provider == "ext:amazon" and n == 3 else "")]
                audio["©ART"] = ["Billie Eilish"]
                audio["©alb"] = [album]
                audio["----:com.apple.iTunes:ISRC"] = [f"USABC22000{n:02}".encode()]
                audio.save()
            if case == "invalid" and first:
                if n == 10:
                    negative.add(path)
                if n == 15:
                    path.write_bytes(b"corrupt")
            if n == 13:
                skipped.append(DownloadSkip(provider=provider, file_path=str(path)))
            elif not first or n <= 12:
                results.append(DownloadResult(success=True, provider=provider, file_path=str(path)))
        await asyncio.gather(*(deliver(n) for n in reversed(numbers_requested)))
        return DownloadReport(succeeded=results, failed=failed, skipped=skipped)

    # Exercise DownloadService and its real adapter. The provider-side album
    # runner leaves many files but the adapter exposes just its first result.
    async def resolve(self, request, **kwargs):
        return []

    async def album_runner(self, source, **kwargs):
        assert self._opts.extension_quality["amazon"] == "eac3"
        assert not self._opts.allow_fallback
        request = DownloadRequest(sources=[source], config=MornyeConfig.from_legacy_options(self._opts))
        batch = await external(self, request)
        results = list(batch.succeeded)
        if batch.skipped:
            results.insert(0, DownloadResult(success=True, skipped=True, provider="ext:amazon",
                                             file_path=batch.skipped[0].file_path))
        if not results:
            results.append(DownloadResult.fail("ext:amazon", "verification paused"))
        self._last_results = {str(n): r for n, r in enumerate(results)}
        return []

    monkeypatch.setattr(MetadataService, "resolve", resolve)
    monkeypatch.setattr(MornyeDownloader, "run_async", album_runner)
    monkeypatch.setattr(AsyncMornye, "download_request", external)

    async def run():
        async def execute():
            main._schedule_job(case)
            await main._job_tasks[case]
            return queue.get(case)[0]
        state = await execute()
        if case == "global":
            assert state["status"] == "paused" and not state["files"]
            assert 50212 <= state["resume_at"] - now < 50213
            assert all(row["scope"] == "global" for row in state["pause"]["sources"])
            return
        if case == "apple_paused":
            assert 50212 <= main.provider_limits.until("apple-music") - now < 50213
            assert state["status"] == "paused" and len(state["files"]) == 10
            assert state["resume_provider"] == "ext:apple-music"
            original = {path: Path(path).stat().st_ino for path in state["files"]}
            snapshot = main.mornye_service.suspended_sources
            monkeypatch.setattr(main.mornye_service, "suspended_sources",
                                lambda fmt: {**snapshot(fmt), "known": False})
            wall, monotonic = time.time, time.monotonic
            monkeypatch.setattr(time, "time", lambda: wall() + 50213)
            monkeypatch.setattr(time, "monotonic", lambda: monotonic() + 50213)
            main._resume_due_pauses(queue)
            assert queue.get(case)[0]["status"] == "queued"
            state = await execute()
            assert all(Path(path).stat().st_ino == inode for path, inode in original.items())
            diagnostic = "\n".join(diagnostics)
            assert "fallback=ext:tidal-web" not in diagnostic
            assert "fallback=ext:apple-music" in diagnostic
        if case == "publication":
            assert state["pause_reason"] == "publication", state
            assert len(faults) == 2
            await main.retry_download(case)
            state = await execute()
        if case in {"pause", "exhausted"}:
            assert state["status"] == "paused", state
            assert len(state["files"]) == 14 and not main._job_tasks
            pause = state["pause"]
            assert pause["sources"][0]["reason"] == "verification"
            assert 295 <= pause["sources"][0]["until"] - now <= 310
            assert not queue.due_pauses(state["resume_at"] - 1)
            main._resume_due_pauses(queue)
            assert queue.get(case)[0]["status"] == "paused" and len(calls) == 1
            backoff.unlink()
            monkeypatch.setattr(time, "time", lambda: now + 310)
            main._resume_due_pauses(queue)
            assert queue.get(case)[0]["status"] == "queued"
            state = await execute()
            if case == "exhausted":
                assert state["status"] == "paused" and not state.get("resume_at")
                assert not state.get("atmos_outcome") and len(state["files"]) == 14
                return
        if case == "tidal_last":
            assert state["status"] == "partial" and len(state["files"]) == 14
            return
        assert state["status"] == "complete", (state, calls)
        assert main._atmos_job_summary(state) == dict(transferred=16, validated=16, published=16, owned=0, missing=0)
        assert len(set(state["files"])) == len(list(library.rglob("*.m4a"))) == 16
        assert not list(data.rglob("validated.json"))

    asyncio.run(run())
    if case == "global":
        assert calls == []
        return
    expected = [("ext:amazon", numbers)]
    if case in {"pause", "exhausted", "apple_paused"}:
        expected.extend(("ext:amazon", [n]) for n in (missing[:1] if case == "exhausted" else missing))
    if case in {"partial", "tidal_last"}:
        expected.extend(("ext:amazon", [n]) for n in missing)
    if case == "invalid":
        expected.append(("ext:amazon", [3]))
    if case == "apple_paused":
        expected.extend(("ext:amazon", [n]) for n in missing)
    if case in {"partial", "invalid", "apple_paused", "tidal_last"}:
        expected.append(("apple", numbers))
    if case == "tidal_last":
        expected.extend(("apple", [n]) for n in missing)
    assert calls == expected


@pytest.mark.parametrize("change", ["device", "inode", "size", "mtime", "path"])
def test_restart_validates_persisted_atmos_manifest(tmp_path, monkeypatch, device_numbers, change):
    import os
    from types import SimpleNamespace

    service = main.mornye_service
    data = tmp_path / "data"
    monkeypatch.setenv("DASHBOARD_DATA", str(data))
    monkeypatch.setenv("MORNYE_DATA_DIR", str(tmp_path / "engine"))
    workspace = service._atmos_workspace("fixture")
    workspace.mkdir(parents=True)
    staged = workspace / "01 Fixture.m4a"
    staged.write_bytes(b"synthetic staged bytes")
    destination = tmp_path / "music"
    destination.mkdir()
    device_numbers[data] = 2064
    stamp = service.publication_stamp(staged)
    manifest = workspace / "validated.json"
    relative = staged.name
    device_numbers[data] = 2048
    state = staged.stat()
    if change == "inode":
        replacement = workspace / "replacement"
        shutil.copy2(staged, replacement)
        replacement.replace(staged)
    elif change == "size":
        staged.write_bytes(b"different length")
        os.utime(staged, ns=(state.st_atime_ns, state.st_mtime_ns))
    elif change == "mtime":
        os.utime(staged, ns=(state.st_atime_ns, state.st_mtime_ns + 1000000000))
    elif change == "path":
        relative = "../fixture/" + relative
    manifest.write_text(json.dumps({"provider": "ext:amazon", "paths": {"1": [relative, stamp]}}))
    track = {"number": 1, "title": "Fixture", "artist": "Artist"}
    candidate = {"kind": "track", "item": {}, "preview": {**track, "album": "Album", "tracks": [track]}}
    reporter = SimpleNamespace(atmos_job_id="fixture", status=lambda *_: None, finish=lambda *_: None)

    if change != "device":
        with pytest.raises(service.LocalPublicationError):
            asyncio.run(service.download_mornye(candidate, [1], destination, "atmos", reporter))
        assert manifest.exists()
        assert not list(destination.rglob("*.m4a"))
    else:
        [published] = asyncio.run(service.download_mornye(candidate, [1], destination, "atmos", reporter))
        assert Path(published).read_bytes() == b"synthetic staged bytes"
        assert not manifest.exists()
