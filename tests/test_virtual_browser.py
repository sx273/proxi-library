import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import WebSocketDisconnect
from playwright import async_api

from app import main


def test_window_probe_uses_xauthority_and_reports_only_mapped_browser(monkeypatch):
    monkeypatch.setenv("XAUTHORITY", "/tmp/proxi-test.Xauthority")
    title = f"{main.VNC_TEST_TITLE} token"
    tree = (
        '  0x11 "Hidden": ("chromium" "Chromium")\n'
        f'  0x12 "{title}": ("chromium" "{main.VNC_TEST_CLASS}")\n'
        '  0x14 "Off-screen": ("chromium" "Chromium")\n'
        '  0x13 "Verification": ("chromium" "Chromium")\n'
    )

    def xwininfo(args, *, env, **kwargs):
        assert args[1:3] == ["-display", ":99"]
        assert env["XAUTHORITY"] == "/tmp/proxi-test.Xauthority"
        x = -32000 if "0x14" in args else 0
        state = "IsUnMapped" if "0x11" in args else "IsViewable"
        geometry = (
            f"Absolute upper-left X: {x}\nAbsolute upper-left Y: 0\n"
            f"Relative upper-left X: 0\nWidth: 1440\nHeight: 960\nMap State: {state}\n"
        )
        return tree + geometry if "-tree" in args else geometry

    monkeypatch.setattr(main.subprocess, "check_output", xwininfo)
    assert main._visible_chromium_window(":99") == "0x13"
    assert main._visible_chromium_window(":99", title) == "0x12"
    tree = '  0x11 "Hidden": ("chromium" "Chromium")\n'
    assert main._visible_chromium_window(":99") is None


@pytest.mark.parametrize("greeting,expected", [(b"RFB 003.008\n", True), (b"HTTP/1.1 200", False)])
def test_vnc_readiness_requires_rfb(monkeypatch, greeting, expected):
    reader = AsyncMock()
    reader.readexactly.return_value = greeting
    writer = MagicMock()
    monkeypatch.setattr(main.asyncio, "open_connection", AsyncMock(return_value=(reader, writer)))
    assert asyncio.run(main._wait_for_port(main.VNC_HOST, main.VNC_PORT)) is expected
    writer.close.assert_called_once()


def test_watcher_clears_readiness_if_window_disappears_during_vnc_start(monkeypatch, tmp_path):
    state = {"running": False, "vnc_ready": True, "cloudflare_required": True}
    monkeypatch.setattr(main, "_access_state", state)
    monkeypatch.setattr(main, "NOVNC_DIR", tmp_path)
    monkeypatch.setattr(main, "_display_vnc_proc", None)
    monkeypatch.setattr(main, "_mornye_browser_job", {
        "verification_status": "automatic", "verification_request_id": "request",
        "_verification_profile": "/tmp/test-profile",
    })
    monkeypatch.setattr(main, "_display_vnc_target", None)
    monkeypatch.setattr(main, "_start_vnc_server", AsyncMock(return_value=MagicMock(returncode=None)))
    monkeypatch.setattr(main, "_stop_process", AsyncMock())
    monkeypatch.setattr(main.asyncio, "to_thread", AsyncMock(side_effect=["0x12", None]))
    monkeypatch.setattr(main.asyncio, "sleep", AsyncMock(side_effect=[None, asyncio.CancelledError]))
    monkeypatch.setattr(main, "_wait_for_port", AsyncMock(return_value=True))

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(main._watch_display_browsers())
    assert not state["vnc_ready"]
    assert not state["cloudflare_required"]


def test_automation_failure_and_backoff_are_job_diagnostics(monkeypatch):
    job = {}
    monkeypatch.setattr(main, "_mornye_browser_job", job)
    state = {"cloudflare_required": False, "vnc_ready": False}
    monkeypatch.setattr(main, "_access_state", state)
    for msg in ("verification paused, 1m left", "Error in cloudflare bypass: secret"):
        main._cloudflare_log_handler.emit(logging.LogRecord(
            "pydoll", logging.WARNING, "", 0, msg, (), None
        ))
        assert not state["cloudflare_required"]
    assert job["browser_error"] == main._MORNYE_BROWSER_ERROR
    assert job["verification_status"] == "backoff"
    assert "secret" not in job["browser_error"]


@pytest.mark.parametrize("reason", ("Turnstile automatico fallito", "Error in cloudflare bypass"))
@pytest.mark.parametrize("window", ("0x21", None, OSError("window unavailable")))
def test_failed_flac_solver_offers_manual_verification_only_for_its_visible_window(monkeypatch, tmp_path, reason, window):
    profile = str(tmp_path / "chromium")
    job = {"format": "flac", "status": "downloading", "verification_status": "automatic",
           "verification_request_id": "current", "_verification_profile": profile}
    monkeypatch.setattr(main, "NOVNC_DIR", tmp_path)
    monkeypatch.setattr(main, "_mornye_browser_job", job)
    monkeypatch.setattr(main, "_access_state", {"running": False, "vnc_ready": False})
    monkeypatch.setenv("DISPLAY", ":99")
    probe = MagicMock(return_value=window, side_effect=window if isinstance(window, OSError) else None)
    monkeypatch.setattr(main, "_visible_chromium_window", probe)

    def emit(message):
        main._cloudflare_log_handler.emit(logging.LogRecord(
            "mornye.core.signed_session_mobile", logging.WARNING, "", 0, message, (), None,
        ))

    emit(f"[signed_session:zarz-v2] {reason} (private)")
    probe.assert_called_once_with(":99", None, profile)
    assert job["verification_request_id"] == "current"
    if isinstance(window, str):
        assert job["verification_status"] == "manual" and job["manual_verification_requested"]
        assert main._active_verification(job) == "current"
        emit("[signed_session:zarz-v2] Ticket requested by the extension")
        assert job["verification_status"] == "complete"
        assert "manual_verification_requested" not in job and "_flac_turnstile_failed" not in job
    else:
        assert job["verification_status"] == "failed"
        assert job["browser_error"] == main._MORNYE_BROWSER_ERROR
        assert "manual_verification_requested" not in job
    assert "private" not in repr(job)


def test_service_websocket_rejects_stale_window(monkeypatch):
    monkeypatch.setattr(main, "_access_state", {"running": False, "vnc_ready": True})
    monkeypatch.setattr(main.asyncio, "to_thread", AsyncMock(return_value=None))
    connect = AsyncMock()
    monkeypatch.setattr(main.asyncio, "open_connection", connect)
    socket = AsyncMock()
    socket.query_params = {}

    asyncio.run(main.vnc_websockify(socket))

    socket.close.assert_awaited_once_with(code=1013)
    socket.accept.assert_not_awaited()
    connect.assert_not_awaited()


def test_browser_test_uses_protected_websocket_and_cleans_up(monkeypatch, tmp_path):
    monkeypatch.setenv("DISPLAY", ":99")
    monkeypatch.setattr(main, "NOVNC_DIR", tmp_path)
    monkeypatch.setattr(main, "_vnc_test_task", None)
    monkeypatch.setattr(main, "_vnc_test_token", None)
    monkeypatch.setattr(main, "_vnc_test_ready", False)
    reader = AsyncMock()
    reader.read.side_effect = [b"RFB 003.008\n", b""]
    writer = MagicMock()
    writer.wait_closed = AsyncMock()
    connect = AsyncMock(return_value=(reader, writer))
    monkeypatch.setattr(main.asyncio, "open_connection", connect)

    async def run():
        closed = asyncio.Event()

        async def test_process(token, started):
            main._vnc_test_ready = True
            started.set_result(None)
            try:
                await asyncio.Future()
            finally:
                main._vnc_test_ready = False
                closed.set()

        monkeypatch.setattr(main, "_run_vnc_test", test_process)
        test = await main.start_browser_test()
        token = test["token"]
        viewer = urlsplit(test["url"])
        assert viewer.path == "/vnc/vnc.html"
        websocket_path, websocket_query = parse_qs(viewer.query)["path"][0].split("?")
        route = next(route for route in main.app.routes if route.path == f"/{websocket_path}")

        socket = AsyncMock()
        socket.headers = {"sec-websocket-protocol": "binary"}
        socket.query_params = {"test": "wrong"}
        await route.endpoint(socket)
        socket.close.assert_awaited_once_with(code=1008)
        connect.assert_not_awaited()

        socket.reset_mock()
        socket.query_params = {"test": parse_qs(websocket_query)["test"][0]}
        socket.receive_bytes.side_effect = WebSocketDisconnect()
        await route.endpoint(socket)
        connect.assert_awaited_once_with(main.VNC_HOST, main.VNC_TEST_PORT)
        socket.accept.assert_awaited_once_with(subprotocol="binary")
        socket.send_bytes.assert_awaited_once_with(b"RFB 003.008\n")

        assert (await main.stop_browser_test(token)).status_code == 204
        assert closed.is_set()
        assert not main._vnc_test_ready

    asyncio.run(run())


def test_diagnostic_browser_is_headed_and_stopped_with_vnc(monkeypatch):
    monkeypatch.setenv("DISPLAY", ":99")
    monkeypatch.setenv("XAUTHORITY", "/tmp/proxi-test.Xauthority")
    monkeypatch.setattr(main.mornye_service, "_find_chrome_binary", lambda: "/test/chromium")
    browser = AsyncMock()
    browser.is_connected = MagicMock(return_value=True)
    playwright = MagicMock()
    playwright.__aenter__.return_value.chromium.launch = AsyncMock(return_value=browser)
    monkeypatch.setattr(async_api, "async_playwright", lambda: playwright)
    window = MagicMock(return_value="0x12")
    monkeypatch.setattr(main, "_visible_chromium_window", window)

    async def run_inline(callback, *args):
        return callback(*args)

    monkeypatch.setattr(main.asyncio, "to_thread", run_inline)
    proc = MagicMock(returncode=None)
    start_vnc = AsyncMock(return_value=proc)
    stop_vnc = AsyncMock()
    monkeypatch.setattr(main, "_start_vnc_server", start_vnc)
    monkeypatch.setattr(main, "_stop_process", stop_vnc)

    async def run():
        started = asyncio.get_running_loop().create_future()
        task = asyncio.create_task(main._run_vnc_test("token", started))
        assert await started is None
        assert main._vnc_test_ready
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not main._vnc_test_ready

    asyncio.run(run())
    options = playwright.__aenter__.return_value.chromium.launch.call_args.kwargs
    assert options["headless"] is False
    assert options["env"]["DISPLAY"] == ":99"
    assert options["env"]["XAUTHORITY"] == "/tmp/proxi-test.Xauthority"
    window.assert_called_once_with(":99", f"{main.VNC_TEST_TITLE} token")
    start_vnc.assert_awaited_once_with(":99", port=main.VNC_TEST_PORT, window_id="0x12")
    stop_vnc.assert_awaited_once_with(proc)
    browser.close.assert_awaited_once()


@pytest.mark.parametrize("window_ready,rfb_ready,available", [
    (True, True, True), (True, False, False), (False, True, False),
])
def test_manual_verification_alert_requires_window_and_rfb(
    monkeypatch, tmp_path, window_ready, rfb_ready, available
):
    state = {"running": False, "vnc_ready": False, "cloudflare_required": False}
    job = {}
    monkeypatch.setattr(main, "_access_state", state)
    monkeypatch.setattr(main, "_mornye_browser_job", job)
    monkeypatch.setattr(main, "NOVNC_DIR", tmp_path)
    monkeypatch.setattr(main, "_display_vnc_target", None)
    monkeypatch.setenv("DISPLAY", ":99")
    proc = MagicMock(pid=321, returncode=None)
    monkeypatch.setattr(main, "_display_vnc_proc", None)
    start = AsyncMock(return_value=proc if rfb_ready else None)
    monkeypatch.setattr(main, "_start_vnc_server", start)
    stop = AsyncMock()
    monkeypatch.setattr(main, "_stop_process", stop)
    monkeypatch.setattr(main.asyncio, "to_thread", AsyncMock(return_value="0x1" if window_ready else None))
    monkeypatch.setattr(main, "_wait_for_port", AsyncMock(return_value=rfb_ready))

    record = logging.LogRecord(
        "mornye.core.signed_session_mobile", logging.WARNING, "", 0,
        "[signed_session] Verification required: https://example.test/verify?token=private", (), None,
    )
    main._cloudflare_log_handler.emit(logging.LogRecord(
        "solver", logging.INFO, "", 0,
        "[solver] Chromium launch options prepared: profile_dir=/tmp/test-profile hidden=True", (), None,
    ))
    automatic_id = job["verification_request_id"]
    main._cloudflare_log_handler.emit(record)
    assert job["verification_request_id"] == automatic_id
    assert job["manual_verification_requested"] is True
    assert job["verification_request_id"]
    assert "private" not in repr(job)

    async def after_tick(_seconds):
        assert state["vnc_ready"] is available
        assert state["cloudflare_required"] is available
        if window_ready:
            start.assert_awaited_once_with(":99", window_id="0x1", view_only=False)
        else:
            start.assert_not_awaited()
        assert main._browser_status()["vnc_ready"] is available
        raise asyncio.CancelledError

    ticks = iter((False, True))

    async def sleep(seconds):
        if next(ticks):
            await after_tick(seconds)

    monkeypatch.setattr(main.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(main._watch_display_browsers())
    assert not state["vnc_ready"]
    assert not state["cloudflare_required"]


def test_automatic_viewer_closes_and_error_clears_after_success(monkeypatch):
    state = {"running": False, "vnc_ready": True, "cloudflare_required": False}
    job = {"id": "test", "status": "downloading"}
    monkeypatch.setattr(main, "_access_state", state)
    monkeypatch.setattr(main, "_mornye_browser_job", job)
    monkeypatch.setattr(main, "_display_vnc_proc", MagicMock(returncode=None))

    def event(message):
        main._cloudflare_log_handler.emit(logging.LogRecord(
            "mornye.core.signed_session_mobile", logging.INFO, "", 0, message, (), None,
        ))

    event("[solver] Chromium launch options prepared: profile_dir=/tmp/profile hidden=True")
    request_id = job["verification_request_id"]
    monkeypatch.setattr(main, "_display_vnc_target", (":99", "0x12", request_id))
    assert main._browser_status()["vnc_ready"]
    assert f"verification={request_id}" in parse_qs(urlsplit(main._browser_status()["remote_browser_url"]).query)["path"][0]
    event("Turnstile automatico fallito")
    assert not main._browser_status()["vnc_ready"]
    event("[signed_session:test] Ticket requested by the extension")
    assert job["verification_status"] == "complete"
    assert "browser_error" not in job
    assert not main._browser_status()["verification_request_id"]
