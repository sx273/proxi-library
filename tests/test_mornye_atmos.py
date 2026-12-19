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


def test_atmos_tidal_fallback_success(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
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

    saved = asyncio.run(
        ms.download_mornye(
            _sample_candidate("https://tidal.com/browse/track/999"),
            [1],
            tmp_path / "music",
            "atmos",
            reporter,
        )
    )

    assert len(saved) == 1
    assert len(calls) == 3
    assert calls[0]["services"] == ["ext:amazon"]
    assert calls[1]["services"] == ["apple"]
    assert calls[2]["services"] == ["ext:tidal-web"]
    assert calls[1]["quality"] == "DOLBY_ATMOS"
    assert calls[1]["allow_fallback"] is False
    assert calls[1]["transcode_to"] is None
    assert any("Fallback su ext:tidal-web" in line for line in reporter.logs)


def test_atmos_tidal_502_and_token_redaction(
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
                        reason="download_failed",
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
        with pytest.raises(RuntimeError, match=r"servizio remoto non riuscito \(HTTP 502\)"):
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
    assert "servizio remoto non riuscito (HTTP 502)" in caplog.text
    assert "download_failed" in caplog.text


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
    assert "ext:tidal-web: formato Atmos non disponibile" in msg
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
    assert calls[0]["services"] == ["ext:qobuz-web", "apple", "ext:deezer", "ext:tidal-web"]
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
    assert len(calls) == (2 if recover else 3)
    assert calls[1] == ("ext:apple-music", [candidate["item"]["album_url"]], [2, 4])
    if not recover:
        assert calls[2] == ("ext:tidal-web", [tracks[1]["url"], tracks[3]["url"]], [2, 4])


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
    assert len(calls) == (1 if outcome == "complete" else 3)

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
    saved = asyncio.run(ms.download_mornye(_sample_candidate(), [1], tmp_path, "atmos", reporter))
    assert len(saved) == 1
    assert [call["services"] for call in calls] == [["ext:amazon"], ["ext:tidal-web"]]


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
