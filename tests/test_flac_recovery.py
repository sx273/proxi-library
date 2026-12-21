import asyncio
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from mutagen.flac import FLAC

from app.services import mornye_service as ms


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg needed for FLAC fixture")
@pytest.mark.parametrize("failure", [None, "corrupt", "tags"])
def test_flac_album_keeps_valid_multidisc_tracks(monkeypatch, tmp_path, failure):
    tracks = [
        dict(number=n, track_number=1, disc_number=n, title=f"Track {n}",
             artist="Fixture", url=f"https://example.invalid/{n}")
        for n in (1, 2)
    ]
    candidate = dict(
        kind="album", item={"url": "https://example.invalid/album"},
        preview=dict(title="Album", artist="Fixture", tracks=tracks),
        album_edition=dict(tags={"ALBUM": "Album"}, tracks={t["number"]: t for t in tracks}),
    )

    async def download(**kwargs):
        if kwargs["services"] != ["ext:qobuz-web"]:
            return SimpleNamespace(failed=[]), []
        root = kwargs["tmp_path"]
        for n in (1, 2):
            path = root / f"{n}.flac"
            subprocess.run(
                ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=96000", "-t", "0.1",
                 "-metadata", f"title=Track {n}", "-metadata", "artist=Fixture", str(path)], check=True,
            )
        shutil.copyfile(root / "1.flac", root / "duplicate.flac")
        (root / "1.lrc").write_text("[00:00.00]Test\n")
        if failure == "corrupt":
            (root / "2.flac").write_bytes(b"fLaC truncated")
        return SimpleNamespace(failed=["old verification failure"]), sorted(root.glob("*.flac"))

    monkeypatch.setattr(ms, "_ensure_valid_registry_settings", lambda: None)
    monkeypatch.setattr(ms, "_run_mornye_download_request", download)
    if failure == "tags":
        clean = ms._clean_audio_file_lyrics

        def fail_second(path, **kwargs):
            if path.name == "2.flac":
                raise OSError("tag write failed")
            clean(path, **kwargs)

        monkeypatch.setattr(ms, "_clean_audio_file_lyrics", fail_second)
    partial = failure is not None
    reporter = MagicMock()
    files = [Path(p) for p in asyncio.run(ms.download_mornye(candidate, [1, 2], tmp_path, "flac", reporter))]
    assert len(files) == (1 if partial else 2)
    assert [FLAC(p)["discnumber"] for p in files] == ([["1"]] if partial else [["1"], ["2"]])
    assert files[0].with_suffix(".lrc").is_file()
    assert reporter.mornye_transfer_recovered.call_count == (2 if partial else 1)
    assert [call.args[1] for call in reporter.finish.call_args_list] == [True, not partial]


def test_flac_publication_rolls_back_without_overwriting(monkeypatch, tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    target = tmp_path / "library"
    target.mkdir()
    existing = target / "1.flac"
    existing.write_bytes(b"existing")
    paths = [source / "1.flac", source / "2.flac"]
    for path in paths:
        path.write_bytes(b"staged")
    paths[0].with_suffix(".lrc").write_text("[00:00.00]Test\n")
    link = ms.os.link

    def fail_second(src, dest):
        if Path(dest) == target / "2.flac":
            raise OSError("publication failed")
        return link(src, dest)

    monkeypatch.setattr(ms.os, "link", fail_second)
    with pytest.raises(OSError, match="publication failed"):
        ms._publish_audio_files(paths, target, suffix=".flac")
    assert sorted(path for path in target.iterdir() if not path.name.startswith(".")) == [existing]
    assert existing.read_bytes() == b"existing"
    assert all(path.exists() for path in paths)


@pytest.mark.parametrize("only_deezer", (False, True))
def test_flac_tiers_preserve_priority_and_skip_suspended(monkeypatch, tmp_path, only_deezer):
    track = dict(number=1, title="Track", artist="Fixture", url="https://example.invalid/track")
    candidate = dict(kind="track", item={"url": track["url"]},
                     preview=dict(title="Track", artist="Fixture", tracks=[track]))
    calls = []

    async def download(**kwargs):
        calls.append((kwargs["quality"], kwargs["services"], kwargs["allow_fallback"], kwargs["transcode_to"]))
        if kwargs["quality"] == "HI_RES_LOSSLESS":
            return SimpleNamespace(failed=[SimpleNamespace(provider="apple", reason="quality_unavailable")]), []
        path = kwargs["tmp_path"] / "lossless.flac"
        path.write_bytes(b"fixture")
        return SimpleNamespace(failed=[]), [path]

    monkeypatch.setattr(ms, "_ensure_valid_registry_settings", lambda: None)
    monkeypatch.setattr(ms, "_run_mornye_download_request", download)
    suspended = [p for p in ms.FLAC_SERVICES if p != "ext:deezer"] if only_deezer else ["ext:qobuz-web"]
    monkeypatch.setattr(ms, "suspended_sources", lambda *_: {"sources": [{"provider": p} for p in suspended]})
    monkeypatch.setattr(ms, "_finalize_flac_results", lambda paths, *_: {1: paths[0]})
    saved = asyncio.run(ms.download_mornye(candidate, [1], tmp_path, "flac", MagicMock(),
                                          flac_providers=["deezer", "apple", "deezer"]))
    expected = [("LOSSLESS", ["ext:deezer"], False, None)] if only_deezer else [
        ("HI_RES_LOSSLESS", ["ext:apple-music"], False, None),
        ("HI_RES_LOSSLESS", ["ext:tidal-web"], False, None),
        ("LOSSLESS", ["ext:deezer"], False, None),
    ]
    assert calls == expected
    assert len(saved) == 1


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg needed for codec fixtures")
@pytest.mark.parametrize("codec,collision", [("alac", False), ("alac", True), ("aac", False)])
def test_native_apple_codec_checked_before_flac_conversion(tmp_path, codec, collision):
    accepted = codec == "alac"
    source = tmp_path / "source.m4a"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc", "-t", "0.12",
         "-metadata", "title=Fixture", "-metadata", "artist=Test",
         "-c:a", codec, str(source)], check=True,
    )
    source.with_suffix(".lrc").write_text("[00:00.00]Test")
    if collision:
        source.with_suffix(".flac").write_bytes(b"existing")
    track = dict(number=1, title="Fixture", artist="Test")
    results = ms._finalize_flac_results([source], tmp_path, [track], {1}, None, MagicMock(), "LOSSLESS")
    assert bool(results) is accepted
    assert bool(list(tmp_path.glob("*.flac"))) is accepted
    if accepted:
        assert results[1].name == ("source (1).flac" if collision else "source.flac")
        assert FLAC(results[1])["title"] == ["Fixture"]
        assert results[1].with_suffix(".lrc").read_text() == "[00:00.00]Test"
        if collision:
            assert source.with_suffix(".flac").read_bytes() == b"existing"
        target = tmp_path / "published"
        target.mkdir()
        [published] = ms._publish_audio_files([results[1]], target, suffix=".flac")
        assert Path(published).name == results[1].name


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg needed for FLAC fixture")
@pytest.mark.parametrize("title,credits,isrc,source_ok,accepted", [
    ("Bad Boy (feat. Shiva, Capo Plaza & AVA)", "AVA, Finesse, Capo Plaza, Shiva", "", True, True),
    ("Bad Boy (feat. Shiva, Capo Plaza & AVA)", "AVA, Finesse, Capo Plaza, Shiva", "", False, False),
    ("Bad Boy (Jam)", "Finesse", "ITM382400152", True, False),
    ("Bad Boy feat. Shiva - Live", "Finesse", "ITM382400152", True, False),
    ("Bad Boy (Remix)", "Finesse", "ITM382400152", True, False),
    ("Another Song", "Finesse", "ITM382400152", True, False),
    ("Bad Boy", "Different Artist", "", True, False),
    ("Bad Boy", "Finesse", "ITM382400167", True, False),
])
def test_single_flac_matches_report_with_secondary_tag_differences(tmp_path, title, credits, isrc, source_ok, accepted):
    source = "https://open.spotify.com/track/1mItEeAlTepKfWUOpu8h6b"
    track = {"number": 1, "title": "Bad Boy (feat. Shiva, Capo Plaza)", "artist": "Finesse, Shiva, Capo Plaza, AVA",
             "isrc": "ITM382400152"}
    path = tmp_path / "output.flac"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc", "-t", "0.1",
         "-metadata", f"title={title}", "-metadata", f"artist={credits}", "-metadata", f"isrc={isrc}", str(path)],
        check=True,
    )
    result = SimpleNamespace(success=True, file_path=str(path), source=source if source_ok else None)
    direct = ms._flac_single_result_path(SimpleNamespace(succeeded=[result]), [source], [path], tmp_path)
    assert bool(direct) is source_ok
    assert ms._flac_single_result_path(SimpleNamespace(succeeded=[result, result]), [source], [path], tmp_path) is None
    reporter = MagicMock()
    uncertain = []
    finalized = ms._finalize_flac_results([path], tmp_path, [track], {1}, None, reporter, "LOSSLESS", direct, uncertain)
    assert bool(finalized) is accepted
    assert uncertain == ([path] if not source_ok else [])
    if uncertain:
        assert FLAC(path)["title"] == [title]
        assert FLAC(path)["artist"] == [credits]


def test_single_report_does_not_accept_a_corrupt_file(tmp_path):
    path = tmp_path / "corrupt.flac"
    path.write_bytes(b"fLaC truncated")
    track = {"number": 1, "title": "Bad Boy", "artist": "Finesse"}
    assert ms._finalize_flac_results([path], tmp_path, [track], {1}, None, MagicMock(), "LOSSLESS", path) == {}


@pytest.mark.parametrize("certain_count", [0, 5, 10])
def test_album_fallback_publishes_only_one_file_per_track(monkeypatch, tmp_path, certain_count):
    tracks = [dict(number=n, track_number=n, disc_number=1, title=f"Track {n}",
                   artist="Fixture, Guest", url=f"https://listen.tidal.com/track/{n}")
              for n in range(1, 11)]
    candidate = dict(kind="album", item={"url": "https://listen.tidal.com/album/1"},
                     preview=dict(title="Album", artist="Fixture", tracks=tracks))
    calls = []

    async def download(**kwargs):
        assert kwargs["allow_fallback"] is False
        quality = kwargs["quality"]
        calls.append((kwargs["services"][0], quality, [track["number"] for track in kwargs["selected_tracks"]]))
        if kwargs["services"] != ["ext:qobuz-web"]:
            return SimpleNamespace(failed=[]), []
        files = []
        for track in kwargs["selected_tracks"]:
            rate = 96000 if quality == "HI_RES_LOSSLESS" else 44100
            path = kwargs["tmp_path"] / f'{track["number"]}.flac'
            artist = ("Fixture" if track["number"] <= certain_count else "") if rate == 96000 else track["artist"]
            subprocess.run(
                ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"anullsrc=r={rate}", "-t", "0.05",
                 "-metadata", f'title={track["title"]}', "-metadata", f"artist={artist}", str(path)], check=True,
            )
            files.append(path)
        return SimpleNamespace(failed=[]), files

    library = tmp_path / "music"
    recovery = tmp_path / "data"
    monkeypatch.setenv("DASHBOARD_DATA", str(recovery))
    monkeypatch.setattr(ms, "_ensure_valid_registry_settings", lambda: None)
    monkeypatch.setattr(ms, "_run_mornye_download_request", download)
    monkeypatch.setattr(ms, "suspended_sources", lambda *_: {"sources": []})
    saved = asyncio.run(ms.download_mornye(candidate, list(range(1, 11)), library, "flac", MagicMock()))
    assert len(saved) == len(list(library.rglob("*.flac"))) == 10
    qobuz, apple, tidal = "ext:qobuz-web", "ext:apple-music", "ext:tidal-web"
    expected_calls = [(qobuz, "HI_RES_LOSSLESS", list(range(1, 11)))]
    if certain_count < 10:
        missing = list(range(certain_count + 1, 11))
        expected_calls.extend((provider, "HI_RES_LOSSLESS", missing) for provider in (apple, tidal))
        expected_calls.append((qobuz, "LOSSLESS", missing))
    assert calls == expected_calls
    assert len(list(recovery.rglob("*.flac"))) == 10 - certain_count

    # A subsequent overlapping selection reuses a published file. Only a
    # newly selected track is sent to the engine, using its individual URL.
    track = dict(number=11, track_number=1, disc_number=2, title="Bonus",
                 artist="Fixture", url="https://listen.tidal.com/track/11")
    tracks.append(track)
    calls.clear()
    overlapping = asyncio.run(ms.download_mornye(candidate, [1, 11], library, "flac", MagicMock()))
    assert set(overlapping) & set(saved) == {saved[0]}
    assert calls == [(p, "HI_RES_LOSSLESS", [11]) for p in (qobuz, apple, tidal)] + [(qobuz, "LOSSLESS", [11])]
    assert len(list(library.rglob("*.flac"))) == 11


def test_album_report_only_identifies_unique_track_and_file_pairs(tmp_path):
    tracks = [dict(number=n, url=f"https://listen.tidal.com/track/{n}") for n in (1, 2, 3)]
    files = [tmp_path / f"{n}.flac" for n in (1, 2, 3)]
    results = [SimpleNamespace(success=True, file_path=str(path), source=track["url"])
               for path, track in zip(files, tracks)]
    report = SimpleNamespace(succeeded=[*results, results[1],
        SimpleNamespace(success=True, file_path=str(files[2]), source=tracks[1]["url"])])
    assert ms._flac_report_tracks(report, files, tmp_path, tracks) == {files[0]: tracks[0]}


def test_preexisting_tagged_flac_is_reused_without_provider_request(monkeypatch, tmp_path):
    library = tmp_path / "music"
    album = library / "Artists/Fixture/Album"
    album.mkdir(parents=True)
    file = album / "old file name.flac"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc", "-t", "0.05",
         "-metadata", "title=Track", "-metadata", "artist=Fixture",
         "-metadata", "track=1", str(file)], check=True)
    contents = file.read_bytes()
    track = dict(number=1, title="Track", artist="Fixture",
                 url="https://listen.tidal.com/track/1")
    candidate = dict(kind="track", item={"url": track["url"]},
                     preview=dict(title="Track", album="Album", artist="Fixture", tracks=[track]))
    monkeypatch.setattr(ms, "_ensure_valid_registry_settings", lambda: None)

    async def download(**kwargs):
        pytest.fail("A valid tagged FLAC already exists")

    monkeypatch.setattr(ms, "_run_mornye_download_request", download)
    assert asyncio.run(ms.download_mornye(candidate, [1], library, "flac", MagicMock())) == [str(file)]
    assert file.read_bytes() == contents


def test_flac_reports_actual_downgrade_after_temporary_hires_failure(monkeypatch, tmp_path):
    track = dict(number=1, title="Track", artist="Fixture", url="https://listen.tidal.com/track/1")
    candidate = dict(kind="track", item={"url": track["url"]},
                     preview=dict(title="Track", artist="Fixture", tracks=[track]))
    reporter = MagicMock()
    tiers = []

    async def download(**kwargs):
        assert not kwargs["allow_fallback"]
        tiers.append(kwargs["quality"])
        path = kwargs["tmp_path"] / "track.flac"
        # Even if the provider ignores the requested tier, this CD-quality
        # fixture must fail the first pass at final validation.
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=44100",
                        "-t", "0.05", "-metadata", "title=Track", "-metadata", "artist=Fixture",
                        str(path)], check=True)
        return SimpleNamespace(failed=[SimpleNamespace(provider="ext:qobuz-web", reason="Timeout")]
                               if tiers[-1] == "HI_RES_LOSSLESS" else []), [path]

    monkeypatch.setattr(ms, "_ensure_valid_registry_settings", lambda: None)
    monkeypatch.setattr(ms, "_run_mornye_download_request", download)
    monkeypatch.setattr(ms, "suspended_sources", lambda *_: {"sources": []})
    saved = asyncio.run(ms.download_mornye(candidate, [1], tmp_path, "flac", reporter))
    assert tiers == ["HI_RES_LOSSLESS"] * 3 + ["LOSSLESS"]
    assert len(saved) == 1
    assert "Verifica Hi-Res incompleta" in str(reporter.log.call_args_list)
    reporter.audio_quality.assert_called_once_with("1", "Lossless · 16 bit / 44.1 kHz · qualità inferiore al tentativo Hi-Res")


@pytest.mark.parametrize("case", ("complete", "partial", "missing_url", "suspended", "all_suspended", "cancel", "resume"))
def test_flac_lossless_provider_sequence_preserves_published_tracks(monkeypatch, tmp_path, case):
    from app.main import JobReporter

    qobuz, apple, deezer, tidal = ms.FLAC_SERVICES
    album = "https://open.spotify.com/album/0000000000000000000001"
    tracks = [dict(number=n, title=f"Track {n}", artist="Fixture",
                   url=f"https://open.spotify.com/track/{n:022d}") for n in range(1, 19)]
    if case == "missing_url":
        tracks[-1]["url"] = album
    candidate = dict(kind="album", item={"url": album}, preview=dict(title="Album", artist="Fixture", tracks=tracks))
    numbers = list(range(1, 19))
    missing = [17, 18]
    paused = set(ms.FLAC_SERVICES) if case == "all_suspended" else {apple} if case in {"suspended", "resume"} else set()
    resuming = False
    job = dict(id="fixture", format="flac", status="downloading", tracks={}, files=[], logs=[])
    reporter = JobReporter(job)
    calls = []

    async def download(**kwargs):
        provider, = kwargs["services"]
        requested = [track["number"] for track in kwargs["selected_tracks"]]
        tier, urls = kwargs["quality"], kwargs["urls"]
        calls.append((tier, provider, requested, urls))
        if tier == "HI_RES_LOSSLESS":
            return SimpleNamespace(failed=[]), []
        if provider == qobuz and not resuming:
            assert (requested, urls) == (numbers, [album])
            delivered = numbers if case == "complete" else numbers[:-2]
        else:
            assert requested == missing
            assert urls == ([album] if case == "missing_url" else [tracks[n-1]["url"] for n in missing])
            assert len(job["files"]) == 16 and all(Path(path).is_file() for path in job["files"])
            assert [job["tracks"][str(n)]["phase"] for n in numbers[:-2]] == ["complete"] * 16
            if case == "cancel":
                raise asyncio.CancelledError
            if case == "resume" and not resuming:
                return SimpleNamespace(failed=[]), []
            delivered = missing
        files = []
        for n in delivered:
            path = kwargs["tmp_path"] / f"{n}.flac"
            path.write_bytes(b"fixture")
            files.append(path)
        return SimpleNamespace(failed=[]), files

    async def validate(files, _root, _tracks, pending, *_args):
        return {int(path.stem): path for path in files if int(path.stem) in pending}

    monkeypatch.setattr(ms, "_ensure_valid_registry_settings", lambda: None)
    monkeypatch.setattr(ms, "_run_mornye_download_request", download)
    monkeypatch.setattr(ms, "_await_flac_finalization", validate)
    monkeypatch.setattr(ms, "suspended_sources", lambda *_: {
        "sources": [{"provider": provider, "until": 2_000_000_000} for provider in paused],
    })
    run = ms.download_mornye(candidate, numbers, tmp_path, "flac", reporter)
    if case == "all_suspended":
        with pytest.raises(ms.VerificationPaused) as err:
            asyncio.run(run)
        assert err.value.providers == list(ms.FLAC_SERVICES)
        assert calls == []
        return
    if case == "cancel":
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(run)
        assert len(job["files"]) == len(list(tmp_path.rglob("*.flac"))) == 16
        return
    if case == "resume":
        with pytest.raises(ms.VerificationPaused) as err:
            asyncio.run(run)
        assert err.value.providers == [apple]
        paused.clear()
        resuming = True
        calls.clear()
        saved = asyncio.run(ms.download_mornye(candidate, numbers, tmp_path, "flac", reporter))
        assert len(saved) == len(set(saved)) == 18
        assert all(requested == missing for _, _, requested, _ in calls)
        return
    saved = asyncio.run(run)
    assert len(saved) == len(set(saved)) == len(list(tmp_path.rglob("*.flac"))) == 18
    assert [provider for tier, provider, *_ in calls if tier == "HI_RES_LOSSLESS"] == (
        [qobuz, tidal] if case == "suspended" else [qobuz, apple, tidal]
    )
    assert [provider for tier, provider, *_ in calls if tier == "LOSSLESS"] == (
        [qobuz] if case == "complete" else [qobuz, deezer if case == "suspended" else apple]
    )
