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
                         root_identity=lambda root: by_root[root].identity())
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
