from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from app.services import audio_publication as publication
from app.services import mornye_service as ms


def identity(number, *, disc=1, title="Track", album="Artists/Fixture/Album"):
    return publication.recording_identity(
        {"number": number, "track_number": number, "disc_number": disc,
         "title": title, "artist": "Fixture"}, album)


def publish_audio(root, source, identities):
    return ms._publish_audio_files(
        source, root / "Artists/Fixture/Album",
        suffix=source[0].suffix, publication=publication.Publication(root),
        identities=dict(zip(source, identities)),
    )


def test_overlapping_publications_share_identity_without_overwriting(tmp_path):
    root = tmp_path / "music"
    album = root / "Artists/Fixture/Album"
    album.mkdir(parents=True)
    (album / "Track.flac").write_bytes(b"existing")
    (album / "Track.lrc").write_text("existing lyrics")
    batch = []
    for group in range(2):
        paths = []
        folder = tmp_path / str(group)
        folder.mkdir()
        for index in range(2):
            path = folder / ("Track.flac" if index == 0 else "Other.flac")
            path.write_bytes(f"{group}:{index}".encode())
            path.with_suffix(".lrc").write_text(f"[00:00.01]<00:00.01>{group}:{index}")
            paths.append(path)
        batch.append(paths)

    barrier = Barrier(2)

    def run(group):
        barrier.wait(timeout=5)
        return publish_audio(root, batch[group], [identity(1), identity(group + 2)])

    with ThreadPoolExecutor(max_workers=2) as executor:
        first, second = executor.map(run, range(2))

    assert first[0] == second[0]
    assert len(set(first + second)) == 3
    assert len(list(album.glob("*.flac"))) == 4
    assert (album / "Track.flac").read_bytes() == b"existing"
    assert (album / "Track.lrc").read_text() == "existing lyrics"
    for path in map(Path, set(first + second)):
        assert path.with_suffix(".lrc").read_text() == "[00:00.01]" + path.read_bytes().decode()

    atmos = tmp_path / "Track.m4a"
    atmos.write_bytes(b"validated Atmos fixture")
    atmos.with_suffix(".lrc").write_text("[00:00.00]Atmos")
    [spatial] = publish_audio(root, [atmos], [identity(1)])
    assert Path(spatial).read_bytes() == b"validated Atmos fixture"
    assert Path(spatial).with_suffix(".lrc").read_text() == "[00:00.00]Atmos"
    assert Path(first[0]).with_suffix(".lrc") != Path(spatial).with_suffix(".lrc")


@pytest.mark.parametrize("interrupt_on", [".flac", ".m4a"])
def test_restart_completes_interrupted_audio_and_lrc_pair(monkeypatch, tmp_path, interrupt_on, device_numbers):
    root = tmp_path / "music"
    device_numbers[root] = 2064
    album = root / "Artists/Fixture/Album"
    source = tmp_path / f"Track{interrupt_on}"
    source.write_bytes(b"validated audio")
    source.with_suffix(".lrc").write_text("[00:00.00]Test")
    install = publication._install

    def stop_between_lyrics_and_audio(src, dst):
        if dst.suffix == interrupt_on:
            raise SystemExit("simulated termination")
        install(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(publication, "_install", stop_between_lyrics_and_audio)
        with pytest.raises(SystemExit, match="simulated termination"):
            publish_audio(root, [source], [identity(1)])

    assert (album / "Track.lrc").exists()
    assert not (album / source.name).exists()
    # The job's temporary download has disappeared, as after a restart.
    source.unlink()
    source.with_suffix(".lrc").unlink()
    device_numbers[root] = 2048
    restarted = publication.Publication(root)
    restarted.recover()
    restarted.recover()
    [restored] = restarted.existing({1: identity(1)}, interrupt_on, album).values()
    assert restored.read_bytes() == b"validated audio"
    assert restored.with_suffix(".lrc").read_text() == "[00:00.00]Test"
    assert not list(album.glob(".proxi-audio-*"))
    assert not restarted.pending.exists()
    device_numbers[root] = 2072
    assert restarted.existing({1: identity(1)}, interrupt_on, album) == {1: restored}
    restored.write_bytes(b"changed")
    assert not restarted.existing({1: identity(1)}, interrupt_on, album)


def test_recording_identity_keeps_disc_and_recording_variants_distinct():
    assert not publication.same_recording(identity(1, disc=1), identity(1, disc=2))
    for title in ("Track (Jam)", "Track (Remix)", "Track feat. A - Live"):
        assert not publication.same_recording(identity(1), identity(1, title=title))
    assert not publication.same_recording(identity(1, title="Track feat. A - Blue Remix"),
                                          identity(1, title="Track feat. A - Red Remix"))


def test_sidecar_is_not_shared_with_an_existing_format_without_lyrics(tmp_path):
    root = tmp_path / "music"
    flac, atmos = tmp_path / "Track.flac", tmp_path / "Track.m4a"
    flac.write_bytes(b"validated FLAC")
    atmos.write_bytes(b"validated Atmos")
    [stereo] = publish_audio(root, [flac], [identity(1)])
    atmos.with_suffix(".lrc").write_text("[00:00.00]Atmos")
    [spatial] = publish_audio(root, [atmos], [identity(1)])
    assert not Path(stereo).with_suffix(".lrc").exists()
    assert Path(spatial).with_suffix(".lrc").is_file()
