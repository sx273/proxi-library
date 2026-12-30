import copy
import os
import shutil
import subprocess

import mutagen
import pytest

from app.services import album_tags, repair_album_tags
from app.services.library_intelligence import LibraryIndex
from app.services.library_storage import Storage


ALBUM = "SILK ROAD"
ARTIST = "Fixture Artist"
ISRC = ["ITABC2400001", "ITABC2400002"]
MBID = "9a84c0d0-26ff-4214-b785-c7621eae87d3"


def candidate(provider="spotify", *, barcode="0123456789012", year="2024", discs=(1, 1)):
    native = {"spotify": "https://open.spotify.com/album/1xcWRxlgPGOEhzSeDUB0pS",
              "apple": "https://music.apple.com/it/album/silk-road/1234"}[provider]
    tracks = [{"number": n, "title": title, "isrc": ISRC[n-1], "url": f"https://example.test/{n}",
               "artist": "Fixture Artist feat. Guest" if n == 2 else ARTIST}
              for n, title in enumerate(("SILK ROAD", "PASSI"), 1)]
    return {"kind": "album", "item": {"album_url": native}, "complete_tracklist": True,
            "preview": {"album": ALBUM, "artist": ARTIST, "tracks": tracks},
            "album_edition": {"tags": album_tags.edition_fields(
                [{"upc": barcode, "release_date": year, "mbid_album": MBID,
                  "album_type": "album", "album_sort": "Silk Road"}], album=ALBUM, artist=ARTIST),
                "tracks": {1: {"disc_number": discs[0], "track_number": 1},
                           2: {"disc_number": discs[1], "track_number": 2 if discs[0] == discs[1] else 1}}}}


def make_index(tmp_path, root):
    return LibraryIndex(tmp_path / "index.sqlite", lambda: [root], lambda _: ("", "", ""))


def test_canonical_edition_persists_without_mutating_sources(tmp_path):
    root = tmp_path / "music"
    root.mkdir()
    original = candidate()
    preserved = copy.deepcopy(original)
    canonical = album_tags.canonical_edition(make_index(tmp_path, root), original)
    assert original == preserved
    assert canonical["tags"]["MUSICBRAINZ_ALBUMID"] == ""
    other = candidate("apple")
    other["album_edition"]["tags"].update(ALBUM="Silk Road", ALBUMSORT="SILK ROAD")
    assert album_tags.canonical_edition(make_index(tmp_path, root), other)["tags"] == canonical["tags"]
    individual = {"kind": "track", "item": {"album_url": other["item"]["album_url"]},
                  "preview": {"album": ALBUM, "artist": "Fixture Artist feat. Guest",
                              "tracks": [other["preview"]["tracks"][1]]}}
    assert album_tags.canonical_edition(make_index(tmp_path, root), individual)["tags"] == canonical["tags"]
    different = candidate("apple", barcode="0123456789013", year="2025", discs=(1, 2))
    assert album_tags.canonical_edition(make_index(tmp_path, root), different)["tags"]["DATE"] == "2025"
    assert album_tags.canonical_edition(make_index(tmp_path, root), original)["tags"] == canonical["tags"]


@pytest.mark.parametrize("suffix,codec", [(".flac", "flac"), (".m4a", "eac3")])
def test_repair_dry_run_atomic_and_idempotent(tmp_path, suffix, codec, device_numbers):
    root = tmp_path / "music"
    device_numbers[root] = 2064
    folder = root / ALBUM
    folder.mkdir(parents=True)
    storage = Storage("fixture", root, True, False)
    index = make_index(tmp_path, root)
    album_tags.canonical_edition(index, candidate())
    paths = []
    for track, title in enumerate(("SILK ROAD", "PASSI"), 1):
        path = folder / f"{track}{suffix}"
        container = "flac" if suffix == ".flac" else "mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=5.1",
                        "-t", "0.12", "-c:a", codec, "-f", container, str(path)], check=True)
        audio = mutagen.File(path)
        fields = {"ALBUM": ALBUM, "ALBUMARTIST": ARTIST if track == 1 else ARTIST + " feat. Guest",
                  "DATE": "2024" if track == 1 else "2025", "MUSICBRAINZ_ALBUMID": MBID if track == 1 else ""}
        album_tags.apply_album_tags(audio, fields, {"track_number": track, "disc_number": 1})
        if suffix == ".flac":
            audio["title"], audio["artist"], audio["isrc"] = [title], [ARTIST], [ISRC[track-1]]
            audio["lyrics"] = ["Fixture lyrics"]
        else:
            audio["©nam"], audio["©ART"], audio["©lyr"] = [title], [ARTIST], ["Fixture lyrics"]
            audio["----:com.apple.iTunes:ISRC"] = [ISRC[track-1].encode()]
        audio.save()
        path.with_suffix(".lrc").write_text("[00:00.01]Fixture")
        paths.append(path)
    index.reconcile()
    storages = {storage.id: storage}
    before = [repair_album_tags._audio_identity(path) for path in paths]
    hashes = [repair_album_tags._digest(path) for path in paths]
    report = repair_album_tags.dry_run(index, storages, folder)
    assert len(report["files"]) == 2 and not report["excluded"]
    assert [repair_album_tags._digest(path) for path in paths] == hashes
    device_numbers[root] = 2048
    assert repair_album_tags.dry_run(index, storages, folder)["files"] == report["files"]
    path = paths[0]
    saved = path.rename(folder / "original")
    shutil.copy2(saved, path)
    with pytest.raises(ValueError, match="file è cambiato"):
        repair_album_tags.apply(index, storages, report)
    saved.replace(path)
    state = path.stat()
    os.utime(path, ns=(state.st_atime_ns, state.st_mtime_ns + 1000000000))
    with pytest.raises(ValueError, match="file è cambiato"):
        repair_album_tags.apply(index, storages, report)
    original_bytes = path.read_bytes()
    path.write_bytes(original_bytes + b"x")
    os.utime(path, ns=(state.st_atime_ns, state.st_mtime_ns))
    with pytest.raises(ValueError, match="file è cambiato"):
        repair_album_tags.apply(index, storages, report)
    path.write_bytes(original_bytes)
    os.utime(path, ns=(state.st_atime_ns, state.st_mtime_ns))
    stale = copy.deepcopy(report)
    stale["files"][0]["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="file è cambiato"):
        repair_album_tags.apply(index, storages, stale)
    assert [repair_album_tags._digest(path) for path in paths] == hashes
    if suffix == ".flac":
        report["volume"] = [2064, root.stat().st_ino]
        for entry in report["files"]:
            del entry["stamp"]
    assert repair_album_tags.apply(index, storages, report) == 2
    device_numbers[root] = 2072
    assert repair_album_tags.apply(index, storages, report) == 0
    assert repair_album_tags.dry_run(index, storages, folder)["files"] == []
    assert [repair_album_tags._audio_identity(path) for path in paths] == before
    for path in paths:
        assert path.with_suffix(".lrc").read_text() == "[00:00.01]Fixture"
        assert not any("MusicBrainz Album Id" in key or key.casefold() == "musicbrainz_albumid"
                       for key in mutagen.File(path).tags.keys())
    assert sorted(repair_album_tags._digest(path) for path in
                  (root / ".proxi-album-repair").rglob("*.original")) == sorted(hashes)


@pytest.mark.parametrize("suffix,codec,keys", [
    (".flac", "flac", ("artist", "albumartist", "title")),
    (".m4a", "eac3", ("©ART", "aART", "©nam")),
])
def test_artist_alias_repairs_existing_files_and_normalizes_new_tags(tmp_path, suffix, codec, keys):
    from app.services.mornye_service import _prepare_audio_tags

    root = tmp_path / "music"
    root.mkdir()
    storage = Storage("fixture", root, True, False)
    path = root / ("Track" + suffix)
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=5.1",
                    "-t", "0.12", "-c:a", codec, "-f", "flac" if suffix == ".flac" else "mp4", str(path)], check=True)
    old = ["tha Supreme, Guest", "tha Supreme", "Track (feat. tha Supreme)"]
    expected = ["thasup, Guest", "thasup", "Track (feat. thasup)"]
    audio = mutagen.File(path)
    for key, value in zip(keys, old):
        audio[key] = [value]
    audio.save()
    tags = _prepare_audio_tags(path, strict=True)
    assert [tags[key][0] for key in keys] == expected
    index = make_index(tmp_path, root)
    index.reconcile()
    storages = {storage.id: storage}
    original_audio = repair_album_tags._audio_identity(path)
    report = repair_album_tags.dry_run(index, storages, root, artist_aliases=True)
    assert len(report["files"]) == 1
    assert [mutagen.File(path)[key][0] for key in keys] == old
    assert repair_album_tags.apply(index, storages, report) == 1
    assert [mutagen.File(path)[key][0] for key in keys] == expected
    assert repair_album_tags._audio_identity(path) == original_audio
    assert repair_album_tags.apply(index, storages, report) == 0
    assert repair_album_tags.dry_run(index, storages, root, artist_aliases=True)["files"] == []
    from app.services.audio_publication import recording_identity, same_recording
    query = {"title": "Track", "number": 1}
    old_id = recording_identity({**query, "artist": "tha Supreme"}, "Artists/tha Supreme/Album")
    new_id = recording_identity({**query, "artist": "thasup"}, "Artists/thasup/Album")
    assert same_recording(old_id, new_id)
    assert same_recording(new_id, old_id)
