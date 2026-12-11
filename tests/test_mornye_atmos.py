"""Targeted unit tests for Mornye Dolby Atmos, TIDAL fallback, HTTP 502, FLAC, and extension updates."""

from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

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

        def application_config(self) -> dict:
            return {"quality": self.kwargs["quality"]}

        async def download_request(self, req: FakeDownloadRequest):
            idx = len(calls)
            calls.append(
                {
                    "services": self.kwargs["services"],
                    "quality": self.kwargs["quality"],
                    "allow_fallback": self.kwargs["allow_fallback"],
                    "transcode_to": self.kwargs["transcode_to"],
                    "sync_extensions": self.kwargs["sync_extensions"],
                    "sources": list(req.sources),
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
    monkeypatch.setattr(ms, "_clean_audio_file_lyrics", lambda _p: None)
    monkeypatch.setattr(ms, "_postprocess_atmos_mp4", lambda p: p)

    async def _noop_relay(*_args, **_kwargs) -> None:
        return None

    monkeypatch.setattr(ms, "_relay_mornye_progress", _noop_relay)


def test_atmos_apple_success(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[dict] = []
    _install_fake_mornye(monkeypatch, calls, [{"create_file": "01 Atmos Track.m4a"}])
    reporter = _DummyReporter()

    saved = asyncio.run(
        ms.download_mornye(_sample_candidate(), [1], tmp_path / "music", "atmos", reporter)
    )

    assert len(saved) == 1
    assert len(calls) == 1
    assert calls[0]["services"] == ["ext:apple-music"]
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
    assert len(calls) == 2
    assert calls[0]["services"] == ["ext:apple-music"]
    assert calls[1]["services"] == ["ext:tidal-web"]
    assert calls[1]["quality"] == "DOLBY_ATMOS"
    assert calls[1]["allow_fallback"] is False
    assert calls[1]["transcode_to"] is None
    assert any("fallback su ext:tidal-web" in line for line in reporter.logs)


def test_atmos_tidal_502_and_token_redaction(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[dict] = []
    _install_fake_mornye(
        monkeypatch,
        calls,
        [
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
        with pytest.raises(RuntimeError, match="HTTP 502 Bad Gateway"):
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
    assert "upstream HTTP 502" in caplog.text
    assert "generic 'download_failed'" in caplog.text


def test_atmos_both_providers_fail(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[dict] = []
    _install_fake_mornye(
        monkeypatch,
        calls,
        [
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
    assert "ext:tidal-web: tidal: no_atmos_stream" in msg
    assert reporter.finished and reporter.finished[0][1] is False


def test_flac_download_success(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[dict] = []
    _install_fake_mornye(monkeypatch, calls, [{"create_file": "01 Atmos Track.flac"}])
    reporter = _DummyReporter()

    saved = asyncio.run(
        ms.download_mornye(_sample_candidate(), [1], tmp_path / "music", "flac", reporter)
    )

    assert len(saved) == 1
    assert calls[0]["services"] == ms.FLAC_SERVICES
    assert calls[0]["quality"] == "HI_RES_LOSSLESS"
    assert calls[0]["allow_fallback"] is True
    assert calls[0]["transcode_to"] == "flac"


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
