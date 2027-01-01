import asyncio
import logging
import os
import shutil
import socket
from contextvars import copy_context
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import WebSocketDisconnect
from playwright import async_api

from app import main


@pytest.fixture(autouse=True)
def active_log_context(monkeypatch):
    attempt = object()
    monkeypatch.setattr(main, "_mornye_browser_attempt", attempt)
    token = main._verification_attempt.set(attempt)
    yield
    main._verification_attempt.reset(token)


@pytest.fixture
def verification_logging(monkeypatch):
    names = set((*main._SOLVER_LOGGERS, *main._SIGNED_SESSION_LOGGERS, "mornye", "pydoll"))
    levels = {}
    for name in names:
        source = logging.getLogger(name)
        levels[source] = source.level
        monkeypatch.setattr(source, "handlers", list(source.handlers))
        monkeypatch.setattr(source, "filters", list(source.filters))
        monkeypatch.setattr(source, "propagate", True)
    main._install_cloudflare_log_handler()
    yield
    for source, level in levels.items():
        source.setLevel(level)


@pytest.mark.parametrize("options", (
    "profile_dir=/tmp/ts_profile_MixedCase hidden=True",
    "binary=/opt/chromium start_timeout=45s profile_dir=/tmp/ts_profile_MixedCase hidden=True debug_visible=True",
))
@pytest.mark.parametrize("logger_name,success", (
    ("mornye.extensions_plugins.signed_session_mobile", "Fetching audio"),
    ("mornye.core.signed_session_mobile", "Ticket requested by the extension"),
))
def test_native_client_keeps_filtered_verification_events_active(
    monkeypatch, tmp_path, caplog, verification_logging, options, logger_name, success,
):
    from mornye import AsyncMornye
    import mornye

    monkeypatch.setenv("MORNYE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(main.mornye_service, "configure_mornye_env", lambda: None)
    monkeypatch.setattr(main, "_access_state", {"running": False, "vnc_ready": False})
    wrapped = MagicMock(wraps=AsyncMornye)
    monkeypatch.setattr(mornye, "AsyncMornye", wrapped)
    caplog.handler.setLevel(logging.INFO)
    solver = logging.getLogger("mornye.extensions_plugins.solver")
    signed = logging.getLogger(logger_name)
    job = {"id": "test", "format": "flac", "status": "downloading", "tracks": {}, "logs": []}
    reporter = main.JobReporter(job)

    async def run():
        with reporter.mornye_transfer_scope():
            client = await main.mornye_service._open_mornye(output_dir=str(tmp_path))
            assert isinstance(client, AsyncMornye)
            assert wrapped.call_args.kwargs["log_level"] == logging.WARNING
            assert logging.getLogger("mornye").getEffectiveLevel() == logging.WARNING
            assert solver.getEffectiveLevel() == signed.getEffectiveLevel() == logging.INFO
            await asyncio.to_thread(solver.info, "[solver] Chromium launch options prepared: %s", options)
            assert job["verification_status"] == "automatic"
            request_id = job["verification_request_id"]
            assert request_id and job["_verification_profile"] == "/tmp/ts_profile_MixedCase"
            AsyncMornye(output_dir=str(tmp_path), sync_extensions=False)
            solver.info("[solver] Chromium launch options prepared: %s", options)
            assert job["verification_request_id"] == request_id

            signed.warning("[signed_session] Verification required: %s", "https://example.test/verify?token=hide-me")
            assert job["verification_status"] == "manual"
            assert job["verification_request_id"] == request_id
            signed.info('[signed_session:scope] %s (GET /dl?grant=hide-me)', success)
            signed.warning('[signed_session:scope] Ticket NOT returned — HTTP 403: {"cookie": "hide-me"}')
            signed.info('HTTP Request: GET https://example.test/?signature=hide-me "HTTP/1.1 200 OK"')
            reporter.log("authorization token=hide-me")
            reporter.log("grant=hide-me")
            reporter.log("Fetch https://example.test/media?signature=hide-me")
            assert job["verification_status"] == "complete"
            assert main._active_verification(job) is None
            assert "hide-me" not in repr(main._job_status_payload(job))

            old_context = copy_context()
        with reporter.mornye_transfer_scope():
            reporter.begin_mornye_attempt()
            old_context.run(solver.info, "[solver] Chromium launch options prepared: %s", options)
            assert "verification_status" not in job
            solver.info("[solver] Chromium launch options prepared: %s", options)
            assert job["verification_request_id"] != request_id
            signed.warning("[signed_session:scope] automatic Turnstile verification failed, no new verification for 5m")
            assert job["verification_status"] == "backoff"
            assert job["verification_backoff"] == "scope"
            assert main._active_verification(job) is None
            reporter.begin_mornye_attempt()
            solver.info("[solver] Chromium launch options prepared: %s", options)
            job["status"] = "cancelling"
            signed.info("[signed_session:scope] %s", success)
            assert job["verification_status"] == "automatic"
            assert main._active_verification(job) is None

    asyncio.run(run())
    assert "[solver] Chromium launch options prepared" in caplog.text
    assert "hide-me" not in caplog.text
    assert "/tmp/ts_profile" not in caplog.text


@pytest.mark.skipif(
    not os.environ.get("DISPLAY") or not main.NOVNC_DIR.is_dir() or not shutil.which("x11vnc"),
    reason="Requires an isolated X11 display with x11vnc and noVNC",
)
def test_offline_verification_from_logging_to_novnc_and_dashboard(
    monkeypatch, tmp_path, verification_logging,
):
    import uvicorn
    from mornye.extensions.runtime import JSRuntime

    profile = tmp_path / "ts_profile_target"
    extension = tmp_path / "fixture.js"
    extension.write_text("registerExtension({ begin: () => session.signedFetch('GET', '/fixture') });")
    monkeypatch.setattr(main, "load_clearance", lambda: (None, None))
    monkeypatch.setattr(main, "_display_vnc_proc", None)
    monkeypatch.setattr(main, "_display_vnc_target", None)
    monkeypatch.setattr(main, "_access_state", {
        "running": False, "vnc_ready": False, "cloudflare_required": False,
        "status": "idle", "message": "",
    })
    job = {"id": "test", "format": "flac", "status": "downloading", "tracks": {}, "logs": [],
           "service": "proxi-mornye", "title": "Local fixture", "kind": "track"}
    solver = logging.getLogger("mornye.extensions_plugins.solver")
    signed = logging.getLogger("mornye.extensions_plugins.signed_session_mobile")

    async def signed_fetch(method, path, body, headers):
        assert path == "/fixture"
        await asyncio.to_thread(
            solver.info,
            "[solver] Chromium launch options prepared: binary=chromium start_timeout=45s profile_dir=%s hidden=True",
            profile,
        )
        return {"fixture": True}

    def run_bridge():
        bridge = JSRuntime(extension, session_handler=signed_fetch)
        try:
            bridge.start()
            return bridge.call("begin", timeout=5)
        finally:
            bridge.stop()

    async def run(server_socket, origin):
        server = uvicorn.Server(uvicorn.Config(main.app, lifespan="off", log_config=None, access_log=False))
        server_task = asyncio.create_task(server.serve(sockets=[server_socket]))
        watcher = asyncio.create_task(main._watch_display_browsers())
        try:
            while not server.started:
                await asyncio.sleep(0.01)
            async with async_api.async_playwright() as pw:
                unrelated = await pw.chromium.launch_persistent_context(
                    str(tmp_path / "unrelated"), headless=False,
                )
                browser = await pw.chromium.launch()
                page = await browser.new_page()
                # A Docker network-none fixture still has a reachable loopback server.
                await page.add_init_script("Object.defineProperty(navigator, 'onLine', {get: () => true});")

                async def routes(route):
                    if not route.request.url.startswith(origin):
                        await route.abort()
                    elif route.request.url.endswith("/api/jobs"):
                        await route.fulfill(json={"revision": 1, "jobs": [job]})
                    elif "/api/" in route.request.url and not route.request.url.endswith("/api/session-status"):
                        await route.fulfill(json={
                            "service": "proxi-mornye", "items": [], "downloads": [], "sources": [], "results": [],
                        })
                    else:
                        await route.continue_()

                await page.route("**/*", routes)
                await page.goto(origin, wait_until="domcontentloaded")
                modal = page.locator("#cloudflare-modal")
                with main.JobReporter(job).mornye_transfer_scope():
                    await main.mornye_service._open_mornye(output_dir=str(tmp_path))
                    assert await asyncio.to_thread(run_bridge) == {"fixture": True}
                    await asyncio.sleep(1.2)
                    before = await page.evaluate("fetch('/api/session-status').then(r => r.json())")
                    assert before["verification_status"] == "automatic" and not before["vnc_ready"]
                    assert await modal.is_hidden()
                    target = await pw.chromium.launch_persistent_context(
                        str(profile), headless=False, executable_path=os.environ.get("CHROME_PATH"),
                    )
                    await target.pages[0].set_content(
                        '<input aria-label="Local fixture" type="checkbox" '
                        'style="position:fixed;inset:0;margin:0;width:100%;height:100%">'
                    )
                    async with asyncio.timeout(8):
                        while not (await page.evaluate("fetch('/api/session-status').then(r => r.json())"))["vnc_ready"]:
                            await asyncio.sleep(0.15)
                    await modal.wait_for(state="visible", timeout=5000)
                    assert await modal.locator("#cloudflareModalTitle").text_content() == "Verifica Cloudflare in corso"
                    assert main._window_uses_profile(os.environ["DISPLAY"], main._display_vnc_target[1], str(profile))
                    viewer = await browser.new_page()
                    await viewer.goto(origin + await modal.locator("#cloudflareModalLink").get_attribute("href"))
                    await viewer.wait_for_function(
                        "document.documentElement.classList.contains('noVNC_connected')", timeout=8000,
                    )
                    await viewer.locator("canvas").click()
                    await target.pages[0].wait_for_function("document.querySelector('input').checked", timeout=4000)
                    signed.info("[signed_session:fixture] Ticket requested by the extension")
                    await modal.wait_for(state="hidden", timeout=5000)
                    await viewer.wait_for_function(
                        "!document.documentElement.classList.contains('noVNC_connected')", timeout=5000,
                    )
                    await viewer.close()
                    await target.close()
                await browser.close()
                await unrelated.close()
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
            server.should_exit = True
            await server_task

    with socket.socket() as vnc_socket:
        vnc_socket.bind(("127.0.0.1", 0))
        monkeypatch.setattr(main, "VNC_PORT", vnc_socket.getsockname()[1])
    with socket.socket() as server_socket:
        server_socket.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{server_socket.getsockname()[1]}"
        asyncio.run(asyncio.wait_for(run(server_socket, origin), timeout=35))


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


@pytest.mark.parametrize("reason", (
    "automatic Turnstile verification failed", "Turnstile automatico fallito", "Error in cloudflare bypass",
))
@pytest.mark.parametrize("logger_name", main._SIGNED_SESSION_LOGGERS)
def test_solver_failure_closes_viewer(monkeypatch, reason, logger_name):
    job = {"format": "flac", "status": "downloading", "verification_status": "automatic",
           "verification_request_id": "current", "_verification_profile": "/tmp/test-profile"}
    monkeypatch.setattr(main, "_mornye_browser_job", job)
    monkeypatch.setattr(main, "_access_state", {"running": False, "vnc_ready": True, "cloudflare_required": False})
    monkeypatch.setattr(main, "_display_vnc_target", (":99", "0x12", "current"))
    monkeypatch.setattr(main, "_display_vnc_proc", MagicMock(returncode=None))

    assert main._browser_status()["vnc_ready"]
    main._cloudflare_log_handler.emit(logging.LogRecord(
        logger_name, logging.WARNING, "", 0, f"[signed_session:zarz-v2] {reason} (private)", (), None,
    ))

    assert job["verification_status"] == "failed"
    assert job["browser_error"] == main._MORNYE_BROWSER_ERROR
    assert "private" not in repr(job)
    assert not main._browser_status()["vnc_ready"]
    assert main._browser_status()["verification_request_id"] is None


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
            start.assert_awaited_once_with(":99", port=main.VNC_PORT, window_id="0x1", view_only=False)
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

    def event(message, logger_name="mornye.core.signed_session_mobile"):
        main._cloudflare_log_handler.emit(logging.LogRecord(
            logger_name, logging.INFO, "", 0, message, (), None,
        ))

    event("[solver] Chromium launch options prepared: profile_dir=/tmp/profile hidden=True", "solver")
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
