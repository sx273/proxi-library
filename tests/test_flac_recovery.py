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
    assert list(target.iterdir()) == [existing]
    assert existing.read_bytes() == b"existing"
    assert all(path.exists() for path in paths)


def test_flac_tiers_preserve_priority_and_skip_suspended(monkeypatch, tmp_path):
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
    monkeypatch.setattr(ms, "suspended_sources", lambda *_: {"sources": [{"provider": "ext:qobuz-web"}]})
    monkeypatch.setattr(ms, "_finalize_flac_results", lambda paths, *_: {1: paths[0]})
    saved = asyncio.run(ms.download_mornye(candidate, [1], tmp_path, "flac", MagicMock(),
                                          flac_providers=["deezer", "apple", "deezer"]))
    expected = ["ext:deezer", "ext:apple-music", "ext:tidal-web"]
    assert calls == [(tier, expected, False, None) for tier in ("HI_RES_LOSSLESS", "LOSSLESS")]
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
    assert uncertain == ([] if accepted else [path])
    if uncertain:
        assert FLAC(path)["title"] == [title]
        assert FLAC(path)["artist"] == [credits]


def test_single_report_does_not_accept_a_corrupt_file(tmp_path):
    path = tmp_path / "corrupt.flac"
    path.write_bytes(b"fLaC truncated")
    track = {"number": 1, "title": "Bad Boy", "artist": "Finesse"}
    assert ms._finalize_flac_results([path], tmp_path, [track], {1}, None, MagicMock(), "LOSSLESS", path) == {}
