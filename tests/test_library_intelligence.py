"""Small local fixtures for index, matching and technical format detection."""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.services import library_intelligence as lib


class LibraryIntelligenceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        base = Path(directory.name)
        self.root = base / "music"
        self.root.mkdir()
        self.items = {}
        self.reads = []

        def read(path):
            key = path.read_text()
            self.reads.append(key)
            return self.items[key]

        self.index = lib.LibraryIndex(base / "appdata" / "library.sqlite3", lambda: [self.root],
                                      lambda parts: ("", "", Path(parts[-1]).stem), read)

    def put(self, name, key, **tags):
        self.items[key] = (tags, "ok")
        path = self.root / name
        path.write_text(key)
        return path

    def match(self, **query):
        return self.index.match_many([(query, "track")])[0]

    def test_isrc_joins_formats_without_inventing_atmos(self):
        tags = dict(title="J", artist="Lazza", album="J", isrc="ITUM72000736")
        self.put("a.flac", "one", **tags, duration_seconds=145.121519, format="flac")
        self.put("b.m4a", "two", **tags, duration_seconds=145.152, format="other")
        self.assertEqual(self.match(**tags)["status"], "uncertain")
        self.index.reconcile()
        self.assertEqual(self.match(**tags)["formats"], ["flac", "other"])
        self.assertEqual(self.match(title="J", artist="Lazza", duration_seconds=145.15)["status"], "uncertain")
        self.assertEqual(self.match(title="J", artist="Different")["status"], "absent")
        self.put("b.m4a", "joc", **tags, format="atmos")
        self.index.reconcile([self.root / "b.m4a"])
        self.assertEqual(self.match(**tags)["formats"], ["atmos", "flac"])

    def test_conflicts_edition_and_credits(self):
        release = "6ce79593-0573-4368-8978-f15a6a4edf82"
        self.put("a.flac", "one", title="Don't Go (feat. Guest)", artist="Artist", format="flac",
                 duration_seconds=200, musicbrainz_release_id=release, disc_number=2, track_number=1)
        self.index.reconcile()
        self.assertEqual(self.match(title="Don’t Go", artist="Guest, Artist",
                                    duration_seconds=201)["status"], "present")
        self.assertEqual(self.match(title="Don't Go (Live)", artist="Artist",
                                    duration_seconds=200)["status"], "uncertain")
        self.assertEqual(self.match(title="Don't Go", artist="Artist", musicbrainz_release_id=release,
                                    disc_number=2, track_number=1)["reason"], "edition_position")
        self.assertNotEqual(self.match(title="Don't Go", artist="Artist", musicbrainz_release_id=release,
                                       disc_number=1, track_number=1)["status"], "present")

    def test_explicit_artist_alias_is_bidirectional(self):
        for slot, artist in (("Uno", "tha Supreme"), ("Due", "thasup")):
            self.put(f"{slot}.flac", slot, title=f"Brano {slot}", artist=artist, album_artist=artist,
                     album=f"Disco {slot}", format="flac")
        self.index.reconcile()
        for slot, alias in (("Uno", "THASUP"), ("Due", "Tha Supreme")):
            query = {"title": f"Brano {slot}", "artist": alias, "album_artist": alias, "album": f"Disco {slot}"}
            self.assertEqual(self.match(**query)["status"], "present")
            self.assertNotEqual(self.match(**{**query, "artist": "Supreme"})["status"], "present")
        self.assertIn("tha Supreme", self.index.summary()["artist_names"])

    def test_sparse_catalog_metadata_and_collaborations(self):
        self.put("a.flac", "one", title="Don’t Go (feat. Guest)", artist="Artist", album="An Album",
                 duration_seconds=180, format="flac")
        self.put("b.m4a", "two", title="Bright-Day", artist="Artist, Guest", album="Another Album",
                 duration_seconds=190, format="other")
        self.index.reconcile()
        query = {"title": "Don't Go", "artist": "Artist", "album": "an album"}
        self.assertEqual(self.match(**query)["reason"], "album_metadata")
        self.assertNotEqual(self.match(**{**query, "album": "Other Album"})["status"], "present")
        self.assertNotEqual(self.match(**{**query, "artist": "Another Artist"})["status"], "present")
        self.assertNotEqual(self.match(**{**query, "duration_seconds": 200})["status"], "present")
        self.assertEqual(self.match(title="Bright Day", artist="Artist & Guest", album="Another Album")["status"],
                         "present")

    def test_mornye_explicit_advisory_with_sparse_metadata(self):
        self.put("track.flac", "one", title="Some Song", artist="Artist", album="An Album", format="flac")
        self.index.reconcile()
        query = {"title": "Some Song", "artist": "Artist", "album": "An Album", "is_explicit": True}
        self.assertEqual(self.match(**query)["reason"], "album_metadata")
        self.put("track.flac", "two", title="Some Song (Clean)", artist="Artist", album="An Album", format="flac")
        self.index.reconcile()
        self.assertNotEqual(self.match(**query)["status"], "present")

    def test_sparse_metadata_rejects_versions_and_ambiguous_recordings(self):
        self.put("a.flac", "one", title="Some Song (feat. Guest) [Live]", artist="Artist", album="Record",
                 duration_seconds=180, format="flac")
        self.index.reconcile()
        query = {"title": "Some Song", "artist": "Artist", "album": "Record"}
        self.assertNotEqual(self.match(**query)["status"], "present")
        self.assertEqual(self.match(**{**query, "title": "Some Song [Live]"})["status"], "present")
        self.put("b.flac", "two", **query, duration_seconds=180, format="flac")
        self.put("c.flac", "three", **query, duration_seconds=240, format="flac")
        self.index.reconcile()
        self.assertEqual(self.match(**query)["status"], "uncertain")

    def test_partial_root_keeps_verified_files_and_changes_revision(self):
        query = {"title": "Some Song", "artist": "Artist", "album": "Album"}
        self.put("a.flac", "one", **query, format="flac")
        inaccessible = self.root / "subdirectory"
        inaccessible.mkdir()
        (inaccessible / "b.flac").write_text("two")
        self.items["two"] = ({"title": "Another Song", "artist": "Artist", "album": "Album"}, "ok")
        self.index.reconcile()
        revision = self.index.revision

        def partial_walk(root, onerror, followlinks):
            yield str(root), ["subdirectory"], ["a.flac"]
            onerror(PermissionError("subdirectory"))

        with patch.object(lib.os, "walk", partial_walk):
            self.index.reconcile()
        self.assertNotEqual(revision, self.index.revision)
        self.assertEqual(self.match(**query)["status"], "present")
        self.assertEqual(self.match(**{**query, "title": "Another Song"})["status"], "uncertain")

    def test_progress_uses_one_walk_and_actual_files(self):
        for number in range(130):
            self.put(f"{number}.flac", str(number), title=f"Track {number}", artist="Artist")
        snapshots = []
        reader = self.index.reader

        def read(path):
            snapshots.append(self.index.scan_progress.copy())
            return reader(path)

        self.index.reader = read
        walk = lib.os.walk

        def enumerate_files(*args, **kwargs):
            self.assertEqual(self.index.scan_progress["state"], "enumerating")
            self.assertNotIn("total", self.index.scan_progress)
            return walk(*args, **kwargs)

        with patch.object(lib.os, "walk", side_effect=enumerate_files) as walked:
            self.index.reconcile()
            self.assertEqual(walked.call_count, 1)
        self.assertEqual(len(snapshots), 130)
        self.assertEqual({state["total"] for state in snapshots}, {130})
        self.assertEqual({state["processed"] for state in snapshots}, set(range(130)))
        self.assertEqual(self.index.progress_status(), {"state": "idle"})

    def test_restart_reuses_tags_and_requests_do_not_walk(self):
        self.put("track.flac", "one", title="Some Song", artist="Artist", album="Record")
        self.index.reconcile()
        query = {"title": "Some Song", "artist": "Artist", "album": "Record"}
        restarted = lib.LibraryIndex(self.index.path, self.index.roots, self.index.path_hints, self.index.reader)
        with patch.object(lib.os, "walk", side_effect=AssertionError("interactive scan")):
            self.assertEqual(restarted.match_many([(query, "track")])[0]["status"], "present")
            self.assertEqual(restarted.summary()["scanned_files"], 1)
            self.assertEqual(restarted.progress_status(), {"state": "idle"})
        restarted.reconcile()
        self.assertEqual(self.reads, ["one"])
        self.assertEqual(restarted.match_many([(query, "track")])[0]["status"], "present")

    def test_incremental_rename_removal_and_unavailable_root(self):
        path = self.put("old.flac", "one", title="Some Song", artist="Artist",
                        duration_seconds=123, format="flac")
        query = dict(title="Some Song", artist="Artist", duration_seconds=123)
        self.index.reconcile()
        self.index.reconcile()
        path.rename(self.root / "new.flac")
        self.index.reconcile()
        self.assertEqual(self.reads, ["one"])
        self.assertEqual(self.index.summary()["scanned_files"], 1)
        off = self.root.with_name("off")
        self.root.rename(off)
        self.index.reconcile()
        self.assertEqual(self.match(**query)["status"], "uncertain")
        self.assertEqual(self.index.progress_status(), {"state": "error"})
        self.assertEqual(self.index.summary()["scanned_files"], 1)
        off.rename(self.root)
        (self.root / "new.flac").unlink()
        self.index.reconcile()
        self.assertEqual(self.match(**query)["status"], "absent")
        self.assertEqual(self.index.summary()["scanned_files"], 0)

    def test_shared_library_separate_appdata(self):
        path = self.put("track.flac", "one", title="Some Song", artist="Artist",
                        duration_seconds=123, format="flac")
        other = lib.LibraryIndex(self.root.parent / "other" / "library.sqlite3", self.index.roots,
                                 self.index.path_hints, self.index.reader)
        self.index.reconcile()
        other.reconcile()
        query = {"title": "Some Song", "artist": "Artist", "duration_seconds": 123}
        path.unlink()
        self.index.reconcile()
        self.assertEqual(self.match(**query)["status"], "absent")
        self.assertEqual(other.match_many([(query, "track")])[0]["status"], "present")
        other.reconcile()
        self.assertEqual(other.match_many([(query, "track")])[0]["status"], "absent")

    def test_interrupted_scan_preserves_rows(self):
        self.put("track.flac", "one", title="Some Song", artist="Artist", format="flac")
        self.index.reconcile()
        (self.root / "track.flac").unlink()
        self.index.stop.set()
        self.index.reconcile()
        self.assertEqual(self.index.summary()["scanned_files"], 1)
        self.index.stop.clear()
        self.index.reconcile()
        self.assertEqual(self.index.summary()["scanned_files"], 0)

    def test_corrupted_changed_file_replaces_old_evidence(self):
        path = self.put("track.flac", "one", title="Some Song", artist="Artist",
                        duration_seconds=123, format="flac")
        self.index.reconcile()
        path.write_text("corrupt")
        self.index.reconcile([path])
        self.assertNotEqual(self.match(title="Some Song", artist="Artist", duration_seconds=123)["status"],
                            "present")

    def test_album_denominator_and_mixed_formats(self):
        tracks = [{"disc": 1, "track": 1, "ownership": lib.ownership("present", ["flac"])},
                  {"disc": 2, "track": 1, "ownership": lib.ownership("absent")}]
        result = lib.album_coverage(tracks, True)
        self.assertEqual((result["status"], result["present"], result["total"]), ("partial", 1, 2))
        tracks[1]["ownership"] = lib.ownership("present", ["atmos"])
        result = lib.album_coverage(tracks, True)
        self.assertEqual((result["status"], result["formats"]), ("complete", []))
        self.assertIsNone(lib.album_coverage(tracks, False)["total"])
        for track in tracks:
            track["recording"] = "same-isrc"
        self.assertEqual(lib.album_coverage(tracks, True)["present"], 1)
        tracks[1]["disc"] = 1
        self.assertNotEqual(lib.album_coverage(tracks, True)["status"], "complete")

    def test_eac3_requires_technical_joc(self):
        audio = SimpleNamespace(tags={"©nam": ["J"], "----:com.apple.iTunes:ISRC": [b"ITUM72000736"]},
                                info=SimpleNamespace(codec="ec-3", channels=6, length=145.152))
        fake_mutagen = SimpleNamespace(File=lambda _: audio, MutagenError=Exception)
        ffprobe = {"streams": [{"codec_name": "eac3", "channels": 6, "profile": "E-AC-3"}]}
        with patch.dict(sys.modules, {"mutagen": fake_mutagen}):
            for profile, expected in (("Dolby Digital Plus", "other"), ("E-AC-3 JOC", "atmos")):
                media = {"media": {"track": [{"@type": "Audio", "Format_Profile": profile}]}}
                with patch.object(lib, "probe", side_effect=[ffprobe, media]):
                    item, status = lib.inspect_audio(self.root / "fixture.m4a")
                    self.assertEqual((item["format"], item["isrc"], status), (expected, "ITUM72000736", "ok"))

    def test_album_url_is_not_a_track_id(self):
        url = "https://music.apple.com/it/album/j/1234"
        self.assertEqual(lib.reference(url, "track"), "")
        self.assertEqual(lib.reference(url + "?i=5678", "track"), "apple:track:5678")


if __name__ == "__main__":
    unittest.main()
