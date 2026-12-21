"""Targeted unit tests for Mornye Dolby Atmos, TIDAL fallback, HTTP 502, FLAC, and extension updates."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from mutagen.mp4 import MP4

from app.services import mornye_service as ms


class _DummyReporter:
    def __init__(self) -> None:
        self.logs: list[str] = []
        self.finished: list[tuple[str, bool, str]] = []

    def start(self, key: str, label: str) -> None:
        pass

    def status(self, key: str, text: str) -> None:
        pass

    def progress(self, key: str, current: int, total: int) -> None:
        pass

    def log(self, text: str) -> None:
        self.logs.append(text)

    def finish(self, key: str, ok: bool, message: str) -> None:
        self.finished.append((key, ok, message))


def _install_fake_mornye(monkeypatch: pytest.MonkeyPatch, calls: list[dict], behaviors: list[dict]) -> None:
    """Stub the `mornye` package in sys.modules for isolated download_mornye tests."""

    class FakeDownloadRequest:
        def __init__(self, sources, config) -> None:
            self.sources = sources
            self.config = config

    class FakeAsyncMornye:
        def __init__(self, **kwargs) -> None:
            self.kwargs = kwargs
            self._opts = SimpleNamespace(finish_event=None)
            self.output_dir = Path(kwargs["output_dir"])

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb) -> None:
            return None

        def application_config(self):
            return SimpleNamespace(download=SimpleNamespace(max_concurrent=2))

        async def download_request(self, req: FakeDownloadRequest):
            idx = len(calls)
            calls.append(
                {
                    "services": self.kwargs["services"],
                    "quality": self.kwargs["quality"],
                    "allow_fallback": self.kwargs["allow_fallback"],
                    "transcode_to": self.kwargs["transcode_to"],
                    "sync_extensions": self.kwargs.get("sync_extensions", False),
                    "sources": list(req.sources),
                    "extension_quality": self.kwargs.get("extension_quality"),
                    "dolby_to_ac3": self.kwargs["dolby_to_ac3"],
                }
            )
            behavior = behaviors[idx]
            filename = behavior.get("create_file")
            if filename:
                out = self.output_dir / filename
                out.write_bytes(b"fake-audio-payload")
                succeeded = [SimpleNamespace(file_path=str(out))]
            else:
                succeeded = []
            return SimpleNamespace(
                succeeded=succeeded,
                skipped=behavior.get("skipped", []),
                failed=behavior.get("failed", []),
            )

    fake_mornye = SimpleNamespace(AsyncMornye=FakeAsyncMornye, DownloadRequest=FakeDownloadRequest)
    def from_options(options):
        engine = FakeAsyncMornye(**vars(options))
        return SimpleNamespace(download=engine.download_request)

    fake_mornye.DownloadOptions = SimpleNamespace
    fake_mornye.MornyeConfig = SimpleNamespace(from_legacy_options=lambda opts: vars(opts))
    monkeypatch.setitem(sys.modules, "mornye.application", SimpleNamespace(
        DownloadService=SimpleNamespace(from_legacy_options=from_options),
    ))
    monkeypatch.setitem(sys.modules, "mornye", fake_mornye)


def _sample_candidate(url: str = "https://music.apple.com/us/song/123456") -> dict:
    return {
        "kind": "track",
        "item": {
            "id": "123456",
            "title": "Atmos Track",
            "artist": "Test Artist",
            "album": "Test Album",
            "external_url": url,
            "url": url,
        },
        "preview": {
            "title": "Atmos Track",
            "artist": "Test Artist",
            "album": "Test Album",
            "tracks": [
                {
                    "number": 1,
                    "title": "Atmos Track",
                    "artist": "Test Artist",
                    "external_url": url,
                    "url": url,
                }
            ],
        },
    }


@pytest.fixture(autouse=True)
def _stub_postprocess_and_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("MORNYE_DATA_DIR", str(tmp_path / "mornye_data"))
    async def inline(callback, *args, **kwargs):
        return callback(*args, **kwargs)

    monkeypatch.setattr(ms.asyncio, "to_thread", inline)
    monkeypatch.setattr(ms.logger, "propagate", True)
    monkeypatch.setattr(ms, "_clean_audio_file_lyrics", lambda _p, **_: None)
    monkeypatch.setattr(ms, "_finalize_atmos_track", lambda p: p)
    async def resolve(*args, **kwargs):
        return ""
    monkeypatch.setattr(ms, "_resolve_apple_music_url", resolve)

    from contextlib import nullcontext
    monkeypatch.setattr(ms, "_relay_mornye_progress", lambda *_: nullcontext())


def test_atmos_amazon_eac3_success(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[dict] = []
    _install_fake_mornye(monkeypatch, calls, [{"create_file": "01 Atmos Track.m4a"}])
    reporter = _DummyReporter()

    saved = asyncio.run(
        ms.download_mornye(_sample_candidate(), [1], tmp_path / "music", "atmos", reporter)
    )

    assert len(saved) == 1
    assert len(calls) == 1
    assert calls[0]["services"] == ["ext:amazon"]
    assert calls[0]["extension_quality"] == {"amazon": "eac3"}
    assert calls[0]["dolby_to_ac3"] is False
    assert Path(saved[0]).read_bytes() == b"fake-audio-payload"
    assert calls[0]["quality"] == "DOLBY_ATMOS"
    assert calls[0]["allow_fallback"] is False
    assert calls[0]["transcode_to"] is None
    assert calls[0]["sync_extensions"] is False
    assert reporter.finished == [("1", True, "Completata: Atmos Track")]


def test_atmos_stops_after_apple_even_with_tidal_available(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[dict] = []
    _install_fake_mornye(
        monkeypatch,
        calls,
        [
            {},
            {
                "failed": [
                    SimpleNamespace(
                        provider="apple",
                        reason="download_failed",
                        attempts=1,
                        retryable=False,
                        source="https://music.apple.com/us/song/123456",
                    )
                ]
            },
            {"create_file": "01 Atmos Track.m4a"},
        ],
    )
    reporter = _DummyReporter()

    with pytest.raises(RuntimeError, match="apple: download_failed"):
        asyncio.run(ms.download_mornye(
            _sample_candidate("https://tidal.com/browse/track/999"), [1], tmp_path / "music", "atmos", reporter,
        ))
    assert [call["services"] for call in calls] == [["ext:amazon"], ["apple"]]
    assert not list((tmp_path / "music").rglob("*.m4a"))
    assert calls[1]["quality"] == "DOLBY_ATMOS"
    assert calls[1]["allow_fallback"] is False
    assert calls[1]["transcode_to"] is None
    assert not any("Fallback su ext:tidal-web" in line for line in reporter.logs)


def test_atmos_apple_502_and_token_redaction(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[dict] = []
    _install_fake_mornye(
        monkeypatch,
        calls,
        [
            {},
            {
                "failed": [
                    SimpleNamespace(
                        provider="apple",
                        reason="Dolby Atmos is unavailable (HTTP 502 Bad Gateway)",
                        attempts=1,
                        retryable=False,
                        source="https://music.apple.com/us/song/123456?token=SECRET_TOK",
                    )
                ]
            },
            {
                "failed": [
                    SimpleNamespace(
                        provider="tidal",
                        reason="Dolby Atmos is unavailable (HTTP 502 Bad Gateway)",
                        attempts=1,
                        retryable=False,
                        source="https://tidal.com/browse/track/999?token=SECRET_TID",
                    )
                ]
            },
        ],
    )
    reporter = _DummyReporter()

    with caplog.at_level(logging.WARNING, logger="proxi-library"):
        with pytest.raises(ms.VerificationPaused, match="temporary_gateway") as outcome:
            asyncio.run(
                ms.download_mornye(
                    _sample_candidate("https://tidal.com/browse/track/999"),
                    [1],
                    tmp_path / "music",
                    "atmos",
                    reporter,
                )
            )

    assert "SECRET_TOK" not in caplog.text
    assert "SECRET_TID" not in caplog.text
    assert outcome.value.providers == ["ext:apple-music"]
    assert outcome.value.reason == "rate_limited"
    assert len(calls) == 2


def test_atmos_both_providers_fail(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[dict] = []
    _install_fake_mornye(
        monkeypatch,
        calls,
        [
            {},
            {"failed": [SimpleNamespace(provider="apple", reason="download_failed")]},
            {"failed": [SimpleNamespace(provider="tidal", reason="no_atmos_stream")]},
        ],
    )
    reporter = _DummyReporter()

    with pytest.raises(RuntimeError) as exc_info:
        asyncio.run(
            ms.download_mornye(_sample_candidate(), [1], tmp_path / "music", "atmos", reporter)
        )

    msg = str(exc_info.value)
    assert "ext:apple-music: apple: download_failed" in msg
    assert "ext:tidal-web" not in msg and len(calls) == 2
    assert reporter.finished and reporter.finished[0][1] is False


def test_flac_download_success(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[dict] = []
    _install_fake_mornye(monkeypatch, calls, [{"create_file": "01 Atmos Track.flac"}])
    # This test checks Mornye options. Real decoding is covered by test_flac_recovery.
    monkeypatch.setattr(ms, "_finalize_flac_results", lambda files, *_: {1: files[0]})
    reporter = _DummyReporter()

    saved = asyncio.run(
        ms.download_mornye(_sample_candidate(), [1], tmp_path / "music", "flac", reporter)
    )

    assert len(saved) == 1
    assert [call["services"] for call in calls] == [["ext:qobuz-web"]]
    assert calls[0]["quality"] == "HI_RES_LOSSLESS"
    assert calls[0]["allow_fallback"] is False
    assert calls[0]["transcode_to"] is None


def test_install_extensions_sync_updates_stale_and_skips_current(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    em = MagicMock()
    em.list_installed.return_value = [
        SimpleNamespace(name="apple-music", version="1.5.2"),
        SimpleNamespace(name="tidal-web", version="1.2.19"),
    ]
    em.update_all.return_value = {
        "apple-music": "updated → 1.5.8",
        "tidal-web": "already_up_to_date",
    }
    fake_ext_mod = SimpleNamespace(ExtensionManager=MagicMock(return_value=em))
    monkeypatch.setitem(sys.modules, "mornye.extensions", fake_ext_mod)

    result = ms._install_extensions_sync()

    assert result["ok"] is True
    assert result["updated"] == {"apple-music": "updated → 1.5.8"}
    em.update_all.assert_called_once_with(registry_url=ms.MORNYE_REGISTRY_URL)
    installed_calls = [c.args[0] for c in em.install.call_args_list]
    assert "apple-music" not in installed_calls
    assert "tidal-web" not in installed_calls
    assert set(installed_calls) == {"utilities", "qobuz-web", "amazon", "deezer"}


@pytest.mark.parametrize("recover", [True, False])
def test_album_validates_each_success_and_only_retries_missing(monkeypatch, tmp_path, recover):
    candidate = _sample_candidate()
    candidate["kind"] = "album"
    candidate["item"]["album_url"] = "https://music.apple.com/it/album/test/123"
    tracks = candidate["preview"]["tracks"] = [
        {"number": n, "title": f"Brano {n}", "artist": "Artista",
         "url": f"https://music.apple.com/it/song/brano-{n}/{100 + n}", "isrc": f"ITABC24000{n:02}"}
        for n in range(1, 5)
    ]
    candidate["album_edition"] = {
        "tags": {"ALBUM": "Test Album"},
        "tracks": {t["number"]: {"track_number": t["number"], "disc_number": 2} for t in tracks},
    }
    calls = []
    checked = []

    def fake_audio(path):
        track = tracks[int(path.stem[0]) - 1]
        return MagicMock(spec=MP4, tags={
            "©nam": [track["title"]], "©ART": [track["artist"]],
            "----:com.apple.iTunes:ISRC": [track["isrc"].encode()],
        })

    def finalize(path, tags, track):
        assert tags["ALBUM"] == "Test Album"
        assert track["disc_number"] == 2
        assert track["track_number"] == int(path.stem[0])
        checked.append(path.name)
        if path.name == "4-incomplete.m4a":
            raise ValueError("File troncato")
        if path.name == "2-invalid.m4a":
            raise ValueError("JOC assente")
        return path

    async def download(**kwargs):
        provider = kwargs["services"][0]
        calls.append((provider, kwargs["urls"], [t["number"] for t in kwargs["selected_tracks"]]))
        root = kwargs["tmp_path"]
        amazon = provider == "ext:amazon"
        names = ["1.m4a", "2-invalid.m4a", "3.m4a"] if amazon else ["2.m4a", "4.mp4"] if recover else []
        files = [root / name for name in names]
        unreported = [root / "4-incomplete.m4a"] if amazon else []
        for path in files + unreported:
            path.write_bytes(provider.encode())
            path.with_suffix(".lrc").write_text(provider)
        failures = [SimpleNamespace(provider=provider, reason="HTTP 503")] if amazon or not recover else []
        return SimpleNamespace(failed=failures, succeeded=[SimpleNamespace(file_path=p) for p in files]), files + unreported

    monkeypatch.setattr("app.services.album_tags.mutagen.File", fake_audio)
    monkeypatch.setattr(ms, "_finalize_atmos_track", finalize)
    monkeypatch.setattr(ms, "_run_mornye_download_request", download)
    run = ms.download_mornye(candidate, [1, 2, 3, 4], tmp_path, "atmos", _DummyReporter())
    if recover:
        saved = list(map(Path, asyncio.run(run)))
        assert [p.name for p in saved] == ["1.m4a", "2.m4a", "3.m4a", "4.m4a"]
        assert [p.read_text() for p in saved] == ["ext:amazon", "ext:apple-music"] * 2
        assert all(p.with_suffix(".lrc").read_text() == p.read_text() for p in saved)
    else:
        saved = list(map(Path, asyncio.run(run)))
        assert [p.name for p in saved] == ["1.m4a", "3.m4a"]
        assert all(p.read_text() == "ext:amazon" for p in saved)

    assert checked[:3] == ["1.m4a", "2-invalid.m4a", "3.m4a"]
    assert "4-incomplete.m4a" in checked
    assert calls[0] == ("ext:amazon", [candidate["item"]["album_url"]], [1, 2, 3, 4])
    assert len(calls) == 2
    assert calls[1] == ("ext:apple-music", [candidate["item"]["album_url"]], [2, 4])


@pytest.mark.parametrize("outcome,count", [
    ("failure", 15), ("suspension", 15), ("complete", 16), ("empty", 0), ("cancel", 0),
])
def test_atmos_publication_after_fallbacks(monkeypatch, tmp_path, outcome, count):
    candidate = _sample_candidate()
    candidate["kind"] = "album"
    candidate["item"]["album_url"] = "https://music.apple.com/it/album/test/123"
    tracks = candidate["preview"]["tracks"] = [
        {"number": n, "title": f"Brano {n}", "artist": "Test Artist",
         "url": f"https://music.apple.com/it/song/brano-{n}/{100 + n}"}
        for n in range(1, 17)
    ]
    monkeypatch.setattr("app.services.album_tags.mutagen.File", lambda p: MagicMock(spec=MP4,
        tags={"©nam": [f"Brano {int(p.stem)}"], "©ART": ["Test Artist"]},
    ))
    calls = []

    async def download(**kwargs):
        provider = kwargs["services"][0]
        calls.append(provider)
        if provider == "ext:amazon":
            paths = [kwargs["tmp_path"] / f"{n:02}.m4a" for n in range(
                1, 1 if outcome == "empty" else 17 if outcome == "complete" else 16
            )]
            for path in paths:
                path.write_bytes(b"audio")
                path.with_suffix(".lrc").write_text("[00:10.99]Parola")
            # A repeated success record must not produce a second library file.
            results = [SimpleNamespace(file_path=path) for path in paths + paths[:1]]
            reasons = [] if outcome == "complete" else ["HTTP 503"]
            return SimpleNamespace(
                succeeded=results, failed=[SimpleNamespace(reason=r, provider=provider) for r in reasons],
            ), paths
        if outcome == "cancel":
            reporter.check_cancelled = cancel
        if outcome == "suspension" and provider == "ext:apple-music":
            raise RuntimeError("Verification required")
        raise ValueError("fallback fallito")

    def cancel():
        raise asyncio.CancelledError

    reporter = _DummyReporter()
    library = tmp_path / "music"
    monkeypatch.setattr(ms, "_run_mornye_download_request", download)
    run = ms.download_mornye(candidate, [t["number"] for t in tracks], library, "atmos", reporter)
    if outcome in {"empty", "cancel"}:
        with pytest.raises(asyncio.CancelledError if outcome == "cancel" else RuntimeError):
            asyncio.run(run)
        # Cancellation during the next provider preserves the prior atomic batch.
        assert len(list(library.rglob("*.m4a"))) == (15 if outcome == "cancel" else 0)
        return

    saved = asyncio.run(run)
    assert len(saved) == len(set(saved)) == count
    assert set(map(Path, saved)) == set(library.rglob("*.m4a"))
    assert all(Path(path).with_suffix(".lrc").read_text().strip() == "[00:10.99]Parola" for path in saved)
    assert [int(key) for key, ok, _ in reporter.finished if ok] == list(range(1, count + 1))
    assert calls == (["ext:amazon"] if outcome == "complete" else ["ext:amazon", "ext:amazon", "ext:apple-music"])

    index = ms.intelligence.LibraryIndex(
        tmp_path / "library.sqlite", lambda: [library], lambda parts: ("", "", parts[-1]),
        lambda path: ({"title": path.stem, "format": "atmos"}, "ok"),
    )
    index.reconcile(saved + saved[:1])
    with sqlite3.connect(index.path) as db:
        assert {r[0] for r in db.execute("SELECT path FROM files")} == set(saved)


def test_atmos_rejects_ambiguous_and_conflicting_identity(monkeypatch, tmp_path):
    tracks = [
        {"number": 1, "title": "Brano", "artist": "Artista", "isrc": "ITABC2400001"},
        {"number": 2, "title": "Parte 2", "artist": "Artista", "isrc": "ITABC2400002"},
    ]
    files = [tmp_path / f"{n}.m4a" for n in range(3)]
    for path in files:
        path.touch()

    def fake_audio(path):
        track = tracks[1 if path == files[2] else 0]
        isrc = "ITABC2499999" if track["number"] == 2 else track["isrc"]
        return MagicMock(spec=MP4, tags={
            "©nam": [track["title"]], "©ART": [track["artist"]],
            "----:com.apple.iTunes:ISRC": [isrc.encode()],
        })

    monkeypatch.setattr("app.services.album_tags.mutagen.File", fake_audio)
    report = SimpleNamespace(succeeded=[SimpleNamespace(file_path=p) for p in files])
    assert ms._match_atmos_successes(report, tmp_path, tracks, {1, 2}, "album", _DummyReporter()) == {}


def test_invalid_amazon_audio_never_published(monkeypatch, tmp_path):
    calls = []
    _install_fake_mornye(monkeypatch, calls, [
        {"create_file": "rejected.mp4"}, {"create_file": "verified.m4a"}
    ])

    def validate(src):
        if src.name == "rejected.mp4":
            raise ValueError("AC-4 rilevato")
        return src

    monkeypatch.setattr(ms, "_finalize_atmos_track", validate)
    reporter = _DummyReporter()
    saved = asyncio.run(ms.download_mornye(_sample_candidate(), [1], tmp_path, "atmos", reporter))
    assert [call["services"] for call in calls] == [["ext:amazon"], ["apple"]]
    assert [Path(file).name for file in saved] == ["verified.m4a"]
    assert any("AC-4 rilevato" in line for line in reporter.logs)
    assert not list(tmp_path.rglob("rejected.*"))


def test_shared_verification_backoff_skips_only_matching_gateway(monkeypatch, tmp_path):
    calls = []
    shared = ("zarz-v2", "https://example.test/v2")
    monkeypatch.setattr(ms, "_signed_session_scope", lambda provider: (
        shared if provider != "ext:tidal-web" else ("zarz-v2", "https://other.test/v2")
    ))
    _install_fake_mornye(monkeypatch, calls, [
        {"failed": [SimpleNamespace(
            provider="amazon", reason="verification paused after a failed attempt — next try in 5m"
        )]},
        {"create_file": "verified.m4a"},
    ])
    monkeypatch.setattr(ms, "suspended_sources", lambda _: {
        "sources": [{"provider": provider, "until": ms.time() + 300}
                    for provider in ("ext:amazon", "ext:apple-music")] if calls else [],
        "scopes": {"ext:amazon": "gateway", "ext:apple-music": "gateway"},
    })
    reporter = _DummyReporter()
    with pytest.raises(ms.VerificationPaused):
        asyncio.run(ms.download_mornye(_sample_candidate(), [1], tmp_path, "atmos", reporter))
    assert [call["services"] for call in calls] == [["ext:amazon"]]


def test_enhanced_lyrics_keep_spacing_metadata_and_crlf(tmp_path):
    start = "[ar:Nome  artista]\r\n[00:10.99]<00:10.99>Prima  <00:11.39>parola! <00:12.89>\r\n"
    end = "[00:20.01]Riga  normale\r\nTesto libero <00:11.00>\r\n"
    path = tmp_path / "track.lrc"
    path.write_bytes((start + end).encode())
    ms._clean_lrc_file(path)
    assert path.read_bytes().decode() == "[ar:Nome  artista]\r\n[00:10.99]Prima  parola! \r\n" + end


def test_atmos_publication_rolls_back_if_later_track_fails(monkeypatch, tmp_path):
    source, library = tmp_path / "source", tmp_path / "library"
    source.mkdir()
    library.mkdir()
    existing = library / "01.m4a"
    existing.write_bytes(b"existing")
    paths = [source / "01.m4a", source / "02.m4a"]
    for path in paths:
        path.write_bytes(b"audio")
        path.with_suffix(".lrc").write_text("[00:10.99]<00:10.99>Parola")
    link = ms.os.link

    def fail_second(src, dest):
        if Path(dest) == library / "02.m4a":
            raise OSError("filesystem failure")
        return link(src, dest)

    monkeypatch.setattr(ms.os, "link", fail_second)
    with pytest.raises(OSError, match="filesystem failure"):
        ms._publish_atmos_files(paths, library)
    assert sorted(path for path in library.iterdir() if not path.name.startswith(".")) == [existing]
    assert existing.read_bytes() == b"existing"


def test_pink_floyd_all_ten_reported_files_reach_publication(tmp_path, monkeypatch):
    candidate = _sample_candidate()
    candidate["kind"] = "album"
    candidate["preview"].update(album="The Dark Side of the Moon", artist="Pink Floyd",
                                tracks=[dict(number=n, title=f"Track {n}", artist="Pink Floyd",
                                             url=f"https://tidal.com/track/{n}") for n in range(1, 11)])

    async def download(**kwargs):
        results = []
        for n in range(1, 11):
            path = kwargs["tmp_path"] / f"{n}.m4a"
            path.write_bytes(b"fixture")
            results.append(SimpleNamespace(file_path=str(path)))
        return SimpleNamespace(succeeded=results, failed=[]), []

    monkeypatch.setattr(ms, "_run_mornye_download_request", download)
    monkeypatch.setattr(ms, "match_edition_tracks",
                        lambda paths, tracks, **kw: {paths[0]: tracks[int(paths[0].stem)-1]})
    saved = asyncio.run(ms.download_mornye(candidate, list(range(1, 11)), tmp_path, "atmos", _DummyReporter()))
    assert len(set(saved)) == 10 and all(Path(path).exists() for path in saved)


@pytest.mark.parametrize("partial_report", [False, True])
def test_complete_amazon_atmos_album_with_sparse_and_edition_specific_tags(monkeypatch, tmp_path, partial_report):
    title = "Happier Than Ever"
    tracks = [
        {"number": number, "title": name, "artist": "Billie Eilish",
         "url": f"https://music.apple.com/us/song/{100000+number}",
         "isrc": f"USABC21000{number:02}", "duration_ms": 240000}
        for number, name in enumerate(["Getting Older", *(f"Fixture {n}" for n in range(2, 17))], 1)
    ]
    album_url = "https://music.amazon.it/albums/B093JBJWDW"
    candidate = {"kind": "album", "item": {"album_url": album_url},
                 "preview": {"title": title, "artist": "Billie Eilish", "tracks": tracks},
                 "album_edition": {"tags": {"ALBUM": title}, "tracks": {}}}
    calls = []
    tags = {}

    async def download(**kwargs):
        calls.append((kwargs["services"], kwargs["urls"]))
        assert kwargs["quality"] == "DOLBY_ATMOS" and not kwargs["allow_fallback"]
        paths = []
        for track in tracks:
            number = track["number"]
            path = kwargs["tmp_path"] / f'{number:02d} - {track["title"]}.m4a'
            path.write_bytes(b"synthetic Atmos fixture")
            if number % 3 == 0:
                tags[path] = {"title": [track["title"]], "artist": [track["artist"]],
                              "album": [title], "isrc": [f"USABC22000{number:02}"]}
            else:
                tags[path] = {"title": [track["title"]]} if number % 3 == 1 else {}
            paths.append(path)
        # Some files can be present without an individual success in the album report.
        return SimpleNamespace(succeeded=[SimpleNamespace(file_path=path) for path in paths[:12]],
                               failed=[SimpleNamespace(reason="postprocessing")] if partial_report else []), []

    monkeypatch.setattr(ms, "_ensure_valid_registry_settings", lambda: None)
    monkeypatch.setattr(ms, "suspended_sources", lambda *_: {"sources": []})
    monkeypatch.setattr(ms, "_run_mornye_download_request", download)
    monkeypatch.setattr("app.services.album_tags.mutagen.File",
                        lambda path: SimpleNamespace(tags=tags[path], info=SimpleNamespace(length=240)))
    verified = []

    def finalize(path, edition, track):
        verified.append(track["number"])
        assert path.read_bytes() == b"synthetic Atmos fixture"
        return path

    monkeypatch.setattr(ms, "_finalize_atmos_track", finalize)
    saved = asyncio.run(ms.download_mornye(candidate, list(range(1, 17)), tmp_path, "atmos", _DummyReporter()))
    assert calls == [(["ext:amazon"], [album_url])]
    assert len(set(saved)) == 16 and sorted(verified) == list(range(1, 17))


@pytest.mark.parametrize("variant", ["Live", "Jam", "Remix"])
def test_atmos_title_conflict_rejected_even_with_matching_isrc(monkeypatch, tmp_path, variant):
    track = {"number": 1, "title": "Getting Older", "artist": "Billie Eilish", "isrc": "USUM72113423"}
    path = tmp_path / "01 - Getting Older.m4a"
    path.touch()
    monkeypatch.setattr("app.services.album_tags.mutagen.File", lambda _: SimpleNamespace(
        tags={"title": [f"Getting Older ({variant})"], "isrc": [track["isrc"]]}))
    report = SimpleNamespace(succeeded=[SimpleNamespace(file_path=path)])
    assert ms._match_atmos_successes(report, tmp_path, [track], {1}, "album", _DummyReporter()) == {}


@pytest.mark.parametrize("recover", [False, True])
def test_atmos_featured_credits_and_individual_retry_keep_published_track(monkeypatch, tmp_path, caplog, recover):
    candidate = _sample_candidate()
    candidate["kind"] = "album"
    album_url = "https://open.spotify.com/album/0000000000000000000001"
    candidate["item"]["album_url"] = album_url
    candidate["preview"].update(title="10", album="10", artist="Drillionaire")
    tracks = [
        {"number": 4, "title": "FASHION (feat. ANNA, Lazza, Tony Effe & Benny Benassi)", "artist": "Drillionaire",
         "isrc": "ITABC2300004", "duration_ms": 180000, "url": "https://open.spotify.com/track/0000000000000000000004"},
        {"number": 8, "title": "CHIAMA (feat. Capo Plaza & Salmo)", "artist": "Drillionaire",
         "isrc": "ITABC2300008", "duration_ms": 200000, "url": "https://open.spotify.com/track/0000000000000000000008"},
    ]
    candidate["preview"]["tracks"] = tracks
    monkeypatch.setattr(ms, "_ensure_valid_registry_settings", lambda: None)
    monkeypatch.setattr(ms, "suspended_sources", lambda _: {"sources": []})
    calls, validated = [], []

    async def download(**kwargs):
        provider = kwargs["services"][0]
        numbers = [track["number"] for track in kwargs["selected_tracks"]]
        calls.append((provider, kwargs["urls"], numbers))
        if provider == "ext:amazon" and numbers == [4, 8]:
            files = [kwargs["tmp_path"] / name for name in ("04 - FASHION.m4a", "08 - incongruente.m4a")]
            for file in files:
                file.write_bytes(b"fixture")
            return SimpleNamespace(succeeded=[SimpleNamespace(file_path=file) for file in files]), files
        assert numbers == [8]
        if provider == "ext:amazon" and recover:
            path = kwargs["tmp_path"] / "08 - CHIAMA.m4a"
            path.write_bytes(b"fixture")
            return SimpleNamespace(succeeded=[SimpleNamespace(file_path=path)]), [path]
        return SimpleNamespace(failed=[SimpleNamespace(reason="HTTP 404", source=tracks[1]["url"])]), []

    def audio(path):
        good = path.name.startswith("04")
        tags = {"title": ["FASHION" if good else "CHIAMA"], "artist": [
            "Drillionaire, ANNA, Lazza, Tony Effe & Benny Benassi" if good else
            "Drillionaire, Capo Plaza & Salmo" if path.name.endswith("CHIAMA.m4a") else "Altro artista"],
            "album": ["10"], "tracknumber": ["4" if good else "8"],
            "isrc": ["ITABC2400004" if good else "ITABC2400008"]}
        return SimpleNamespace(tags=tags, info=SimpleNamespace(length=180 if good else 200))

    def finalize(path):
        validated.append(path.name)
        return path

    monkeypatch.setattr(ms, "_run_mornye_download_request", download)
    monkeypatch.setattr("app.services.album_tags.mutagen.File", audio)
    monkeypatch.setattr(ms, "_finalize_atmos_track", finalize)
    caplog.set_level(logging.INFO, logger="proxi-library")
    reporter = _DummyReporter()
    saved = asyncio.run(ms.download_mornye(candidate, [4, 8], tmp_path, "atmos", reporter))
    assert len(saved) == (2 if recover else 1)
    assert validated == (["04 - FASHION.m4a", "08 - CHIAMA.m4a"] if recover else ["04 - FASHION.m4a"])
    expected = [
        ("ext:amazon", [album_url], [4, 8]),
        ("ext:amazon", [tracks[1]["url"]], [8]),
    ]
    if not recover:
        expected.append(("ext:apple-music", [album_url], [8]))
    assert calls == expected
    assert "Atmos non associato" in caplog.text and "ITABC2400008".lower() in caplog.text
    assert "duration_ms" in caplog.text and "Altro artista" in caplog.text


@pytest.mark.parametrize(("position", "duration"), [("3", 180), ("4", 183)])
def test_atmos_isrc_change_requires_consistent_position_and_duration(monkeypatch, tmp_path, position, duration):
    from app.services.album_tags import match_edition_tracks

    path = tmp_path / "04 - FASHION.m4a"
    track = {"number": 4, "title": "FASHION (feat. ANNA)", "artist": "Drillionaire",
             "isrc": "ITABC2300004", "duration_ms": 180000}
    monkeypatch.setattr("app.services.album_tags.mutagen.File", lambda _: SimpleNamespace(
        tags={"title": ["FASHION"], "artist": ["Drillionaire, ANNA"], "tracknumber": [position],
              "isrc": ["ITABC2400004"]}, info=SimpleNamespace(length=duration)))
    with pytest.raises(ValueError, match="non associabile"):
        match_edition_tracks([path], [track])


def test_apple_album_delivery_failure_retries_confirmed_public_track_once(monkeypatch, tmp_path, caplog):
    candidate = _sample_candidate()
    candidate["kind"] = "album"
    album_url = "https://music.apple.com/it/album/10/100"
    candidate["item"]["album_url"] = album_url
    candidate["preview"].update(title="10", album="10", artist="Drillionaire", tracks=[
        {"number": number, "title": title, "artist": "Drillionaire", "isrc": f"ITABC230000{number}",
         "url": f"https://music.apple.com/it/song/brano/{100+number}"}
        for number, title in ((1, "Altro"), (2, "CHIAMA"), (4, "FASHION"))
    ])
    monkeypatch.setattr(ms, "_ensure_valid_registry_settings", lambda: None)
    monkeypatch.setattr(ms, "suspended_sources", lambda _: {"sources": []})
    source = "https://music.apple.com/it/album/10/100?i=204"
    calls = []

    def resolve(album_id, track):
        assert (album_id, track["number"]) == ("100", 4)
        return {"id": "204", "url": source, "audioTraits": ["dolby-atmos", "https://secret.invalid/?token=hidden"]}

    async def download(**opts):
        provider = opts["services"][0]
        tracks = [track["number"] for track in opts["selected_tracks"]]
        calls.append((provider, opts["urls"], tracks))
        if provider == "ext:apple-music" and tracks == [4]:
            return SimpleNamespace(failed=[SimpleNamespace(reason="no_atmos_stream", source=source)]), []
        number, title = (1, "Altro") if provider == "ext:amazon" else (2, "CHIAMA")
        path = opts["tmp_path"] / f"{number:02} - {title}.m4a"
        path.write_bytes(b"fixture")
        failure = SimpleNamespace(source=candidate["preview"]["tracks"][-1]["url"],
                                  reason="HTTP 404" if provider == "ext:amazon" else "download_failed")
        failures = [failure]
        if provider == "ext:amazon":
            failures.append(SimpleNamespace(source=candidate["preview"]["tracks"][1]["url"], reason="HTTP 404"))
        return SimpleNamespace(succeeded=[SimpleNamespace(file_path=path)], failed=failures), [path]

    monkeypatch.setattr(ms, "_resolve_apple_retry_sync", resolve)
    monkeypatch.setattr(ms, "_run_mornye_download_request", download)
    reporter = _DummyReporter()
    outcomes = []
    reporter.note_atmos_outcome = outcomes.append
    caplog.set_level(logging.INFO, logger="proxi-library")
    saved = asyncio.run(ms.download_mornye(candidate, [1, 2, 4], tmp_path, "atmos", reporter))
    assert len(saved) == 2
    assert calls[-1] == ("ext:apple-music", [source], [4])
    assert [call[0] for call in calls] == ["ext:amazon", "ext:apple-music", "ext:apple-music"]
    attempt = outcomes[0]["attempts"][-1]
    assert attempt["confirmed"] and attempt["tracks"][4]["code"] == "confirmed_unavailable"
    assert "apple:track:204" in caplog.text and "dolby-atmos" in caplog.text
    assert "secret.invalid" not in caplog.text and "token=hidden" not in caplog.text


def test_flac_apple_catalog_retry_keeps_hires_and_uses_verified_track(monkeypatch, tmp_path):
    original = "https://open.spotify.com/track/0000000000000000000004"
    apple_url = "https://music.apple.com/it/album/10/1694363174?i=1694363425"
    candidate = _sample_candidate(original)
    candidate["preview"].update(artist="Drillionaire", title="FASHION", album="10")
    candidate["preview"]["tracks"][0].update(number=4, title="FASHION", artist="Drillionaire", isrc="ITUM72301010")
    calls = []
    monkeypatch.setattr(ms, "flac_provider_order", lambda *_: ["ext:apple-music"])
    _install_fake_mornye(monkeypatch, calls, [
        {"failed": [SimpleNamespace(provider="apple", source=original,
                                    reason="No matching Apple Music recording available")]},
        {"create_file": "04 FASHION.flac"},
    ])
    monkeypatch.setattr(ms, "_finalize_flac_results", lambda files, *_: {4: files[0]})

    async def resolve(title, artist, kind, **metadata):
        assert (title, artist, kind) == ("FASHION", "Drillionaire", "track")
        assert metadata["isrc"] == "ITUM72301010" and metadata["quality"] == "HI_RES_LOSSLESS"
        return apple_url

    monkeypatch.setattr(ms, "_resolve_apple_music_url", resolve)
    saved = asyncio.run(ms.download_mornye(candidate, [4], tmp_path / "music", "flac", _DummyReporter()))
    assert len(saved) == 1
    assert [call["sources"] for call in calls] == [[original], [apple_url]]
    assert [call["quality"] for call in calls] == ["HI_RES_LOSSLESS", "HI_RES_LOSSLESS"]
    assert calls[-1]["services"] == ["apple"]
    assert not calls[-1]["allow_fallback"] and calls[-1]["transcode_to"] is None


@pytest.mark.parametrize(("store", "alternate", "recovered"), [("us", "it", True), ("it", "us", False)])
def test_atmos_apple_storefront_retries_same_id_once(monkeypatch, tmp_path, store, alternate, recovered):
    origin = f"https://music.apple.com/{store}/song/fashion/1694363425"
    alternative = origin.replace(f"/{store}/song/", f"/{alternate}/song/")
    calls = []
    error = "Track not available in this storefront"
    _install_fake_mornye(monkeypatch, calls, [
        {"failed": [SimpleNamespace(provider="amazon", source=origin, reason="HTTP 404")]},
        {"failed": [SimpleNamespace(provider="apple", source=origin, reason=error)]},
        ({"create_file": "01 Atmos Track.m4a"} if recovered else
         {"failed": [SimpleNamespace(provider="apple", source=alternative, reason=error)]}),
    ])
    run = ms.download_mornye(_sample_candidate(origin), [1], tmp_path / "music", "atmos", _DummyReporter())
    if recovered:
        assert len(asyncio.run(run)) == 1
    else:
        with pytest.raises(RuntimeError):
            asyncio.run(run)
    assert [call["sources"] for call in calls] == [[origin], [origin], [alternative]]


def test_flac_native_storefront_retry_keeps_hires(monkeypatch, tmp_path):
    origin = "https://music.apple.com/it/song/fashion/1694363425"
    alternate = "https://music.apple.com/us/song/fashion/1694363425"
    calls = []
    monkeypatch.setattr(ms, "flac_provider_order", lambda *_: ["ext:apple-music"])
    _install_fake_mornye(monkeypatch, calls, [
        {"failed": [SimpleNamespace(provider="apple", source=origin, reason="Track not available in this storefront")]},
        {"create_file": "01 Atmos Track.flac"},
    ])
    monkeypatch.setattr(ms, "_finalize_flac_results", lambda files, *_: {1: files[0]})
    saved = asyncio.run(ms.download_mornye(
        _sample_candidate(origin), [1], tmp_path / "music", "flac", _DummyReporter(),
        flac_providers=["ext:apple-music"],
    ))
    assert len(saved) == 1
    assert [call["sources"] for call in calls] == [[origin], [alternate]]
    assert [call["quality"] for call in calls] == ["HI_RES_LOSSLESS", "HI_RES_LOSSLESS"]


@pytest.mark.parametrize("legacy_success", [True, False])
def test_atmos_italian_lookup_waits_for_existing_transfer(monkeypatch, tmp_path, legacy_success):
    original = "https://open.spotify.com/track/0000000000000000000004"
    native = "https://music.apple.com/it/album/10/1694363174?i=1694363425"
    calls = []
    _install_fake_mornye(monkeypatch, calls, [
        {"failed": [SimpleNamespace(provider="amazon", source=original, reason="HTTP 404")]},
        ({"create_file": "01 Atmos Track.m4a"} if legacy_success else
         {"failed": [SimpleNamespace(provider="apple", source=original, reason="checkAvailability returned no track_id")]}),
        {"create_file": "01 Atmos Track.m4a"},
    ])

    async def italian(*args):
        assert not legacy_success and len(calls) == 2
        return native

    monkeypatch.setattr(ms, "_resolve_apple_it_url", italian)
    saved = asyncio.run(ms.download_mornye(_sample_candidate(original), [1], tmp_path, "atmos", _DummyReporter()))
    assert len(saved) == 1
    assert [call["sources"] for call in calls] == ([[original], [original]] if legacy_success else
                                                   [[original], [original], [native]])


@pytest.mark.parametrize("legacy_success", [True, False])
def test_flac_italian_lookup_waits_for_existing_quality_paths(monkeypatch, tmp_path, legacy_success):
    original = "https://open.spotify.com/track/0000000000000000000004"
    native = "https://music.apple.com/it/album/10/1694363174?i=1694363425"
    calls = []
    miss = {"failed": [SimpleNamespace(provider="apple", source=original, reason="No matching Apple Music recording available")]}
    monkeypatch.setattr(ms, "flac_provider_order", lambda *_: ["ext:apple-music"])
    _install_fake_mornye(monkeypatch, calls, [
        miss, {"create_file": "01 Atmos Track.flac"} if legacy_success else miss,
        {"create_file": "01 Atmos Track.flac"},
    ])
    monkeypatch.setattr(ms, "_finalize_flac_results", lambda files, *_: {1: files[0]})

    async def italian(*args):
        assert not legacy_success and [call["quality"] for call in calls] == ["HI_RES_LOSSLESS", "LOSSLESS"]
        return native

    monkeypatch.setattr(ms, "_resolve_apple_it_url", italian)
    saved = asyncio.run(ms.download_mornye(_sample_candidate(original), [1], tmp_path, "flac", _DummyReporter()))
    assert len(saved) == 1
    assert [call["sources"] for call in calls] == ([[original], [original]] if legacy_success else
                                                   [[original], [original], [native]])
