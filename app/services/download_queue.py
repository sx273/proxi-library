"""SQLite queue and recording reservations for a single dashboard runtime."""

import json
import re
import sqlite3
import stat
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from app.services.audio_publication import same_recording
from app.services import library_intelligence, notifications
from app.services.library_storage import StorageUnavailable

ACTIVE = {"queued", "downloading", "cancelling", "paused"}


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def public_metadata(value):
    """Persist public edition metadata without signed media URLs or credentials."""
    if isinstance(value, dict):
        return {
            str(key): public_metadata(item) for key, item in value.items()
            if isinstance(key, (int, str)) and not re.search(
                r"cookie|token|session|secret|password|credential|authorization|headers|signature",
                str(key), re.I,
            )
        }
    if isinstance(value, (tuple, list, set)):
        return [public_metadata(item) for item in value]
    if isinstance(value, str) and value.startswith(("https://", "http://")):
        url = urlsplit(value)
        if url.username or url.password:
            return ""
        query = urlencode([
            (key, item) for key, item in parse_qsl(url.query)
            if key.lower() in {"i", "trackasin", "trackid", "albumid", "id"}
            and re.fullmatch(r"[a-zA-Z0-9_-]{1,40}", item)
        ])
        return urlunsplit((url.scheme, url.netloc, url.path, query, ""))
    return value


def publication_stamp(path):
    # Keep the original format readable by older versions.
    info = Path(path).stat()
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


def file_stamp_matches(path, saved, *, device=None):
    try:
        if path.resolve(strict=True) != path:
            return False
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or (device is not None and info.st_dev != device):
            return False
        if isinstance(saved, list) and all(type(value) is int for value in saved):
            return saved[-3:] == [info.st_ino, info.st_size, info.st_mtime_ns] and len(saved) in (3, 4)
        return False
    except (OSError, RuntimeError):
        return False


def published_file_is_present(track, device=None):
    return bool(track.get("file") and file_stamp_matches(Path(track["file"]), track.get("file_stamp"), device=device))


class DownloadQueue:
    def __init__(self, path, publication_roots=None, *, storage_check=None):
        self.path = path
        self.publication_roots = publication_roots
        self.storage_check = storage_check

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS queue_jobs (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL,
                    status TEXT NOT NULL, snapshot TEXT NOT NULL, visible INTEGER NOT NULL DEFAULT 1,
                    candidate TEXT NOT NULL, identities TEXT NOT NULL, format TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS queue_requests (
                    key TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES queue_jobs(id)
                );
                CREATE INDEX IF NOT EXISTS queue_status ON queue_jobs(status, seq);
                CREATE TABLE IF NOT EXISTS queue_revision (revision INTEGER NOT NULL);
                INSERT INTO queue_revision SELECT 0 WHERE NOT EXISTS (SELECT 1 FROM queue_revision);
            """)

            db.execute("""DELETE FROM queue_requests WHERE NOT EXISTS (
                SELECT 1 FROM queue_jobs WHERE id=queue_requests.job_id AND visible=1
                AND status IN ('queued', 'downloading', 'paused', 'cancelling'))""")
            notifications.initialize(db)
            if "queue_order" not in {row[1] for row in db.execute("PRAGMA table_info(queue_jobs)")}:
                db.execute("ALTER TABLE queue_jobs ADD COLUMN queue_order INTEGER")

    def connect(self):
        return sqlite3.connect(self.path, timeout=5)

    @staticmethod
    def _snapshot(job):
        fields = {key: value for key, value in job.items() if not key.startswith("_")}
        # Provider exception text and live logs can contain signed URLs.
        fields["logs"] = []
        if "artwork_url" in fields:
            fields["artwork_url"] = public_metadata(fields["artwork_url"])
        for field in ("manual_verification_requested", "verification_request_id", "browser_error"):
            fields.pop(field, None)
        if fields.get("error"):
            fields["error"] = "Download non completato."
        return encode(fields)

    def get(self, job_id, *, by_request=False):
        with closing(self.connect()) as db:
            if by_request:
                job_id = self._request_job(db, job_id)
            row = db.execute("SELECT snapshot, candidate FROM queue_jobs WHERE id=? AND visible=1", (job_id,)).fetchone()
            if by_request and row and json.loads(row[0])["status"] not in ACTIVE:
                return None
        if row:
            job, candidate = map(json.loads, row)
            if "track_urls" in candidate:
                candidate["track_urls"] = {int(key): url for key, url in candidate["track_urls"].items()}
            if edition := candidate.get("album_edition"):
                edition["tracks"] = {int(key): value for key, value in edition["tracks"].items()}
            evidence = candidate.get("atmos_evidence") or {}
            if isinstance(evidence.get("tracks"), dict):
                evidence["tracks"] = {int(k): v for k, v in evidence["tracks"].items() if k.isdecimal()}
            return job, candidate

    def revision(self):
        with closing(self.connect()) as db:
            return db.execute("SELECT revision FROM queue_revision").fetchone()[0]

    def snapshot(self):
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            revision = db.execute("SELECT revision FROM queue_revision").fetchone()[0]
            jobs = [json.loads(row[0]) for row in db.execute("SELECT snapshot FROM queue_jobs WHERE visible=1 ORDER BY COALESCE(queue_order, seq), seq")]
        return revision, jobs

    def due_pauses(self, now):
        with closing(self.connect()) as db:
            return [json.loads(row[0]) for row in db.execute(
                "SELECT snapshot FROM queue_jobs WHERE visible=1 AND status='paused' "
                "AND json_extract(snapshot, '$.resume_at') <= ?", (now,))]

    def pending(self, *statuses):
        marks = ",".join("?" for _ in statuses)
        with closing(self.connect()) as db:
            return [row[0] for row in db.execute(
                f"SELECT id FROM queue_jobs WHERE visible=1 AND status IN ({marks}) ORDER BY COALESCE(queue_order, seq), seq", statuses
            )]

    @staticmethod
    def _request_job(db, key):
        row = db.execute("SELECT job_id FROM queue_requests WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def _matches(self, db, identities, *, job=None, publications_only=False):
        if not identities:
            return
        roots = self.publication_roots() if self.publication_roots is not None else None
        query = "SELECT id, status, snapshot, identities, visible, format FROM queue_jobs"
        params = ()
        if job is not None:
            query += " WHERE format=? AND id<>?"
            params = (job["format"], job["id"])
        for job_id, status, snapshot, previous, visible, audio_format in db.execute(query, params):
            other = json.loads(snapshot)
            retry_numbers = other.get("retry_track_numbers")
            device = None
            for number, identity in json.loads(previous).items():
                track = other["tracks"].get(number, {})
                phase = track.get("phase")
                reserved = (not publications_only and visible and status in ACTIVE
                            and phase not in {None, "owned", "complete"}
                            and (retry_numbers is None or int(number) in retry_numbers))
                if not reserved and phase != "complete":
                    continue
                selected = [int(n) for n, value in identities.items() if same_recording(identity, value)]
                if not selected:
                    continue
                path = None
                if not reserved:
                    if self.storage_check is not None and "storage" in other:
                        if device is None:
                            try:
                                device = self.storage_check(other, db=db)[0]
                            except StorageUnavailable:
                                device = False
                        if (device is False or not track.get("file")
                                or not Path(track["file"]).is_relative_to(other["destination"])):
                            continue
                    if not published_file_is_present(track, device):
                        continue
                    file = Path(track["file"])
                    if roots is not None:
                        try:
                            resolved = file.resolve(strict=True)
                        except (OSError, RuntimeError):
                            continue
                        root = next((root for root in roots if resolved.is_relative_to(root)), None)
                        if root is None:
                            continue
                        relative = resolved.relative_to(root)
                        if (resolved.suffix.lower() not in library_intelligence.EXTENSIONS
                                or any(part.startswith(".") or part in library_intelligence.SKIP
                                       for part in relative.parts)):
                            continue
                        path = str(Path("library") / relative)
                    else:
                        path = file.name
                yield other, {"job_id": job_id, "status": status, "visible": bool(visible),
                              "track_number": int(number), "track_title": track.get("title") or identity["title"],
                              "selected_numbers": selected, "branch": "reserved" if reserved else "published",
                              "format": audio_format, **({"file_path": path} if path else {})}

    def published_tracks(self, identities):
        with closing(self.connect()) as db, db:
            if identities and self.storage_check is not None:
                # The volume check may update a rollback stamp. Acquire the write
                # reservation before the cursor over job snapshots is opened.
                db.execute("BEGIN IMMEDIATE")
            return [match for _, match in self._matches(db, identities, publications_only=True)]

    def submit(self, job, candidate, identities, request_key, free_bytes=None):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT snapshot FROM queue_jobs WHERE id=? AND visible=1 "
                             "AND status IN ('queued','downloading','paused','cancelling')", (self._request_job(db, request_key),)).fetchone()
            if row:
                return json.loads(row[0]), False
            db.execute("DELETE FROM queue_requests WHERE key=?", (request_key,))
            for other, conflict in self._matches(db, identities, job=job):
                if conflict["branch"] == "reserved" and other.get("selection") == job["selection"]:
                    db.execute("INSERT INTO queue_requests VALUES (?,?)", (request_key, other["id"]))
                    return other, False
                raise ReservationConflict(conflict)
            if free_bytes is not None:
                self._reserve_space(db, job, free_bytes)
            db.execute("INSERT INTO queue_jobs(id, status, snapshot, candidate, identities, format)"
                       " VALUES (?,?,?,?,?,?)", (
                           job["id"], job["status"], self._snapshot(job),
                           encode(public_metadata(candidate)), encode(identities), job["format"],
                       ))
            db.execute("INSERT INTO queue_requests VALUES (?,?)", (request_key, job["id"]))
            db.execute("UPDATE queue_revision SET revision=revision+1")
            return job, True

    def _reservation_device(self, db, job):
        if self.storage_check is not None:
            return self.storage_check(job, db=db)[0]
        destination = Path(job["destination"])
        for path in (destination, *destination.parents):
            try:
                return path.stat().st_dev
            except FileNotFoundError:
                continue
        raise StorageUnavailable("Destinazione non disponibile.")

    def _reserve_space(self, db, job, free_bytes):
        device = self._reservation_device(db, job)
        allocated = 0
        for (snapshot,) in db.execute(
            """SELECT snapshot FROM queue_jobs WHERE visible=1
               AND status IN ('queued', 'downloading', 'cancelling')
               AND id <> ? AND json_extract(snapshot, '$.reserved_bytes') > 0""", (job["id"],),
        ):
            other = json.loads(snapshot)
            try:
                if self._reservation_device(db, other) == device:
                    allocated += other["reserved_bytes"]
            except OSError:
                continue
        if allocated + job["reserved_bytes"] > free_bytes:
            raise InsufficientSpace

    def save(self, job, *, reserve=False, free_bytes=None):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if reserve:
                row = db.execute("SELECT identities FROM queue_jobs WHERE id=?", (job["id"],)).fetchone()
                if row:
                    retry_numbers = job.get("retry_track_numbers")
                    identities = {n: identity for n, identity in json.loads(row[0]).items()
                                  if job["tracks"][n]["phase"] not in {"owned", "complete"}
                                  and (retry_numbers is None or int(n) in retry_numbers)}
                    match = next(self._matches(db, identities, job=job), None)
                    if match:
                        raise ReservationConflict(match[1])
            if free_bytes is not None:
                self._reserve_space(db, job, free_bytes)
            snapshot = self._snapshot(job)
            cursor = db.execute("UPDATE queue_jobs SET status=?, snapshot=? WHERE id=? AND visible=1 AND snapshot<>?",
                                (job["status"], snapshot, job["id"], snapshot))
            if cursor.rowcount:
                if job["status"] not in ACTIVE:
                    db.execute("DELETE FROM queue_requests WHERE job_id=?", (job["id"],))
                notifications.download_finished(db, job)
                db.execute("UPDATE queue_revision SET revision=revision+1")

    def move(self, job_id, direction):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                "SELECT id, COALESCE(queue_order, seq) FROM queue_jobs WHERE status='queued'"
                " ORDER BY COALESCE(queue_order, seq), seq"
            ).fetchall()
            ids = [row[0] for row in rows]
            if job_id not in ids:
                return False
            index = ids.index(job_id)
            adjacent = index + direction
            if 0 <= adjacent < len(ids):
                ids[index], ids[adjacent] = ids[adjacent], ids[index]
                db.executemany("UPDATE queue_jobs SET queue_order=? WHERE id=?",
                               [(row[1], key) for row, key in zip(rows, ids)])
                db.execute("UPDATE queue_revision SET revision=revision+1")
            return True

    def remove(self, job_id):
        with closing(self.connect()) as db, db:
            db.execute("DELETE FROM queue_requests WHERE job_id=?", (job_id,))
            cursor = db.execute("UPDATE queue_jobs SET visible=0 WHERE id=? AND visible=1", (job_id,))
            if cursor.rowcount:
                db.execute("UPDATE queue_revision SET revision=revision+1")


class ReservationConflict(Exception):
    def __init__(self, conflict):
        super().__init__(conflict["branch"])
        self.conflict = conflict


class InsufficientSpace(Exception):
    pass
