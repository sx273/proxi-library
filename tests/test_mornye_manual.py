import asyncio
import json
import os
import secrets
import shutil
import time
from contextlib import asynccontextmanager, nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import WebSocketDisconnect

from app import main
from app.services import mornye_manual as manual


def example_grant():
    return "gr_" + secrets.token_urlsafe()


class FixtureRecord:
    def __init__(self, provider, mode="browser"):
        self.providers = [provider]
        self.mode = mode
        self.client = SimpleNamespace(
            authenticated=mode == "already", namespace="fixture",
            bootstrap=AsyncMock(side_effect=self.bootstrap),
            exchange_grant=AsyncMock(side_effect=self.exchange),
        )
        self.until = None
        self.saved = False
        self.closed = False
        self.failed = 0

    async def bootstrap(self):
        if self.mode == "direct":
            self.client.authenticated = True
            return True
        return "https://fixture.invalid/challenge"

    async def exchange(self, _value):
        if self.mode == "failure":
            raise RuntimeError("Exchange denied")
        self.client.authenticated = True

    def challenge(self, _url, callback):
        return callback

    def auth_lock(self):
        return nullcontext()

    def reload(self):
        pass

    def confirm_saved(self):
        assert self.client.authenticated
        self.saved = True

    def deadline(self):
        return self.until

    def record_failure(self, _exc):
        self.failed += 1
        self.until = time.time() + 600

    async def close(self):
        self.closed = True


async def until(predicate):
    async with asyncio.timeout(4):
        while not predicate():
            await asyncio.sleep(.01)


def make_browser(opened, closed):
    @asynccontextmanager
    async def browser(callback, step):
        gone = asyncio.get_running_loop().create_future()
        opened.append((callback, step, gone))
        try:
            yield gone
        finally:
            closed.append(step)
    return browser


def test_record_identity_uses_native_key(monkeypatch, tmp_path):
    native = fixtures_mobile()
    root = tmp_path / "mornye"
    monkeypatch.setenv("MORNYE_DATA_DIR", str(root))
    monkeypatch.setattr(manual.mornye_service, "FLAC_SERVICES", ["ext:a", "ext:b", "ext:c", "ext:d"])
    for name in ("utilities", "a", "b", "c", "d"):
        folder = root / "extensions" / name
        folder.mkdir(parents=True)
        config = {"baseUrl": "https://fixture.invalid", "namespace": "fixture",
                  "appVersion": "2" if name == "c" else "1",
                  "platform": "other" if name == "d" else "extension"}
        (folder / "manifest.json").write_text(json.dumps({"signedSession": config, "requiredRuntimeFeatures": ["signedSession@1"]}))
    from mornye.extensions import utilities

    monkeypatch.setattr(utilities, "load_module", lambda _: native)
    assert [row.providers for row in manual.discover()] == [["ext:a", "ext:b"], ["ext:c"], ["ext:d"]]


def fixtures_mobile():
    from mornye.extensions.utilities import load_module

    return load_module("signed_session_mobile")


def test_four_records_callback_and_paste_are_idempotent(monkeypatch):
    records = [FixtureRecord("ext:a", "direct"), FixtureRecord("ext:b"), FixtureRecord("ext:c"), FixtureRecord("ext:d", "already")]
    monkeypatch.setattr(manual, "discover", lambda: records)
    validation = manual.ManualValidation()
    opened, closed = [], []
    browser = make_browser(opened, closed)

    async def run():
        first = validation.start(browser)
        second = validation.start(browser)
        assert first["request_id"] == second["request_id"]
        await until(lambda: validation.viewer)
        callback, step, _ = opened[0]
        async with httpx.AsyncClient(trust_env=False) as http:
            origin = callback.rsplit("/", 1)[0].rsplit("/", 1)[0]
            value = example_grant()
            for url, state, grant in (
                (origin + "/outdated/callback", "fixture", value),
                (callback, "different", value),
                (callback, "fixture", ""),
                (callback, "fixture", "unexpected"),
            ):
                response = await http.get(url, params={"state": state, "grant": grant})
                assert response.status_code == 400
            assert not validation.offer(step, "unexpected")
            assert not validation.offer("old", value)

            request = asyncio.create_task(http.get(callback, params={"state": "fixture", "grant": value}))
            await asyncio.sleep(0)
            accepted = validation.offer(step, value)
            try:
                response = await request
            except httpx.ConnectError:
                assert accepted  # First submission already closed the listener.
            else:
                assert int(accepted) + int(response.status_code == 200) == 1
                assert value not in response.text
            assert value not in repr(validation.status())

            await until(lambda: len(opened) == 2 and validation.viewer)
            next_callback, next_step, _ = opened[1]
            assert not validation.offer(step, value)
            assert not validation.offer("missing", value)
            result = await http.get(next_callback, params={"state": "fixture", "grant": value})
            assert result.status_code == 200
            assert value not in result.text
        await validation.task
        assert validation.status()["stage"] == "valid"
        assert list(validation.status()["results"].values()) == ["valid"] * 4
        assert closed == [step, next_step]
        for record in records[1:3]:
            record.client.exchange_grant.assert_awaited_once()
        records[0].client.exchange_grant.assert_not_awaited()
        records[3].client.bootstrap.assert_not_awaited()
        assert all(record.closed for record in records)

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["failure", "timeout", "cancel", "browser-closed", "backoff"])
def test_stops_without_consuming_other_records(monkeypatch, mode, caplog):
    records = [FixtureRecord("first", "direct"), FixtureRecord("second", mode), FixtureRecord("third")]
    if mode == "backoff":
        records[1].until = time.time() + 300
    if mode == "timeout":
        monkeypatch.setattr(manual, "RECORD_SECONDS", .15)
    monkeypatch.setattr(manual, "discover", lambda: records)
    validation = manual.ManualValidation()
    opened, closed = [], []

    async def run():
        validation.start(make_browser(opened, closed))
        value = example_grant()
        if mode == "backoff":
            assert validation.status()["until"] == records[1].until
            assert validation.task is None
            records[0].client.bootstrap.assert_not_called()
            return
        await until(lambda: validation.viewer)
        _, step, gone = opened[0]
        if mode == "failure":
            assert validation.offer(step, value)
        elif mode == "cancel":
            await validation.cancel("outdated")
            assert validation.active
            await validation.cancel(validation.run_id)
        elif mode == "browser-closed":
            gone.set_result(None)
        await asyncio.gather(validation.task, return_exceptions=True)
        assert validation.status()["results"]["first"] == "valid"
        assert validation.status()["results"]["third"] == "pending"
        assert not validation.viewer and validation.step is None and closed == [step]
        assert not validation.offer(step, value)
        assert value not in repr(validation.status()) and value not in caplog.text
        if mode != "cancel":
            assert records[1].failed == 1
            assert validation.status()["until"] is not None
        records[2].client.bootstrap.assert_not_called()

    asyncio.run(run())


def test_manual_websocket_survives_two_disconnects_and_rejects_old_id(monkeypatch):
    validation = SimpleNamespace(step="current", viewer=True)
    monkeypatch.setattr(main, "manual_validation", validation)

    async def connect(*_):
        reader = AsyncMock()
        reader.read.side_effect = [b"RFB 003.008\n", b""]
        writer = MagicMock()
        writer.wait_closed = AsyncMock()
        return reader, writer

    transport = AsyncMock(side_effect=connect)
    monkeypatch.setattr(main.asyncio, "open_connection", transport)

    async def run():
        stale = AsyncMock()
        stale.query_params = {"verification": "old"}
        await main.vnc_websockify(stale)
        stale.accept.assert_not_awaited()
        clients = [AsyncMock(), AsyncMock()]
        for client in clients:
            client.query_params = {"verification": "current"}
            client.headers = {"sec-websocket-protocol": "binary"}
            client.receive_bytes.side_effect = WebSocketDisconnect()
        await asyncio.gather(*(main.vnc_websockify(client) for client in clients))
        for client in clients:
            client.accept.assert_awaited_once_with(subprotocol="binary")
            client.send_bytes.assert_any_await(b"RFB 003.008\n")
        assert validation.viewer
        assert transport.await_count == 2

    asyncio.run(run())


@pytest.mark.skipif(not os.environ.get("DISPLAY") or not shutil.which("x11vnc"), reason="Requires X11 and x11vnc")
def test_manual_chromium_and_real_rfb_close(monkeypatch):
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    monkeypatch.setattr(main, "VNC_PORT", port)

    async def run():
        served = asyncio.Event()

        async def handler(reader, writer):
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 19\r\n"
                         b"Connection: close\r\n\r\n<title>Test</title>")
            await writer.drain()
            writer.close()
            served.set()

        server = await asyncio.start_server(handler, "127.0.0.1", 0)
        async with server:
            url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/page"
            async with main._manual_verification_browser(url, "fixture"):
                assert served.is_set()
                assert await main._wait_for_port(main.VNC_HOST, port)
            with pytest.raises(OSError):
                await asyncio.open_connection(main.VNC_HOST, port)

    asyncio.run(run())


def test_http_action_and_paste_are_bound_to_current_record(monkeypatch):
    record = FixtureRecord("ext:qobuz-web")
    monkeypatch.setattr(manual, "discover", lambda: [record])
    validation = manual.ManualValidation()
    opened, closed = [], []
    monkeypatch.setattr(main, "manual_validation", validation)
    monkeypatch.setattr(main, "_manual_verification_browser", make_browser(opened, closed))

    async def run():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test.invalid") as first, \
                httpx.AsyncClient(transport=transport, base_url="http://test.invalid") as second:
            status = (await first.get("/api/access/mornye")).json()
            assert not status["active"] and not opened
            inputs = await asyncio.gather(first.post("/api/access/mornye"), second.post("/api/access/mornye"))
            assert all(response.status_code == 202 for response in inputs)
            assert inputs[0].json()["request_id"] == inputs[1].json()["request_id"]
            await until(lambda: validation.viewer)
            state = (await second.get("/api/access/mornye")).json()
            value = example_grant()
            bad = await first.post("/api/access/mornye/grant/obsolete", content=value)
            assert bad.status_code == 409 and value not in bad.text
            bad = await first.post("/api/access/mornye/grant/" + state["step"], content="invalid")
            assert bad.status_code == 400
            done = await first.post("/api/access/mornye/grant/" + state["step"], content="grant=" + value)
            assert done.status_code == 204 and not done.content
            await validation.task
            assert (await second.get("/api/access/mornye")).json()["stage"] == "valid"
            assert len(opened) == len(closed) == 1
            record.client.exchange_grant.assert_awaited_once()

    asyncio.run(run())


@pytest.mark.parametrize("direct", [True, False])
def test_native_adapter_persists_in_manifest_record(monkeypatch, tmp_path, direct):
    from datetime import datetime, timedelta, timezone
    from urllib.parse import parse_qs, urlsplit

    mobile = fixtures_mobile()
    manifest = {"namespace": "fixture", "baseUrl": "https://fixture.invalid",
                "endpoints": {"bootstrap": "/bootstrap", "exchange": "/exchange"}}
    value = example_grant()
    calls = []

    async def handler(request):
        calls.append(request.url.path)
        if request.url.path == "/bootstrap" and not direct:
            return httpx.Response(200, json={
                "auth_url": "https://fixture.invalid/manual?challenge=fixture-page",
                "sitekey": "fixture",
                "challenge_id": "fixture-page",
            })
        if request.url.path == "/exchange":
            assert secrets.compare_digest(json.loads(request.content)["grant"], value)
        return httpx.Response(200, json={
            "session_id": secrets.token_hex(16),
            "session_secret": secrets.token_hex(16),
            "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        })

    async def run():
        client = mobile.client_from_manifest(manifest, str(tmp_path))
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        local = mobile._auth_backoff_path(client)
        mobile._status._write_json(local, {"not_before": time.time() - 10})
        record = manual.SessionRecord(["ext:qobuz-web"], client, mobile)
        monkeypatch.setattr(manual, "discover", lambda: [record])
        opened, closed = [], []
        validation = manual.ManualValidation()
        validation.start(make_browser(opened, closed))
        if not direct:
            await until(lambda: validation.viewer)
            challenge = urlsplit(opened[0][0])
            assert challenge.path == "/manual"
            query = parse_qs(challenge.query)
            assert query["challenge"] == ["fixture-page"]
            assert "v2grant" in query["cb"][0]
            async with httpx.AsyncClient(trust_env=False) as http:
                response = await http.get(query["cb"][0], params={
                    **parse_qs(urlsplit(query["cb"][0]).query), "grant": value,
                })
                assert response.status_code == 200 and value not in response.text
        await validation.task
        assert validation.status()["stage"] == "valid"
        assert mobile.client_from_manifest(manifest, str(tmp_path)).authenticated
        assert not local.exists()
        assert calls == (["/bootstrap"] if direct else ["/bootstrap", "/exchange"])
        assert len(opened) == len(closed) == int(not direct)

    asyncio.run(run())


def test_shared_pause_retry_requires_the_job_records_and_keeps_other_limits(monkeypatch):
    ok, missing = "ext:qobuz-web", "ext:apple-music"
    state = {"stage": "partial", "active": False, "until": None,
             "results": {ok: "valid", missing: "failed"}}
    validation = SimpleNamespace(status=lambda: state, run_id="manual")
    monkeypatch.setattr(main, "manual_validation", validation)
    job = {"format": "flac", "status": "paused", "suspension_reason": "shared_verification",
           "pause_observed": {ok: time.time() - 3, missing: time.time() - 3}}
    snapshot = {"sources": [], "available": [ok, missing], "known": True, "blocked": False}
    pause = main._read_job_pause(job, [ok, missing], snapshot)
    assert not pause["can_retry"] and pause["mornye_validation_required"]
    assert main._read_job_pause(job, [ok], snapshot)["can_retry"]
    state["results"][missing] = "valid"
    assert main._read_job_pause(job, [ok, missing], snapshot)["can_retry"]
    snapshot["global_until"] = time.time() + 60
    snapshot["sources"] = [{"provider": provider, "until": snapshot["global_until"]} for provider in (ok, missing)]
    snapshot["blocked"] = True
    assert not main._read_job_pause(job, [ok, missing], snapshot)["can_retry"]
