from concurrent.futures import ThreadPoolExecutor

import pytest

from app.services.download_queue import DownloadQueue, ReservationConflict


def job(job_id, selection, numbers=(1,)):
    return {"id": job_id, "selection": selection, "format": "flac", "status": "queued",
            "tracks": {str(n): {"phase": "queued"} for n in numbers},
            "logs": ["https://cdn.invalid/?token=secret"], "files": []}


def identities(*numbers):
    return {str(n): dict(title=f"track {n}", artist="artist", variant="", album_variant="",
                         isrc=f"ID{n}", recording="", catalog="", duration=20000,
                         position=["album", 1, n]) for n in numbers}


def test_concurrent_submission_and_reopened_snapshot(tmp_path):
    queue = DownloadQueue(tmp_path / "queue.sqlite")
    queue.initialize()

    def submit(n):
        return queue.submit(job(str(n), "same"), {"track_urls": {1: "https://example.test/1?token=secret&i=9"}},
                            identities(1), str(n))

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(submit, range(16)))
    assert sum(created for _, created in results) == 1
    assert len({item["id"] for item, _ in results}) == 1
    reopened = DownloadQueue(queue.path)
    revision, jobs = reopened.snapshot()
    assert revision == 1
    assert jobs[0]["logs"] == []
    restored, candidate = reopened.get(jobs[0]["id"])
    assert candidate["track_urls"] == {1: "https://example.test/1?i=9"}
    assert restored["status"] == "queued"
    assert b"secret" not in queue.path.read_bytes()


def test_overlap_retry_and_cancellation(tmp_path):
    queue = DownloadQueue(tmp_path / "queue.sqlite")
    queue.initialize()
    first = job("a", "first", (1, 2))
    queue.submit(first, {}, identities(1, 2), "a")
    second = job("b", "second")
    with pytest.raises(ReservationConflict):
        queue.submit(second, {}, identities(1), "b")
    first["status"] = "partial"
    queue.save(first)
    queue.submit(second, {}, identities(1), "b")
    first["status"] = "queued"
    with pytest.raises(ReservationConflict):
        queue.save(first, reserve=True)
    second["status"] = "cancelled"
    queue.save(second)
    queue.save(first, reserve=True)
    assert queue.pending("queued") == ["a"]


def test_space_is_reserved_across_destinations_on_same_device(tmp_path):
    from app.services.download_queue import InsufficientSpace

    queue = DownloadQueue(tmp_path / "queue.sqlite")
    queue.initialize()
    first = {**job("a", "a"), "volume_identity": [111, 1], "reserved_bytes": 60}
    second = {**job("b", "b", (2,)), "volume_identity": [111, 2], "reserved_bytes": 60}
    queue.submit(first, {}, identities(1), "a", free_bytes=100)
    with pytest.raises(InsufficientSpace):
        queue.submit(second, {}, identities(2), "b", free_bytes=100)
    first["status"] = "cancelled"
    queue.save(first)
    assert queue.submit(second, {}, identities(2), "b", free_bytes=100)[1]


def test_removed_job_keeps_verified_publication_evidence(tmp_path):
    from app.services.download_queue import publication_stamp

    queue = DownloadQueue(tmp_path / "queue.sqlite")
    queue.initialize()
    first = job("a", "a")
    queue.submit(first, {}, identities(1), "a")
    saved = tmp_path / "fixture.flac"
    saved.write_bytes(b"fixture")
    first["tracks"]["1"].update(phase="complete", file=str(saved), file_stamp=publication_stamp(saved))
    first["status"] = "complete"
    queue.save(first)
    queue.remove("a")
    assert queue.snapshot()[1] == []
    with pytest.raises(ReservationConflict):
        queue.submit(job("b", "b"), {}, identities(1), "b")
    saved.unlink()
    assert queue.submit(job("b", "b"), {}, identities(1), "b")[1]


def test_reorder_updates_snapshot_and_claim_order_after_restart(tmp_path):
    queue = DownloadQueue(tmp_path / "queue.sqlite")
    queue.initialize()
    for n in range(1, 4):
        queue.submit(job(str(n), str(n), (n,)), {}, identities(n), str(n))
    previous, _ = queue.snapshot()
    assert queue.move("3", -1)
    reopened = DownloadQueue(queue.path)
    assert reopened.pending("queued") == ["1", "3", "2"]
    revision, jobs = reopened.snapshot()
    assert revision == previous + 1
    assert [item["id"] for item in jobs] == ["1", "3", "2"]
    terminal = reopened.get("3")[0]
    terminal["status"] = "downloading"
    reopened.save(terminal)
    assert not reopened.move("3", 1)


def test_preserves_atmos_evidence_by_track_across_reopen(tmp_path):
    queue = DownloadQueue(tmp_path / "queue.sqlite")
    queue.initialize()
    candidate = {"atmos_evidence": {"tracks": {1: {"duration_ms": 240000, "explicit": False}}},
                 "album_edition": {"tracks": {1: {"disc_number": 1, "track_number": 1}}}}
    item = job("atmos", "edition")
    item["format"] = "atmos"
    queue.submit(item, candidate, identities(1), "request")
    assert DownloadQueue(queue.path).get("atmos")[1] == candidate


def test_reopen_releases_legacy_hidden_and_terminal_recordings(tmp_path):
    queue = DownloadQueue(tmp_path / "queue.sqlite")
    queue.initialize()
    queue.submit(job("hidden", "original", (1, 2)), {}, identities(1, 2), "same-request")
    queue.submit(job("partial", "partial", (3,)), {}, identities(3), "partial-request")
    # Legacy rows can be hidden or terminal while their request keys still exist.
    with queue.connect() as db:
        db.execute("UPDATE queue_jobs SET visible=0 WHERE id='hidden'")
        db.execute("UPDATE queue_jobs SET status='partial' WHERE id='partial'")
    reopened = DownloadQueue(queue.path)
    reopened.initialize()
    assert reopened.pending("queued") == []
    assert reopened.get("same-request", by_request=True) is None
    assert reopened.get("partial-request", by_request=True) is None
    new = job("new", "retry", (1, 3))
    assert reopened.submit(new, {}, identities(1, 3), "same-request")[1]
    assert reopened.submit(job("duplicate", "retry", (1, 3)), {}, identities(1, 3), "duplicate")[0]["id"] == "new"
    reopened.remove("new")
    assert reopened.submit(job("resubmit", "retry", (1, 3)), {}, identities(1, 3), "same-request")[1]


def test_retry_subset_reserves_only_selected_tracks(tmp_path):
    queue = DownloadQueue(tmp_path / "queue.sqlite")
    queue.initialize()
    old = job("paused", "old", (1, 2))
    queue.submit(old, {}, identities(1, 2), "old")
    old.update(status="paused", retry_track_numbers=[1])
    queue.save(old)
    assert queue.submit(job("new", "new", (2,)), {}, identities(2), "new")[1]
    with pytest.raises(ReservationConflict) as error:
        queue.submit(job("duplicate", "other"), {}, identities(1), "other")
    assert error.value.conflict["branch"] == "reserved"
    assert error.value.conflict["track_number"] == 1 and error.value.conflict["visible"]


@pytest.mark.parametrize("relative", ["../old-library/01.flac", ".staging/01.flac"])
def test_publication_outside_visible_library_does_not_conflict(tmp_path, relative):
    from app.services.download_queue import publication_stamp

    library = tmp_path / "library"
    library.mkdir()
    queue = DownloadQueue(tmp_path / "queue.sqlite", lambda: [library])
    queue.initialize()
    old = job("old", "old")
    queue.submit(old, {}, identities(1), "old")
    file = (library / relative).resolve()
    file.parent.mkdir(exist_ok=True)
    file.write_bytes(b"fixture")
    old.update(status="complete")
    old["tracks"]["1"].update(phase="complete", file=str(file), file_stamp=publication_stamp(file))
    queue.save(old)
    queue.remove("old")
    assert not queue.published_tracks(identities(1))
    assert queue.submit(job("new", "new"), {}, identities(1), "new")[1]
