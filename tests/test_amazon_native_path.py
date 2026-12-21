"""Exercise both Amazon entry points down to Mornye's JavaScript RPC boundary."""

import asyncio
import importlib.util
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from mutagen.mp4 import MP4

from app import main
from app.services import atmos_container, atmos_validation, mornye_service as ms
from test_atmos_reconciliation import TITLES


def test_native_amazon_inputs_and_partial_album(monkeypatch, tmp_path):
    from mornye.application import download_engine
    from mornye.application.metadata_service import MetadataService
    from mornye.core import lyrics, metadata_enrichment, musicbrainz
    from mornye.core.link_resolver import LinkResolver
    from mornye.core.models import TrackMetadata
    from mornye.extensions.provider import JSExtensionProvider

    engine = tmp_path / "engine"
    manifest = engine / "extensions/amazon/manifest.json"
    manifest.parent.mkdir(parents=True)
    extension = {"name": "amazon", "version": "2.3.21", "qualityOptions": [
        {"id": "eac3", "label": "Dolby Atmos", "kind": "spatial"},
    ]}
    manifest.write_text(json.dumps(extension))
    data, library = tmp_path / "dashboard", tmp_path / "music"
    library.mkdir()
    monkeypatch.setenv("MORNYE_DATA_DIR", str(engine))
    monkeypatch.setenv("MORNYE_EXT_ALLOW_ANY_WRITE", "0")
    monkeypatch.setenv("DASHBOARD_DATA", str(data))
    monkeypatch.setattr(main, "DATABASE_FILE", data / "jobs.db")
    monkeypatch.setattr(main, "DATA_DIR", data)
    monkeypatch.setattr(main, "MUSIC_ROOT", library)
    monkeypatch.setattr(main, "_queue_wakeup", asyncio.Event())
    monkeypatch.setattr(main, "_library_index", main.intelligence.LibraryIndex(
        data / "library-intelligence.sqlite3", lambda: [library], main._parse_audio_path,
    ))
    monkeypatch.setattr(ms, "_signed_session_scope", lambda _: None)
    main._ensure_storage()
    main.provider_limits.observe("apple-music", "HTTP 429 Retry-After: 50212")
    apple_deadline = main.provider_limits.until("apple-music")
    queue = main._download_queue()
    queue.initialize()

    album = "Happier Than Ever"
    artist = "Billie Eilish"
    album_url = "https://open.spotify.com/album/1xcWRxlgPGOEhzSeDUB0pS"
    tracks = {
        n: TrackMetadata(id=f"{n:022d}", title=title, artists=artist, album_artist=artist, album=album,
                         isrc=f"USABC21000{n:02}", track_number=n, total_tracks=16, duration_ms=400,
                         external_url=f"https://open.spotify.com/track/{n:022d}", album_url=album_url,
                         extra_info={"provider_id": "spotify"})
        for n, title in enumerate(TITLES, 1)
    }
    missing = {1, 2, 7, 10, 13, 15}
    errors = {n: ("Verification required" if n == 1 else "Download API failed: HTTP 404")
              for n in missing}
    candidate = {
        "service": "proxi-mornye", "kind": "album", "item": {"album_url": album_url},
        "preview": {"title": album, "album": album, "artist": artist, "tracks": [
            {"number": n, "title": t.title, "artist": artist, "isrc": t.isrc, "duration_ms": t.duration_ms,
             "url": album_url} for n, t in tracks.items()
        ]},
        "mornye_sources": {str(n): {"external_url": t.external_url, "album_url": album_url}
                           for n, t in tracks.items()},
        "complete_tracklist": True,
        "album_edition": {"tags": {"ALBUM": album, "ALBUMARTIST": artist, "DATE": "2021"},
                          "tracks": {n: {"track_number": n, "disc_number": 1} for n in tracks}},
    }
    job = {"id": "amazon_native", "format": "atmos", "service": "proxi-mornye", "status": "queued",
           "track_numbers": list(tracks), "selection": "native", "destination": str(library),
           "tracks": {str(n): {"title": t.title, "phase": "queued"} for n, t in tracks.items()},
           "files": [], "logs": []}
    queue.submit(job, candidate, {}, "native")

    audio = tmp_path / "sample.m4a"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=5.1",
                    "-t", "0.4", "-c:a", "eac3", "-f", "mp4", str(audio)], check=True)
    packet_hash = atmos_container.audio_packet_hash(audio)
    real_run = atmos_validation._run

    def synthetic_joc(*args):
        output = real_run(*args)
        if args[0] != "mediainfo":
            return output
        info = json.loads(output)
        stream = next(t for t in info["media"]["track"] if t.get("@type") == "Audio")
        stream.update(Format_AdditionalFeatures="JOC", ComplexityIndex="16")
        return json.dumps(info)

    monkeypatch.setattr(atmos_validation, "_run", synthetic_joc)
    monkeypatch.setattr(atmos_container, "_run", synthetic_joc)
    inputs, resolutions, checked_isrcs = {}, [], []
    phase = "stable"

    async def resolve_batch(self, request, **kwargs):
        return []

    async def catalogue(self, url):
        resolutions.append(url)
        if url == album_url:
            return album, [t.model_copy(deep=True) for t in tracks.values()], {"type": "album"}
        number = int(url.rsplit("/", 1)[-1])
        return tracks[number].title, [tracks[number].model_copy(deep=True)], {"type": "track"}

    async def link_resolver(self, url, provider):
        assert provider == "amazon"
        return f"https://music.amazon.it/tracks/B{int(url.rsplit('/', 1)[-1]):09d}"

    async def no_external_tags(*args, **kwargs):
        return None

    async def same_recording(left, right):
        checked_isrcs.append((left, right))
        return (left, right) == (tracks[3].isrc, "USABC2200003")

    async def no_external_enrichment(*args, **kwargs):
        return metadata_enrichment.EnrichedMetadata()

    def rpc(self, method, *args, **kwargs):
        if method == "checkAvailability":
            isrc, title, credited, options = args
            n = int(options["spotify_url"].rsplit("/", 1)[-1])
            asin = f"B{n:09d}"
            inputs[(n, method)] = (isrc, title, credited, options)
            return {"available": True, "track_id": asin, "prepared_context": {"track": {"id": asin}}}
        if method == "download":
            asin, quality, output, _, options = args
            n = int(asin[1:])
            inputs[(n, method)] = (asin, quality, options)
            if phase != "retry" and n in missing:
                return {"success": False, "error_message": errors[n]}
            shutil.copyfile(audio, output)
            if n == 3:
                delivered = MP4(output)
                delivered["©nam"] = [tracks[n].title]
                delivered["©ART"] = [artist]
                delivered["©alb"] = [album]
                delivered["----:com.apple.iTunes:ISRC"] = [b"USABC2200003"]
                delivered.save()
                return {"success": True, "file_path": output, "isrc": "USABC2200003", "title": tracks[n].title,
                        "artist": artist, "album": album}
            return {"success": True, "file_path": output}
        raise AssertionError(method)

    def providers(name, options):
        assert name == "ext:amazon"
        assert options.max_concurrent_downloads == 2 and options.track_max_retries == 0
        provider = object.__new__(JSExtensionProvider)
        provider.name = name
        provider._ext = SimpleNamespace(name="amazon", manifest=extension)
        provider._timeout_s = 10
        provider._stop_event = None
        return [provider]

    monkeypatch.setattr(MetadataService, "resolve", resolve_batch)
    monkeypatch.setattr(download_engine.MornyeDownloader, "_resolve_metadata_impl_async", catalogue)
    monkeypatch.setattr(download_engine, "_build_providers_for_name", providers)
    monkeypatch.setattr(LinkResolver, "resolve_provider_url_async", link_resolver)
    monkeypatch.setattr(musicbrainz, "fetch_mb_metadata_async", no_external_tags)
    monkeypatch.setattr(musicbrainz, "isrcs_share_recording_async", same_recording)
    monkeypatch.setattr(lyrics, "fetch_lyrics_async", no_external_tags)
    monkeypatch.setattr(metadata_enrichment, "enrich_metadata_async", no_external_enrichment)
    monkeypatch.setattr(JSExtensionProvider, "_call", rpc)
    monkeypatch.setattr(JSExtensionProvider, "close", lambda self: None)

    async def run():
        nonlocal phase
        reference = Path("/phase1/newEngine/app/services/mornye_service.py")
        if reference.is_file():
            spec = importlib.util.spec_from_file_location("stable_amazon_fixture", reference)
            stable = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(stable)
            legacy_report, legacy_files = await stable._run_mornye_download_request(
                urls=[album_url], tmp_path=tmp_path / "stable", services=["ext:amazon"],
                quality="DOLBY_ATMOS", allow_fallback=False, transcode_to=None,
                selected_tracks=candidate["preview"]["tracks"], reporter=main.JobReporter(job),
                log_label="stable Amazon",
            )
            assert len(inputs) == 32
            assert resolutions == [album_url]
            assert legacy_report.succeeded or legacy_files
        stable_inputs = inputs.copy()
        inputs.clear()
        resolutions.clear()
        phase = "current"
        main._schedule_job(job["id"])
        await main._job_tasks[job["id"]]
        state, stored = queue.get(job["id"])
        assert stored["mornye_sources"] == candidate["mornye_sources"]
        assert stored["preview"] == candidate["preview"]
        assert resolutions == [album_url]
        assert len(inputs) == 32
        for n, track in tracks.items():
            isrc, title, credited, match = inputs[(n, "checkAvailability")]
            asin, quality, transfer = inputs[(n, "download")]
            assert (isrc, title, credited) == (track.isrc, track.title, artist)
            assert match["amazon_id"] == asin == f"B{n:09d}"
            assert quality == "eac3" and transfer["requestedQuality"] == "DOLBY_ATMOS"
            # Mornye enables the extension flag for an explicit quality override,
            # even though legacy DownloadOptions disables fallback.
            assert transfer["allowFallback"] is True
        if reference.is_file():
            assert inputs == stable_inputs
        assert state["status"] == "paused", state
        assert len(state["files"]) == 10
        outcomes = state["atmos_attempts"][0]["tracks"]
        assert {int(n) for n, result in outcomes.items() if result["transferred"]} == set(tracks) - missing
        assert outcomes["1"]["issues"] == [{"code": "verification", "http": None}]
        for n in missing - {1}:
            assert outcomes[str(n)]["issues"] == [{"code": "not_found", "http": 404}]
        assert state["resume_at"] == pytest.approx(apple_deadline, abs=0.1, rel=0)
        assert main.provider_limits.until("apple-music") == pytest.approx(apple_deadline, abs=0.05, rel=0)
        for path in map(Path, state["files"]):
            assert MP4(path)["©day"] == ["2021"]
            assert atmos_container.audio_packet_hash(path) == packet_hash
        assert (tracks[3].isrc, "USABC2200003") in checked_isrcs
        if reference.is_file():
            alternative = next(Path(path) for path in state["files"] if "Billie Bossa Nova" in path)
            legacy = next(path for path in legacy_files if "Billie Bossa Nova" in Path(path).name)
            tag = "----:com.apple.iTunes:ISRC"
            assert MP4(alternative).get(tag) == MP4(legacy).get(tag)

        phase = "retry"
        inputs.clear()
        resolutions.clear()
        wall, monotonic = main.time.time, main.time.monotonic
        advance = apple_deadline - wall() + 1
        monkeypatch.setattr(main.time, "time", lambda: wall() + advance)
        monkeypatch.setattr(main.provider_limits, "time", SimpleNamespace(
            time=main.time.time, monotonic=lambda: monotonic() + advance,
        ))
        main._resume_due_pauses(queue)
        assert queue.get(job["id"])[0]["status"] == "queued"
        main._schedule_job(job["id"])
        await main._job_tasks[job["id"]]
        finished = queue.get(job["id"])[0]
        assert finished["status"] == "complete", finished
        assert len(set(finished["files"])) == 16
        assert {n for n, _ in inputs} == missing
        assert set(resolutions) == {tracks[n].external_url for n in missing}

    asyncio.run(asyncio.wait_for(run(), 45))
