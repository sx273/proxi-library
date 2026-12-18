import asyncio
import json
import sqlite3

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app import main
from app.services import artist_follow, notifications
from app.services.download_queue import DownloadQueue


def keys():
    point = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint,
    )
    return {"auth": notifications.b64(b"x" * 16), "p256dh": notifications.b64(point)}


def test_download_outbox_preferences_restart_and_retry_after(tmp_path, monkeypatch):
    path = tmp_path / "dashboard.db"
    queue = DownloadQueue(path)
    queue.initialize()
    store = notifications.Notifications(path)
    endpoint = "https://fcm.googleapis.com/fcm/send/fixture"
    store.subscribe({"endpoint": endpoint, "keys": keys()}, downloads=True, artists=False)
    store.subscribe({"endpoint": endpoint + "-disabled", "keys": keys()}, downloads=False, artists=True)
    job = {"id": "test", "status": "queued", "format": "flac", "tracks": {"1": {"phase": "queued"}}, "title": "Fixture"}
    queue.submit(job, {}, {}, "request")
    job["status"] = "complete"
    job["tracks"]["1"]["phase"] = "complete"
    queue.save(job)
    queue.save(job)

    clock = [1000]
    with sqlite3.connect(path) as db:
        db.execute("UPDATE notification_events SET created=?", (clock[0],))
        db.execute("UPDATE notification_delivery SET next_attempt=?", (clock[0],))
    monkeypatch.setattr(notifications.time, "time", lambda: clock[0])
    calls = []

    async def transport(subscription, payload, topic):
        calls.append((subscription["endpoint"], json.loads(payload), topic))
        return (429, "10700") if len(calls) == 1 else (201, None)

    asyncio.run(store.dispatch(transport))
    clock[0] += 10699
    asyncio.run(notifications.Notifications(path).dispatch(transport))
    assert len(calls) == 1
    clock[0] += 1
    asyncio.run(notifications.Notifications(path).dispatch(transport))
    asyncio.run(notifications.Notifications(path).dispatch(transport))
    assert len(calls) == 2 and calls[0] == calls[1]
    assert calls[0][0] == endpoint
    assert calls[0][1]["url"] == "/#downloads?job=test"
    assert calls[0][1]["body"] == "Fixture · 1/1 tracce pubblicate"


def test_rejects_wrong_push_host_and_origin(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DATABASE_FILE", tmp_path / "dashboard.db")
    DownloadQueue(main.DATABASE_FILE).initialize()
    monkeypatch.setattr(main, "_push_origin", "https://proxi.test")
    monkeypatch.setattr(main, "_push_transport", object())

    async def run():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="https://proxi.test") as http:
            path = "/api/notifications/subscription"
            data = {"endpoint": "https://fcm.googleapis.com/fcm/send/fixture", "keys": keys(),
                    "downloads": True, "artists": False}
            assert (await http.put(path, json=data, headers={"origin": "https://other.test"})).status_code == 403
            data["endpoint"] = "https://127.0.0.1/forbidden"
            assert (await http.put(path, json=data, headers={"origin": "https://proxi.test"})).status_code == 422
            data["endpoint"] = "https://fcm.googleapis.com/fcm/send/fixture"
            assert (await http.put(path, json=data, headers={"origin": "https://proxi.test"})).status_code == 204

    asyncio.run(run())


def test_vapid_encryption_and_transport_without_network(monkeypatch):
    pytest.importorskip("pywebpush")
    pem = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    )
    vapid = notifications.VapidTransport(pem, "mailto:fixture@example.test")
    sent = []

    class Transport(httpx.MockTransport):
        def __init__(self, **kwargs):
            super().__init__(self.respond)

        def respond(self, request):
            sent.append(request)
            return httpx.Response(410)

    monkeypatch.setattr(notifications.httpx, "AsyncHTTPTransport", Transport)
    sub = {"endpoint": "https://web.push.apple.com/fixture", "keys": keys()}
    result = asyncio.run(vapid(sub, '{"title":"fixture"}', "stable"))
    assert result == (410, None)
    assert sent[0].headers["authorization"].startswith("vapid ")
    assert sent[0].headers["content-encoding"] == "aes128gcm"
    assert sent[0].headers["topic"] == "stable"
    assert b"fixture" not in sent[0].content


def test_artist_follow_deduplicates_and_preserves_catalog_cadence(tmp_path, monkeypatch):
    path = tmp_path / "dashboard.db"
    DownloadQueue(path).initialize()
    with sqlite3.connect(path) as db:
        artist_follow.initialize(db)
    clock = [1733011200.0]  # 2024-12-01 UTC
    monkeypatch.setattr(artist_follow.time, "time", lambda: clock[0])
    monkeypatch.setattr(artist_follow.provider_limits, "until", lambda _: 0)
    store = artist_follow.ArtistFollow(path)
    notifications.Notifications(path).subscribe(
        {"endpoint": "https://web.push.apple.com/fixture", "keys": keys()}, downloads=False, artists=True,
    )
    store.follow({"id": "1", "name": "Fixture"})

    def album(native, date, barcode=""):
        return {"kind": "album", "artist": "Fixture", "title": "Release", "release_date": date,
                "url": f"https://www.deezer.com/album/{native}", "barcode": barcode}

    items = [album("2", "2024-12-01"), album("3", "2024-11-30")]
    calls = []

    async def catalog(*args):
        calls.append(args[:3])
        return list(items), None

    monkeypatch.setattr(artist_follow.artist_catalog, "artist_part", catalog)

    async def scan():
        await artist_follow.scan_due(artist_follow.ArtistFollow(path), lambda _: True, lambda item: item)

    asyncio.run(scan())
    assert store.feed() == []
    clock[0] += 899
    asyncio.run(scan())
    assert len(calls) == 1
    clock[0] += 1
    items[:0] = [album("4", "2024-12-01", "040"), album("5", "2024-12-01", "040")]
    asyncio.run(scan())
    clock[0] += 900
    asyncio.run(scan())
    assert [item["url"] for item in store.feed()] == ["https://www.deezer.com/album/4"]
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT id FROM notification_events").fetchall() == [("release:deezer:4",)]
    store.unfollow("1")
    assert store.feed() == []
    store.follow({"id": "1", "name": "Fixture"})
    asyncio.run(scan())
    assert store.feed() == []


def test_push_test_scoped_and_worker_survives_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DATABASE_FILE", tmp_path / "test.sqlite")
    DownloadQueue(main.DATABASE_FILE).initialize()
    store = notifications.Notifications(main.DATABASE_FILE)
    monkeypatch.setattr(main, "_push_origin", "https://proxi.test")
    monkeypatch.setattr(main, "_push_transport", object())
    endpoint = "https://web.push.apple.com/test"
    headers = {"origin": main._push_origin}
    data = {"endpoint": endpoint}
    calls = []

    async def transport(subscription, payload, topic):
        calls.append(subscription["endpoint"])
        assert json.loads(payload)["id"].startswith("test:")
        if len(calls) == 1:
            raise RuntimeError("invalid signature")
        return 201, None

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url=main._push_origin) as http:
            path = "/api/notifications/test"
            assert (await http.post(path, json=data)).status_code == 403
            assert (await http.post(path, json=data, headers=headers)).status_code == 404
            for suffix in ("", "2"):
                store.subscribe({"endpoint": endpoint + suffix, "keys": keys()}, False, True)
            assert (await http.post(path, json=data, headers=headers)).status_code == 202
            assert (await http.post(path, json=data, headers=headers)).status_code == 429
            await store.dispatch(transport)
            assert calls == [endpoint]
            assert store.queue_test(endpoint + "2")
            await store.dispatch(transport)
            assert calls == [endpoint, endpoint + "2"]
            with sqlite3.connect(main.DATABASE_FILE) as db:
                assert sorted(db.execute("SELECT attempts,done FROM notification_delivery")) == [(0, 1), (1, 0)]

    asyncio.run(run())


def test_download_retry_notifies_completion_once(tmp_path):
    queue = DownloadQueue(tmp_path / "push.sqlite")
    queue.initialize()
    item = {"id": "test", "status": "queued", "format": "flac", "tracks": {"1": {"phase": "queued"}}}
    queue.submit(item, {}, {}, "request")
    for state in ("partial", "queued", "partial", "queued", "complete"):
        item["status"] = state
        queue.save(item)
    with sqlite3.connect(queue.path) as db:
        assert sorted(db.execute("SELECT id FROM notification_events")) == [
            ("download:test",), ("download:test:partial",)]


def test_apple_download_payload_roundtrip(tmp_path, monkeypatch):
    """Use a real test key pair and decrypt the worker payload without contacting Apple."""
    import base64
    import http_ece

    queue = DownloadQueue(tmp_path / "push.sqlite")
    queue.initialize()
    store = notifications.Notifications(queue.path)
    device = ec.generate_private_key(ec.SECP256R1())
    point = device.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    endpoint = "https://web.push.apple.com/fixture"
    store.subscribe({"endpoint": endpoint, "keys": {
        "auth": notifications.b64(b"x" * 16), "p256dh": notifications.b64(point),
    }}, True, False)
    item = {"id": "test", "status": "queued", "format": "flac", "tracks": {"1": {"phase": "queued"}}}
    queue.submit(item, {}, {}, "request")
    item.update(status="complete", tracks={"1": {"phase": "complete"}})
    queue.save(item)
    requests = []

    class LocalTransport(httpx.MockTransport):
        def __init__(self, **kwargs):
            super().__init__(self.respond)

        def respond(self, request):
            requests.append(request)
            return httpx.Response(201)

    monkeypatch.setattr(notifications.httpx, "AsyncHTTPTransport", LocalTransport)
    vapid = notifications._load_vapid_transport(tmp_path / "private.pem", "mailto:test@example.test")
    asyncio.run(store.dispatch(vapid))
    assert len(requests) == 1
    request = requests[0]
    jwt = request.headers["authorization"].split("t=", 1)[1].split(",")[0]
    claims = json.loads(base64.urlsafe_b64decode(jwt.split(".")[1] + "=="))
    assert claims["aud"] == "https://web.push.apple.com"
    assert 0 < claims["exp"] - notifications.time.time() <= 86400
    payload = json.loads(http_ece.decrypt(request.content, private_key=device, auth_secret=b"x" * 16,
                                          version="aes128gcm"))
    assert payload["id"] == "download:test" and payload["url"] == "/#downloads?job=test"
    assert payload["title"] == "Download completato"
