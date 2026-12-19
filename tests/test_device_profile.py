import asyncio
import json
import sqlite3
from types import SimpleNamespace

import httpx
import pytest

from app import main
from app.services.download_queue import DownloadQueue


@pytest.mark.parametrize("with_name", [False, True])
def test_requester_snapshot_legacy_database_and_push(tmp_path, monkeypatch, with_name):
    db_path = tmp_path / "dashboard.db"
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    monkeypatch.setattr(main, "DATABASE_FILE", db_path)
    with sqlite3.connect(db_path) as db:
        db.execute("""CREATE TABLE downloads (
            id TEXT PRIMARY KEY, title TEXT NOT NULL, artist TEXT NOT NULL, album TEXT NOT NULL,
            kind TEXT NOT NULL, service TEXT NOT NULL, files TEXT NOT NULL, created_at INTEGER NOT NULL
        )""")
        db.execute("INSERT INTO downloads VALUES ('legacy','Album','Artist','','album','amazon','[]',1)")
    main._ensure_storage()
    main._ensure_storage()
    queue = DownloadQueue(db_path)
    queue.initialize()
    candidate = {"service": "amazon", "kind": "track", "item": {},
                 "preview": {"title": "Track", "artist": "Artist", "album": "Album",
                             "tracks": [{"number": 1, "available": True, "title": "Track"}]}}
    monkeypatch.setattr(main, "_candidates", {"fixture": candidate})
    monkeypatch.setattr(main, "_prune_candidates", lambda: None)
    monkeypatch.setattr(main, "_browser_status", lambda: {})
    monkeypatch.setattr(main, "_track_ownership", lambda rows: [{"ownership": {"status": "missing"}} for _ in rows])
    monkeypatch.setattr(main, "_storage_destination",
                        lambda *_: (SimpleNamespace(id="music", free=lambda: 10**12), tmp_path, (1, 2)))

    async def no_artwork(*_):
        return ""

    monkeypatch.setattr(main, "_candidate_artwork", no_artwork)
    name = "<Marta>" if with_name else ""
    identity = {"name": name, "deviceId": "00000000-0000-4000-8000-000000000001"}
    request = {"track_numbers": [1], "requester": identity} if with_name else {"track_numbers": [1]}

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://fixture") as client:
            url = "/api/candidates/fixture/download"
            invalid = {"requester": {**identity, "name": "a" * 65}}
            assert (await client.post(url, json=invalid)).status_code == 422
            response = await client.post(url, json=request)
            assert response.status_code == 202, response.text
            state = response.json()
            assert state["job"].get("requester_name") == (name or None)
            assert "requester" not in state["job"]
            later = await client.post(url, json={**request, "requester": {**identity, "name": "Nuovo nome"}})
            assert later.json()["id"] == state["id"]
            reopened = DownloadQueue(db_path)
            job, _ = reopened.get(state["id"])
            assert job.get("requester") == (identity if with_name else None)
            job.update(status="complete")
            job["tracks"]["1"]["phase"] = "complete"
            reopened.save(job)
            main._save_download("Track", "Artist", "Album", "track", "amazon", [], "", job["id"], job.get("requester"))
            main._save_download("Track", "Artist", "Album", "track", "amazon", [], "", job["id"],
                                {**identity, "name": "Nuovo nome"})
            recent = {row["id"]: row for row in (await client.get("/api/recent")).json()["downloads"]}
            assert recent["legacy"]["requester_name"] is None
            assert recent[job["id"]]["requester_name"] == (name or None)
            with sqlite3.connect(db_path) as db:
                saved = db.execute("SELECT requester_device_id FROM downloads WHERE id=?", (job["id"],)).fetchone()
                assert saved == (identity["deviceId"] if with_name else None,)
                payload = json.loads(db.execute("SELECT payload FROM notification_events").fetchone()[0])
            assert ("Scaricato da <Marta>" in payload["body"]) is with_name
            assert payload["url"] == f"/#downloads?job={job['id']}"

    asyncio.run(run())
