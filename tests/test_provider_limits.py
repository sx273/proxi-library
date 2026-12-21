import asyncio
import os
from email.utils import formatdate
from types import SimpleNamespace

import pytest

from app.services import mornye_service as ms, provider_limits as limits


@pytest.fixture
def clock(monkeypatch, tmp_path):
    monkeypatch.setenv("MORNYE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(limits, "_live", {})
    now = [1_800_000_000]
    monkeypatch.setattr(limits, "time", SimpleNamespace(time=lambda: now[0], monotonic=lambda: now[0]))
    return now


@pytest.mark.parametrize("kind", ["header", "date", "text"])
def test_scoped_wait_survives_restart_and_shorter_circuit(clock, kind, monkeypatch):
    end = clock[0] + 10700
    error = SimpleNamespace(status_code=429, headers={
        "Retry-After": formatdate(end, usegmt=True) if kind == "date" else "10700"})
    limits.observe("amazon", "HTTP 429 retry after 10700s" if kind == "text" else error)
    limits.observe("ext:amazon", "HTTP 429 Retry-After: 300")
    limits._live.clear()
    clock[0] += 901
    assert limits.until("ext:amazon") == end
    assert not limits.until("apple")
    monkeypatch.setattr(ms, "mornye_circuit_remaining", lambda p: 300 if p == "ext:amazon" else 0)
    snapshot = ms.suspended_sources("atmos")
    assert snapshot["sources"] == [{"provider": "ext:amazon", "until": end}]
    assert not snapshot["blocked"]
    clock[0] = end
    assert limits.until("amazon") == 0


@pytest.mark.parametrize("code,delay", [(404, 0), (502, 5), (503, 15), (429, 60)])
def test_default_backoff(clock, code, delay):
    assert limits.observe("tidal", f"HTTP {code}") == delay
    assert limits.observe("tidal", f"HTTP {code} Retry-After: 9000") == 9000


def test_native_limiter_holds_internal_attempts_and_restores_global_deadline(clock, monkeypatch):
    from mornye.core import rate_limiting
    from mornye.application import download_engine

    monkeypatch.setenv("NODE_OPTIONS", "")
    for restart in (False, True):
        limiter = rate_limiting.DownloadRateLimiter()
        monkeypatch.setattr(rate_limiting, "download_rate_limiter", limiter)
        monkeypatch.setattr(download_engine, "download_rate_limiter", limiter)
        limits.install()
        assert "provider_limits.cjs" in os.environ["NODE_OPTIONS"]
        if not restart:
            assert limiter.cooldown_after_429("HTTP 429 retry after 10700s") == 10700
        assert limiter._cooldown_until - rate_limiting.time.monotonic() > 10699

        async def attempt():
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(download_engine.download_rate_limiter.wait("provider"), 0.02)

        asyncio.run(attempt())
        limits._live.clear()


def test_retry_after_report_and_native_cooldown_reuse_original_deadline(clock, monkeypatch):
    import httpx
    from mornye.core import rate_limiting
    from mornye.core.http import AsyncHttpClient
    from mornye.core.errors import RateLimitedError

    start = clock[0]
    response = httpx.Response(429, headers={"Retry-After": "50212"})
    limiter = rate_limiting.DownloadRateLimiter()
    monkeypatch.setattr(rate_limiting, "download_rate_limiter", limiter)
    limits.install()
    client = AsyncHttpClient("ext:apple-music")
    with pytest.raises(RateLimitedError) as error:
        client._raise_for_status(response)
    clock[0] += 289
    limits.observe("apple-music", "HTTP 429 Retry-After: 50212", reported=True)
    assert limits.until("apple-music") == start + 50212
    replay = SimpleNamespace(response=httpx.Response(429, headers={"Retry-After": "50212"}))
    assert limits.observe("global", replay, reported=True) == 50212 - 289
    assert limiter.cooldown_after_429(error.value) == 0
    clock[0] += 289
    limits._live.clear()
    assert limits.observe("ext:apple-music", replay, reported=True) == 50212 - 578
    assert limits.until("apple-music") == start + 50212
    assert not limits.until("global")
    clock[0] = start + 50212
    limits._live.clear()
    assert limits.observe("apple-music", replay, reported=True) == 0
    assert limits.observe("amazon", "HTTP 429 Retry-After: 500000", reported=True) == 86400
    assert limits.observe("qobuz", httpx.Response(429, headers={"Retry-After": "500000"}),
                          reported=False) == 500000


def test_equal_retry_after_reports_suspend_each_provider_independently(clock):
    start = clock[0]
    limits.observe("apple", "HTTP 429 Retry-After: 50212")
    clock[0] += 60
    replay = SimpleNamespace(response=SimpleNamespace(status_code=429, headers={"Retry-After": "50212"}))
    assert limits.observe("ext:amazon", replay) == 50212
    assert limits.until("apple-music") == start + 50212
    assert limits.until("amazon") == start + 50272

    clock[0] += 289
    limits._live.clear()
    assert limits.observe("amazon", replay) == 50212 - 289
    assert limits.observe("ext:apple-music", replay) == 50212 - 349
    assert limits.observe("global", replay) == 50212 - 289
    assert not limits.until("global")


@pytest.mark.parametrize("status", [429, 503])
def test_actual_native_http_retry_cannot_send_early(clock, status):
    import httpx
    from mornye.core.http import AsyncHttpClient
    from mornye.core.errors import MornyeError

    sent = []

    async def run():
        def respond(request):
            sent.append(request.method)
            return httpx.Response(status, headers={"Retry-After": "10700"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            class FixtureClient(AsyncHttpClient):
                async def _client(self):
                    return http

            FixtureClient._proxi_guard = False
            limits._install_http_guard(FixtureClient)
            client = FixtureClient("ext:amazon")
            with pytest.raises(MornyeError):
                await client.get("https://fixture.invalid/test")
            clock[0] += 901
            with pytest.raises(RuntimeError, match="suspended"):
                await client.get("https://fixture.invalid/test")
            assert sent == ["GET"]
            assert not limits.until("tidal-web")

    asyncio.run(run())


def test_atmos_deadline_reasons_and_global_scope(clock, monkeypatch):
    monkeypatch.setattr(ms, "mornye_circuit_remaining", lambda p: 30 if p == "ext:amazon" else 0)
    state = ms.suspended_sources("atmos")
    assert state["reasons"]["ext:amazon"] == "circuit"
    limits.observe("amazon", "HTTP 429 Retry-After: 700")
    state = ms.suspended_sources("atmos")
    assert state["reasons"]["ext:amazon"] == "rate_limited"
    assert state["scopes"]["ext:amazon"] == "provider"
    limits.observe("global", SimpleNamespace(status_code=429, headers={"Retry-After": "900"}), reported=False)
    state = ms.suspended_sources("atmos")
    assert state["blocked"] and set(state["scopes"].values()) == {"global"}


def test_tidal_suspension_is_flac_only(clock):
    limits.observe("tidal-web", "HTTP 429 Retry-After: 700")
    assert ms.ATMOS_SERVICES == ["ext:amazon", "ext:apple-music"]
    assert not ms.suspended_sources("atmos")["sources"]
    assert any(row["provider"] == "ext:tidal-web" for row in ms.suspended_sources("flac")["sources"])
