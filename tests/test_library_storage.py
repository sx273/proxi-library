from pathlib import Path

import pytest

from app.services.library_intelligence import LibraryIndex
from app.services.library_storage import StorageUnavailable, configured


def test_storage_marker_and_nested_root_offline(tmp_path, monkeypatch):
    music = tmp_path / "music"
    secondary = music / "disk"
    secondary.mkdir(parents=True)
    (secondary / ".proxi-volume-id").write_text("secondary")
    (music / "one.flac").touch()
    (secondary / "two.flac").touch()
    monkeypatch.setenv("PROXI_LIBRARY_STORAGES", '[{"id":"secondary","path":"%s","writable":true}]' % secondary)
    storage = configured(music, "")
    roots = [secondary, music]
    by_root = {item.root: item for item in storage.values()}
    index = LibraryIndex(tmp_path / "index.sqlite", lambda: roots, lambda parts: ("", "", ""),
                         lambda path: ({"title": path.stem, "artist": "Artist"}, "ok"),
                         root_identity=lambda root: by_root[root].snapshot())
    with pytest.raises(ValueError):
        storage["secondary"].destination("../escape")
    index.reconcile()
    assert index.summary()["scanned_files"] == 2

    secondary.rename(tmp_path / "offline")
    secondary.mkdir()
    (secondary / "wrong.flac").touch()
    with pytest.raises(StorageUnavailable):
        storage["secondary"].identity()
    index.reconcile()
    assert index.summary()["scanned_files"] == 2
    with index.connect() as db:
        assert {Path(row[0]).name for row in db.execute("SELECT path FROM files")} == {"one.flac", "two.flac"}
    secondary.rename(tmp_path / "wrong")
    (tmp_path / "offline").rename(secondary)
    index.reconcile()
    assert index.summary()["scanned_files"] == 2


@pytest.fixture
def legacy_storages(tmp_path, monkeypatch, device_numbers):
    import json
    import sqlite3

    from app import main
    from app.services import library_storage

    music, disk = tmp_path / "music", tmp_path / "music2"
    music.mkdir()
    disk.mkdir()
    (disk / ".proxi-volume-id").write_text("proxy-disk")
    monkeypatch.setattr(library_storage, "DEFAULT_MUSIC_MOUNT", music)
    monkeypatch.setattr(library_storage, "mounted", lambda path: path == music)
    monkeypatch.setattr(main, "MUSIC_ROOT", music)
    monkeypatch.setattr(main, "NAVIDROME_MUSIC_ROOT", "")
    monkeypatch.setattr(main, "DATABASE_FILE", tmp_path / "dashboard.sqlite")
    monkeypatch.setenv("PROXI_LIBRARY_STORAGES", json.dumps([{"id": "proxy-disk", "path": str(disk), "writable": True}]))
    with sqlite3.connect(main.DATABASE_FILE) as db:
        db.execute("CREATE TABLE storage_identity (id TEXT PRIMARY KEY, root TEXT NOT NULL, stamp TEXT NOT NULL)")
        db.executemany("INSERT INTO storage_identity VALUES (?,?,?)", [
            ("music", str(music), json.dumps([2056, music.stat().st_ino])),
            ("proxy-disk", str(disk), json.dumps([2064, disk.stat().st_ino])),
        ])
    device_numbers.update({music: 2072, disk: 2048})
    return music, disk


def test_legacy_storage_registry_migrates_across_reboots(legacy_storages, device_numbers):
    import json
    import sqlite3

    from app import main

    music, disk = legacy_storages
    assert {row["id"]: row["online"] for row in main._storage_status()} == {"music": True, "proxy-disk": True}
    with sqlite3.connect(main.DATABASE_FILE) as db:
        stamps = {key: json.loads(stamp) for key, stamp in db.execute("SELECT id, stamp FROM storage_volume_identity")}
        legacy = {key: json.loads(stamp) for key, stamp in db.execute("SELECT id, stamp FROM storage_identity")}
    assert legacy == {"music": [2072, music.stat().st_ino], "proxy-disk": [2048, disk.stat().st_ino]}
    assert stamps == {key: storage.identity() for key, storage in main._storages().items()}
    assert stamps["music"]["marker"] is None
    assert stamps["proxy-disk"]["marker"] == "proxy-disk"
    assert not (music / ".proxi-volume-id").exists()
    device_numbers.update({music: 2048, disk: 2056})
    assert all(row["online"] for row in main._storage_status())
    with sqlite3.connect(main.DATABASE_FILE) as db:
        assert {key: json.loads(stamp) for key, stamp in db.execute("SELECT id, stamp FROM storage_volume_identity")} == stamps
        # The previous version inserts positional columns and compares the serialized stamp.
        from app.services.download_queue import encode
        for key, root in (("music", music), ("proxy-disk", disk)):
            stamp = encode([root.stat().st_dev, root.stat().st_ino])
            db.execute("INSERT OR IGNORE INTO storage_identity VALUES (?,?,?)", (key, str(root), stamp))
            assert db.execute("SELECT root, stamp FROM storage_identity WHERE id=?", (key,)).fetchone() == (str(root), stamp)


@pytest.mark.parametrize("failure", ["missing_marker", "wrong_marker", "inode", "root", "unmounted"])
def test_legacy_registry_rejects_storage_mismatches(legacy_storages, failure, monkeypatch, device_numbers):
    import json
    import sqlite3

    from app import main
    from app.services import library_storage

    music, disk = legacy_storages
    key = "proxy-disk"
    marker = disk / ".proxi-volume-id"
    if failure == "missing_marker":
        marker.unlink()
    elif failure == "wrong_marker":
        marker.write_text("wrong")
    elif failure == "inode":
        disk.rename(disk.with_name("old"))
        disk.mkdir()
        marker.write_text("proxy-disk")
        device_numbers[disk] = 2064
    elif failure == "root":
        moved = disk.rename(disk.with_name("new"))
        monkeypatch.setenv("PROXI_LIBRARY_STORAGES", json.dumps([{"id": key, "path": str(moved), "writable": True}]))
    else:
        key = "music"
        monkeypatch.setattr(library_storage, "mounted", lambda _: False)
    assert not next(row for row in main._storage_status() if row["id"] == key)["online"]
    with sqlite3.connect(main.DATABASE_FILE) as db:
        assert isinstance(json.loads(db.execute("SELECT stamp FROM storage_identity WHERE id=?", (key,)).fetchone()[0]), list)


@pytest.mark.parametrize("status", ["queued", "paused", "downloading"])
def test_persisted_job_validates_after_device_swap(legacy_storages, device_numbers, status):
    from app import main

    _, disk = legacy_storages
    destination = disk / "download"
    destination.mkdir()
    queue = main._download_queue()
    queue.initialize()
    job = {"id": "fixture", "status": status, "format": "flac", "selection": "fixture",
           "tracks": {"1": {"phase": "queued"}}, "track_numbers": [1], "storage": "proxy-disk",
           "destination": str(destination), "volume_identity": [2064, disk.stat().st_ino],
           "directory_identity": [2064, destination.stat().st_ino]}
    queue.submit(job, {}, {}, job["id"])
    restored, _ = main._download_queue().get(job["id"])
    assert main._check_job_storage(restored) == [2048, disk.stat().st_ino]
    assert restored["directory_identity"] == [2048, destination.stat().st_ino]
    assert restored["directory_inode"] == destination.stat().st_ino
    assert restored["volume_identity"] == [2048, disk.stat().st_ino]
    assert restored["volume_key"] == main._storages()["proxy-disk"].identity()
    queue.save(restored)
    device_numbers[disk] = 2056
    with pytest.raises(StorageUnavailable):
        main._check_job_storage(restored)
    with pytest.raises(StorageUnavailable):
        main._storages()["proxy-disk"].create_directory(destination / "new", restored["_mount_fingerprint"])
    assert not (destination / "new").exists()
    again, _ = queue.get(job["id"])
    assert main._check_job_storage(again)[0] == 2056


@pytest.mark.parametrize("failure", ["marker", "root_inode", "directory_inode"])
def test_legacy_job_rejects_mismatches(legacy_storages, failure):
    from app import main

    _, disk = legacy_storages
    destination = disk / "download"
    destination.mkdir()
    job = {"storage": "proxy-disk", "destination": str(destination),
           "volume_identity": [2064, disk.stat().st_ino], "directory_identity": [2064, destination.stat().st_ino]}
    if failure == "marker":
        (disk / ".proxi-volume-id").write_text("wrong")
    elif failure == "root_inode":
        disk.rename(disk.with_name("old"))
        destination.mkdir(parents=True)
        (disk / ".proxi-volume-id").write_text("proxy-disk")
    else:
        destination.rename(destination.with_name("old"))
        destination.mkdir()
    with pytest.raises(StorageUnavailable):
        main._check_job_storage(job)
    assert job["volume_identity"][0] == 2064
    assert "_mount_fingerprint" not in job


def test_index_rebases_legacy_device_without_reading_tags(tmp_path, device_numbers):
    root = tmp_path / "music2"
    root.mkdir()
    (root / ".proxi-volume-id").write_text("proxy-disk")
    (root / "track.flac").touch()
    from app.services.library_storage import Storage

    storage = Storage("proxy-disk", root, True)
    query = {"title": "Track", "artist": "Artist", "isrc": "ITABC2400001", "format": "flac"}
    reads = []
    def read(path):
        reads.append(path)
        return query, "ok"

    def open_index():
        return LibraryIndex(tmp_path / "index.sqlite", lambda: [root], lambda _: ("", "", ""),
                            read, root_identity=lambda _: storage.snapshot())

    device_numbers[root] = 2064
    index = open_index()
    index.reconcile()
    with index.connect(write=True) as db:
        db.execute("DROP TABLE scan_volumes")
    device_numbers[root] = 2048
    index = open_index()
    assert index.match_many([(query, "track")])[0]["status"] == "present"
    index.reconcile()
    assert reads == [root / "track.flac"]
    with index.connect() as db:
        assert tuple(db.execute("SELECT dev,status FROM files").fetchone()) == (2048, "ok")
        assert db.execute("SELECT dev FROM scan_state").fetchone()[0] == 2048
    device_numbers[root] = 2056
    index.reconcile([root / "track.flac"])
    assert reads == [root / "track.flac"]
    root.rename(tmp_path / "old")
    root.mkdir()
    (root / ".proxi-volume-id").write_text("proxy-disk")
    (root / "replacement.flac").touch()
    index.reconcile()
    assert index.summary()["scanned_files"] == 1
    assert index.match_many([(query, "track")])[0]["status"] == "uncertain"
    assert reads == [root / "track.flac"]


def test_queue_reserves_by_verified_current_device(legacy_storages, device_numbers, monkeypatch):
    import json

    from app import main
    from app.services.download_queue import InsufficientSpace

    music, disk = legacy_storages
    nested = disk / "nested"
    nested.mkdir()
    (nested / ".proxi-volume-id").write_text("nested")
    monkeypatch.setenv("PROXI_LIBRARY_STORAGES", json.dumps([
        {"id": "proxy-disk", "path": str(disk), "writable": True},
        {"id": "nested", "path": str(nested), "writable": True},
    ]))
    main._storage_identity(main._storages()["nested"])
    queue = main._download_queue()
    queue.initialize()

    def job(key, root, old_dev):
        return {"id": key, "status": "queued", "format": "flac", "selection": key, "tracks": {},
                "destination": str(root), "storage": key, "volume_identity": [old_dev, root.stat().st_ino],
                "reserved_bytes": 60}

    # Keep one pre-restart snapshot in SQLite and submit against the new enumeration.
    queue.submit(job("proxy-disk", disk, 2064), {}, {}, "first")
    device_numbers.update({disk: 2072, music: 2064})
    with pytest.raises(InsufficientSpace):
        queue.submit(job("nested", nested, 2072), {}, {}, "nested", free_bytes=100)
    assert queue.submit(job("music", music, 2056), {}, {}, "music", free_bytes=100)[1]


def test_queue_publication_evidence_validates_stable_volume(legacy_storages, device_numbers):
    from app import main
    from app.services.audio_publication import recording_identity
    from app.services.download_queue import publication_stamp

    _, disk = legacy_storages
    path = disk / "track.flac"
    path.touch()
    queue = main._download_queue()
    queue.initialize()
    job = {"id": "fixture", "status": "complete", "format": "flac", "selection": "fixture",
           "tracks": {"1": {"phase": "complete", "file": str(path), "file_stamp": [2064, *publication_stamp(path)[1:]]}},
           "storage": "proxy-disk", "destination": str(disk),
           "volume_identity": [2064, disk.stat().st_ino], "directory_identity": [2064, disk.stat().st_ino]}
    identities = {"1": recording_identity({"title": "Track", "artist": "Artist", "number": 1}, "Album")}
    queue.submit(job, {}, identities, "fixture")
    assert len(queue.published_tracks(identities)) == 1
    device_numbers[disk] = 2056
    assert len(queue.published_tracks(identities)) == 1
    (disk / ".proxi-volume-id").write_text("wrong")
    assert queue.published_tracks(identities) == []


def test_create_directory_detects_mount_change_during_operation(legacy_storages, device_numbers, monkeypatch):
    import os

    from app import main

    _, disk = legacy_storages
    storage = main._storages()["proxy-disk"]
    _, runtime = storage.snapshot()
    mkdir = os.mkdir

    def renumber_after_mkdir(path, *args, **kwargs):
        mkdir(path, *args, **kwargs)
        if path == "download":
            device_numbers[disk] = 2056

    monkeypatch.setattr(os, "mkdir", renumber_after_mkdir)
    with pytest.raises(StorageUnavailable):
        storage.create_directory(disk / "download" / "album", runtime)
    assert not (disk / "download" / "album").exists()


def test_concurrent_registry_migration(legacy_storages):
    import asyncio
    import sqlite3
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from app import main

    music, disk = legacy_storages
    job = {"storage": "proxy-disk", "destination": str(disk), "volume_identity": [2064, disk.stat().st_ino]}
    operations = [
        lambda: main._storage_identity(main._storages()["music"])["inode"] == music.stat().st_ino,
        lambda: all(row["online"] for row in asyncio.run(main.library_storage_status())["storages"]),
        lambda: main._library_root_identity(disk)[1][0] == 2048,
        lambda: main._check_job_storage(job.copy())[0] == 2048,
    ] * 4
    start = Barrier(len(operations))

    def run(operation):
        start.wait()
        return operation()

    with ThreadPoolExecutor(max_workers=len(operations)) as pool:
        assert all(pool.map(run, operations))
    with sqlite3.connect(main.DATABASE_FILE) as db:
        assert db.execute("SELECT COUNT(*) FROM storage_volume_identity").fetchone()[0] == 2


@pytest.mark.parametrize("bad_stamp", ["{", "null", "[]", "[2056]", '["2056", 42]', "[true, 42]", "{}", "[2056,null]"])
def test_malformed_stamp_returns_offline(legacy_storages, bad_stamp):
    import asyncio
    import sqlite3

    import httpx

    from app import main

    with sqlite3.connect(main.DATABASE_FILE) as db:
        db.execute("UPDATE storage_identity SET stamp=? WHERE id='music'", (bad_stamp,))

    async def verify():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://fixture") as client:
            response = await client.get("/api/library/storages")
            assert response.status_code == 200
            assert {row["id"]: row["online"] for row in response.json()["storages"]} == {
                "music": False, "proxy-disk": True}
    asyncio.run(verify())


@pytest.mark.parametrize("marker_value", ["music", "wrong"])
def test_external_music_marker_appearing_before_migration_commit(legacy_storages, monkeypatch, marker_value):
    from app import main
    from app.services.library_storage import Storage

    music, _ = legacy_storages
    snapshot = Storage.snapshot
    marker = music / ".proxi-volume-id"

    def snapshot_with_external_marker(storage):
        result = snapshot(storage)
        if storage.root == music and result[0]["marker"] is None:
            marker.write_text(marker_value)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(Storage, "snapshot", snapshot_with_external_marker)
        assert main._storage_status()[0]["online"] == (marker_value == "music")
    assert main._storage_status()[0]["online"] == (marker_value == "music")
    assert marker.read_text() == marker_value
    if marker_value == "music":
        marker.unlink()
        assert not main._storage_status()[0]["online"]


def test_read_only_navidrome_index_rebases_only_its_root(tmp_path, device_numbers, monkeypatch):
    from app import main

    music = tmp_path / "music"
    navidrome = music / "navidrome"
    navidrome.mkdir(parents=True)
    (music / "one.flac").touch()
    (navidrome / "two.flac").touch()
    monkeypatch.setattr(main, "MUSIC_ROOT", music)
    monkeypatch.setattr(main, "NAVIDROME_MUSIC_ROOT", navidrome)
    monkeypatch.setattr(main, "DATABASE_FILE", tmp_path / "dashboard.sqlite")
    monkeypatch.delenv("PROXI_LIBRARY_STORAGES", raising=False)
    reads = []

    def read(path):
        reads.append(path.name)
        return {"title": path.stem, "artist": "Artist"}, "ok"

    index = LibraryIndex(tmp_path / "index.sqlite", main._library_scan_roots, lambda _: ("", "", ""),
                         read, root_identity=main._library_root_identity)
    assert not main._storages()["navidrome"].writable
    device_numbers[music] = 2064
    index.reconcile()
    with index.connect(write=True) as db:
        db.execute("DROP TABLE scan_volumes")
    device_numbers[music] = 2048
    index.reconcile([navidrome / "two.flac"])
    with index.connect() as db:
        assert dict(db.execute("SELECT root,dev FROM files")) == {str(music): 2064, str(navidrome): 2048}
    index.reconcile()
    assert reads == ["two.flac", "one.flac"]
    with index.connect(write=True) as db:
        assert dict(db.execute("SELECT root,dev FROM files")) == {str(music): 2048, str(navidrome): 2048}
        # The rollback scanner replaces the row using the original five columns.
        db.execute("INSERT OR REPLACE INTO scan_state VALUES (?,?,unixepoch(),?,?)",
                   (str(navidrome), 1, 2048, navidrome.stat().st_ino))
    assert index.summary()["scanned_files"] == 2


def test_incomplete_legacy_row_is_offline(legacy_storages):
    import sqlite3

    from app import main

    with sqlite3.connect(main.DATABASE_FILE) as db:
        db.execute("ALTER TABLE storage_identity RENAME TO original")
        db.execute("CREATE TABLE storage_identity (id TEXT PRIMARY KEY, root TEXT, stamp TEXT)")
        db.execute("INSERT INTO storage_identity SELECT id,root,NULL FROM original WHERE id='music'")
    assert not main._storage_status()[0]["online"]

    with sqlite3.connect(main.DATABASE_FILE) as db:
        db.execute("DELETE FROM storage_identity")
        db.execute("INSERT INTO storage_identity SELECT NULL,root,stamp FROM original WHERE id='music'")
    assert not main._storage_status()[0]["online"]


def test_music_volume_rejects_marker_symlink(legacy_storages):
    from app import main

    music, _ = legacy_storages
    target = music / "other"
    target.write_text("music")
    (music / ".proxi-volume-id").symlink_to(target)
    assert not main._storage_status()[0]["online"]
