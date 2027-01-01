"""FastAPI dashboard that wraps lucidadl's search and download core."""

from __future__ import annotations

import asyncio
import copy
import difflib
import errno
import fcntl
import hashlib
import json
import logging
import os
import random
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing, contextmanager, nullcontext
from contextvars import ContextVar
import threading
import math
import time
import uuid
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlencode, urljoin, urlparse

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response, StreamingResponse
from starlette.background import BackgroundTask
from fastapi.staticfiles import StaticFiles
import httpx
from pydantic import BaseModel, Field, field_validator

from lucidadl import api as lucida_api
from lucidadl import downloader, paths, utils
from lucidadl.api import LucidaClient
from lucidadl.session import (
    acquire_clearance,
    chromium_installed,
    install_chromium,
    load_clearance,
)

from app.services import store_rotation
from app.services.audio_publication import Publication, recording_identity
from app.services.library_storage import StorageUnavailable, configured as library_storages, fingerprint, matches_identity
from app.services.download_queue import DownloadQueue, InsufficientSpace, ReservationConflict, encode, publication_stamp
from app.services import download_limits, notifications, provider_limits
from app.services.timing import timed
from app.services import artist_catalog, artist_follow, artist_logo, library_intelligence as intelligence, mornye_service


APP_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("DASHBOARD_DATA", "/data/dashboard"))
MUSIC_ROOT = Path(os.environ.get("MUSIC_ROOT", "/music")).absolute()
NAVIDROME_MUSIC_ROOT = os.environ.get("NAVIDROME_MUSIC_ROOT", "").strip()
SETTINGS_FILE = DATA_DIR / "settings.json"
DATABASE_FILE = DATA_DIR / "dashboard.sqlite3"
ALLOWED_SERVICES = {"amazon", "proxi-mornye"}
CANDIDATE_TTL_SECONDS = 15 * 60
PREVIEW_CACHE_TTL_SECONDS = 30 * 60
STORE_CACHE_TTL_SECONDS = 5 * 60
NOVNC_DIR = Path(os.environ.get("NOVNC_DIR", "/usr/share/novnc"))
VNC_HOST = "127.0.0.1"
VNC_PORT = 5900
VNC_TEST_PORT = 5901
VNC_TEST_TITLE = "Proxi Library - Test browser virtuale"
VNC_TEST_CLASS = "ProxiVncDiagnostic"
REMOTE_BROWSER_URL = "/vnc/vnc.html?autoconnect=true&resize=scale&path=vnc/websockify"

logger = logging.getLogger("proxi-library")
logger.setLevel(logging.INFO)
logger.propagate = False
if not logger.handlers:
    _handler = logging.StreamHandler(sys.stdout)
    _handler.setFormatter(
        logging.Formatter(
            "%(asctime)s  %(levelname)-8s  %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    logger.addHandler(_handler)

app = FastAPI(title="Proxi Library")
app.mount("/static", StaticFiles(directory=APP_DIR / "static"), name="static")


@app.on_event("startup")
async def _startup_checks() -> None:
    """Run health checks at boot and log every component's status."""
    logger.info("=" * 56)
    logger.info("  PROXI LIBRARY — starting up")
    logger.info("=" * 56)

    # 1. Xvfb / virtual display
    display = os.environ.get("DISPLAY", "")
    xvfb_bin = shutil.which("Xvfb") or shutil.which("xvfb")
    xauth_bin = shutil.which("xauth")
    if display:
        logger.info("✔  Virtual display          : %s", display)
    else:
        logger.warning("⚠  DISPLAY not set (Xvfb may not be running)")
    if xvfb_bin:
        logger.info("✔  Xvfb found               : %s", xvfb_bin)
    else:
        logger.warning("⚠  Xvfb not found in PATH")
    if xauth_bin:
        logger.info("✔  xauth found              : %s", xauth_bin)
    else:
        logger.error("✖  xauth NOT found — xvfb-run will fail")

    # 2. Data directories
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        logger.info("✔  Data directory           : %s", DATA_DIR)
    except OSError as exc:
        logger.error("✖  Data directory           : %s — %s", DATA_DIR, exc)

    # 3. Music directory
    try:
        _storage_identity(_storages()["music"])
        logger.info("✔  Music directory          : %s", MUSIC_ROOT)
    except OSError as exc:
        logger.error("✖  Music directory          : %s — %s", MUSIC_ROOT, exc)

    # 4. Database
    try:
        _ensure_storage()
        logger.info("✔  SQLite database          : %s", DATABASE_FILE)
    except Exception as exc:
        logger.error("✖  SQLite database          : %s", exc)

    # 5. Chromium (Playwright)
    try:
        installed = await asyncio.wait_for(chromium_installed(), timeout=5.0)
        if installed:
            logger.info("✔  Chromium (Playwright)    : installed")
        else:
            logger.warning("⚠  Chromium (Playwright)    : not installed — will be installed on first use")
    except Exception as exc:
        logger.warning("⚠  Chromium (Playwright)    : check failed — %s", exc)

    # 6. lucida.to session
    try:
        _clearance, user_agent = load_clearance()
        if user_agent:
            logger.info("✔  lucida.to session        : ready")
        else:
            logger.info("⚬  lucida.to session        : not prepared (use the button in the dashboard)")
    except Exception as exc:
        logger.warning("⚠  lucida.to session        : check failed — %s", exc)

    # 7. Remote browser tools (x11vnc + noVNC)
    if shutil.which("x11vnc") and NOVNC_DIR.is_dir():
        logger.info("✔  Remote browser (noVNC)   : available at /vnc/")
    else:
        logger.warning("⚠  Remote browser (noVNC)   : x11vnc or %s missing", NOVNC_DIR)

    # 8. Settings
    try:
        settings = _read_settings()
        logger.info("✔  Default source           : %s", settings["service"])
    except Exception as exc:
        logger.warning("⚠  Settings                 : %s", exc)

    # 9. Mornye-Python extensions
    _install_cloudflare_log_handler()
    provider_limits.install()
    await mornye_service.ensure_extensions_installed()

    # 10. Virtual DISPLAY Chromium / Cloudflare watcher
    _ensure_display_watcher()

    logger.info("-" * 56)
    logger.info("  Dashboard available at http://0.0.0.0:%s", os.environ.get("PORT", "6067"))
    logger.info("=" * 56)

_candidates: dict[str, dict[str, Any]] = {}
_jobs: dict[str, dict[str, Any]] = {}
_job_tasks: dict[str, asyncio.Task] = {}
_job_candidates: dict[str, dict[str, Any]] = {}
_job_controls: dict[str, "DownloadControl"] = {}
_FINISHED_DOWNLOADS = {"complete", "partial", "error", "cancelled"}
_jobs_lock = asyncio.Lock()
_queue_worker: asyncio.Task | None = None
_queue_lease = None
_queue_stopping = False
_queue_wakeup = asyncio.Event()


def _download_queue():
    return DownloadQueue(DATABASE_FILE, _queue_publication_roots, storage_check=_check_job_storage)


def _lookup_job(job_id):
    if job_id in _jobs:
        return _jobs[job_id]
    record = _download_queue().get(job_id)
    return record[0] if record else None


def _schedule_job(job_id, job=None, candidate=None, control=None):
    if job is None:
        job, candidate = _download_queue().get(job_id)
    _jobs[job_id] = job
    _job_candidates[job_id] = candidate
    if control is None:
        control = DownloadControl()
        control.retry_track_numbers = job.get("retry_track_numbers")
    _job_controls[job_id] = control
    _job_tasks[job_id] = asyncio.create_task(_run_download(job_id))


def _reset_retry(job):
    job["generation"] = job.get("generation", 0) + 1
    for field in ("pause", "pause_reason", "pause_providers", "pause_observed", "verification_status",
                  "verification_backoff", "browser_error", "browser_viewer_reason", "resume_at",
                  "suspended_providers", "atmos_outcome", "_circuit_waits", "active_provider", "suspension_reason",
                  "manual_verification_requested", "verification_request_id", "_verification_profile",
                  "_flac_turnstile_failed"):
        job.pop(field, None)
    job.update(status="queued", error=None, circuit_wait_active=False, publishing=False)
    for track in job["tracks"].values():
        if track["phase"] in {"owned", "complete"}:
            continue
        for key in ("bytes_per_second", "eta_seconds", "bytes_received", "bytes_total", "sample_time",
                    "size_conflict", "transferred", "provider", "attempt", "audio_quality"):
            track.pop(key, None)
        track.update(status="In attesa", phase="queued", progress=None)


_MAX_AUTOMATIC_RESUMES = 3


def _pause_for_suspension(job, snapshot, providers, reason):
    now = time.time()
    deadlines = {row["provider"]: row["until"] for row in snapshot["sources"]
                 if row.get("until") and row["until"] > now}
    recoverable = [provider for provider in providers if provider in deadlines]
    provider = min(recoverable, key=deadlines.get) if recoverable else None
    job.update(status="paused", error=None, pause_providers=providers, suspension_reason=reason,
               suspended_providers=providers, resume_provider=provider)
    job["pause"] = _read_job_pause(job, providers, snapshot)
    manual_retry = False
    if (job.get("format") == "flac" and job.get("_flac_turnstile_failed") and provider
            and os.getenv("PROXI_FLAC_MANUAL_RETRY_AFTER_TURNSTILE", "1") != "0"
            and snapshot.get("reasons", {}).get(provider) == "verification"):
        scope = mornye_service._signed_session_scope(provider)
        manual_retry = bool(scope and scope[0].lower() == job["_flac_turnstile_failed"])
    job["resume_at"] = (deadlines[provider] if provider and
                        job.get("automatic_resume_count", 0) < _MAX_AUTOMATIC_RESUMES
                        and not manual_retry else None)
    if manual_retry:
        job.setdefault("verification_status", "failed")
        notice = "Verifica automatica non riuscita. Riprova il download manualmente dopo la sospensione."
        logs = job.setdefault("logs", [])
        if notice not in logs:
            logs.append(notice)
    job.pop("atmos_outcome", None)
    for track in job["tracks"].values():
        if track["phase"] not in {"complete", "owned", "validated"}:
            track.update(phase="waiting", status="In attesa", progress=None)
            track.pop("bytes_per_second", None)
            track.pop("eta_seconds", None)


def _resume_due_pauses(queue):
    for job in queue.due_pauses(time.time()):
        if job["id"] in _job_tasks:
            continue
        if job.get("pause_reason") == "provider":
            pause = _lucida_pause()
            snapshot = {"sources": pause["sources"], "blocked": not pause["can_retry"]}
        else:
            snapshot = mornye_service.suspended_sources(job["format"])
            pause = None
        providers = job.get("pause_providers", [])
        if job["format"] == "atmos":
            providers = [p for p in providers if p in mornye_service.ATMOS_SERVICES]
        if pause is None:
            pause = _read_job_pause(job, providers, snapshot)
        if not providers and not snapshot["blocked"] and not snapshot.get("global_until"):
            pause["can_retry"] = True
        if not pause["can_retry"] or snapshot.get("global_until"):
            job["pause"] = pause
            deadlines = [row["until"] for row in snapshot["sources"] if row["until"] and row["until"] > time.time()]
            job["resume_at"] = snapshot.get("global_until") or (min(deadlines) if deadlines else None)
            queue.save(job)
            continue
        count = job.get("automatic_resume_count", 0)
        if count >= _MAX_AUTOMATIC_RESUMES:
            job["resume_at"] = None
            queue.save(job)
            continue
        _reset_retry(job)
        job.update(automatic_resume=True, automatic_resume_count=count + 1)
        try:
            _reserve_retry(job)
        except HTTPException as exc:
            if isinstance(exc.detail, dict) and exc.detail.get("code") == "recording_conflict":
                job.update(status="partial" if job["files"] else "error", error=exc.detail["message"])
            else:
                job.update(status="paused", pause_reason="storage", pause=_storage_pause(job))
            queue.save(job)


async def _dispatch_downloads():
    while True:
        _queue_wakeup.clear()
        try:
            queue = _download_queue()
            for job_id, job in _jobs.items():
                job["publishing"] = _job_controls[job_id].committing and job["status"] == "downloading"
                job["circuit_wait_active"] = bool(job.get("_circuit_waits"))
                for track in job["tracks"].values():
                    if time.time() - track.get("sample_time", 0) > 4:
                        track.pop("bytes_per_second", None)
                        track.pop("eta_seconds", None)
                queue.save(job)
            if not _queue_stopping:
                slots = download_limits.albums() - len(_job_tasks)
                if slots > 0:
                    _resume_due_pauses(queue)
                    pending = (job_id for job_id in queue.pending("queued") if job_id not in _job_tasks)
                    for job_id in list(pending)[:slots]:
                        _schedule_job(job_id)
        except Exception:
            logger.exception("Dispatcher download interrotto, riavvio al prossimo ciclo")
        try:
            await asyncio.wait_for(_queue_wakeup.wait(), 0.75)
        except asyncio.TimeoutError:
            pass


@app.on_event("startup")
async def _start_download_queue():
    global _queue_lease, _queue_worker, _queue_stopping
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    lease = (DATA_DIR / "download-queue.lock").open("a")
    try:
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        download_limits.albums()
        queue = _download_queue()
        queue.initialize()
        with closing(sqlite3.connect(DATABASE_FILE)) as db, db:
            artist_follow.initialize(db)
        for job_id in queue.pending("downloading", "cancelling"):
            job, _ = queue.get(job_id)
            if job["status"] == "cancelling":
                _mark_cancelled(job)
            else:
                _reset_retry(job)
            job["publishing"] = False
            for field in ("verification_status", "verification_backoff", "browser_viewer_reason"):
                job.pop(field, None)
            queue.save(job)
    except BaseException:
        lease.close()
        raise
    _queue_lease = lease
    _queue_stopping = False
    _queue_worker = asyncio.create_task(_dispatch_downloads())


@app.on_event("shutdown")
async def _stop_download_queue():
    global _queue_lease, _queue_stopping, _queue_worker
    _queue_stopping = True
    if _queue_worker:
        _queue_worker.cancel()
        await asyncio.gather(_queue_worker, return_exceptions=True)
        _queue_worker = None
    for job_id, task in list(_job_tasks.items()):
        if not _job_controls[job_id].committing:
            task.cancel()
    await asyncio.gather(*_job_tasks.values(), return_exceptions=True)
    _job_tasks.clear()
    _job_controls.clear()
    _job_candidates.clear()
    _jobs.clear()
    if _queue_lease:
        _queue_lease.close()
        _queue_lease = None

_access_lock = asyncio.Lock()
_access_state: dict[str, Any] = {
    "running": False,
    "vnc_ready": False,
    "cloudflare_required": False,
    "remote_browser_url": REMOTE_BROWSER_URL,
    "status": "idle",
    "message": "",
}
_display_watcher_task: asyncio.Task[None] | None = None
_display_vnc_proc: asyncio.subprocess.Process | None = None
_display_vnc_target: tuple[str, str, str] | None = None
_vnc_test_task: asyncio.Task[None] | None = None
_vnc_test_token: str | None = None
_vnc_test_ready = False
_mornye_browser_job: dict[str, Any] | None = None
_mornye_browser_attempt: object | None = None
_verification_attempt: ContextVar[object | None] = ContextVar("verification_attempt", default=None)
_VERIFICATION_INACTIVE_JOB_STATUSES = {"cancelling", "paused", *_FINISHED_DOWNLOADS}
_MORNYE_BROWSER_ERROR = (
    "Mornye ha segnalato un errore nella verifica automatica Cloudflare. "
    "La verifica manuale è disponibile solo finché la finestra del provider è visibile."
)
_MORNYE_VERIFICATION_BACKOFF = "Mornye ha sospeso i tentativi di verifica dopo un errore."
_connectivity_cache: dict[str, Any] = {"checked_at": 0.0, "online": True}
_artwork_cache: dict[tuple[str, str], list[dict[str, Any]]] = {}
_preview_cache: dict[tuple[str, str], tuple[float, str]] = {}
_preview_requests: dict[tuple[str, str], asyncio.Task[str]] = {}
_library_cache: dict[str, Any] = {"data": None}
_artist_info_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_store_rotation_lock = asyncio.Lock()
_store_cache: dict[tuple[str, str, str, str], tuple[float, dict[str, Any]]] = {}
_library_worker: asyncio.Task | None = None
_library_wakeup = asyncio.Event()
_library_paths: set[str] = set()
_library_search_logged: dict[str, float] = {}
_coverage_tracklists: dict[tuple[str, str], tuple[float, list, bool]] = {}
_artist_releases_cache: dict[tuple[str, str], tuple[float, list[dict[str, Any]]]] = {}

FALLBACK_ARTISTS = [
    "Lazza",
    "tha Supreme",
    "Marracash",
    "Blanco",
    "Sfera Ebbasta",
    "Fred again..",
    "Daft Punk",
    "The Weeknd",
]
RANDOM_DISCOVERY_QUERIES = [
    "pop hits",
    "electronic dance",
    "indie alternative",
    "hip hop",
    "italian rap",
    "rock classics",
    "r&b soul",
    "synthwave",
    "lo-fi beats",
    "jazz fusion",
    "nu disco",
    "ambient electronic",
]


class SearchRequest(BaseModel):
    """Validate the user's search query."""

    query: str = Field(min_length=2, max_length=200)


class SettingsRequest(BaseModel):
    """Validate the provider and library subfolder settings."""

    service: str
    music_folder: str = Field(max_length=400)
    flac_providers: list[str] | None = None
    storage: str | None = Field(default=None, max_length=40)


class DownloadRequester(BaseModel):
    name: str = Field(default="", max_length=64)
    deviceId: uuid.UUID

    @field_validator("name")
    @classmethod
    def clean_name(cls, name: str) -> str:
        if any(ord(char) < 32 or ord(char) == 127 for char in name):
            raise ValueError("Il nome deve essere su una sola riga.")
        return name.strip()


class DownloadRequest(BaseModel):
    """Validate the requested track numbers and audio format for a confirmed result."""

    track_numbers: list[int] | None = None
    format: Literal["flac", "atmos"] = "flac"
    requester: DownloadRequester | None = None


def _ensure_storage() -> None:
    """Create persistent directories and the recent-downloads table."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DATABASE_FILE) as connection:
        connection.execute(
            """CREATE TABLE IF NOT EXISTS downloads (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                artist TEXT NOT NULL,
                album TEXT NOT NULL,
                kind TEXT NOT NULL,
                service TEXT NOT NULL,
                files TEXT NOT NULL,
                artwork_url TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL,
                requester_name TEXT,
                requester_device_id TEXT
            )"""
        )
        additions = {
            "artwork_url": "TEXT NOT NULL DEFAULT ''",
            "requester_name": "TEXT",
            "requester_device_id": "TEXT",
        }
        columns = {row[1] for row in connection.execute("PRAGMA table_info(downloads)")}
        if additions.keys() - columns:
            connection.execute("BEGIN IMMEDIATE")
            columns = {row[1] for row in connection.execute("PRAGMA table_info(downloads)")}
            for name, definition in additions.items():
                if name not in columns:
                    connection.execute(f"ALTER TABLE downloads ADD COLUMN {name} {definition}")


def _read_settings() -> dict[str, Any]:
    """Load settings, falling back to Amazon Music and the library root."""
    try:
        value = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        value = {}
    if not isinstance(value, dict):
        value = {}
    service = value.get("service", "amazon")
    if service not in ALLOWED_SERVICES:
        service = "amazon"
    music_folder = str(value.get("music_folder", "")).strip()
    return {"service": service, "music_folder": music_folder, "storage": value.get("storage") or "music",
            "flac_providers": mornye_service.flac_provider_order(value.get("flac_providers"))}


def _storages():
    return library_storages(MUSIC_ROOT, NAVIDROME_MUSIC_ROOT)


def _storage_identity(storage, snapshot=None, *, db=None, existing=False, pin=True):
    """Update the stable identity and the rollback stamp in the same transaction."""
    identity, runtime = storage.snapshot() if snapshot is None else snapshot
    if not storage.writable:
        return identity
    if db is None:
        try:
            with closing(sqlite3.connect(DATABASE_FILE)) as connection, connection:
                return _storage_identity(storage, (identity, runtime), db=connection, existing=existing, pin=pin)
        except sqlite3.Error as exc:
            raise StorageUnavailable("Registro dei volumi non disponibile.") from exc

    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    current, checked_runtime = storage.snapshot()
    if checked_runtime != runtime or not matches_identity(identity, current):
        raise StorageUnavailable("Il volume montato è cambiato.")
    identity = current
    db.execute("""CREATE TABLE IF NOT EXISTS storage_identity (
        id TEXT PRIMARY KEY, root TEXT NOT NULL, stamp TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS storage_volume_identity (
        id TEXT PRIMARY KEY, stamp TEXT NOT NULL
    )""")
    root, legacy, stable = str(storage.root), encode(runtime), encode(identity)
    row = db.execute(
        """SELECT storage_identity.root,storage_identity.stamp,storage_volume_identity.id,storage_volume_identity.stamp
           FROM storage_identity LEFT JOIN storage_volume_identity USING(id) WHERE id=?""", (storage.id,),
    ).fetchone()
    if row is None:
        if (existing or db.execute("SELECT 1 FROM storage_identity WHERE root=?", (root,)).fetchone()
                or db.execute("SELECT 1 FROM storage_volume_identity WHERE id=?", (storage.id,)).fetchone()):
            raise StorageUnavailable("Identità del volume non registrata.")
        if pin:
            db.execute("INSERT INTO storage_identity VALUES (?,?,?)", (storage.id, root, legacy))
            db.execute("INSERT INTO storage_volume_identity VALUES (?,?)", (storage.id, stable))
        return identity
    try:
        saved = json.loads(row[3]) if row[2] is not None else None
        valid = (row[0] == root and matches_identity(json.loads(row[1]), identity, legacy_only=True)
                 and (row[2] is None or (isinstance(saved, dict) and matches_identity(saved, identity))))
    except (TypeError, ValueError) as exc:
        raise StorageUnavailable("Identità del volume registrata non valida.") from exc
    if not valid:
        raise StorageUnavailable("Il volume montato è diverso da quello registrato.")
    if row[3] != stable:
        db.execute("INSERT OR REPLACE INTO storage_volume_identity VALUES (?,?)", (storage.id, stable))
    if row[1] != legacy:
        db.execute("UPDATE storage_identity SET stamp=? WHERE id=?", (legacy, storage.id))
    return identity


def _storage_minimum(track_count):
    # Headroom for validated audio and publication staging on the target filesystem.
    minimum = int(os.environ.get("PROXI_STORAGE_BYTES_PER_TRACK", str(128 * 1024**2)))
    if minimum < 0:
        raise ValueError("PROXI_STORAGE_BYTES_PER_TRACK deve essere positivo o zero.")
    return track_count * minimum


def _storage_destination(storage_id, folder, count=0):
    storages = _storages()
    if storage_id != "auto" and (storage_id not in storages or not storages[storage_id].writable):
        raise HTTPException(422, "Destinazione di download non configurata o di sola lettura.")
    candidates = [s for s in storages.values() if s.writable] if storage_id == "auto" else [storages[storage_id]]
    best = None
    for storage in candidates:
        try:
            identity, runtime = storage.snapshot()
            identity = _storage_identity(storage, (identity, runtime))
            destination = storage.destination(folder)
            free = storage.free(runtime)
            parent = next((path for path in (destination, *destination.parents) if path.exists()), storage.root)
            if (free < _storage_minimum(count) or not parent.is_dir()
                    or not os.access(parent, os.W_OK | os.X_OK)
                    or parent.stat().st_dev != runtime[0]):
                continue
        except (OSError, RuntimeError):
            continue
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if best is None or free > best[0]:
            best = (free, storage, destination, identity)
    if best is None:
        raise HTTPException(409, "Destinazione non disponibile, non scrivibile o senza spazio sufficiente.")
    return best[1:]


def _check_job_storage(job, count=0, *, db=None):
    storage = _storages().get(job["storage"])
    if storage is None or not storage.writable:
        raise StorageUnavailable("Volume del download non disponibile.")
    identity, runtime = storage.snapshot()
    # Legacy jobs have no root field. Their storage ID is bound to the root by
    # the existing registry entry created before the job was admitted.
    identity = _storage_identity(storage, (identity, runtime), db=db, existing=True)
    saved_volume = job.get("volume_key", identity)
    if (("volume_identity" not in job and "volume_key" not in job)
            or not matches_identity(job.get("volume_identity", runtime), identity, legacy_only=True)
            or not isinstance(saved_volume, dict) or not matches_identity(saved_volume, identity)
            or job.get("_mount_fingerprint", runtime) != runtime):
        raise StorageUnavailable("Volume del download non disponibile.")
    destination = Path(job["destination"])
    try:
        if destination.resolve() != destination or not destination.is_relative_to(storage.root):
            raise StorageUnavailable("Percorso del download non disponibile.")
        parent = next(path for path in (destination, *destination.parents) if path.exists())
        directory = fingerprint(destination) if parent == destination else None
        if (directory is not None and directory[0] != runtime[0]) or parent.stat().st_dev != runtime[0]:
            raise StorageUnavailable("La cartella è su un altro volume.")
        saved = job.get("directory_identity")
        inode = job.get("directory_inode")
        if ((saved is not None and (directory is None or not matches_identity(
                saved, {"inode": directory[1]}, legacy_only=True)))
                or (inode is not None and (directory is None or inode != directory[1]))
                or ("_directory_fingerprint" in job and job["_directory_fingerprint"] != directory)):
            raise StorageUnavailable("Cartella del download sostituita.")
        if count and storage.free(runtime) < _storage_minimum(count):
            raise StorageUnavailable("Spazio insufficiente per il download.")
    except (OSError, RuntimeError) as exc:
        if isinstance(exc, StorageUnavailable):
            raise
        raise StorageUnavailable("Percorso del download non disponibile.") from exc
    if storage.snapshot() != (identity, runtime):
        raise StorageUnavailable("Il volume montato è cambiato.")
    job.update(volume_identity=runtime, volume_key=identity, _mount_fingerprint=runtime)
    if directory is not None:
        job.update(directory_identity=directory, directory_inode=directory[1], _directory_fingerprint=directory)
    return runtime


def _music_directory(music_folder: str) -> Path:
    try:
        return _storages()["music"].destination(music_folder)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def _write_settings(settings: dict[str, Any]) -> None:
    """Atomically persist validated dashboard settings."""
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = SETTINGS_FILE.with_suffix(".tmp")
    temporary.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(SETTINGS_FILE)


def _prune_candidates() -> None:
    """Discard expired search selections and their short-lived provider data."""
    now = time.time()
    expired = [key for key, value in _candidates.items() if value["expires_at"] < now]
    for key in expired:
        _candidates.pop(key, None)


class GuardedLucidaClient(LucidaClient):
    async def start_http(self):
        await super().start_http()
        if self._wait_for_provider not in self.http.event_hooks["request"]:
            self.http.event_hooks["request"].append(self._wait_for_provider)
            self.http.event_hooks["response"].append(self._observe_provider_response)

    async def _wait_for_provider(self, _request):
        if provider_limits.until("amazon"):
            raise HTTPException(503, "Amazon temporaneamente sospeso.")

    async def _observe_provider_response(self, response):
        if response.status_code in {429, 502, 503} or response.headers.get("Retry-After"):
            provider_limits.observe("amazon", response, reported=False, origin="http")


async def _open_client(service: str) -> tuple[LucidaClient, str]:
    """Open lucidadl's HTTP client using its persisted Cloudflare session."""
    clearance, user_agent = load_clearance()
    if not user_agent:
        raise HTTPException(
            status_code=409,
            detail="Prepara prima la sessione lucida.to dalla dashboard.",
        )
    country = lucida_api.default_country(service)
    client = GuardedLucidaClient(
        clearance,
        user_agent,
        acquire=lambda: acquire_clearance(hidden=True),
        country=country,
        downscale="original",
        metadata=True,
        jobs=3,
        log=lambda _message: None,
    )
    await client.start_http()
    return client, country


async def _fetch_item_page(
    client: LucidaClient, item_url: str, country: str
) -> tuple[dict[str, Any], str]:
    """Fetch item metadata and apply lucidadl's Amazon region fallback."""
    host = (urlparse(item_url).hostname or "").lower()
    if not host.startswith("music.amazon."):
        return await client.fetch_page_data(item_url, country), country

    last_error: Exception | None = None
    for region in ("", "US", "GB", "JP"):
        try:
            page = await client.fetch_page_data(item_url, region)
            info = page.get("info") or {}
            tracks = client.tracks_from_pd(page)
            if (
                info.get("type") not in ("track", "album")
                or page.get("tokenExpiry") is None
                or not any(track.get("url") and track.get("csrf") for track in tracks)
            ):
                raise lucida_api.LucidaError("Amazon Music non ha restituito tracce disponibili.")
            return page, region
        except Exception as exc:
            last_error = exc
    if last_error:
        raise last_error
    raise lucida_api.LucidaError("Impossibile leggere i dettagli del risultato Amazon Music.")


def _artists(value: Any) -> str:
    """Format the artist objects returned by lucidadl as a readable string."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return ", ".join(
            str(item.get("name", ""))
            for item in value
            if isinstance(item, dict) and item.get("name")
        )
    return ""


def _normalized_text(value: str) -> str:
    """Normalize catalog text before comparing artwork metadata."""
    return " ".join(
        "".join(character.casefold() if character.isalnum() else " " for character in value).split()
    )


def _match_artwork(candidate: dict[str, Any], catalog: list[dict[str, Any]], kind: str) -> str:
    """Choose artwork only when both the catalog title and artist match confidently."""
    candidate_title = _normalized_text(str(candidate.get("title") or ""))
    candidate_artist = _normalized_text(str(candidate.get("artist") or ""))
    best_score = 0.0
    best_url = ""
    title_key = "collectionName" if kind == "album" else "trackName"

    for entry in catalog:
        title = _normalized_text(str(entry.get(title_key) or ""))
        artist = _normalized_text(str(entry.get("artistName") or ""))
        if not title or not candidate_title:
            continue
        title_score = difflib.SequenceMatcher(None, candidate_title, title).ratio()
        artist_score = difflib.SequenceMatcher(None, candidate_artist, artist).ratio()
        if candidate_artist and (candidate_artist in artist or artist in candidate_artist):
            artist_score = max(artist_score, 0.95)
        if title_score < 0.88 or (candidate_artist and artist_score < 0.82):
            continue
        score = title_score * 0.65 + artist_score * 0.35
        artwork_url = str(entry.get("artworkUrl100") or "")
        if (
            score > best_score
            and _is_artwork_url(artwork_url)
        ):
            best_score = score
            if (urlparse(artwork_url).hostname or "").lower().endswith("mzstatic.com"):
                artwork_url = re.sub(r"/\d+x\d+bb(?=\.)", "/400x400bb", artwork_url)
            best_url = artwork_url
    return best_url


async def _fetch_artwork_catalog(query: str, kind: str) -> list[dict[str, Any]]:
    """Fetch one small artwork search result page for a result category."""
    cache_key = (query.casefold(), kind)
    if cache_key in _artwork_cache:
        return _artwork_cache[cache_key]
    entity = "album" if kind == "album" else "song"
    try:
        async with httpx.AsyncClient(
            timeout=8,
            headers={"User-Agent": "ProxiLibrary/1.0 (artwork lookup)"},
            event_hooks=provider_limits.catalog_hooks("itunes-catalog"),
        ) as client:
            response = await client.get(
                "https://itunes.apple.com/search",
                params={"term": query, "entity": entity, "limit": 50},
            )
            response.raise_for_status()
            results = response.json().get("results", [])
            if not isinstance(results, list):
                results = []
    except (httpx.HTTPError, ValueError, AttributeError):
        results = []
    if results:
        if len(_artwork_cache) >= 100:
            _artwork_cache.pop(next(iter(_artwork_cache)))
        _artwork_cache[cache_key] = results
    return results


async def _fetch_deezer_artwork_catalog(query: str, kind: str) -> list[dict[str, Any]]:
    """Fetch title, artist, and cover metadata from Deezer's public catalog API."""
    cache_key = (f"deezer:{query.casefold()}", kind)
    if cache_key in _artwork_cache:
        return _artwork_cache[cache_key]
    entity = "album" if kind == "album" else "track"
    try:
        async with httpx.AsyncClient(timeout=8, event_hooks=provider_limits.catalog_hooks("deezer-catalog")) as client:
            response = await client.get(
                f"https://api.deezer.com/search/{entity}",
                params={"q": query, "limit": 50},
            )
            response.raise_for_status()
            data = response.json().get("data", [])
    except (httpx.HTTPError, ValueError, AttributeError):
        data = []
    results = []
    if isinstance(data, list):
        for item in data:
            artist = item.get("artist") if isinstance(item.get("artist"), dict) else {}
            album = item.get("album") if isinstance(item.get("album"), dict) else {}
            results.append(
                {
                    "collectionName": item.get("title", "") if kind == "album" else album.get("title", ""),
                    "trackName": item.get("title", "") if kind == "track" else "",
                    "artistName": artist.get("name", ""),
                    "artworkUrl100": (item.get("cover_xl") or item.get("cover_big"))
                    if kind == "album"
                    else (album.get("cover_xl") or album.get("cover_big")),
                }
            )
    if results:
        if len(_artwork_cache) >= 100:
            _artwork_cache.pop(next(iter(_artwork_cache)))
        _artwork_cache[cache_key] = results
    return results


async def _candidate_artwork(
    item: dict[str, Any],
    kind: str,
    query: str,
    albums: list[dict[str, Any]],
    tracks: list[dict[str, Any]],
    fallback_limit: asyncio.Semaphore,
) -> str:
    """Find artwork from broad results, album metadata, then a targeted lookup."""
    artwork = _match_artwork(item, albums if kind == "album" else tracks, kind)
    album_title = str(item.get("album") or "").strip()
    artist = str(item.get("artist") or "").strip()
    if not artwork and kind == "track" and album_title:
        artwork = _match_artwork(
            {"title": album_title, "artist": artist}, albums, "album"
        )
    if artwork:
        return artwork

    title = str(item.get("title") or "").strip()
    specific_query = " ".join(part for part in (title, artist) if part)
    if specific_query and _normalized_text(specific_query) != _normalized_text(query):
        async with fallback_limit:
            catalog = await _fetch_artwork_catalog(specific_query, kind)
        artwork = _match_artwork(item, catalog, kind)
    if not artwork and kind == "track" and album_title:
        album_query = " ".join(part for part in (album_title, artist) if part)
        if album_query and _normalized_text(album_query) != _normalized_text(query):
            async with fallback_limit:
                catalog = await _fetch_artwork_catalog(album_query, "album")
            artwork = _match_artwork(
                {"title": album_title, "artist": artist}, catalog, "album"
            )
    if not artwork:
        deezer_query = specific_query or query or title
        if deezer_query:
            async with fallback_limit:
                catalog = await _fetch_deezer_artwork_catalog(deezer_query, kind)
            artwork = _match_artwork(item, catalog, kind)
    if not artwork and kind == "track" and album_title:
        album_query = " ".join(part for part in (album_title, artist) if part)
        if album_query:
            async with fallback_limit:
                catalog = await _fetch_deezer_artwork_catalog(album_query, "album")
            artwork = _match_artwork(
                {"title": album_title, "artist": artist}, catalog, "album"
            )
    return artwork


def _is_artwork_url(url: str) -> bool:
    """Allow only HTTPS artwork images hosted by approved catalog image CDNs."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    approved_host = (
        host == "mzstatic.com"
        or host.endswith(".mzstatic.com")
        or host == "dzcdn.net"
        or host.endswith(".dzcdn.net")
        or host == "i.scdn.co"
        or host == "resources.tidal.com"
        or host == "static.qobuz.com"
        or host == "media-amazon.com"
        or host.endswith(".media-amazon.com")
    )
    return parsed.scheme == "https" and approved_host


_IGNORED_FOLDER_NAMES = {
    "music",
    "musica",
    "downloads",
    "download",
    "library",
    "navidrome",
    "unknown artist",
    "unknown",
    "various artists",
    "compilations",
    "flac",
    "mp3",
    "alac",
    "m4a",
}
_DISC_FOLDER_RE = re.compile(r"^(?:disc|cd|disk)\s*[-_.]?\s*\d+$", re.IGNORECASE)
_TRACK_PREFIX_RE = re.compile(
    r"^\s*(?:(?:\d{1,2}[-.])?\d{1,3}\s*[-._)\]]+\s+|0\d\s+(?=[A-Za-zÀ-ÿ(\[]))"
)
_EDITION_SUFFIX_RE = re.compile(
    r"\s*[\(\[]\s*(?:feat\.?|ft\.?|remaster(?:ed)?|deluxe|explicit|clean|bonus track|live|radio edit|version).*?[\)\]]",
    re.IGNORECASE,
)


def _strip_track_prefix(stem: str) -> str:
    """Remove leading track numbers like '01 - ' or '1-02.' from a filename stem."""
    cleaned = _TRACK_PREFIX_RE.sub("", stem).strip()
    return cleaned or stem.strip()


def _core_title(value: str) -> str:
    """Strip common featured/edition annotations for the existing preview lookup."""
    stripped = _EDITION_SUFFIX_RE.sub("", value).strip()
    return stripped or value.strip()


def _invalidate_library_cache(paths=()) -> None:
    """Queue published paths without invalidating provider data."""
    _library_paths.update(map(str, paths))
    if paths:
        _library_wakeup.set()


def _queue_publication_roots():
    roots = []
    for storage in _storages().values():
        try:
            storage.identity()
        except StorageUnavailable:
            continue
        roots.append(storage.root)
    return sorted(roots, key=lambda root: -len(root.parts))


def _library_scan_roots() -> list[Path]:
    """Give nested roots precedence over their parent."""
    return sorted((storage.root for storage in _storages().values()), key=lambda root: -len(root.parts))


def _library_root_identity(root):
    storage = next(storage for storage in _storages().values() if storage.root == root)
    snapshot = storage.snapshot()
    return _storage_identity(storage, snapshot, pin=False), snapshot[1]


def _parse_audio_path(
    rel_parts: tuple[str, ...],
) -> tuple[str, str, str]:
    """Extract (artist, album, title) hints from a relative audio file path."""
    if not rel_parts:
        return "", "", ""
    parts = list(rel_parts)
    if len(parts) > 2 and parts[0].lower() in {"music", "musica", "downloads"}:
        parts = parts[1:]
    stem = Path(parts[-1]).stem
    title = _strip_track_prefix(stem)
    dir_parts = parts[:-1]
    while dir_parts and _DISC_FOLDER_RE.match(dir_parts[-1]):
        dir_parts.pop()
    while dir_parts and dir_parts[0].lower() in _IGNORED_FOLDER_NAMES:
        dir_parts.pop(0)

    artist = ""
    album = ""
    if len(dir_parts) >= 2:
        artist = dir_parts[-2].strip()
        album = dir_parts[-1].strip()
    elif len(dir_parts) == 1:
        artist = dir_parts[0].strip()

    if not artist and " - " in title:
        maybe_artist, maybe_title = title.split(" - ", 1)
        if maybe_artist.strip() and maybe_title.strip():
            artist = maybe_artist.strip()
            title = _strip_track_prefix(maybe_title.strip())
    if artist.lower() in _IGNORED_FOLDER_NAMES:
        artist = ""
    return artist, album, title


_library_index = intelligence.LibraryIndex(
    (DATA_DIR / "library-intelligence.sqlite3").absolute(), _library_scan_roots, _parse_audio_path,
    root_identity=_library_root_identity,
)


async def _run_library_index():
    _library_cache["data"] = await asyncio.to_thread(_library_index.summary)
    next_scan = time.monotonic()
    while True:
        paths = list(_library_paths)
        _library_paths.difference_update(paths)
        _library_wakeup.clear()
        try:
            if time.monotonic() >= next_scan:
                await asyncio.to_thread(_library_index.reconcile)
                next_scan = time.monotonic() + 900 + random.uniform(0, 60)
            if paths:
                await asyncio.to_thread(_library_index.reconcile, paths)
            summary = await asyncio.to_thread(_library_index.summary)
            _library_cache["data"] = summary
        except (OSError, sqlite3.Error):
            logger.warning("Library index update failed", exc_info=True)
            next_scan = time.monotonic() + 60
        try:
            await asyncio.wait_for(_library_wakeup.wait(), max(0, next_scan - time.monotonic()))
        except asyncio.TimeoutError:
            pass


@app.on_event("startup")
async def _start_library_index():
    global _library_worker
    try:
        settings = _read_settings()
        storage, destination, identity = _storage_destination(settings["storage"], settings["music_folder"])
        record = {"storage": storage.id, "destination": str(destination), "volume_key": identity}
        _check_job_storage(record)
        await asyncio.to_thread(Publication(destination, lambda: _check_job_storage(record)).recover)
    except (OSError, ValueError, HTTPException):
        logger.warning("Recupero pubblicazione audio non riuscito", exc_info=True)
    _library_index.stop.clear()
    _library_worker = asyncio.create_task(_run_library_index())


@app.on_event("shutdown")
async def _stop_library_index():
    _library_index.stop.set()
    if _library_worker:
        _library_worker.cancel()
        await asyncio.gather(_library_worker, return_exceptions=True)


def _artists_match(norm_a: str, norm_b: str) -> bool:
    """Return True if two normalized artist strings refer to the same artist."""
    if not norm_a or not norm_b:
        return False
    if norm_a == norm_b or norm_a in norm_b or norm_b in norm_a:
        return True
    return difflib.SequenceMatcher(None, norm_a, norm_b).ratio() >= 0.86


def _is_owned(
    library: dict[str, Any],
    title: str,
    artist: str = "",
    album: str = "",
    kind: str = "track",
) -> bool:
    match = _library_index.match_many([({"title": title, "artist": artist, "album": album}, kind)])[0]
    return match["status"] in {"present", "complete"}


def _is_deezer_preview_url(url: str) -> bool:
    try:
        target = urlparse(url)
        host = target.hostname or ""
        return (
            target.scheme == "https" and target.port in (None, 443)
            and not target.username and not target.password
            and host.endswith(".dzcdn.net") and "preview" in host.split(".")[0]
            and (
                (target.path.startswith("/stream/") and target.path.lower().endswith(".mp3"))
                or (host == "cdnt-preview.dzcdn.net" and re.fullmatch(
                    r"/api/(?:[0-9]+/){3}(?:[a-f0-9]/){3}[a-f0-9]{32}\.mp3", target.path
                ) is not None)
            )
        )
    except ValueError:
        return False


async def _fetch_deezer_preview(
    title: str, artist: str = "", force_refresh: bool = False, *, stale_url: str | None = None
) -> str:
    """Resolve and share a public Deezer preview lookup."""
    cache_key = (_normalized_text(title), _normalized_text(artist))
    if not cache_key[0]:
        return ""
    cached = _preview_cache.get(cache_key)
    if cached and time.monotonic() - cached[0] < (PREVIEW_CACHE_TTL_SECONDS if cached[1] else 60):
        recently_checked = stale_url is not None and (
            stale_url != cached[1] or time.monotonic() - cached[0] < 20
        )
        if not force_refresh or recently_checked:
            return cached[1]
    task = _preview_requests.get(cache_key)
    if task is None:
        task = asyncio.create_task(_resolve_deezer_preview(title, artist, cache_key))
        _preview_requests[cache_key] = task

        def done(finished):
            _preview_requests.pop(cache_key, None)
            if not finished.cancelled():
                finished.exception()

        task.add_done_callback(done)
    return await asyncio.shield(task)


async def _resolve_deezer_preview(title: str, artist: str, cache_key: tuple[str, str]) -> str:
    norm_title, norm_artist = cache_key
    query = " ".join(part for part in (title.strip(), artist.strip()) if part)
    preview_url = ""
    try:
        async with httpx.AsyncClient(timeout=8, event_hooks=provider_limits.catalog_hooks("deezer-catalog")) as client:
            response = await client.get(
                "https://api.deezer.com/search/track",
                params={"q": query, "limit": 12},
            )
            response.raise_for_status()
            payload = response.json()
            if payload.get("error"):
                raise ValueError("Errore di catalogo Deezer")
            items = payload.get("data", [])
    except (httpx.HTTPError, ValueError, AttributeError) as exc:
        raise HTTPException(502, "Catalogo anteprime Deezer non raggiungibile.") from exc

    if isinstance(items, list):
        best_score = 0.0
        core_target = _normalized_text(_core_title(title))
        for item in items:
            if not isinstance(item, dict):
                continue
            candidate_preview = str(item.get("preview") or "").strip()
            if not _is_deezer_preview_url(candidate_preview):
                if candidate_preview:
                    logger.warning("Preview resolver: public URL rejected by origin/path policy")
                continue
            item_title = _normalized_text(str(item.get("title") or ""))
            item_core = _normalized_text(_core_title(str(item.get("title") or "")))
            artist_obj = item.get("artist") if isinstance(item.get("artist"), dict) else {}
            item_artist = _normalized_text(str(artist_obj.get("name") or ""))
            title_score = max(
                difflib.SequenceMatcher(None, norm_title, item_title).ratio(),
                difflib.SequenceMatcher(None, core_target, item_core).ratio(),
            )
            artist_score = 1.0
            if norm_artist:
                artist_score = difflib.SequenceMatcher(None, norm_artist, item_artist).ratio()
                if norm_artist in item_artist or item_artist in norm_artist:
                    artist_score = max(artist_score, 0.95)
            if title_score < 0.72 or (norm_artist and artist_score < 0.62):
                continue
            score = title_score * 0.65 + artist_score * 0.35
            if score > best_score:
                best_score = score
                preview_url = candidate_preview

    if len(_preview_cache) >= 400:
        _preview_cache.pop(next(iter(_preview_cache)))
    _preview_cache[cache_key] = (time.monotonic(), preview_url)
    return preview_url


async def _fetch_deezer_artist_info(artist_name: str, *, portrait_only: bool = False) -> dict[str, Any]:
    """Fetch a portrait and, when needed, recent albums and related artists."""
    norm_key = _normalized_text(artist_name)
    now = time.monotonic()
    cache_key = f"portrait:{norm_key}" if portrait_only else norm_key
    if cache_key in _artist_info_cache:
        cached_at, cached_data = _artist_info_cache[cache_key]
        if (now - cached_at) < STORE_CACHE_TTL_SECONDS * 4:
            return cached_data

    info: dict[str, Any] = {
        "id": None,
        "name": artist_name,
        "picture_url": "",
        "albums": [],
        "related": [],
    }
    try:
        async with httpx.AsyncClient(timeout=8, event_hooks=provider_limits.catalog_hooks("deezer-catalog")) as client:
            search_resp = await client.get(
                "https://api.deezer.com/search/artist",
                params={"q": artist_name, "limit": 5},
            )
            search_resp.raise_for_status()
            artists = search_resp.json().get("data", [])
            artists = [entry for entry in artists if isinstance(entry, dict)] if isinstance(artists, list) else []
            exact = [entry for entry in artists if _normalized_text(str(entry.get("name") or "")) == norm_key]
            chosen = next((entry for entry in exact if artist_catalog.identifier(entry.get("id"), "deezer")), None)
            if chosen is None:
                chosen = next((entry for entry in artists if difflib.SequenceMatcher(
                    None, norm_key, _normalized_text(str(entry.get("name") or ""))
                ).ratio() >= 0.8), artists[0] if artists else None)
            if chosen:
                artist_id = chosen.get("id")
                picture = str(chosen.get("picture_xl") or chosen.get("picture_big") or "")
                info["id"] = artist_id
                exact_ids = {native for entry in exact if (native := artist_catalog.identifier(entry.get("id"), "deezer"))}
                if len(exact_ids) == 1 and str(artist_id) in exact_ids:
                    info["navigation_id"] = str(artist_id)
                info["name"] = str(chosen.get("name") or artist_name)
                if _is_artwork_url(picture):
                    info["picture_url"] = picture
                if artist_id and not portrait_only:
                    albums_resp, related_resp = await asyncio.gather(
                        client.get(f"https://api.deezer.com/artist/{artist_id}/albums", params={"limit": 12}),
                        client.get(f"https://api.deezer.com/artist/{artist_id}/related", params={"limit": 8}),
                        return_exceptions=True,
                    )
                    if isinstance(albums_resp, httpx.Response) and albums_resp.status_code == 200:
                        albums = albums_resp.json().get("data", [])
                        if isinstance(albums, list):
                            albums.sort(key=lambda a: str(a.get("release_date") or ""), reverse=True)
                            info["albums"] = [
                                {
                                    "title": str(a.get("title") or ""),
                                    "release_date": str(a.get("release_date") or ""),
                                    "cover": str(a.get("cover_xl") or a.get("cover_big") or ""),
                                }
                                for a in albums
                                if a.get("title")
                            ]
                    if isinstance(related_resp, httpx.Response) and related_resp.status_code == 200:
                        related = related_resp.json().get("data", [])
                        if isinstance(related, list):
                            info["related"] = [
                                str(r.get("name") or "")
                                for r in related
                                if r.get("name")
                            ]
    except (httpx.HTTPError, ValueError, AttributeError):
        pass

    if not info["picture_url"]:
        itunes_albums = await _fetch_artwork_catalog(artist_name, "album")
        if itunes_albums:
            art = str(itunes_albums[0].get("artworkUrl100") or "")
            if _is_artwork_url(art):
                info["picture_url"] = re.sub(r"/\d+x\d+bb(?=\.)", "/400x400bb", art)

    if len(_artist_info_cache) >= 200:
        _artist_info_cache.pop(next(iter(_artist_info_cache)))
    _artist_info_cache[cache_key] = (now, info)
    return info


async def _fetch_deezer_charts() -> dict[str, list[dict[str, str]]]:
    """Fetch public Deezer chart tracks and albums to seed random store discovery."""
    tracks_out: list[dict[str, str]] = []
    albums_out: list[dict[str, str]] = []
    try:
        async with httpx.AsyncClient(timeout=8, event_hooks=provider_limits.catalog_hooks("deezer-catalog")) as client:
            t_resp, a_resp = await asyncio.gather(
                client.get("https://api.deezer.com/chart/0/tracks", params={"limit": 30}),
                client.get("https://api.deezer.com/chart/0/albums", params={"limit": 25}),
                return_exceptions=True,
            )
            if isinstance(t_resp, httpx.Response) and t_resp.status_code == 200:
                for item in t_resp.json().get("data", []) or []:
                    artist = item.get("artist") if isinstance(item.get("artist"), dict) else {}
                    if item.get("title") and artist.get("name"):
                        tracks_out.append(
                            {"title": str(item["title"]), "artist": str(artist["name"])}
                        )
            if isinstance(a_resp, httpx.Response) and a_resp.status_code == 200:
                for item in a_resp.json().get("data", []) or []:
                    artist = item.get("artist") if isinstance(item.get("artist"), dict) else {}
                    if item.get("title") and artist.get("name"):
                        albums_out.append(
                            {"title": str(item["title"]), "artist": str(artist["name"])}
                        )
    except (httpx.HTTPError, ValueError, AttributeError):
        pass
    return {"tracks": tracks_out, "albums": albums_out}


def _save_download(
    title: str,
    artist: str,
    album: str,
    kind: str,
    service: str,
    files: list[str],
    artwork_url: str,
    download_id: str | None = None,
    requester: dict | None = None,
) -> None:
    """Store a completed download for the dashboard's recent-items list."""
    requester = requester or {}
    with sqlite3.connect(DATABASE_FILE) as connection:
        connection.execute(
            """INSERT INTO downloads
                    (id, title, artist, album, kind, service, files, artwork_url, created_at,
                     requester_name, requester_device_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET files = excluded.files""",
            (
                download_id or str(uuid.uuid4()),
                title,
                artist,
                album,
                kind,
                service,
                json.dumps(files, ensure_ascii=False),
                artwork_url,
                int(time.time()),
                requester.get("name") or None,
                requester.get("deviceId"),
            ),
        )


class DownloadControl:
    storage_check = staticmethod(lambda: None)

    def __init__(self) -> None:
        self.cancelled = asyncio.Event()
        self.lock = threading.Lock()
        self.committing = False
        self.retry_track_numbers: list[int] | None = None

    def request_cancel(self) -> bool:
        with self.lock:
            if self.committing:
                return False
            self.cancelled.set()
            return True

    def check(self) -> None:
        if self.cancelled.is_set():
            raise asyncio.CancelledError

    def begin_publication(self) -> None:
        with self.lock:
            self.check()
            self.committing = True

    async def interrupt(self, method, *args, **kwargs):
        self.check()
        work = asyncio.create_task(method(*args, **kwargs))
        stop = asyncio.create_task(self.cancelled.wait())
        try:
            done, _ = await asyncio.wait((work, stop), return_when=asyncio.FIRST_COMPLETED)
            if stop in done:
                raise asyncio.CancelledError
            return work.result()
        finally:
            for task in (work, stop):
                if not task.done():
                    task.cancel()
            await asyncio.gather(work, stop, return_exceptions=True)


class LucidaJobClient:
    """Cancel Lucida's network operations while allowing started file workers to drain."""

    def __init__(self, client, control: DownloadControl, incoming: str):
        self.client = client
        self.control = control
        self.incoming = incoming

    def __getattr__(self, name):
        method = getattr(self.client, name)
        if name not in ("search", "fetch_page_data", "start_download"):
            return method

        async def run(*args, **kwargs):
            return await self.control.interrupt(method, *args, **kwargs)

        return run

    async def run_job(self, handoff, server, _destination, *args, **kwargs):
        return await self.control.interrupt(
            self.client.run_job, handoff, server, self.incoming, *args, **kwargs,
        )


def _safe_job_text(message):
    text = re.sub(r"https?://[^\s]+", "[URL]", str(message))
    if re.search(
        r"cookie|authorization|credential|\b(?:[\w-]*token|[\w-]*grant|session[_ -]?(?:secret|id)|ticket[_ -]id)\b"
        r"|[?&](?:sig|signature|x-amz-[\w-]+)=",
        text, re.I,
    ):
        return "Dettagli della sessione omessi."
    return text[:2000]


class JobReporter:
    """Capture lucidadl download messages and per-track progress for polling."""

    def __init__(self, job: dict[str, Any], control: DownloadControl | None = None) -> None:
        """Attach the reporter to one in-memory dashboard job."""
        self.job = job
        self.control = control
        self._transfer_samples = {}
        self.generation = job.get("generation", 0)
        self.native_transfers = set()
        self.album_index = _library_index
        self.atmos_job_id = job.get("id")
        self.resume_provider = job.get("resume_provider")
        self.automatic_resume = job.get("automatic_resume", False)

    def select_atmos_provider(self, provider):
        self.native_transfers.clear()
        self.job["active_provider"] = provider

    def atmos_request_started(self, provider):
        if provider == self.resume_provider and self.job.pop("automatic_resume", False):
            self.job.setdefault("recovered_providers", []).append(provider)

    def end_publication(self):
        if self.control:
            with self.control.lock:
                self.control.committing = False

    @contextmanager
    def mornye_transfer_scope(self):
        global _mornye_browser_job, _mornye_browser_attempt
        attempt = object()
        token = _verification_attempt.set(attempt)
        _mornye_browser_attempt = attempt
        _mornye_browser_job = self.job
        try:
            with mornye_service.bind_verification_to_bridge(_verification_attempt, attempt):
                yield
        finally:
            _mornye_browser_job = None
            _mornye_browser_attempt = None
            _verification_attempt.reset(token)
            if not _access_state["running"]:
                _access_state.update(cloudflare_required=False, vnc_ready=False)

    def check_storage(self) -> None:
        if self.control is not None:
            self.control.storage_check()

    def check_cancelled(self) -> None:
        if self.control is not None:
            self.control.check()
        self.check_storage()

    def begin_publication(self) -> None:
        if self.control is not None:
            self.control.storage_check()
            self.control.begin_publication()

    def log(self, message: object = "") -> None:
        """Append a bounded diagnostic without URLs or access data."""
        self.job["logs"].append(_safe_job_text(message))
        del self.job["logs"][:-100]

    def note_published(self, files):
        for number, path in files.items():
            track = self.job["tracks"].get(str(number))
            if track is not None:
                track["file"] = str(path)
                track["file_stamp"] = publication_stamp(path)
        self.job["files"] = list(dict.fromkeys([*self.job.get("files", []), *map(str, files.values())]))

    def note_atmos_outcome(self, outcome: dict[str, Any]) -> None:
        self.job["atmos_outcome"] = outcome
        history = self.job.setdefault("atmos_attempts", [])
        history.extend({**attempt, "generation": self.generation} for attempt in outcome["attempts"])
        del history[:-12]

    def mornye_circuit_wait(self, providers: tuple[str, ...], seconds: float) -> None:
        if self.job.get("status") != "downloading" or self.job.get("format") != "flac":
            return
        now = time.monotonic()
        waits = {names: expiry for names, expiry in self.job.get("_circuit_waits", {}).items() if expiry > now}
        waits[providers] = now + seconds
        self.job["_circuit_waits"] = waits

    def clear_mornye_circuit_wait(self) -> None:
        self.job.pop("_circuit_waits", None)

    def begin_mornye_attempt(self, track_numbers: list[int] | None = None) -> None:
        self.job.pop("_verification_closed", None)
        self.job.pop("manual_verification_requested", None)
        self.job.pop("verification_request_id", None)
        self.job.pop("_verification_profile", None)
        self.job.pop("verification_status", None)
        self.job.pop("browser_error", None)
        self.job.pop("verification_backoff", None)
        self.job.pop("browser_viewer_reason", None)
        for number in self.job["tracks"] if track_numbers is None else track_numbers:
            key = str(number)
            track = self.job["tracks"].get(key)
            if track and track["phase"] not in {"complete", "owned", "validated"}:
                self._reset_transfer(key)
                track.pop("provider", None)
                track.update(status="In attesa", phase="queued")
        if _mornye_browser_job is self.job and not _access_state["running"]:
            _access_state["cloudflare_required"] = False

    def mornye_transfer_recovered(self) -> None:
        self.job["_verification_closed"] = True
        for field in ("manual_verification_requested", "verification_request_id", "_verification_profile",
                      "verification_status", "browser_error", "verification_backoff", "browser_viewer_reason"):
            self.job.pop(field, None)

    def mornye_verification_paused(self, namespace: str) -> bool:
        return self.job.get("verification_backoff") == namespace.lower()

    def note_mornye_suspension(self, providers: list[str]) -> None:
        self.job["suspended_providers"] = list(dict.fromkeys(providers))

    def provider(self, key, provider):
        if key in self.job["tracks"] and isinstance(provider, str) and re.fullmatch(r"(?:ext:)?[a-zA-Z0-9_-]{1,32}", provider):
            self.job["tracks"][key]["provider"] = provider

    def audio_quality(self, key, label):
        if key in self.job["tracks"]:
            self.job["tracks"][key]["audio_quality"] = label

    def _reset_transfer(self, key):
        self._transfer_samples.pop(key, None)
        track = self.job["tracks"][key]
        for field in ("bytes_per_second", "eta_seconds", "bytes_received", "bytes_total", "sample_time", "size_conflict"):
            track.pop(field, None)
        track["progress"] = None

    def begin_transfer(self, key, provider):
        if self.generation != self.job.get("generation", 0):
            return
        track = self.job["tracks"][key]
        if track["phase"] in {"complete", "owned", "validated", "publishing"}:
            return
        self._reset_transfer(key)
        track.pop("transferred", None)
        attempt = track.get("attempt", 0) + 1
        track.update(attempt=attempt, phase="queued", status="Verifica disponibilità" if attempt == 1 else "Nuovo tentativo")
        self.provider(key, provider)
        if attempt > 1:
            self.log(f"Traccia {key} · tentativo {attempt} · {provider}")

    def start(self, key: str, label: str) -> None:
        """Record that a track has entered the download queue."""
        previous = self.job["tracks"].get(key, {})
        self._transfer_samples.pop(key, None)
        self.job["tracks"][key] = {
            "label": label, "title": previous.get("title"), "attempt": previous.get("attempt", 0), "status": "In attesa", "phase": "queued", "progress": None,
        }

    def status(self, key: str, message: str) -> None:
        """Update the current provider status for a track."""
        if self.generation != self.job.get("generation", 0):
            return
        if key in self.job["tracks"]:
            track = self.job["tracks"][key]
            phase = {
                "Download in corso...": "downloading",
                "Trasferimento completato": "transferred",
                "Finalizzazione e validazione": "finalizing",
                "Conversione ALAC": "converting",
                "Pubblicazione": "publishing",
                "In attesa di fallback": "waiting",
                "Verifica esito del provider": "waiting",
                "Validata": "validated",
                "Validazione non riuscita": "validation_failed",
            }.get(message)
            # Broadcaster snapshots can repeat a transfer after it has moved on.
            previous_phase = track["phase"]
            if previous_phase in {"owned", "complete", "cancelled"}:
                return
            settled = {"waiting", "publishing", "converting", "finalizing", "validated", "validation_failed", "complete", "error", "cancelled"}
            if phase == "downloading" and (previous_phase == "transferred" or previous_phase in settled):
                return
            if phase == "transferred" and previous_phase in settled:
                track["transferred"] = True
                return
            if phase and phase != "downloading":
                track.pop("eta_seconds", None)
                track.pop("bytes_per_second", None)
            track["status"] = message
            if phase == "downloading" and previous_phase != phase:
                track["progress"] = None
            if phase:
                track["phase"] = phase
            if phase == "transferred":
                self.native_transfers.add(str(key))
            if phase == "transferred" or (phase == "finalizing" and self.job.get("format") == "atmos"):
                track["transferred"] = True
            elif phase == "downloading" and self.job.get("format") != "atmos":
                track["transferred"] = False

    def _clear_recovered_verification(self) -> None:
        if _mornye_browser_job is self.job and self.job.get("verification_status") == "failed":
            self.job.pop("verification_status", None)
            self.job.pop("browser_error", None)
            self.job.pop("browser_viewer_reason", None)

    def progress(self, key: str, downloaded: float, total: float | None) -> None:
        if self.generation != self.job.get("generation", 0):
            return
        track = self.job["tracks"].get(key)
        if not track or track["phase"] not in {"queued", "downloading"}:
            return
        if not math.isfinite(downloaded) or downloaded < track.get("bytes_received", 0):
            return
        if downloaded == track.get("bytes_received") and total == track.get("bytes_total"):
            return
        now = time.monotonic()
        previous = self._transfer_samples.get(key)
        if previous is None:
            self._transfer_samples[key] = (downloaded, now)
        elif now - previous[1] >= 0.4:
            track["bytes_per_second"] = int((downloaded - previous[0]) / (now - previous[1]))
            self._transfer_samples[key] = (downloaded, now)
        if not total or not math.isfinite(total) or total < downloaded:
            total = None
        if total and track.get("bytes_total") and total != track["bytes_total"]:
            track["size_conflict"] = True
        if track.get("size_conflict"):
            total = None
        track.update(bytes_received=downloaded, bytes_total=total, sample_time=time.time())
        track.pop("eta_seconds", None)
        # Bytes can finish before the provider returns, or before validation.
        track["progress"] = int(downloaded * 100 / total) if total and downloaded < total else None
        if total and downloaded < total and track.get("bytes_per_second"):
            track["eta_seconds"] = math.ceil((total - downloaded) / track["bytes_per_second"])
        if downloaded > 0:
            self._clear_recovered_verification()
            track.update(phase="downloading", status="Download in corso...")

    def finish(self, key: str, ok: bool, line: str) -> None:
        """Mark a track complete or failed and retain lucidadl's message."""
        if self.generation != self.job.get("generation", 0):
            return
        if key in self.job["tracks"]:
            if self.job["tracks"][key]["phase"] in {"owned", "complete", "cancelled"}:
                return
            self._reset_transfer(key)
            self.job["tracks"][key]["status"] = "Completata" if ok else "Errore"
            self.job["tracks"][key]["progress"] = 100 if ok else None
            self.job["tracks"][key]["phase"] = "complete" if ok else "error"
        self.log(line)

    def close(self) -> None:
        """Satisfy lucidadl's reporter contract; no resources need closing."""


@app.get("/")
async def dashboard() -> FileResponse:
    """Serve the single-page music dashboard."""
    return FileResponse(APP_DIR / "static" / "index.html", headers={"Cache-Control": "no-cache"})


def _storage_status():
    result = []
    for storage in _storages().values():
        try:
            identity, runtime = storage.snapshot()
            _storage_identity(storage, (identity, runtime))
            free = storage.free(runtime)
        except StorageUnavailable:
            free = None
        result.append({"id": storage.id, "path": str(storage.root), "writable": storage.writable,
                       "online": free is not None, "free_bytes": free})
    return result


@app.get("/api/library/storages")
async def library_storage_status():
    return {"storages": _storage_status()}


class LucidaTransferReporter(JobReporter):
    def __init__(self, job, track_urls):
        super().__init__(job)
        self.numbers = {url: str(number) for number, url in track_urls.items()}

    def start(self, key, label):
        number = self.numbers.get(key)
        if number in self.job["tracks"]:
            super().start(number, self.job["tracks"][number]["label"])
            self.provider(number, "ext:amazon")

    def status(self, key, message):
        super().status(self.numbers.get(key), _safe_job_text(message))

    def progress(self, key, downloaded, total):
        super().progress(self.numbers.get(key), downloaded, total)

    def finish(self, key, success, message):
        number = self.numbers.get(key)
        if success:
            super().status(number, "Trasferimento completato")
        else:
            super().finish(number, False, _safe_job_text(message))




@app.get("/api/settings")
async def get_settings() -> dict[str, Any]:
    """Return current provider and destination settings."""
    settings = _read_settings()
    storage = _storages().get(settings["storage"], _storages()["music"])
    try:
        destination = storage.destination(settings["music_folder"])
    except ValueError:
        destination = storage.root
    return {
        **settings,
        "music_root": str(storage.root),
        "storages": _storage_status(),
        "music_directory": str(destination),
    }


@app.put("/api/settings")
async def update_settings(body: SettingsRequest) -> dict[str, Any]:
    """Validate and save a provider plus a destination under /music."""
    if body.service not in ALLOWED_SERVICES:
        raise HTTPException(status_code=422, detail="Sorgente non supportata da lucidadl.")
    previous = _read_settings()
    storage_id = body.storage or previous.get("storage", "music")
    folder = body.music_folder.strip()
    if storage_id != previous.get("storage") or folder != previous["music_folder"]:
        storage, destination, _ = _storage_destination(storage_id, folder)
        folder = str(destination.relative_to(storage.root))
        if folder == ".":
            folder = ""
    order = body.flac_providers if body.flac_providers is not None else previous.get("flac_providers")
    settings = {"service": body.service, "music_folder": folder, "storage": storage_id,
                "flac_providers": mornye_service.flac_provider_order(order)}
    _write_settings(settings)
    _store_cache.clear()
    _artist_releases_cache.clear()
    return await get_settings()


def _clear_stale_browser_locks() -> None:
    """Remove leftover Chromium singleton lock files when no browser is running."""
    profile_dir = Path(paths.PROFILE_DIR)
    for name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
        lock_file = profile_dir / name
        if lock_file.exists() or lock_file.is_symlink():
            try:
                lock_file.unlink()
            except OSError:
                pass


def _mark_profile_cleanly_exited() -> None:
    """Clear Chrome's crash-restore state so reopening never shows session-error popups."""
    prefs_file = Path(paths.PROFILE_DIR) / "Default" / "Preferences"
    if not prefs_file.is_file():
        return
    try:
        data = json.loads(prefs_file.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return
        profile = data.setdefault("profile", {})
        if isinstance(profile, dict):
            profile["exit_type"] = "Normal"
            profile["exited_cleanly"] = True
        tmp_file = prefs_file.with_suffix(".tmp")
        tmp_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp_file.replace(prefs_file)
    except (OSError, ValueError):
        pass


def _invalidate_clearance() -> None:
    """Delete the persisted Cloudflare clearance so the dashboard prompts re-preparation."""
    clearance_path = Path(paths.CLEARANCE_PATH)
    try:
        if clearance_path.exists():
            clearance_path.unlink()
    except OSError:
        pass


def _invalidate_on_session_error(exc: Exception) -> None:
    """Invalidate saved clearance when an error indicates lost connectivity or expired session."""
    if isinstance(exc, (httpx.HTTPError, OSError, TimeoutError)):
        _invalidate_clearance()
        return
    text = str(exc).lower()
    markers = (
        "403", "cloudflare", "clearance", "challenge", "forbidden",
        "browser", "closed", "connect", "timeout", "dns", "network", "ssl", "reset",
    )
    if any(marker in text for marker in markers):
        _invalidate_clearance()


async def _has_internet() -> bool:
    """Check whether lucida.to is reachable, caching the result briefly to avoid spam."""
    now = time.monotonic()
    if now - _connectivity_cache["checked_at"] < 15.0:
        return bool(_connectivity_cache["online"])
    online = False
    try:
        _reader, writer = await asyncio.wait_for(
            asyncio.open_connection("lucida.to", 443), timeout=2.5
        )
        writer.close()
        await writer.wait_closed()
        online = True
    except (OSError, asyncio.TimeoutError):
        online = False
    _connectivity_cache["checked_at"] = now
    _connectivity_cache["online"] = online
    return online


async def _wait_for_port(host: str, port: int, timeout: float = 4.0) -> bool:
    """Wait briefly for the local server to send an RFB protocol greeting."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        writer = None
        try:
            async with asyncio.timeout(max(0, deadline - time.monotonic())):
                reader, writer = await asyncio.open_connection(host, port)
                greeting = await reader.readexactly(12)
                return re.fullmatch(rb"RFB \d{3}\.\d{3}\n", greeting) is not None
        except (OSError, EOFError, TimeoutError):
            pass
        finally:
            if writer is not None:
                writer.close()
        await asyncio.sleep(0.15)
    return False


_SOLVER_LOGGERS = ("mornye.extensions_plugins.solver", "mornye.core.solver", "solver")
_SIGNED_SESSION_LOGGERS = (
    "mornye.extensions_plugins.signed_session_mobile",
    "mornye.core.signed_session_mobile",
)
_SOLVER_LAUNCH = re.compile(
    r"^\[solver\] Chromium launch options prepared: [^\r\n]*?\bprofile_dir=(/[^\r\n]+?) hidden=(?:True|False)\b",
    re.I,
)
_SIGNED_SCOPE = re.compile(r"^\[signed_session:([a-z0-9._-]{1,64})\]\s*", re.I)
_VERIFICATION_FAILURE = re.compile(r"automatic turnstile verification failed|turnstile automatico fallito", re.I)


def _verification_event(name: str, message: str) -> tuple[str, str | None]:
    """Extract only the event and the profile or namespace that identifies it."""
    msg = message.lower()
    if name in _SOLVER_LOGGERS and (launch := _SOLVER_LAUNCH.match(message)):
        return "automatic", launch[1]
    if name in _SIGNED_SESSION_LOGGERS:
        scope = _SIGNED_SCOPE.match(msg)
        detail = msg[scope.end():] if scope else msg
        namespace = scope[1] if scope else None
        if _VERIFICATION_FAILURE.match(detail):
            return ("failed_backoff" if "no new verification for" in detail else "failed"), namespace
        if detail.startswith("verification paused") or "no new verification for" in detail:
            return "backoff", namespace
        if msg.startswith("[signed_session] verification required: https://"):
            return "manual", None
        if scope and detail.startswith(("ticket requested", "fetching audio")):
            return "complete", namespace
    if name == "mornye" or name in (*_SOLVER_LOGGERS, *_SIGNED_SESSION_LOGGERS) or name.startswith("pydoll"):
        if "error in cloudflare bypass" in msg:
            return "failed", None
        if msg.startswith("verification paused"):
            return "backoff", None
    return "", None


class _VerificationLogFilter(logging.Filter):
    """Keep the private event fields out of rendered signed-session messages."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except (TypeError, ValueError):
            return False
        event, detail = _verification_event(record.name, message)
        record._proxi_verification_event = event, detail
        if record.name in _SIGNED_SESSION_LOGGERS:
            # Paths, error bodies and exception details can contain signed data.
            msg = message.lower()
            status = re.search(r"HTTP (\d{3})\b", message)
            label = {
                "failed": "automatic Turnstile verification failed",
                "failed_backoff": "automatic Turnstile verification failed (verification paused)",
                "backoff": "Verification paused",
                "manual": "[signed_session] Verification required:",
            }.get(event)
            if event == "complete":
                label = "Ticket requested" if "ticket requested" in msg else "Fetching audio"
            elif "ticket returned" in msg or "ticket granted" in msg:
                label = "Ticket returned"
            elif "audio timeout" in msg:
                label = "audio timeout"
            elif status and "audio source responded" in msg:
                label = f"Audio source responded HTTP {status[1]}"
            elif status and "ticket not returned" in msg:
                label = f"Ticket NOT returned — HTTP {status[1]}"
            if label is None:
                if not status and record.levelno < logging.WARNING:
                    return False
                label = "Signed-session request"
                if status:
                    label += f" (HTTP {status[1]})"
            message = label
        elif event == "automatic":
            message = "[solver] Chromium launch options prepared"
        else:
            message = _safe_job_text(message)
        record.msg, record.args = message, ()
        record.exc_info = record.exc_text = record.stack_info = None
        return True


class _CloudflareLogHandler(logging.Handler):
    """Apply browser lifecycle events to the active native transfer only."""

    def emit(self, record: logging.LogRecord) -> None:
        job = _mornye_browser_job
        attempt = _verification_attempt.get()
        if (job is None or attempt is None or attempt is not _mornye_browser_attempt
                or job.get("status") in _VERIFICATION_INACTIVE_JOB_STATUSES
                or job.get("_verification_closed")):
            return
        try:
            event, detail = getattr(record, "_proxi_verification_event", None) or _verification_event(
                record.name, record.getMessage()
            )
        except (TypeError, ValueError):
            return
        if event in {"failed", "failed_backoff"}:
            if job.get("format") == "flac" and detail:
                job["_flac_turnstile_failed"] = detail
            job.pop("manual_verification_requested", None)
            job["browser_error"] = _MORNYE_BROWSER_ERROR
            if job.get("verification_status") != "backoff":
                job["verification_status"] = "failed"
        if event in {"backoff", "failed_backoff"}:
            job.pop("manual_verification_requested", None)
            provider = job.get("active_provider")
            scope = mornye_service._signed_session_scope(provider) if provider and not detail else None
            job["verification_backoff"] = detail or (scope[0] if scope else provider)
            job["verification_status"] = "backoff"
            job.setdefault("browser_error", _MORNYE_VERIFICATION_BACKOFF)
        elif event == "manual" and job.get("verification_status") not in {"backoff", "complete", "failed"}:
            if not job.get("verification_request_id"):
                job["verification_request_id"] = uuid.uuid4().hex
            job["manual_verification_requested"] = True
            job["verification_status"] = "manual"
        elif event == "automatic":
            # A legacy manual notification can arrive before Chromium options.
            if detail != job.get("_verification_profile"):
                if not job.get("manual_verification_requested") or job.get("_verification_profile"):
                    job["verification_request_id"] = uuid.uuid4().hex
                    job.pop("manual_verification_requested", None)
                    job["verification_status"] = "automatic"
                job["_verification_profile"] = detail
                job.pop("browser_error", None)
                job.pop("verification_backoff", None)
        elif event == "complete" and job.get("verification_status") in {"manual", "automatic", "failed"}:
            job["verification_status"] = "complete"
            if detail == job.get("_flac_turnstile_failed"):
                job.pop("_flac_turnstile_failed", None)
            job.pop("manual_verification_requested", None)
            job.pop("browser_error", None)
            job.pop("browser_viewer_reason", None)


_cloudflare_log_handler = _CloudflareLogHandler()
_verification_log_filter = _VerificationLogFilter()


def _install_cloudflare_log_handler() -> None:
    """Enable just the lifecycle emitters, independently of Mornye client log levels."""
    for name in (*_SOLVER_LOGGERS, *_SIGNED_SESSION_LOGGERS):
        source = logging.getLogger(name)
        source.addFilter(_verification_log_filter)
        source.setLevel(logging.INFO)
    for name in ("mornye", "solver", "pydoll"):
        logging.getLogger(name).addHandler(_cloudflare_log_handler)


async def _start_vnc_server(
    display: str | None = None, *, port: int = VNC_PORT, window_id: str | None = None, view_only: bool = True
) -> asyncio.subprocess.Process | None:
    """Start an on-demand local-only x11vnc server attached to Xvfb."""
    resolved_display = (display or os.environ.get("DISPLAY", ":99")).strip() or ":99"
    if not shutil.which("x11vnc"):
        return None
    proc = await asyncio.create_subprocess_exec(
        "x11vnc",
        "-display",
        resolved_display,
        "-listen",
        VNC_HOST,
        "-rfbport",
        str(port),
        "-nopw",
        "-forever",
        "-shared",
        "-noxdamage",
        "-xkb",
        "-quiet",
        *(("-id", window_id, "-nosel", "-localhost") if window_id else ()),
        *(("-viewonly",) if window_id and view_only else ()),
        stdout=asyncio.subprocess.DEVNULL,
    )
    ready = False
    try:
        ready = await _wait_for_port(VNC_HOST, port) and proc.returncode is None
        if ready:
            return proc
        logger.warning("⚠  x11vnc did not become ready on %s:%s", VNC_HOST, port)
        return None
    finally:
        if not ready:
            await _stop_process(proc)


async def _stop_process(proc: asyncio.subprocess.Process | None) -> None:
    """Gracefully terminate a helper subprocess."""
    if proc is None or proc.returncode is not None:
        return
    try:
        proc.terminate()
    except ProcessLookupError:
        await proc.wait()
        return
    try:
        await asyncio.wait_for(proc.wait(), timeout=3.0)
    except asyncio.TimeoutError:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        await proc.wait()


def _x11_window_info(display: str, *args: str) -> str:
    """Query the selected X server with Uvicorn's inherited XAUTHORITY."""
    try:
        return subprocess.check_output(
            ["xwininfo", "-display", display, *args],
            env={**os.environ, "LC_ALL": "C"},
            stderr=subprocess.DEVNULL, text=True, timeout=1,
        )
    except (OSError, subprocess.SubprocessError):
        return ""


def _window_uses_profile(display: str, window_id: str, profile: str) -> bool:
    try:
        prop = subprocess.check_output(
            ["xprop", "-display", display, "-id", window_id, "_NET_WM_PID"],
            text=True, stderr=subprocess.DEVNULL, timeout=1,
        )
        pid = re.fullmatch(r"_NET_WM_PID\(CARDINAL\) = ([1-9]\d*)\s*", prop)
        if pid:
            args = Path(f"/proc/{pid[1]}/cmdline").read_bytes().split(b"\0")
            return os.fsencode(f"--user-data-dir={profile}") in args
    except (OSError, subprocess.SubprocessError):
        pass
    return False


def _visible_chromium_window(
    display: str, test_title: str | None = None, profile: str | None = None,
) -> str | None:
    root = _x11_window_info(display, "-root", "-tree", "-stats")
    screen = _x11_geometry(root)
    if test_title is None and screen is None:
        return None
    for line in root.splitlines():
        window = re.match(r'^\s*(0x[0-9a-f]+)\s+".*":\s+\("([^"]*)" "([^"]*)"\)', line, re.I)
        if not window:
            continue
        window_class = " ".join(window.groups()[1:]).lower()
        is_test = VNC_TEST_CLASS.lower() in window_class or VNC_TEST_TITLE in line
        if test_title is None and (is_test or not re.search("chrome|chromium", window_class)):
            continue
        if test_title is not None and test_title not in line:
            continue
        window_id = window[1]
        info = _x11_window_info(display, "-id", window_id, "-stats")
        if "Map State: IsViewable" not in info:
            continue
        if test_title is not None:
            return window_id
        geometry = _x11_geometry(info)
        if geometry is None or screen is None:
            continue
        _, _, screen_width, screen_height = screen
        x, y, width, height = geometry
        if x < screen_width and y < screen_height and x + width > 0 and y + height > 0:
            if profile is None or _window_uses_profile(display, window_id, profile):
                return window_id
    return None


def _x11_geometry(info: str) -> tuple[int, int, int, int] | None:
    match = re.search(
        r"Absolute upper-left X:\s*(-?\d+)\s+Absolute upper-left Y:\s*(-?\d+)"
        r".*?\n\s*Width:\s*(\d+)\s+Height:\s*(\d+)",
        info, re.DOTALL,
    )
    if match is None:
        return None
    x, y, width, height = map(int, match.groups())
    return x, y, width, height


def _active_verification(job) -> str | None:
    if (job is not None and job is _mornye_browser_job and not _access_state["running"]
            and job.get("status") not in _VERIFICATION_INACTIVE_JOB_STATUSES
            and job.get("verification_status") in {"automatic", "manual"}):
        return job.get("verification_request_id")
    return None


async def _watch_display_browsers() -> None:
    """Expose only the Chromium window belonging to the current verification."""
    global _display_vnc_proc, _display_vnc_target
    try:
        while True:
            await asyncio.sleep(1.0)
            if _access_state["running"]:
                continue
            try:
                job = _mornye_browser_job
                request_id = _active_verification(job)
                profile = job.get("_verification_profile") if request_id else None
                display = os.environ.get("DISPLAY", ":99").strip() or ":99"
                window = await asyncio.to_thread(_visible_chromium_window, display, None, profile) if profile else None
                target = (display, window, request_id) if window else None
                if _access_state["running"]:
                    continue
                if target != _display_vnc_target or not request_id:
                    _access_state.update(vnc_ready=False, cloudflare_required=False)
                    if _display_vnc_proc is not None:
                        await _stop_process(_display_vnc_proc)
                    _display_vnc_proc = _display_vnc_target = None
                if target and NOVNC_DIR.is_dir() and _active_verification(job) == request_id:
                    if _display_vnc_proc is None or _display_vnc_proc.returncode is not None:
                        _display_vnc_proc = await _start_vnc_server(
                            display, port=VNC_PORT, window_id=window, view_only=False,
                        )
                        if _display_vnc_proc is not None:
                            _display_vnc_target = target
                    if _display_vnc_proc is not None and _display_vnc_proc.returncode is None:
                        ready = await asyncio.to_thread(_visible_chromium_window, display, None, profile) == window
                        if _active_verification(job) == request_id and ready:
                            _access_state.update(vnc_ready=True, cloudflare_required=job["verification_status"] == "manual")
                            job.pop("browser_viewer_reason", None)
                            continue
                        if not _access_state["running"]:
                            _access_state.update(vnc_ready=False, cloudflare_required=False)
                        await _stop_process(_display_vnc_proc)
                        _display_vnc_proc = _display_vnc_target = None
                if not _access_state["running"]:
                    _access_state.update(vnc_ready=False, cloudflare_required=False)
            except Exception:
                if not _access_state["running"]:
                    _access_state.update(vnc_ready=False, cloudflare_required=False)
                logger.debug("DISPLAY watcher tick failed", exc_info=True)
    finally:
        if not _access_state["running"]:
            _access_state.update(vnc_ready=False, cloudflare_required=False)
        if _display_vnc_proc is not None:
            await _stop_process(_display_vnc_proc)
        _display_vnc_proc = _display_vnc_target = None


def _ensure_display_watcher() -> None:
    """Start the background Xvfb DISPLAY watcher once."""
    global _display_watcher_task
    if _display_watcher_task is None or _display_watcher_task.done():
        _display_watcher_task = asyncio.create_task(_watch_display_browsers())


async def _run_access_prepare() -> None:
    """Launch visible Chromium in Xvfb with on-demand noVNC so the user can clear Cloudflare."""
    vnc_proc: asyncio.subprocess.Process | None = None
    async with _access_lock:
        try:
            logger.info("Starting lucida.to session preparation...")
            if not await chromium_installed() and not await install_chromium():
                raise RuntimeError("Chromium non è stato installato. Riprova dalla dashboard.")
            _clear_stale_browser_locks()
            _mark_profile_cleanly_exited()
            vnc_proc = await _start_vnc_server()
            has_novnc = vnc_proc is not None and NOVNC_DIR.is_dir()
            _access_state["vnc_ready"] = has_novnc
            _access_state["cloudflare_required"] = has_novnc
            _access_state["remote_browser_url"] = REMOTE_BROWSER_URL
            _access_state["message"] = (
                "Browser aperto: se Cloudflare richiede verifica, clicca 'Apri browser remoto'."
                if has_novnc
                else "Verifica accesso a lucida.to in corso..."
            )
            await acquire_clearance(hidden=False)
            _access_state.update(
                running=False,
                vnc_ready=False,
                cloudflare_required=False,
                status="ready",
                message="Sessione lucida.to preparata.",
            )
            logger.info("✔  lucida.to session prepared successfully")
        except Exception as exc:
            _access_state.update(
                running=False,
                vnc_ready=False,
                cloudflare_required=False,
                status="error",
                message=f"Preparazione sessione non riuscita: {exc}",
            )
            logger.warning("⚠  lucida.to session preparation failed: %s", exc)
        finally:
            _access_state["running"] = False
            _access_state["vnc_ready"] = False
            _access_state["cloudflare_required"] = False
            await _stop_process(vnc_proc)
            _clear_stale_browser_locks()
            _mark_profile_cleanly_exited()


def _browser_status() -> dict[str, Any]:
    job = _mornye_browser_job
    mornye_verification = job is not None and not _access_state["running"]
    request_id = _active_verification(job)
    ready = bool(_access_state["vnc_ready"] and (
        _access_state["running"] or (
            request_id and _display_vnc_target and _display_vnc_target[2] == request_id
            and _display_vnc_proc and _display_vnc_proc.returncode is None
        )
    ))
    remote_url = _access_state.get("remote_browser_url", REMOTE_BROWSER_URL)
    if request_id:
        remote_url = "/vnc/vnc.html?" + urlencode({
            "autoconnect": "true", "resize": "scale",
            "path": f"vnc/websockify?verification={request_id}",
        })
    return {
        "vnc_ready": ready,
        "cloudflare_required": ready and _access_state["cloudflare_required"],
        "verification_status": job.get("verification_status") if mornye_verification else None,
        "verification_request_id": request_id,
        "verification_job_id": job.get("id") if request_id else None,
        "browser_snapshot": time.monotonic_ns() // 1000,
        "remote_browser_url": remote_url,
    }



async def _build_session_status() -> dict[str, Any]:
    """Verify lucidadl session/cookie files in LUCIDADL_HOME and return live prepare state."""
    lucidadl_home = Path(os.environ.get("LUCIDADL_HOME", "/data/lucidadl"))
    clearance_path = Path(paths.CLEARANCE_PATH)
    session_exists = False
    try:
        session_exists = clearance_path.is_file() and clearance_path.stat().st_size > 0
    except OSError:
        session_exists = False

    _clearance, user_agent = load_clearance()
    ready = bool(user_agent) and session_exists
    if ready and not _access_state["running"]:
        if not await _has_internet():
            _invalidate_clearance()
            ready = False
            session_exists = False
    return {
        "ready": ready,
        "valid": ready,
        "session_exists": session_exists,
        "running": _access_state["running"],
        **_browser_status(),
        "status": _access_state["status"],
        "message": _access_state["message"],
        "lucidadl_home": str(lucidadl_home),
        "library_revision": _library_index.revision,
        "library_scan": _library_index.progress_status(),
    }


@app.get("/api/session-status")
async def session_status() -> dict[str, Any]:
    """Verify whether lucidadl session/cookie files exist and are valid."""
    return await _build_session_status()


@app.get("/api/access")
async def access_status() -> dict[str, Any]:
    """Report whether lucidadl has a saved browser session and live prepare state."""
    return await _build_session_status()


@app.get("/api/artwork")
async def artwork_image(url: str) -> Response:
    """Proxy approved catalog artwork so browsers need no cross-origin access."""
    if not _is_artwork_url(url):
        raise HTTPException(status_code=422, detail="Host copertina non consentito.")
    try:
        async with httpx.AsyncClient(timeout=8, follow_redirects=False) as client:
            response = await client.get(url)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="Copertina non raggiungibile.") from exc
    media_type = response.headers.get("content-type", "").split(";", 1)[0].lower()
    if response.status_code != 200 or not media_type.startswith("image/"):
        raise HTTPException(status_code=404, detail="Copertina non disponibile.")
    if len(response.content) > 5 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Copertina troppo grande.")
    return Response(
        content=response.content,
        media_type=media_type,
        headers={"Cache-Control": "public, max-age=604800"},
    )


@app.post("/api/access/prepare", status_code=202)
async def prepare_access() -> dict[str, Any]:
    """Start lucidadl's browser clearance flow inside Xvfb with optional noVNC access."""
    if _access_state["running"] or _access_lock.locked():
        return dict(_access_state)
    _access_state.update(
        running=True,
        vnc_ready=False,
        status="preparing",
        message="Avvio del browser remoto in corso...",
    )
    asyncio.create_task(_run_access_prepare())
    return dict(_access_state)


async def _run_vnc_test(token: str, started: asyncio.Future[str | None]) -> None:
    global _vnc_test_ready
    title = f"{VNC_TEST_TITLE} {token}"
    proc = None
    try:
        from playwright.async_api import async_playwright

        display = os.environ["DISPLAY"]
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                headless=False,
                executable_path=mornye_service._find_chrome_binary() or None,
                env={**os.environ, "DISPLAY": display},
                args=[f"--class={VNC_TEST_CLASS}", "--ozone-platform=x11"],
                timeout=10000,
            )
            try:
                page = await browser.new_page()
                await page.set_content(
                    f"<title>{title}</title><h1>Test browser virtuale</h1>"
                    "<p>Se leggi questo messaggio, noVNC sta ricevendo l’immagine di Chromium.</p>",
                    timeout=3000,
                )
                deadline = time.monotonic() + 4
                window_id = None
                while time.monotonic() < deadline:
                    window_id = await asyncio.to_thread(_visible_chromium_window, display, title)
                    if window_id:
                        break
                    await asyncio.sleep(0.15)
                if window_id is None:
                    raise RuntimeError("Nessuna finestra Chromium visibile sul display X11.")
                proc = await _start_vnc_server(display, port=VNC_TEST_PORT, window_id=window_id)
                if proc is None:
                    raise RuntimeError("Server VNC di test non disponibile.")
                _vnc_test_ready = True
                started.set_result(None)
                deadline = time.monotonic() + 120
                while browser.is_connected() and proc.returncode is None and time.monotonic() < deadline:
                    await asyncio.sleep(1)
            finally:
                _vnc_test_ready = False
                await _stop_process(proc)
                await browser.close()
    except Exception as exc:
        logger.warning("Test browser virtuale: %s", exc)
    finally:
        if not started.done():
            started.set_result("Test browser virtuale non riuscito. Consulta i log di Proxi Library.")


@app.post("/api/access/browser-test")
async def start_browser_test() -> dict[str, str]:
    global _vnc_test_task, _vnc_test_token
    if _vnc_test_task is not None and not _vnc_test_task.done():
        raise HTTPException(409, "Test browser virtuale già in corso.")
    if not os.environ.get("DISPLAY") or not NOVNC_DIR.is_dir():
        raise HTTPException(503, "Display X11 o noVNC non disponibile.")
    token = _vnc_test_token = uuid.uuid4().hex
    started = asyncio.get_running_loop().create_future()
    task = _vnc_test_task = asyncio.create_task(_run_vnc_test(token, started))
    try:
        error = await asyncio.shield(started)
    except asyncio.CancelledError:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        raise
    if error:
        raise HTTPException(503, error)
    query = urlencode({
        "autoconnect": "true", "resize": "scale", "view_only": "true",
        "path": f"vnc/websockify?test={token}",
    })
    return {"token": token, "url": f"/vnc/vnc.html?{query}"}


@app.delete("/api/access/browser-test/{token}", status_code=204)
async def stop_browser_test(token: str) -> Response:
    if token == _vnc_test_token:
        await _close_browser_test()
    return Response(status_code=204)


@app.on_event("shutdown")
async def _close_browser_test() -> None:
    task = _vnc_test_task
    if task is not None and not task.done():
        if not task.cancelling():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@app.websocket("/vnc/websockify")
@app.websocket("/websockify")
async def vnc_websockify(websocket: WebSocket) -> None:
    """Bridge browser noVNC WebSocket traffic to the local x11vnc TCP socket."""
    port = VNC_PORT
    token = websocket.query_params.get("test")
    request_id = websocket.query_params.get("verification")
    if token is not None:
        if not _vnc_test_ready or token != _vnc_test_token:
            await websocket.close(code=1008)
            return
        port = VNC_TEST_PORT
    elif not _access_state["running"] or request_id is not None:
        job = _mornye_browser_job
        status = _browser_status()
        if not request_id or request_id != status["verification_request_id"] or not status["vnc_ready"]:
            await websocket.close(code=1013)
            return
        target = _display_vnc_target
        window = await asyncio.to_thread(_visible_chromium_window, target[0], None, job["_verification_profile"])
        if (window != target[1] or target != _display_vnc_target
                or _active_verification(job) != request_id or not _browser_status()["vnc_ready"]):
            await websocket.close(code=1013)
            return
    offered = [
        item.strip()
        for item in websocket.headers.get("sec-websocket-protocol", "").split(",")
        if item.strip()
    ]
    subprotocol = "binary" if "binary" in offered else (offered[0] if offered else None)
    await websocket.accept(subprotocol=subprotocol)
    try:
        reader, writer = await asyncio.open_connection(VNC_HOST, port)
    except OSError as exc:
        if token is None:
            logger.info("Remote browser connection closed: x11vnc unavailable (port=%d, errno=%s)", port, exc.errno)
        await websocket.close(code=1013)
        return
    if token is None and request_id is not None and _active_verification(job) != request_id:
        writer.close()
        await websocket.close(code=1013)
        return

    async def tcp_to_ws() -> None:
        try:
            while True:
                chunk = await reader.read(65536)
                if not chunk:
                    break
                await websocket.send_bytes(chunk)
        except (WebSocketDisconnect, OSError):
            pass

    async def ws_to_tcp() -> None:
        try:
            while True:
                data = await websocket.receive_bytes()
                writer.write(data)
                await writer.drain()
        except (WebSocketDisconnect, OSError):
            pass

    tasks = {
        asyncio.create_task(tcp_to_ws()),
        asyncio.create_task(ws_to_tcp()),
    }
    try:
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            if not task.cancelled():
                task.exception()
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass
        try:
            await websocket.close()
        except Exception:
            pass


# Mount /vnc static assets AFTER /vnc/websockify so StaticFiles does not intercept the WebSocket.
if NOVNC_DIR.is_dir():
    app.mount("/vnc", StaticFiles(directory=NOVNC_DIR), name="novnc")


def _register_candidate(
    kind: str,
    item: dict[str, Any],
    service: str,
    artwork_url: str = "",
    preview_url: str = "",
    match: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Store a verified lucida.to item in _candidates and return its public card payload."""
    item_copy = dict(item)
    if artwork_url:
        item_copy["artwork_url"] = artwork_url
    if preview_url:
        item_copy["preview_url"] = preview_url
    title = item_copy.get("title") or "Titolo sconosciuto"
    artist = item_copy.get("artist") or "Artista sconosciuto"
    album = item_copy.get("album") or ""
    if match is None:
        match = _card_matches([(kind, item_copy, service)])[0]
    candidate_id = uuid.uuid4().hex
    _candidates[candidate_id] = {
        "id": candidate_id,
        "kind": kind,
        "item": item_copy,
        "service": service,
        "expires_at": time.time() + CANDIDATE_TTL_SECONDS,
        "preview": None,
    }
    return {
        "id": candidate_id,
        "kind": kind,
        "title": title,
        "artist": artist,
        "album": album,
        "artwork_url": item_copy.get("artwork_url", ""),
        "preview_url": item_copy.get("preview_url", ""),
        **_public_ownership(match),
        "identity": _public_identity(item_copy, kind),
        "navigation": artist_catalog.navigation(item_copy, kind, _is_artwork_url),
        "service": service,
        "availability": {"flac": None, "atmos": None},
    }


async def _enrich_store_items(
    pairs: list[tuple[str, dict[str, Any]]],
    service: str,
    query_hint: str = "",
) -> list[dict[str, Any]]:
    """Register Store candidates and resolve artwork. Audio previews are fetched on play."""
    if not pairs:
        return []
    artwork_albums, artwork_tracks = (
        await asyncio.gather(
            _fetch_artwork_catalog(query_hint, "album"),
            _fetch_artwork_catalog(query_hint, "track"),
        )
        if query_hint and not (
            service == "proxi-mornye" and all(
                _is_artwork_url(str(item.get("artwork_url") or item.get("cover_url") or ""))
                for _, item in pairs
            )
        )
        else ([], [])
    )
    art_sem = asyncio.Semaphore(4)

    async def resolve_art(kind: str, item: dict[str, Any]) -> str:
        existing_art = str(item.get("artwork_url") or item.get("cover_url") or "").strip()
        if service == "proxi-mornye" and existing_art and _is_artwork_url(existing_art):
            return existing_art
        return await _candidate_artwork(
            item, kind, query_hint, artwork_albums, artwork_tracks, art_sem
        )

    artworks = await asyncio.gather(*(resolve_art(kind, item) for kind, item in pairs))
    matches = await asyncio.to_thread(_card_matches, [(kind, item, service) for kind, item in pairs])
    return [
        _register_candidate(
            kind, item, service, artwork_url=art,
            preview_url=str(item.get("preview_url") or ""), match=match
        )
        for (kind, item), art, match in zip(pairs, artworks, matches)
    ]


@app.get("/api/preview-audio")
async def preview_audio(title: str, artist: str = "", refresh: bool = True) -> dict[str, str]:
    """Fetch a fresh 30-second Deezer preview URL on demand."""
    clean_title = title.strip()
    if not clean_title:
        raise HTTPException(status_code=422, detail="Titolo mancante per l'anteprima audio.")
    url = await _fetch_deezer_preview(clean_title, artist.strip(), force_refresh=refresh)
    return {"preview_url": url}


async def _open_deezer_preview_stream(client, method: str, url: str, headers: dict[str, str]):
    for _ in range(3):
        if not _is_deezer_preview_url(url):
            raise HTTPException(502, "Origine dell’anteprima non valida.")
        response = await client.send(client.build_request(method, url, headers=headers), stream=True)
        if response.status_code not in (301, 302, 303, 307, 308):
            return response
        location = response.headers.get("location")
        await response.aclose()
        if not location:
            break
        url = urljoin(url, location)
    raise HTTPException(502, "Reindirizzamento dell’anteprima non valido.")


# Public previews only. Bounded, short-lived memory cache also serves Safari byte probes.
_PREVIEW_AUDIO_CACHE: dict[tuple[str, str], tuple[float, bytes]] = {}
_PREVIEW_AUDIO_TASKS: dict[tuple[str, str], asyncio.Task] = {}


async def _load_preview_audio(title: str, artist: str, deezer_id: str = "") -> bytes:
    async def resolve(stale=None):
        if deezer_id:
            try:
                native_url = await artist_catalog.deezer_preview(deezer_id, refresh=bool(stale))
            except artist_catalog.CatalogError as exc:
                raise HTTPException(exc.status, str(exc)) from exc
            return native_url if _is_deezer_preview_url(native_url) else ""
        if stale:
            return await _fetch_deezer_preview(title, artist, force_refresh=True, stale_url=stale)
        return await _fetch_deezer_preview(title, artist)

    url = await resolve()
    if not url:
        raise HTTPException(404, "Anteprima Deezer non disponibile.")
    async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
        for attempt in range(2):
            response = await _open_deezer_preview_stream(client, "GET", url, {"Accept-Encoding": "identity"})
            try:
                if response.status_code in (401, 403, 404, 410) and not attempt:
                    refreshed = await resolve(url)
                    if refreshed and refreshed != url:
                        url = refreshed
                        continue
                if response.status_code in (404, 410):
                    raise HTTPException(404, "Anteprima Deezer non disponibile.")
                content_type = response.headers.get("content-type", "").split(";", 1)[0].lower().strip()
                if (response.status_code != 200 or content_type not in
                        ("audio/mpeg", "audio/mp3", "audio/x-mpeg", "application/octet-stream")
                        or response.headers.get("content-encoding", "identity").lower() != "identity"):
                    logger.warning("Preview proxy: upstream status=%s, audio_type_valid=%s", response.status_code, content_type.startswith("audio/"))
                    raise HTTPException(502, "Anteprima Deezer temporaneamente non riproducibile.")
                data = bytearray()
                async for chunk in response.aiter_raw():
                    data.extend(chunk)
                    if len(data) > 2 * 1024 * 1024:
                        raise HTTPException(502, "Dimensione anteprima non valida.")
                length = response.headers.get("content-length")
                if not data or (length is not None and length != str(len(data))):
                    raise HTTPException(502, "Anteprima incompleta.")
                if not (data.startswith(b"ID3") or (len(data) > 1 and data[0] == 255 and data[1] & 224 == 224)):
                    raise HTTPException(502, "Formato anteprima non valido.")
                return bytes(data)
            finally:
                await response.aclose()
    raise HTTPException(502, "Anteprima non disponibile.")


async def _cached_preview_audio(key: tuple[str, str], title: str, artist: str, deezer_id: str = "") -> bytes:
    try:
        data = await (_load_preview_audio(title, artist, deezer_id) if deezer_id else _load_preview_audio(title, artist))
        now = time.monotonic()
        for old_key, (expires, _) in list(_PREVIEW_AUDIO_CACHE.items()):
            if expires <= now:
                del _PREVIEW_AUDIO_CACHE[old_key]
        if len(_PREVIEW_AUDIO_CACHE) >= 16:
            del _PREVIEW_AUDIO_CACHE[next(iter(_PREVIEW_AUDIO_CACHE))]
        _PREVIEW_AUDIO_CACHE[key] = (now + 180, data)
        return data
    finally:
        _PREVIEW_AUDIO_TASKS.pop(key, None)


@app.api_route("/api/preview-audio/stream", methods=["GET", "HEAD"])
async def stream_preview_audio(request: Request, title: str, artist: str = "", deezer_id: str = ""):
    """Resolve public preview on demand and serve deterministic byte ranges."""
    title, artist = title.strip(), artist.strip()
    if not title or len(title) > 512 or len(artist) > 512:
        raise HTTPException(422, "Metadati anteprima non validi.")
    if deezer_id and not artist_catalog.identifier(deezer_id, "deezer"):
        raise HTTPException(422, "Riferimento anteprima non valido.")
    key = (f"deezer:{deezer_id}", "") if deezer_id else (_normalized_text(title), _normalized_text(artist))
    cached = _PREVIEW_AUDIO_CACHE.get(key)
    try:
        if cached and cached[0] > time.monotonic():
            data = cached[1]
        else:
            task = _PREVIEW_AUDIO_TASKS.get(key)
            if task is None:
                if len(_PREVIEW_AUDIO_TASKS) >= 8:
                    raise HTTPException(503, "Anteprime occupate. Riprova tra poco.")
                task = asyncio.create_task(_cached_preview_audio(key, title, artist, deezer_id))
                # Retrieve failures even if all HTTP clients disconnect.
                task.add_done_callback(lambda completed: None if completed.cancelled() else completed.exception())
                _PREVIEW_AUDIO_TASKS[key] = task
            data = await asyncio.shield(task)
    except HTTPException as exc:
        logger.info("Preview proxy: response status=%s", exc.status_code)
        raise
    except httpx.HTTPError as exc:
        logger.warning("Preview proxy: network error=%s", type(exc).__name__)
        raise HTTPException(502, "Trasmissione dell’anteprima non riuscita.") from exc
    headers = {"Accept-Ranges": "bytes", "Cache-Control": "private, no-store"}
    start, end, status = 0, len(data) - 1, 200
    byte_range = request.headers.get("range") if request.method == "GET" else None
    if byte_range:
        match = re.fullmatch(r"bytes=([0-9]{0,20})-([0-9]{0,20})", byte_range)
        if not match or not any(match.groups()):
            return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{len(data)}"})
        first, last = match.groups()
        if first:
            start = int(first)
            end = min(int(last), end) if last else end
        else:
            start = max(0, len(data) - int(last))
            if int(last) == 0:
                start = len(data)
        if start > end:
            return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{len(data)}"})
        status = 206
        headers["Content-Range"] = f"bytes {start}-{end}/{len(data)}"
    headers["Content-Length"] = str(end - start + 1)
    return Response(content=b"" if request.method == "HEAD" else data[start:end + 1],
                    status_code=status, headers=headers, media_type="audio/mpeg")


async def _search_lucida_safe(
    client: LucidaClient | None,
    query: str,
    service: str,
    sem: asyncio.Semaphore,
) -> tuple[dict[str, Any] | None, Exception | None]:
    """Run one bounded provider search and capture errors without crashing discovery."""
    async with sem:
        try:
            if service == "proxi-mornye":
                res = await mornye_service.search_mornye(query)
            else:
                if client is None:
                    return None, RuntimeError("Client lucida.to non inizializzato.")
                res = await client.search(query, service)
            return res if isinstance(res, dict) else {}, None
        except Exception as exc:
            return None, exc


async def _build_artist_releases(
    client: LucidaClient | None,
    artist_name: str,
    service: str,
    sem: asyncio.Semaphore,
    force: bool = False,
) -> tuple[list[dict[str, Any]], bool]:
    """Find the latest releases for an artist and verify each one on lucida.to."""
    cache_key = (service, _normalized_text(artist_name))
    now = time.monotonic()
    if not force and cache_key in _artist_releases_cache:
        cached_at, cached_items = _artist_releases_cache[cache_key]
        if (now - cached_at) < STORE_CACHE_TTL_SECONDS:
            valid_items = [item for item in cached_items if item["id"] in _candidates]
            if len(valid_items) == len(cached_items):
                for item in valid_items:
                    _candidates[item["id"]]["expires_at"] = time.time() + CANDIDATE_TTL_SECONDS
                return await asyncio.to_thread(_refresh_card_ownership, valid_items), False

    if service == "proxi-mornye":
        seen_queries: list[str] = [artist_name]
    else:
        artist_info = await _fetch_deezer_artist_info(artist_name)
        queries = [f"{artist_name} {alb['title']}" for alb in artist_info.get("albums", [])[:3]]
        queries.append(artist_name)
        seen_queries = []
        for q in queries:
            qn = _normalized_text(q)
            if qn and qn not in {_normalized_text(x) for x in seen_queries}:
                seen_queries.append(q)

    responses = await asyncio.gather(
        *(_search_lucida_safe(client, q, service, sem) for q in seen_queries[:4])
    )
    session_error = False
    norm_target = _normalized_text(artist_name)
    seen_items: set[tuple[str, str, str]] = set()
    picked: list[tuple[str, dict[str, Any]]] = []

    def _collect_releases(res_list: list[tuple[dict[str, Any] | None, Exception | None]]) -> None:
        nonlocal session_error
        for res, exc in res_list:
            if exc is not None:
                if service != "proxi-mornye":
                    _invalidate_on_session_error(exc)
                    session_error = True
                continue
            if not res:
                continue
            for index in range(8):
                for kind, key in (("album", "albums"), ("track", "tracks")):
                    items = res.get(key) or []
                    if index >= len(items):
                        continue
                    item = items[index]
                    item_artist = _normalized_text(str(item.get("artist") or ""))
                    item_title = _normalized_text(str(item.get("title") or ""))
                    if not item_title or not item.get("url"):
                        continue
                    if item_artist and not _artists_match(norm_target, item_artist):
                        continue
                    dedup_key = (kind, item_title, item_artist)
                    if dedup_key in seen_items:
                        continue
                    seen_items.add(dedup_key)
                    picked.append((kind, item))
                    if len(picked) >= 8:
                        break
                if len(picked) >= 8:
                    break
            if len(picked) >= 8:
                break

    _collect_releases(responses)
    if service == "proxi-mornye" and not picked:
        artist_info = await _fetch_deezer_artist_info(artist_name)
        fallback_queries = [f"{artist_name} {alb['title']}" for alb in artist_info.get("albums", [])[:3]]
        if fallback_queries:
            fallback_responses = await asyncio.gather(
                *(_search_lucida_safe(client, q, service, sem) for q in fallback_queries)
            )
            _collect_releases(fallback_responses)

    enriched = await _enrich_store_items(picked[:8], service, query_hint=artist_name)
    if enriched:
        if len(_artist_releases_cache) >= 80:
            _artist_releases_cache.pop(next(iter(_artist_releases_cache)))
        _artist_releases_cache[cache_key] = (now, enriched)
    return enriched, session_error


async def _cancel_on_disconnect(request: Request, operation):
    async def disconnected():
        while (await request.receive())["type"] != "http.disconnect":
            pass

    work = asyncio.create_task(operation)
    watcher = asyncio.create_task(disconnected())
    try:
        done, _ = await asyncio.wait((work, watcher), return_when=asyncio.FIRST_COMPLETED)
        if work in done:
            return work.result()
        return Response(status_code=499)
    finally:
        for task in (work, watcher):
            if not task.done():
                task.cancel()
        await asyncio.gather(work, watcher, return_exceptions=True)


async def _scan_store_library(force: bool):
    return _library_cache["data"] or await asyncio.to_thread(_library_index.summary)


@app.get("/api/store/artist-releases")
async def store_artist_releases(request: Request, artist: str, refresh: bool = False):
    return await _cancel_on_disconnect(request, _store_artist_releases(artist, refresh))


async def _store_artist_releases(artist: str, refresh: bool) -> dict[str, Any]:
    """Return latest releases for a given artist verified as downloadable on lucida.to."""
    artist_name = artist.strip()
    if not artist_name:
        raise HTTPException(status_code=422, detail="Artista mancante.")
    settings = _read_settings()
    service = settings["service"]
    if service != "proxi-mornye":
        _clearance, user_agent = load_clearance()
        if not user_agent:
            return {"lucida_ready": False, "artist": artist_name, "releases": []}

    cache_key = (service, _normalized_text(artist_name))
    now = time.monotonic()
    if not refresh and cache_key in _artist_releases_cache:
        cached_at, cached_items = _artist_releases_cache[cache_key]
        if (now - cached_at) < STORE_CACHE_TTL_SECONDS and all(
            item["id"] in _candidates for item in cached_items
        ):
            for item in cached_items:
                _candidates[item["id"]]["expires_at"] = time.time() + CANDIDATE_TTL_SECONDS
            return {"lucida_ready": True, "artist": artist_name, "releases": await asyncio.to_thread(_refresh_card_ownership, cached_items)}

    client: LucidaClient | None = None
    if service != "proxi-mornye":
        try:
            client, _country = await _open_client(service)
        except HTTPException:
            return {"lucida_ready": False, "artist": artist_name, "releases": []}
    try:
        sem = asyncio.Semaphore(3)
        releases, session_error = await _build_artist_releases(
            client, artist_name, service, sem, force=refresh
        )
        return {
            "lucida_ready": True if service == "proxi-mornye" else not (session_error and not releases),
            "artist": artist_name,
            "releases": releases,
        }
    finally:
        if client is not None:
            await client.aclose()


def _cache_store_payload(key: tuple[str, str, str, str], payload: dict[str, Any]) -> None:
    if key not in _store_cache and len(_store_cache) >= 24:
        _store_cache.pop(next(iter(_store_cache)))
    _store_cache[key] = (time.monotonic(), payload)


@app.get("/api/store/discover")
async def store_discover(
    request: Request,
    mode: str = "taste",
    refresh: bool = False,
    artist: str = "",
    section: Literal["all", "artists", "recommended", "random"] = "all",
):
    return await _cancel_on_disconnect(request, _store_discover(mode, refresh, artist, section))


def _carousel_artist_cards(names, infos, counts):
    cards = {}
    for name, info in zip(names, infos):
        native = artist_catalog.identifier(info.get("navigation_id"), "deezer")
        if native and _normalized_text(name) == _normalized_text(info.get("name", "")):
            cards.setdefault(native, {"name": info["name"], "picture_url": info.get("picture_url", ""),
                                      "catalog": "deezer", "id": native,
                                      "track_count": counts.get(_normalized_text(name), 0)})
    return list(cards.values())


async def _store_discover(mode: str, refresh: bool, artist: str, section: str) -> dict[str, Any]:
    """Build the Store feed from the Navidrome library and verify items on lucida.to."""
    mode = "random" if mode == "random" else "taste"
    settings = _read_settings()
    service = settings["service"]
    cache_key = (service, "" if section == "artists" else mode, section, _normalized_text(artist))
    now = time.monotonic()
    session_ready = section == "artists" or service == "proxi-mornye" or bool(load_clearance()[1])
    cached = _store_cache.get(cache_key)
    if session_ready and not refresh and cached and now - cached[0] < STORE_CACHE_TTL_SECONDS:
        payload = cached[1]
        items = payload["latest_releases"] + payload["recommended"] + payload["random_tracks"]
        if all(item["id"] in _candidates for item in items):
            for item in items:
                _candidates[item["id"]]["expires_at"] = time.time() + CANDIDATE_TTL_SECONDS
            return {**payload, **{
                key: await asyncio.to_thread(_refresh_card_ownership, payload[key])
                for key in ("latest_releases", "recommended", "random_tracks")
            }}

    library = await _scan_store_library(refresh and section == "all")

    history_path = DATA_DIR / "store-rotation.json"
    artist_names = list({_normalized_text(name): name for name in
                         (library["artist_names"] or FALLBACK_ARTISTS) if _normalized_text(name)}.values())
    carousel_bucket = f"carousel:{service}"
    shown_artists = store_rotation.history(history_path).get(carousel_bucket, [])
    carousel_names = store_rotation.carousel(artist_names, shown_artists, refresh, _normalized_text)
    taste_names = [name for _, name in store_rotation.weighted(list(enumerate(artist_names)))[:5]]

    active_artist = artist.strip() or (carousel_names[0] if carousel_names else FALLBACK_ARTISTS[0])
    if _normalized_text(active_artist) not in {_normalized_text(n) for n in carousel_names}:
        carousel_names = [active_artist] + carousel_names[:7]

    artist_cards = []
    artist_infos = []
    if section in ("all", "artists"):
        artist_infos = await asyncio.gather(
            *(_fetch_deezer_artist_info(name, portrait_only=section == "artists") for name in carousel_names)
        )
        counts = {entry["norm"]: entry["count"] for entry in library["artists"]}
        artist_cards = _carousel_artist_cards(carousel_names, artist_infos, counts)
        try:
            anchors = {_normalized_text(name) for name in artist_names[:3]}
            store_rotation.remember(history_path, carousel_bucket, [
                _normalized_text(card["name"]) for card in artist_cards
                if _normalized_text(card["name"]) not in anchors
            ])
        except OSError:
            logger.warning("Impossibile salvare la rotazione del carosello")
        if artist_cards and not any(_normalized_text(card["name"]) == _normalized_text(active_artist)
                                    for card in artist_cards):
            active_artist = artist_cards[0]["name"]
    if section == "artists":
        payload = {
            "service": service, "artists": artist_cards, "active_artist": active_artist,
            "library_stats": {"artists": len(library["artists"]), "files": library["scanned_files"]},
            "latest_releases": [], "recommended": [], "random_tracks": [],
        }
        _cache_store_payload(cache_key, payload)
        return payload

    if not session_ready:
        return {
            "lucida_ready": False,
            "service": service,
            "mode": mode,
            "library_stats": {
                "artists": len(library["artists"]),
                "files": library["scanned_files"],
            },
            "artists": artist_cards,
            "active_artist": active_artist,
            "latest_releases": [],
            "recommended": [],
            "random_tracks": [],
            "message": "Sessione lucida.to non pronta. Prepara la sessione per esplorare i brani scaricabili.",
        }

    client: LucidaClient | None = None
    if service != "proxi-mornye":
        try:
            client, _country = await _open_client(service)
        except HTTPException:
            return {
                "lucida_ready": False,
                "service": service,
                "mode": mode,
                "library_stats": {
                    "artists": len(library["artists"]),
                    "files": library["scanned_files"],
                },
                "artists": artist_cards,
                "active_artist": active_artist,
                "latest_releases": [],
                "recommended": [],
                "random_tracks": [],
                "message": "Sessione lucida.to scaduta o non pronta. Prepara la sessione.",
            }

    try:
        _prune_candidates()
        sem = asyncio.Semaphore(3)
        latest_releases, latest_session_err = [], False
        if section == "all":
            latest_releases, latest_session_err = await _build_artist_releases(
                client, active_artist, service, sem, force=refresh
            )
        include_random = section != "recommended"
        include_recommended = section != "random"

        # Build query seeds for Recommended (18 items = 3 pages x 6) and Random Tracks (not in library)
        rec_queries: list[str] = []
        if service == "proxi-mornye":
            if include_recommended and mode == "taste":
                for name in taste_names:
                    if _normalized_text(name) not in {_normalized_text(q) for q in rec_queries}:
                        rec_queries.append(name)
            genre_pool = list(RANDOM_DISCOVERY_QUERIES)
            random.shuffle(genre_pool)
            for seed in genre_pool if include_recommended else ():
                if _normalized_text(seed) not in {_normalized_text(q) for q in rec_queries}:
                    rec_queries.append(seed)
                if len(rec_queries) >= 9:
                    break
            random_queries = random.sample(
                RANDOM_DISCOVERY_QUERIES, k=min(5, len(RANDOM_DISCOVERY_QUERIES))
            ) if include_random else []
        else:
            if include_recommended and mode == "taste":
                if not artist_infos:
                    artist_infos = await asyncio.gather(
                        *(_fetch_deezer_artist_info(name) for name in taste_names[:4])
                    )
                related_pool: list[str] = []
                random.shuffle(artist_infos)
                for info in artist_infos[:4]:
                    related_pool.extend(info.get("related", [])[:4])
                random.shuffle(related_pool)
                for rel_artist in related_pool:
                    if _normalized_text(rel_artist) not in {_normalized_text(q) for q in rec_queries}:
                        rec_queries.append(rel_artist)
                    if len(rec_queries) >= 6:
                        break
                for info in artist_infos[:3]:
                    albums = info.get("albums", [])
                    for alb in random.sample(albums, min(6, len(albums))):
                        if not _is_owned(library, alb["title"], info["name"], alb["title"], kind="album"):
                            rec_queries.append(f"{info['name']} {alb['title']}")
                            break
            charts = await _fetch_deezer_charts() if include_random or mode == "random" or len(rec_queries) < 6 else {}
            chart_seeds = [f"{item['artist']} {item['title']}" for item in charts.get("albums", [])[:10]]
            chart_seeds += [f"{item['artist']} {item['title']}" for item in charts.get("tracks", [])[:12]]
            random.shuffle(chart_seeds)
            if include_recommended and (mode == "random" or len(rec_queries) < 6):
                genre_pool = list(RANDOM_DISCOVERY_QUERIES)
                random.shuffle(genre_pool)
                for seed in chart_seeds + genre_pool:
                    if _normalized_text(seed) not in {_normalized_text(q) for q in rec_queries}:
                        rec_queries.append(seed)
                    if len(rec_queries) >= 9:
                        break

            random_queries = (list(chart_seeds[:4]) + random.sample(
                RANDOM_DISCOVERY_QUERIES, k=min(4, len(RANDOM_DISCOVERY_QUERIES))
            )) if include_random else []

        # Deduplicate query list to minimize redundant calls
        all_queries: list[str] = []
        seen_q: set[str] = set()
        for q in rec_queries[:8] + random_queries:
            qn = _normalized_text(q)
            if qn and qn not in seen_q:
                seen_q.add(qn)
                all_queries.append(q)

        search_results = await asyncio.gather(
            *(_search_lucida_safe(client, q, service, sem) for q in all_queries[:10])
        )
        if service == "proxi-mornye" and len(search_results) < 10 and not any(res for res, _exc in search_results):
            charts = await _fetch_deezer_charts()
            deezer_seeds = [f"{item['artist']} {item['title']}" for item in charts.get("albums", [])[:4]]
            deezer_seeds += [f"{item['artist']} {item['title']}" for item in charts.get("tracks", [])[:4]]
            if deezer_seeds:
                search_results.extend(await asyncio.gather(
                    *(_search_lucida_safe(client, q, service, sem) for q in deezer_seeds[:10 - len(search_results)])
                ))

        rec_pool = []
        rec_bucket = f"recommended:{service}:{mode}"

        def card_key(kind, title, artist):
            return json.dumps([kind, _normalized_text(title), _normalized_text(artist or "Artista sconosciuto")], ensure_ascii=False)
        random_track_pairs: list[tuple[str, dict[str, Any]]] = []
        random_seen: set[str] = set()
        any_session_err = latest_session_err
        any_success = bool(latest_releases)

        # Interleave albums and tracks across responses for balanced 18-card variety
        valid_responses: list[dict[str, Any]] = []
        for res, exc in search_results:
            if exc is not None:
                _invalidate_on_session_error(exc)
                any_session_err = True
                continue
            if res is not None:
                any_success = True
                valid_responses.append(res)

        owned_by_item = {}
        pairs_to_check = [(kind, item, service) for res in valid_responses
                          for kind, key in (("album", "albums"), ("track", "tracks"))
                          for item in (res.get(key) or [])]
        possession = await asyncio.to_thread(_card_matches, pairs_to_check)
        for (_, item, _), match in zip(pairs_to_check, possession):
            owned_by_item[id(item)] = match["status"] in {"present", "complete"}

        for query, res in enumerate(valid_responses):
            albums = list(res.get("albums") or [])
            tracks = list(res.get("tracks") or [])
            interleaved: list[tuple[str, dict[str, Any]]] = []
            for idx in range(max(len(albums), len(tracks))):
                if idx < len(albums):
                    interleaved.append(("album", albums[idx]))
                if idx < len(tracks):
                    interleaved.append(("track", tracks[idx]))
            for kind, item in interleaved:
                title = str(item.get("title") or "").strip()
                item_artist = str(item.get("artist") or "").strip()
                if not title or not item.get("url"):
                    continue
                if owned_by_item[id(item)]:
                    continue
                if include_recommended:
                    rec_pool.append((card_key(kind, title, item_artist), _normalized_text(item_artist),
                                     query, (kind, item)))

        async with (_store_rotation_lock if include_recommended else nullcontext()):
            recent = store_rotation.history(history_path).get(rec_bucket, [])
            rec_pairs = store_rotation.recommendations(rec_pool, recent)
            selected = {card_key(kind, item["title"], item.get("artist") or "") for kind, item in rec_pairs}
            if include_random:
                tracks = [item for res in valid_responses for item in (res.get("tracks") or [])
                          if item.get("title") and item.get("url") and not owned_by_item[id(item)]]
                tracks.sort(key=lambda item: card_key("track", item["title"], item.get("artist") or "") in selected)
                for item in tracks:
                    key = card_key("track", item["title"], item.get("artist") or "")
                    if key not in random_seen:
                        random_seen.add(key)
                        random_track_pairs.append(("track", item))
                    if len(random_track_pairs) == 10:
                        break
            recommended, random_tracks = await asyncio.gather(
                _enrich_store_items(rec_pairs, service), _enrich_store_items(random_track_pairs, service),
            )
            try:
                store_rotation.remember(history_path, rec_bucket, [
                    card_key(card["kind"], card["title"], card.get("artist") or "") for card in recommended
                ])
            except OSError:
                logger.warning("Impossibile salvare la rotazione dei consigliati")

        if service != "proxi-mornye" and any_session_err and not any_success:
            return {
                "lucida_ready": False,
                "service": service,
                "mode": mode,
                "library_stats": {
                    "artists": len(library["artists"]),
                    "files": library["scanned_files"],
                },
                "artists": artist_cards,
                "active_artist": active_artist,
                "latest_releases": [],
                "recommended": [],
                "random_tracks": [],
                "message": "Sessione lucida.to non valida o scaduta. Prepara nuovamente la sessione.",
            }

        payload = {
            "lucida_ready": True,
            "service": service,
            "mode": mode,
            "library_stats": {
                "artists": len(library["artists"]),
                "files": library["scanned_files"],
            },
            "artists": artist_cards,
            "active_artist": active_artist,
            "latest_releases": latest_releases,
            "recommended": recommended,
            "random_tracks": random_tracks,
            "message": "",
        }
        _cache_store_payload(cache_key, payload)
        return payload
    finally:
        if client is not None:
            await client.aclose()


def _artist_id(catalog: str, native: str) -> str:
    if catalog != "deezer" or not artist_catalog.identifier(native, catalog):
        raise HTTPException(404, "Riferimento artista non supportato.")
    return native


def _public_artist_release(item):
    return {
        **{key: item[key] for key in ("kind", "title", "artist", "album", "artwork_url", "release_date", "release_type")},
        "identity": _public_identity(item, item["kind"]),
        "navigation": artist_catalog.navigation(item, item["kind"], _is_artwork_url),
    }


_follow_task = None


@app.on_event("startup")
async def _start_artist_follow():
    global _follow_task
    _follow_task = asyncio.create_task(artist_follow.worker(
        artist_follow.ArtistFollow(DATABASE_FILE), _is_artwork_url, _public_artist_release,
    ))


@app.on_event("shutdown")
async def _stop_artist_follow():
    if _follow_task:
        _follow_task.cancel()
        await asyncio.gather(_follow_task, return_exceptions=True)


@app.get("/api/follow/artists/{native}")
async def followed_artist(native: str):
    return {"following": artist_follow.ArtistFollow(DATABASE_FILE).has(_artist_id("deezer", native))}


def _require_same_origin(request):
    origin = request.headers.get("origin", "")
    if (request.headers.get("sec-fetch-site") == "cross-site"
            or (origin and urlparse(origin).netloc != request.headers.get("host"))):
        raise HTTPException(403, "Origine non autorizzata.")


@app.put("/api/follow/artists/{native}")
async def follow_artist(native: str, request: Request):
    _require_same_origin(request)
    native = _artist_id("deezer", native)
    store = artist_follow.ArtistFollow(DATABASE_FILE)
    if not store.has(native):
        try:
            profile = await artist_catalog.artist_part(native, "profile", 0, _is_artwork_url)
        except artist_catalog.CatalogError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        store.follow(profile)
    return {"following": True}


@app.delete("/api/follow/artists/{native}")
async def unfollow_artist(native: str, request: Request):
    _require_same_origin(request)
    artist_follow.ArtistFollow(DATABASE_FILE).unfollow(_artist_id("deezer", native))
    return {"following": False}


@app.get("/api/follow/releases")
async def followed_releases():
    return {"items": artist_follow.ArtistFollow(DATABASE_FILE).feed()}


@app.get("/api/follow/releases/{native}/{album}")
async def followed_release(native: str, album: str):
    _artist_id("deezer", native)
    if not artist_catalog.identifier(album, "deezer"):
        raise HTTPException(404, "Uscita non trovata.")
    item = artist_follow.ArtistFollow(DATABASE_FILE).release(native, album)
    if item is None:
        raise HTTPException(404, "Uscita non trovata.")
    return item


@app.get("/api/artists/resolve")
async def artist_resolve(name: str = Query(min_length=1, max_length=160)):
    try:
        return {"artists": await artist_catalog.resolve_artist(name.strip(), _is_artwork_url)}
    except artist_catalog.CatalogError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@app.get("/api/artists/{catalog}/{native}")
async def artist_profile(catalog: str, native: str):
    try:
        return await artist_catalog.artist_part(_artist_id(catalog, native), "profile", 0, _is_artwork_url)
    except artist_catalog.CatalogError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


_artist_logos = artist_logo.ArtistLogos(DATA_DIR / "artist-logos.sqlite3")


@app.get("/api/artists/{catalog}/{native}/logo")
async def artist_logo_metadata(catalog: str, native: str):
    _artist_id(catalog, native)

    async def evidence():
        try:
            profile = await artist_catalog.artist_part(native, "profile", 0, _is_artwork_url)
            releases, _ = await artist_catalog.artist_part(native, "releases", 0, _is_artwork_url, profile)
        except artist_catalog.CatalogError as exc:
            raise artist_logo.LogoUnavailable from exc
        return profile, releases

    available = await _artist_logos.get(native, evidence)
    return {"url": f"/api/artists/deezer/{native}/logo/image" if available else None}


@app.get("/api/artists/{catalog}/{native}/logo/image")
async def artist_logo_image(catalog: str, native: str):
    _artist_id(catalog, native)
    png = await _artist_logos.image(native)
    if not png:
        raise HTTPException(404, "Logo artista non disponibile.")
    return Response(png, media_type="image/png",
                    headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"})


@app.get("/api/artists/{catalog}/{native}/{part}")
async def artist_section(catalog: str, native: str, part: Literal["releases", "top", "related", "collaborations"],
                         page: int = Query(0, ge=0, le=100)):
    _artist_id(catalog, native)
    try:
        profile = await artist_catalog.artist_part(native, "profile", 0, _is_artwork_url) if part == "releases" else None
        if part == "collaborations":
            items, following = await artist_catalog.collaborations(native, _is_artwork_url), None
        else:
            items, following = await artist_catalog.artist_part(native, part, page, _is_artwork_url, profile)
    except artist_catalog.CatalogError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    if part != "related":
        items = [_public_artist_release(item) for item in items]
    return {"items": items, "next_page": following if following is None or following <= 100 else None}


class CatalogResolveRequest(BaseModel):
    kind: Literal["album", "track"]
    title: str = Field("", max_length=300)
    artist: str = Field("", max_length=300)
    album: str = Field("", max_length=300)
    catalog: str = Field("", max_length=12)
    native: str = Field("", max_length=32)
    isrc: str = Field("", max_length=15)
    barcode: str = Field("", max_length=14)
    duration_ms: int = Field(0, ge=0, le=86400000)
    candidate_id: str = Field("", max_length=32)


@app.post("/api/catalog/resolve")
async def resolve_catalog_item(body: CatalogResolveRequest, request: Request):
    return await _cancel_on_disconnect(request, _resolve_catalog_item(body))


async def _resolve_catalog_item(body):
    service = _read_settings()["service"]
    _prune_candidates()
    if existing := _candidates.get(body.candidate_id):
        if existing["service"] == service and existing["kind"] == body.kind:
            item = existing["item"]
            return _register_candidate(body.kind, item, service, item.get("artwork_url", ""))

    native = artist_catalog.identifier(body.native, body.catalog)
    if body.native and not native:
        raise HTTPException(422, "Riferimento musicale non valido.")
    lookup = body.model_dump()
    if native:
        lookup["catalog"] = f"{body.catalog}:{body.kind}:{native}"
    if native and body.catalog == "deezer":
        try:
            item = await artist_catalog.native_deezer(body.kind, native, _is_artwork_url)
        except artist_catalog.CatalogError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        if not item:
            raise HTTPException(404, "Contenuto non trovato nel catalogo.")
        if service == "proxi-mornye":
            return _register_candidate(body.kind, item, service, item["artwork_url"])
        lookup = {**lookup, **item}

    if not lookup["title"] or not lookup["artist"]:
        raise HTTPException(409, "Edizione non identificata con certezza.")
    query = f"{lookup['title']} {lookup['artist']}"
    if service == "proxi-mornye":
        results = await _shared_metadata(
                ("search", service, query), lambda: mornye_service.search_mornye(query), 15)
    else:
        client, _ = await _open_client(service)
        try:
            results = await client.search(query, service)
        finally:
            await client.aclose()
    key = "albums" if body.kind == "album" else "tracks"
    matches = {}
    for item in results.get(key) or []:
        if artist_catalog.same_publication(lookup, item, body.kind):
            identity = intelligence.describe(item, body.kind)["catalog"] or item.get("url")
            if identity:
                matches[identity] = item
    if len(matches) != 1:
        raise HTTPException(409, "Edizione non identificata con certezza.")
    item = next(iter(matches.values()))
    artwork = item.get("artwork_url") or item.get("cover_url") or ""
    return _register_candidate(body.kind, item, service, artwork if _is_artwork_url(artwork) else "")


@app.post("/api/search")
@timed("search_total")
async def search(body: SearchRequest) -> dict[str, Any]:
    """Search tracks and albums, returning opaque IDs for safe preview steps."""
    settings = _read_settings()
    service = settings["service"]
    query = body.query.strip()
    if len(query) < 2:
        raise HTTPException(status_code=422, detail="Inserisci almeno due caratteri.")

    if service == "proxi-mornye":
        try:
            results = await _shared_metadata(
                ("search", service, query), lambda: mornye_service.search_mornye(query), 15)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Ricerca Mornye non riuscita: {exc}") from exc
    else:
        client, _country = await _open_client(service)
        try:
            results = await client.search(query, service)
        except Exception as exc:
            _invalidate_on_session_error(exc)
            raise HTTPException(status_code=502, detail=f"Ricerca non riuscita: {exc}") from exc
        finally:
            await client.aclose()

    def needs_artwork(kind):
        return any(service != "proxi-mornye" or not _is_artwork_url(
            str(item.get("artwork_url") or item.get("cover_url") or "").strip()
        ) for item in (results.get(kind + "s") or [])[:15])

    async def artwork(kind):
        if not needs_artwork(kind) and not (kind == "album" and needs_artwork("track")):
            return []
        return await _shared_metadata(("artwork", query, kind),
                                      lambda: _fetch_artwork_catalog(query, kind), 60)

    artwork_albums, artwork_tracks = await asyncio.gather(artwork("album"), artwork("track"))
    _prune_candidates()
    entries: list[dict[str, Any]] = []
    pending = []
    for kind in ("album", "track"):
        key = "albums" if kind == "album" else "tracks"
        pending.extend((kind, item) for item in (results.get(key) or [])[:15])
    fallback_limit = asyncio.Semaphore(4)
    async def lookup_artwork(kind: str, item: dict[str, Any]) -> str:
        existing_art = str(item.get("artwork_url") or item.get("cover_url") or "").strip()
        if service == "proxi-mornye" and existing_art and _is_artwork_url(existing_art):
            return existing_art
        return await _candidate_artwork(
            item, kind, query, artwork_albums, artwork_tracks, fallback_limit
        )

    artwork_urls = await asyncio.gather(*(lookup_artwork(kind, item) for kind, item in pending))
    matches = await asyncio.to_thread(_card_matches, [(kind, item, service) for kind, item in pending])
    now = time.monotonic()
    if now - _library_search_logged.get(service, float("-inf")) >= 600:
        _library_search_logged[service] = now
        track_ids = [intelligence.describe(item) for kind, item in pending if kind == "track"]
        logger.info("Library search: service=%s tracks=%d isrc=%d duration=%d ids=%d owned=%d uncertain=%d",
                     service, len(track_ids), sum(bool(t["isrc"]) for t in track_ids),
                     sum(bool(t["duration"]) for t in track_ids),
                     sum(bool(t["recording"] or t["catalog"]) for t in track_ids),
                     sum(m["status"] in {"present", "complete"} for m in matches),
                     sum(m["status"] in {"uncertain", "unknown"} for m in matches))
    for (kind, item), artwork_url, match in zip(pending, artwork_urls, matches):
        entries.append(
            _register_candidate(
                kind,
                item,
                service,
                artwork_url=artwork_url,
                match=match,
            )
        )
    return {"results": entries, "query": query}


def _public_ownership(match):
    return {"ownership": match, "already_downloaded": match["status"] in {"present", "complete"}}


def _public_identity(item, kind):
    desc = intelligence.describe(item, kind)
    return {
        "isrc": desc["isrc"], "musicbrainz_recording_id": desc["recording"],
        "musicbrainz_release_id": desc["release"], "barcode": desc["barcode"], "duration_ms": desc["duration"],
        "references": desc["references"], "album_artist": desc["album_artist"],
        "catalog": desc["catalog"],
    }


def _tracklist_key(item, service):
    return service, intelligence.describe(item, "album")["catalog"] or str(item.get("url") or "")


def _track_ownership(tracks):
    matches = _library_index.match_many([(track, "track") for track in tracks])
    return [{**track, **_public_ownership(match)} for track, match in zip(tracks, matches)]


def _queue_recordings(edition, tracks):
    album = intelligence.normalized(edition["artist"]) + "/" + edition["album"]
    return {str(track["number"]): recording_identity(track, album) for track in tracks}


def _confirmed_track_ownership(edition, tracks):
    indexed = [{**original, **result} for original, result in zip(tracks, _track_ownership(tracks))]
    # Publication may precede the next library scan or supply stronger recording evidence.
    identities = _queue_recordings(edition, [track for track in indexed
                                             if track.get("title") and track["ownership"]["status"] != "present"])
    if not identities:
        return indexed, []
    try:
        publications = _download_queue().published_tracks(identities)
    except sqlite3.Error:
        return indexed, []
    formats = {}
    for entry in publications:
        for number in entry["selected_numbers"]:
            formats.setdefault(number, set()).add(entry["format"])
    for track in indexed:
        if found := formats.get(track["number"]):
            track.update(_public_ownership(intelligence.ownership("present", found, "publication")))
    return indexed, publications


def _reservation_error(conflict, *, tracks=()):
    conflict = dict(conflict)
    for field in ("job_id", "track_title", "file_path"):
        if field in conflict:
            conflict[field] = _safe_job_text(conflict[field])
    logger.warning("Conflitto coda branch=%s job=%s status=%s visible=%s track=%s title=%r path=%r",
                   conflict["branch"], conflict["job_id"], conflict["status"], conflict["visible"],
                   conflict["track_number"], conflict["track_title"], conflict.get("file_path"))
    if conflict["branch"] == "published":
        message = f'Già in libreria: {conflict["track_title"]}.'
        if not tracks:
            tracks = [{"number": number, **_public_ownership(
                intelligence.ownership("present", [conflict["format"]], "publication"))}
                      for number in conflict["selected_numbers"]]
    else:
        message = (f'Traccia «{conflict["track_title"]}» prenotata dal download '
                   f'{conflict["job_id"]} ({conflict["status"]}). Apri Download per gestirlo.')
    return HTTPException(409, detail={"code": "recording_conflict", "message": message,
                                      "conflict": conflict, "tracks": list(tracks)})


def _coverage(tracks, complete):
    positions = []
    for track in tracks:
        identity = intelligence.describe(track)
        recording = identity["isrc"] or identity["recording"] or (
            identity["artist"], identity["title"], identity["version"],
        )
        positions.append({"disc": identity["disc"], "track": identity["track"],
                          "recording": recording, "ownership": track["ownership"]})
    return intelligence.album_coverage(positions, complete)


def _card_matches(entries):
    queries = []
    spans = []
    for kind, item, service in entries:
        start = len(queries)
        cached = _coverage_tracklists.get(_tracklist_key(item, service)) if kind == "album" else None
        if cached and time.monotonic() - cached[0] < CANDIDATE_TTL_SECONDS:
            _, tracks, complete = cached
            queries.extend((track, "track") for track in tracks)
            spans.append((start, len(queries), tracks, complete))
        else:
            queries.append((item, kind))
            spans.append((start, len(queries), None, False))
    matches = _library_index.match_many(queries)
    return [
        _coverage([{**track, "ownership": match} for track, match in zip(tracks, matches[start:end])], complete)
        if tracks is not None else matches[start] for start, end, tracks, complete in spans
    ]


def _card_entry(candidate):
    item = candidate["item"]
    if candidate["kind"] == "track" and candidate.get("preview"):
        tracks = candidate["preview"]["tracks"]
        if len(tracks) == 1:
            item = {**item, **{key: value for key, value in tracks[0].items() if value}}
    return candidate["kind"], item, candidate["service"]


def _refresh_card_ownership(items):
    candidates = [_candidates.get(item["id"]) for item in items]
    matches = iter(_card_matches([_card_entry(c) for c in candidates if c]))
    return [{**item, **_public_ownership(next(matches))} if candidate else item
            for item, candidate in zip(items, candidates)]


def _preview_track_identity(track):
    fields = {**track, **track.get("ownership_metadata", {})}
    return {**_public_identity(track, "track"),
            "navigation": artist_catalog.navigation(track, "track", _is_artwork_url),
            "disc_number": intelligence.positive(fields.get("disc_number") or fields.get("discNumber")),
            "track_number": intelligence.positive(fields.get("track_number") or fields.get("trackNumber")),
            "explicit": fields.get("explicit")}


async def _preview_with_ownership(candidate_id: str, candidate: dict[str, Any]) -> dict[str, Any]:
    preview = candidate["preview"]
    tracks, _ = await asyncio.to_thread(_confirmed_track_ownership, preview, preview["tracks"])
    match = (_coverage(tracks, candidate.get("complete_tracklist", False))
             if candidate["kind"] == "album" else tracks[0]["ownership"])
    if candidate["kind"] == "album":
        key = _tracklist_key(candidate["item"], candidate["service"])
        if len(_coverage_tracklists) >= 80 and key not in _coverage_tracklists:
            _coverage_tracklists.pop(next(iter(_coverage_tracklists)))
        _coverage_tracklists[key] = (time.monotonic(), preview["tracks"], candidate.get("complete_tracklist", False))
    return {
        "id": candidate_id, "kind": candidate["kind"], **preview,
        "tracks": tracks, **_public_ownership(match),
        "identity": _public_identity(candidate["item"], candidate["kind"]),
        "navigation": {
            **artist_catalog.navigation(candidate["item"], candidate["kind"], _is_artwork_url),
            **({"album": tracks[0]["navigation"]["album"]}
               if candidate["kind"] == "track" and (tracks[0].get("navigation", {}).get("album") or {}).get("navigation", {}).get("ref")
               else {}),
        },
        "available_count": sum(track["available"] for track in tracks),
    }


_ownership_catalog_slots = asyncio.Semaphore(3)


@app.post("/api/library/ownership")
async def library_ownership(items: list[dict[str, Any]]):
    if len(items) > 30:
        raise HTTPException(422, "Sono ammessi al massimo 30 elementi.")
    entries = []
    for item in items:
        candidate_id = item.get("id")
        candidate = _candidates.get(candidate_id) if isinstance(candidate_id, str) else None
        if candidate:
            entries.append(_card_entry(candidate))
        else:
            entries.append(("album" if item.get("kind") == "album" else "track", item, str(item.get("service") or "")))
    matches = await asyncio.to_thread(_card_matches, entries)

    sheet_groups = {}
    for index, item in enumerate(items):
        key = item.get("sheet_candidate")
        number = item.get("sheet_track")
        if isinstance(key, str) and type(number) is int:
            sheet_groups.setdefault(key, {}).setdefault(number, []).append(index)
    sheet_matches = {}
    for key, rows in sheet_groups.items():
        candidate = _candidates.get(key) or {}
        preview = candidate.get("preview")
        if preview:
            tracks = [track for track in preview["tracks"] if track["number"] in rows]
            checked, _ = await asyncio.to_thread(_confirmed_track_ownership, preview, tracks)
            for track in checked:
                for index in rows[track["number"]]:
                    sheet_matches[index] = track["ownership"]

    async def resolve(index, kind, item):
        if index in sheet_matches:
            return sheet_matches[index]
        match = matches[index]
        needs_album = kind == "album" and match.get("reason") == "album_metadata_needed"
        needs_track = kind == "track" and match.get("reason") == "track_metadata_needed"
        if not (needs_album or needs_track):
            return match
        identity = intelligence.describe(item, kind)
        ref = next((value for value in identity["references"] if value.startswith(f"deezer:{kind}:")), "")
        try:
            async with _ownership_catalog_slots:
                if ref:
                    native = await artist_catalog.native_deezer(kind, ref.rsplit(":", 1)[-1], _is_artwork_url)
                    if native and artist_catalog.same_publication({**item, "catalog": ref}, native, kind):
                        if needs_track:
                            return (await asyncio.to_thread(_library_index.match_many, [(native, "track")]))[0]
                        tracks = native.get("tracks") or []
                        if tracks:
                            tracks = [
                                {**track, "title": track.get("title") or track.get("name", ""),
                                 "album": native["title"], "barcode": native.get("barcode", ""),
                                 "duration_seconds": track.get("duration"),
                                 "artist": track["artist"].get("name") or native["artist"]
                                 if isinstance(track.get("artist"), dict) else track.get("artist") or native["artist"]}
                                for track in tracks
                            ]
                            owned = await asyncio.to_thread(_track_ownership, tracks)
                            return _coverage(owned, len(tracks) == native.get("total_tracks"))
                candidate_id = items[index].get("id")
                if isinstance(candidate_id, str) and candidate_id in _candidates:
                    return (await _load_candidate_preview(candidate_id))["ownership"]
        except (HTTPException, artist_catalog.CatalogError):
            pass
        return match

    return {"ownership": await asyncio.gather(
        *(resolve(i, kind, item) for i, (kind, item, _) in enumerate(entries))
    )}


_metadata_cache = {}
_metadata_pending = {}


async def _shared_metadata(key, load, ttl, *, cache_if=None):
    now = time.monotonic()
    cached = _metadata_cache.get(key)
    if cached and now < cached[0]:
        return copy.deepcopy(cached[1])

    async def resolve():
        try:
            result = await load()
            if cache_if is None or cache_if(result):
                if len(_metadata_cache) >= 80:
                    _metadata_cache.pop(next(iter(_metadata_cache)))
                _metadata_cache[key] = (time.monotonic() + ttl, result)
            return result
        finally:
            _metadata_pending.pop(key, None)

    task = _metadata_pending.get(key)
    if task is None:
        task = asyncio.create_task(resolve())
        _metadata_pending[key] = task
        task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
    return copy.deepcopy(await asyncio.shield(task))


def _metadata_key(candidate_id, candidate):
    item = candidate["item"]
    kind = candidate["kind"]
    desc = intelligence.describe(item, kind)
    source = desc["catalog"] or item.get("external_url") or item.get("url") or candidate_id
    return (candidate["service"], kind, source, str(item.get("album_url")), str(item.get("market")),
            str(item.get("country")), desc["barcode"], desc["isrc"], desc["title"], desc["version"],
            desc["album"], desc["artist"], desc["duration"], desc["release"], desc["recording"])


@app.post("/api/candidates/{candidate_id}/atmos")
async def candidate_atmos(candidate_id: str):
    _prune_candidates()
    candidate = _candidates.get(candidate_id)
    if not candidate or not candidate.get("preview"):
        raise HTTPException(404, "Anteprima scaduta")
    preview = candidate["preview"]
    probe = candidate.get("_pending_probe")
    if probe:
        async def resolve():
            observations = []
            available = await mornye_service._probe_atmos_availability(probe, candidate["kind"], observations)
            return available, observations

        available, observations = await _shared_metadata(
            ("atmos", *_metadata_key(candidate_id, candidate)), resolve, 60,
            cache_if=lambda result: mornye_service.atmos_probe_status(*result) in {"available", "unavailable"},
        )
        if candidate["preview"] is not preview:
            raise HTTPException(409, "Anteprima aggiornata")
        candidate["atmos_evidence"]["observations"] = observations
        status = mornye_service.atmos_probe_status(available, observations)
        if status in {"available", "unavailable"}:
            candidate.pop("_pending_probe", None)
        hinted = {o["number"] for o in observations if o.get("atmos_marker") and o.get("number")}
        for track in preview["tracks"]:
            if track["number"] in hinted:
                track["atmos_hint"] = True
        preview.update(dolby_atmos=available, atmos_pending=status in {"unknown", "timeout", "suspended"},
                       atmos_status=status)
        preview["availability"]["atmos"] = True if available else False if status == "unavailable" else None
    return {"id": candidate_id, "dolby_atmos": preview["dolby_atmos"],
            "atmos_status": preview.get("atmos_status", "unknown"),
            "hinted_tracks": [tr["number"] for tr in preview["tracks"] if tr.get("atmos_hint")]}


@app.post("/api/candidates/{candidate_id}/preview")
async def preview_candidate(request: Request, candidate_id: str):
    return await _cancel_on_disconnect(request, _load_candidate_preview(candidate_id))


@timed("preview_total")
async def _load_candidate_preview(candidate_id: str) -> dict[str, Any]:
    """Resolve availability and reuse recent album metadata with current ownership."""
    _prune_candidates()
    candidate = _candidates.get(candidate_id)
    if not candidate:
        raise HTTPException(status_code=404, detail="Risultato scaduto. Ripeti la ricerca.")
    if (
        candidate.get("preview") and (candidate["kind"] == "album" or candidate["service"] == "proxi-mornye")
        and time.monotonic() - candidate.get("preview_loaded_at", -60) < 60
    ):
        return await _preview_with_ownership(candidate_id, candidate)

    if candidate["service"] == "proxi-mornye":
        try:
            mornye_preview = await _shared_metadata(
                ("preview", *_metadata_key(candidate_id, candidate)),
                lambda: mornye_service.preview_mornye(candidate["item"], candidate["kind"], defer_probe=True),
                60,
            )
            if candidate.get("preview") and time.monotonic() - candidate.get("preview_loaded_at", -60) < 60:
                return await _preview_with_ownership(candidate_id, candidate)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Anteprima Mornye non riuscita: {exc}") from exc

        preview_title = mornye_preview["title"]
        preview_album = mornye_preview["album"]
        fallback_artist = mornye_preview["artist"]
        artwork_url = mornye_preview["artwork_url"] or candidate["item"].get("artwork_url", "")
        preview_tracks = []
        track_urls = {}
        edition = mornye_preview.get("album_edition") or {}
        edition_tags = edition.get("tags") or {}
        for tr in mornye_preview["tracks"]:
            number = tr["number"]
            available = bool(tr.get("available"))
            if available and tr.get("url"):
                track_urls[number] = tr["url"]
            track_title = tr["title"]
            track_artist = tr["artist"] or fallback_artist
            search_item = candidate["item"] if candidate["kind"] == "track" else {}
            metadata = {
                "musicbrainz_release_id": edition_tags.get("MUSICBRAINZ_ALBUMID"),
                "barcode": edition_tags.get("BARCODE"),
                "album_artist": edition_tags.get("ALBUMARTIST"),
                **search_item.get("ownership_metadata", {}),
                **tr.get("ownership_metadata", {}),
            }
            preview_tracks.append(
                {
                    **_preview_track_identity({**search_item, **tr, "ownership_metadata": metadata}),
                    "album": (metadata.get("album") or preview_album) if candidate["kind"] == "track" else preview_album,
                    "number": number,
                    "title": track_title,
                    "artist": track_artist,
                    "url": tr.get("url", ""),
                    "available": available,
                    "atmos_hint": bool(tr.get("atmos_hint")),
                    "artwork_url": tr.get("artwork_url") or artwork_url,
                    "preview_url": "",
                }
            )
        if not preview_tracks:
            raise HTTPException(status_code=404, detail="Il risultato non contiene tracce disponibili.")

        candidate["preview"] = {
            "tracks": preview_tracks,
            "title": preview_title,
            "artist": fallback_artist,
            "album": preview_album,
            "artwork_url": artwork_url,
            "atmos_pending": bool(mornye_preview.get("pending_probe")),
            "atmos_status": mornye_preview.get("atmos_status", "unknown"),
            "dolby_atmos": bool(mornye_preview.get("dolby_atmos", False)),
            "availability": {"flac": None, "atmos": True if mornye_preview.get("dolby_atmos") else None},
        }
        candidate["_pending_probe"] = mornye_preview.get("pending_probe")
        candidate.pop("_amazon_edition", None)
        candidate["album_edition"] = mornye_preview.get("album_edition")
        candidate["atmos_evidence"] = mornye_preview.get("atmos_evidence", {})
        candidate["complete_tracklist"] = mornye_preview.get("complete_tracklist", False)
        candidate["mornye_sources"] = {
            str(tr["number"]): {
                key: tr[key] for key in ("url", "external_url", "album_url")
                if tr.get(key) and (mornye_service._atmos_track_reference(tr[key])
                                    or intelligence.reference(tr[key], "album"))
            }
            for tr in mornye_preview["tracks"]
        }
        candidate["track_urls"] = track_urls
        candidate["preview_loaded_at"] = time.monotonic()
        return await _preview_with_ownership(candidate_id, candidate)

    client, country = await _open_client(candidate["service"])
    try:
        page, _resolved_country = await _fetch_item_page(
            client, candidate["item"]["url"], country
        )
        info = page.get("info") or {}
        tracks = client.tracks_from_pd(page)
        preview_tracks = []
        track_urls = {}
        preview_title = info.get("title") or candidate["item"].get("title") or ""
        preview_album = info.get("title") if info.get("type") == "album" else candidate["item"].get("album", "")
        fallback_artist = _artists(info.get("artists")) or candidate["item"].get("artist", "")
        for number, track in enumerate(tracks, 1):
            available = track.get("producers", "x") is not None and bool(track.get("url"))
            if available:
                track_urls[number] = track["url"]
            track_title = track.get("title") or "Traccia senza titolo"
            track_artist = _artists(track.get("artists")) or fallback_artist
            track_album = track.get("album")
            if isinstance(track_album, dict):
                track_album = track_album.get("title") or track_album.get("name")
            preview_tracks.append(
                {
                    **_preview_track_identity({**track, "musicbrainz_release_id": info.get("musicbrainz_release_id")}),
                    "album": preview_album or track_album or "",
                    "number": number,
                    "title": track_title,
                    "artist": track_artist,
                    "available": available,
                    "artwork_url": candidate["item"].get("artwork_url", ""),
                    "preview_url": "",
                    "url": track.get("url", ""),
                }
            )
        if not preview_tracks:
            raise HTTPException(status_code=404, detail="Il risultato non contiene tracce disponibili.")

        candidate["preview"] = {
            "tracks": preview_tracks,
            "title": preview_title,
            "artist": fallback_artist,
            "album": preview_album,
            "artwork_url": candidate["item"].get("artwork_url", ""),
            "dolby_atmos": False,
            "availability": {"flac": None, "atmos": False},
        }
        declared_count = intelligence.positive(info.get("totalTracks") or info.get("trackCount") or info.get("total_tracks"))
        candidate["complete_tracklist"] = info.get("type") == "album" and (
            not declared_count or declared_count == len(tracks)
        ) and all(track.get("title") and _artists(track.get("artists")) for track in tracks)
        candidate["track_urls"] = track_urls
        candidate["preview_loaded_at"] = time.monotonic()
        return await _preview_with_ownership(candidate_id, candidate)
    except HTTPException:
        raise
    except Exception as exc:
        _invalidate_on_session_error(exc)
        raise HTTPException(status_code=502, detail=f"Anteprima non riuscita: {exc}") from exc
    finally:
        await client.aclose()


def _mark_cancelled(job: dict[str, Any]) -> None:
    job.update(status="cancelled", error=None)
    for field in ("manual_verification_requested", "verification_status", "browser_error", "browser_viewer_reason",
                  "pause", "pause_providers", "resume_at", "_circuit_waits", "active_provider"):
        job.pop(field, None)
    for track in job["tracks"].values():
        if track["phase"] not in {"complete", "owned"}:
            track.update(status="Annullata", phase="cancelled", progress=None)


@timed("download_job_total")
async def _run_download(job_id: str) -> None:
    job = _jobs[job_id]
    control = _job_controls[job_id]
    try:
        control.check()
        if "storage" in job:
            runtime = _check_job_storage(job, len(control.retry_track_numbers or job["track_numbers"]))
            destination = Path(job["destination"])
            try:
                directory = _storages()[job["storage"]].create_directory(destination, runtime)
            except StorageUnavailable:
                raise
            except OSError as exc:
                if exc.errno not in {errno.ENOSPC, errno.EROFS, errno.EIO, errno.ENODEV, errno.EACCES, errno.ENOENT, errno.ELOOP, errno.ENOTDIR}:
                    raise
                raise StorageUnavailable("Cartella di destinazione non scrivibile.") from exc
            job.setdefault("directory_identity", directory)
            job.setdefault("directory_inode", directory[1])
            job.setdefault("_directory_fingerprint", directory)
            _check_job_storage(job)
            control.storage_check = lambda: _check_job_storage(job)
        job["status"] = "downloading"
        _download_queue().save(job)
        await _run_download_serial(job, _job_candidates[job_id], control)
    except StorageUnavailable:
        job.update(status="paused", error=None, pause_reason="storage", pause=_storage_pause(job))
    except asyncio.CancelledError:
        if _queue_stopping and not control.cancelled.is_set():
            job.update(status="queued", error=None)
        else:
            _mark_cancelled(job)
    except Exception as exc:
        if control.cancelled.is_set():
            _mark_cancelled(job)
        elif job["files"]:
            job.update(status="partial", error=None)
            job["logs"].append(_safe_job_text(exc))
        else:
            job.update(status="error", error=_safe_job_text(exc))
    finally:
        for field in ("active_provider", "verification_backoff", "_circuit_waits"):
            job.pop(field, None)
        try:
            _download_queue().save(job)
        except Exception:
            logger.exception("Salvataggio finale del download %s non riuscito", job_id)
        finally:
            _job_tasks.pop(job_id, None)
            _job_controls.pop(job_id, None)
            _job_candidates.pop(job_id, None)
            _jobs.pop(job_id, None)
            _queue_wakeup.set()


async def _run_download_serial(job, candidate, control: DownloadControl) -> None:
    """Run a claimed job with the pinned edition and destination."""
    if not candidate or not candidate.get("preview"):
        job.update(status="error", error="Anteprima scaduta; ripeti la ricerca.")
        return

    settings = _read_settings()
    service = candidate["service"]
    destination = Path(job["destination"]) if "destination" in job else _music_directory(settings["music_folder"])
    job["status"] = "downloading"
    selected_numbers = control.retry_track_numbers or job["track_numbers"]

    if service == "proxi-mornye":
        previous_files = set(job["files"])
        try:
            order = job.get("flac_providers", settings.get("flac_providers"))
            preferences = {"flac_providers": order} if order and job.get("format") == "flac" else {}
            new_files = await mornye_service.download_mornye(
                candidate=candidate,
                selected_numbers=selected_numbers,
                destination=destination,
                audio_format=job.get("format", "flac"),
                reporter=JobReporter(job, control),
                individual_only=control.retry_track_numbers is not None,
                **preferences,
            )
            files = list(dict.fromkeys([*job["files"], *new_files]))
            status = "partial" if _atmos_job_summary(job)["missing"] else "complete"
            job.update(status=status, files=files, error=None)
            preview = candidate["preview"]
            _invalidate_library_cache([path for path in new_files if path not in previous_files])
            _save_download(
                title=preview["title"],
                artist=preview["artist"],
                album=preview["album"],
                kind=candidate["kind"],
                service=service,
                files=files,
                artwork_url=preview.get("artwork_url") or candidate["item"].get("artwork_url", ""),
                download_id=job["id"],
                requester=job.get("requester"),
            )
            for field in ("verification_status", "browser_error", "browser_viewer_reason", "active_provider",
                          "verification_backoff", "_circuit_waits"):
                job.pop(field, None)
            if status == "complete":
                job.pop("atmos_outcome", None)
            job.update(status=status, files=files, error=None)
        except StorageUnavailable:
            raise
        except mornye_service.LocalPublicationError as exc:
            job.update(status="paused", pause_reason="publication", error=None)
            job["logs"].append(_safe_job_text(exc))
            for track in job["tracks"].values():
                if track["phase"] == "publishing":
                    track.update(status="Pubblicazione locale sospesa", phase="validated")
        except mornye_service.VerificationPaused as exc:
            control.check()
            snapshot = mornye_service.suspended_sources(job["format"])
            providers = exc.providers or [entry["provider"] for entry in snapshot["sources"]]
            deadlines = {row["provider"] for row in snapshot["sources"]
                         if (row.get("until") or 0) > time.time()}
            if job["format"] == "flac" and job["files"] and not deadlines.intersection(providers):
                job.update(status="partial", error=None, suspended_providers=providers)
            else:
                _pause_for_suspension(job, snapshot, providers, exc.reason)
            if added := [path for path in job["files"] if path not in previous_files]:
                _invalidate_library_cache(added)
            job["logs"].append(_safe_job_text(exc))
        except Exception as exc:
            control.check()
            diagnostic = _safe_job_text(exc)
            job.update(status="partial" if job["files"] else "error", error=diagnostic)
            job["logs"].append(diagnostic)
        if job["status"] in {"partial", "error"} and not control.committing:
            snapshot = mornye_service.suspended_sources(job["format"])
            providers = [entry["provider"] for entry in snapshot["sources"] if (entry.get("until") or 0) > time.time()]
            if providers and _atmos_job_summary(job)["missing"]:
                _pause_for_suspension(job, snapshot, providers, "suspended")
        return

    if job["format"] != "flac":
        raise RuntimeError("Dolby Atmos richiede Proxi-Mornye.")
    await _run_lucida_download(job, candidate, control, destination, selected_numbers)
    if service == "amazon" and (job["status"] in {"partial", "error"} or job.get("pause_reason") == "provider"):
        pause = _lucida_pause()
        if pause["sources"]:
            deadline = pause["sources"][0]["until"]
            job.update(status="paused", error=None, pause_reason="provider", pause=pause,
                       resume_at=deadline if job.get("automatic_resume_count", 0) < _MAX_AUTOMATIC_RESUMES else None)


async def _run_lucida_download(job, candidate, control, destination, numbers):
    preview = candidate["preview"]
    tracks = [track for track in preview["tracks"] if track["number"] in numbers]
    reporter = JobReporter(job, control)
    publication, target, identities = mornye_service.download_publication(
        destination, preview, tracks, reporter.check_storage,
    )
    found = await asyncio.to_thread(publication.existing, identities, ".flac", target)
    missing = [number for number in numbers if number not in found]
    saved = []
    if missing:
        service = candidate["service"]
        track_urls = candidate["track_urls"]
        whole_album = candidate["kind"] == "album" and missing == sorted(track_urls)
        urls = [candidate["item"]["url"]] if whole_album else [track_urls[number] for number in missing]
        with tempfile.TemporaryDirectory(prefix="proxi-lucida-") as directory:
            root = Path(directory)
            incoming = root / ".incoming"
            incoming.mkdir()
            state = utils.State(str(root / ".state.json"))
            async with download_limits.provider_slot(service):
                if provider_limits.until(service):
                    job.update(status="paused", error=None, pause_reason="provider", pause=_lucida_pause())
                    return
                client, country = await _open_client(service)
                try:
                    await downloader.run_batch(
                        LucidaJobClient(client, control, str(incoming)), state, urls,
                        "album" if whole_album else "track", service, country, directory,
                        jobs=download_limits.tracks(service, 3), dedup=True, organize_on=True,
                        reporter=LucidaTransferReporter(job, track_urls), track_numbers=[str(n) for n in missing],
                    )
                except Exception as exc:
                    provider_limits.observe(service, exc, reported=True)
                    _invalidate_on_session_error(exc)
                    raise
                finally:
                    await client.aclose()
            reporter.check_cancelled()
            files = sorted({Path(path) for group in state.done.values() for path in group
                            if Path(path).suffix.lower() in {".flac", ".m4a"}})
            direct = {
                Path(state.done[track_urls[n]][0]).resolve(): track for track in tracks
                if (n := track["number"]) in missing and len(state.done.get(track_urls[n], ())) == 1
            }
            unassociated = []
            for number in missing:
                reporter.status(str(number), "Finalizzazione e validazione")
            validated = await mornye_service._await_flac_finalization(
                files, root, preview["tracks"], set(missing), None, reporter, "LOSSLESS", direct, unassociated,
            )
            if unassociated:
                await asyncio.to_thread(mornye_service._recover_unassociated_flacs, unassociated, destination)
            if validated:
                for number in validated:
                    reporter.status(str(number), "Pubblicazione")
                task = asyncio.create_task(asyncio.to_thread(
                    mornye_service._publish_audio_files, list(validated.values()), target,
                    reporter.begin_publication, reporter.check_cancelled, suffix=".flac",
                    publication=publication, identities={path: identities[n] for n, path in validated.items()},
                ))
                try:
                    saved = await asyncio.shield(task)
                except asyncio.CancelledError:
                    await asyncio.gather(task, return_exceptions=True)
                    raise
                published = await asyncio.to_thread(publication.existing,
                                                    {n: identities[n] for n in validated}, ".flac", target)
                reporter.note_published(published)
                for number in published:
                    reporter.finish(str(number), True, "Pubblicata")
    reporter.note_published(found)
    for number in found:
        reporter.finish(str(number), True, "File già pubblicato")
    new_files = [*map(str, found.values()), *saved]
    files = list(dict.fromkeys([*job["files"], *new_files]))
    _invalidate_library_cache(new_files)
    if files:
        _save_download(preview["title"], preview["artist"], preview["album"], candidate["kind"],
                       candidate["service"], files, preview.get("artwork_url", ""), job["id"],
                       requester=job.get("requester"))
    missing = _atmos_job_summary(job)["missing"]
    if not files and provider_limits.until(candidate["service"]):
        job.update(status="paused", error=None, pause_reason="provider", pause=_lucida_pause())
        return
    job.update(files=files, status="partial" if missing and files else "error" if missing else "complete",
               error="Nessun file FLAC valido associato." if missing and not files else None)


def _read_job_pause(job, providers, snapshot=None):
    if snapshot is None:
        snapshot = mornye_service.suspended_sources(job["format"])
    if job["format"] == "atmos":
        providers = [p for p in providers if p in mornye_service.ATMOS_SERVICES]
    if not providers and not snapshot["blocked"] and not snapshot.get("global_until"):
        return {"sources": [], "can_retry": True, "server_time": time.time()}
    active = {entry["provider"]: entry["until"] for entry in snapshot["sources"]}
    observed = job.setdefault("pause_observed", {})
    now = time.time()
    sources = []
    recovered = False
    default_reason = job.get("suspension_reason") or ("verification" if job.get("verification_backoff") else "suspended")
    for provider in providers:
        if provider in active:
            observed[provider] = active[provider]
            reason = snapshot.get("reasons", {}).get(provider, default_reason)
            if reason == "rate_limited" and job.get("suspension_reason") == "temporary_gateway":
                reason = "temporary_gateway"
            sources.append({"provider": provider, "until": active[provider], "reason": reason,
                            "scope": snapshot.get("scopes", {}).get(provider, "provider"),
                            **snapshot.get("retry_details", {}).get(provider, {})})
        elif provider in observed and observed[provider] is not None and observed[provider] <= now:
            recovered = True
        elif provider in observed or provider not in snapshot["available"] or not snapshot["known"]:
            until = observed.get(provider)
            sources.append({"provider": provider, "until": until if until and until > now else None,
                            "reason": default_reason})
    can_retry = bool(not snapshot["blocked"] and (
        recovered or (snapshot["known"] and providers and not observed and (
            set(providers).issubset(snapshot["available"]) or
            (job.get("resume_provider") and not set(providers).intersection(active))
        ))
    ))
    return {"sources": sources, "can_retry": can_retry, "server_time": now}


@app.get("/api/download/suspensions")
async def download_suspensions(format: Literal["atmos", "flac"] = "atmos") -> dict[str, Any]:
    state = mornye_service.suspended_sources(format) if _read_settings()["service"] == "proxi-mornye" else {
        "sources": [], "blocked": False, "known": True,
    }
    return {**state, "server_time": time.time()}


@app.post("/api/candidates/{candidate_id}/download", status_code=202)
async def confirm_download(
    candidate_id: str, body: DownloadRequest | None = None
) -> dict[str, Any]:
    """Queue a download only after the selected result has been previewed."""
    queue = _download_queue()
    request_key = hashlib.sha256(encode([
        candidate_id, sorted(set(body.track_numbers)) if body and body.track_numbers is not None else None,
        body.format if body else "flac", None,
    ]).encode()).hexdigest()
    if previous := queue.get(request_key, by_request=True):
        job = _lookup_job(previous[0]["id"]) or previous[0]
        return {"id": job["id"], "job": _job_status_payload(job)}
    _prune_candidates()
    candidate = _candidates.get(candidate_id)
    if not candidate:
        raise HTTPException(status_code=404, detail="Risultato scaduto. Ripeti la ricerca.")
    if not candidate.get("preview"):
        raise HTTPException(status_code=409, detail="Visualizza prima l'anteprima del risultato.")
    available_numbers = {
        track["number"] for track in candidate["preview"]["tracks"] if track["available"]
    }
    requested_numbers = (
        set(body.track_numbers)
        if body is not None and body.track_numbers is not None
        else available_numbers
    )
    if not requested_numbers or not requested_numbers.issubset(available_numbers):
        raise HTTPException(status_code=422, detail="Seleziona almeno una traccia disponibile.")

    audio_format = "atmos" if (body is not None and body.format == "atmos") else "flac"
    if audio_format == "atmos" and candidate["service"] != "proxi-mornye":
        raise HTTPException(422, "Dolby Atmos richiede Proxi-Mornye.")
    selected_tracks = [
        track for track in candidate["preview"]["tracks"] if track["number"] in requested_numbers
    ]
    edition = candidate["preview"]
    checked, publications = await asyncio.to_thread(_confirmed_track_ownership, edition, selected_tracks)
    owned_tracks = [{"number": track["number"], **_public_ownership(track["ownership"])}
                    for track in checked if track["ownership"]["status"] == "present"]
    if owned_tracks:
        if publications:
            raise _reservation_error(publications[0], tracks=owned_tracks)
        raise HTTPException(409, detail={"code": "already_in_library", "message": "Tracce già presenti in libreria.",
                                         "tracks": owned_tracks})

    if candidate["service"] == "proxi-mornye" and audio_format != "atmos" and mornye_service.suspended_sources(audio_format)["blocked"]:
        raise HTTPException(409, "Tutte le sorgenti per questo formato sono temporaneamente sospese.")
    settings = _read_settings()
    storage, destination, identity = _storage_destination(
        settings["storage"], settings["music_folder"], len(selected_tracks),
    )
    identities = _queue_recordings(edition, selected_tracks)
    selection = hashlib.sha256(encode([audio_format, str(destination), identities]).encode()).hexdigest()
    job_id = uuid.uuid4().hex
    job = {
        "id": job_id,
        "candidate_id": candidate_id,
        "destination": str(destination),
        "storage": storage.id,
        "volume_key": identity,
        "reserved_bytes": _storage_minimum(len(selected_tracks)),
        "selection": selection,
        "flac_providers": settings.get("flac_providers"),
        "kind": candidate["kind"],
        "service": candidate["service"],
        "title": candidate["preview"]["title"],
        "artwork_url": candidate["preview"].get("artwork_url") or "",
        "artist": candidate["preview"]["artist"],
        "album": candidate["preview"]["album"],
        "track_numbers": sorted(requested_numbers),
        "format": audio_format,
        "status": "queued",
        "tracks": {
            str(track["number"]): {
                "label": f"{track['number']:02d}. {track['title']}",
                "title": track["title"],
                "status": "In attesa", "phase": "queued", "progress": None,
            }
            for track in selected_tracks
        },
        "logs": [],
        "files": [],
        "error": None,
    }
    if body and body.requester:
        job["requester"] = body.requester.model_dump(mode="json")
    payload = {key: candidate[key] for key in (
        "service", "kind", "item", "preview", "track_urls", "album_edition", "atmos_evidence",
        "complete_tracklist", "mornye_sources",
    ) if key in candidate}
    async with _jobs_lock:
        try:
            runtime = _check_job_storage(job)
            job, _ = queue.submit(job, payload, identities, request_key, free_bytes=storage.free(runtime))
        except ReservationConflict as exc:
            raise _reservation_error(exc.conflict) from exc
        except (StorageUnavailable, InsufficientSpace) as exc:
            raise HTTPException(409, "Destinazione offline o spazio già prenotato.") from exc
        _queue_wakeup.set()
    return {"id": job["id"], "job": _job_status_payload(job)}


def _atmos_job_summary(job):
    tracks = job["tracks"].values()
    published = sum(track["phase"] == "complete" for track in tracks)
    owned = sum(track["phase"] == "owned" for track in tracks)
    return {
        "transferred": sum(track.get("transferred", False) or track["phase"] == "complete" for track in tracks),
        "validated": sum(track["phase"] in {"validated", "complete"} for track in tracks),
        "published": published,
        "owned": owned,
        "missing": len(tracks) - published - owned,
    }


def _job_status_payload(job):
    payload = {key: value for key, value in job.items() if not key.startswith("_")}
    requester = payload.pop("requester", None)
    if requester and requester.get("name"):
        payload["requester_name"] = requester["name"]
    payload["tracks"] = {
        number: {key: value for key, value in track.items() if key != "file_stamp"}
        for number, track in job["tracks"].items()
    }
    browser = _browser_status()
    browser["verification_browser_status"] = browser.pop("verification_status", None)
    payload.update(browser)
    control = _job_controls.get(job["id"])
    payload["publishing"] = bool(control and control.committing and job["status"] == "downloading")
    payload["can_cancel"] = bool(
        job["status"] in ("queued", "downloading", "paused") and not (control and control.committing)
    )
    if job["status"] == "paused":
        pause = _current_pause(job)
        payload["pause"] = {**pause, "server_time": time.time()}
    if job["status"] == "downloading" and job.get("verification_status") == "backoff" and job.get("active_provider"):
        pause = _read_job_pause(dict(job), [job["active_provider"]])
        if any(row["until"] for row in pause["sources"]):
            payload["pause"] = pause
    if job["status"] == "downloading" and job.get("format") == "flac" and job.get("_circuit_waits"):
        now, server_time = time.monotonic(), time.time()
        waits = []
        for providers, expiry in job["_circuit_waits"].items():
            remaining = expiry - now
            if remaining > 0 and len(providers) == 1:
                actual = mornye_service.mornye_circuit_remaining(providers[0])
                if actual is not None:
                    remaining = min(remaining, actual)
            if remaining > 0:
                waits.append({"providers": providers, "until": server_time + remaining})
        if waits:
            payload["circuit_wait"] = {"server_time": server_time, "waits": waits}
    payload["summary"] = _atmos_job_summary(job)
    return payload


_push_origin = None
_push_transport = None
_push_task = None


@app.on_event("startup")
async def _start_push():
    global _push_origin, _push_transport, _push_task
    try:
        _push_origin, _push_transport = notifications.configuration()
    except Exception:
        _push_origin = _push_transport = None
        logger.error("Configurazione Web Push non valida.")
        return
    if _push_transport:
        _push_task = asyncio.create_task(notifications.worker(notifications.Notifications(DATABASE_FILE), _push_transport))


@app.on_event("shutdown")
async def _stop_push():
    if _push_task:
        _push_task.cancel()
        await asyncio.gather(_push_task, return_exceptions=True)


class PushEndpoint(BaseModel):
    endpoint: str = Field(max_length=2048)


class PushPreferences(PushEndpoint):
    keys: dict[Literal["p256dh", "auth"], str]
    downloads: bool
    artists: bool


def _push_store(request):
    if not _push_transport:
        raise HTTPException(503, "Web Push non configurato.")
    if request.headers.get("origin") != _push_origin:
        raise HTTPException(403, "Origine non autorizzata per Web Push.")
    return notifications.Notifications(DATABASE_FILE)


@app.get("/service-worker.js")
async def push_service_worker():
    return FileResponse(APP_DIR / "static" / "service-worker.js", media_type="text/javascript",
                        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})


@app.get("/api/notifications/config")
async def push_settings():
    return {"origin": _push_origin, "public_key": _push_transport.public_key if _push_transport else None}


@app.post("/api/notifications/preferences")
async def push_preferences(request: Request, body: PushEndpoint):
    try:
        return {"preferences": _push_store(request).preferences(body.endpoint)}
    except ValueError as exc:
        raise HTTPException(422, "Endpoint push non valido.") from exc


@app.post("/api/notifications/test", status_code=202)
async def push_test(request: Request, body: PushEndpoint):
    try:
        if not _push_store(request).queue_test(body.endpoint):
            raise HTTPException(429, "Attendi 30 secondi tra le prove.")
    except LookupError as exc:
        raise HTTPException(404, "Salva di nuovo le notifiche su questo dispositivo.") from exc
    except ValueError as exc:
        raise HTTPException(422, "Endpoint push non valido.") from exc
    return {"queued": True}


@app.put("/api/notifications/subscription", status_code=204)
async def push_subscribe(request: Request, body: PushPreferences):
    try:
        _push_store(request).subscribe({"endpoint": body.endpoint, "keys": body.keys}, body.downloads, body.artists)
    except ValueError as exc:
        raise HTTPException(422, "Sottoscrizione push non valida.") from exc
    return Response(status_code=204)


@app.delete("/api/notifications/subscription", status_code=204)
async def push_unsubscribe(request: Request, body: PushEndpoint):
    try:
        _push_store(request).unsubscribe(body.endpoint)
    except ValueError as exc:
        raise HTTPException(422, "Endpoint push non valido.") from exc
    return Response(status_code=204)


@app.get("/api/jobs")
async def list_jobs():
    revision, jobs = _download_queue().snapshot()
    # Keep progress tied to the SQLite revision even during an SSE reconnect.
    result = []
    for snapshot in jobs:
        live = _jobs.get(snapshot["id"])
        if live:
            snapshot.update({k: v for k, v in live.items() if k.startswith("_") or k in {
                "logs", "manual_verification_requested", "verification_request_id", "browser_error",
            }})
        result.append(_job_status_payload(snapshot))
    return {"revision": revision, "jobs": result}


@app.get("/api/jobs/events")
async def job_events(request: Request):
    async def stream():
        previous = request.headers.get("last-event-id")
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline and not await request.is_disconnected():
            revision = str(_download_queue().revision())
            if revision != previous:
                snapshot = await list_jobs()
                revision = previous = str(snapshot["revision"])
                yield f"id: {revision}\ndata: {json.dumps(snapshot, ensure_ascii=False)}\n\n"
            else:
                yield ": keepalive\n\n"
            await asyncio.sleep(1.2)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@app.post("/api/jobs/{job_id}/move/{direction}", status_code=204)
async def move_download(job_id: str, direction: Literal["up", "down"]):
    async with _jobs_lock:
        if job_id in _job_tasks or not _download_queue().move(job_id, -1 if direction == "up" else 1):
            raise HTTPException(409, "Il download non è più in coda.")
        _queue_wakeup.set()
    return Response(status_code=204)


@app.get("/api/jobs/{job_id}")
async def get_job(job_id: str) -> dict[str, Any]:
    """Return the live status, track progress, and logs for one job."""
    job = _lookup_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Download non trovato.")
    return _job_status_payload(job)


def _lucida_pause():
    deadline = provider_limits.until("amazon")
    return {"sources": [{"provider": "ext:amazon", "until": deadline}] if deadline else [],
            "can_retry": not deadline, "server_time": time.time()}


def _current_pause(job):
    reason = job.get("pause_reason")
    if reason == "publication":
        return {"sources": [], "can_retry": True, "server_time": time.time(), "reason": reason}
    if reason == "storage":
        return _storage_pause(job)
    if reason == "provider":
        return _lucida_pause()
    return _read_job_pause(job, job["pause_providers"])


def _storage_pause(job):
    try:
        _check_job_storage(job, len(job.get("retry_track_numbers") or job["track_numbers"]))
        ready = True
    except StorageUnavailable:
        ready = False
    return {"sources": [], "can_retry": ready, "server_time": time.time(),
            "reason": "storage"}


@app.get("/api/jobs/{job_id}/pause")
async def job_pause(job_id: str) -> dict[str, Any]:
    job = _lookup_job(job_id)
    if not job or job["status"] != "paused":
        raise HTTPException(409, "Il download non è in pausa.")
    if job.get("pause_reason"):
        return _current_pause(job)
    snapshot = mornye_service.suspended_sources(job["format"])
    if not job["pause_providers"]:
        job["pause_providers"] = [entry["provider"] for entry in snapshot["sources"]]
    job["pause"] = _read_job_pause(job, job["pause_providers"], snapshot)
    _download_queue().save(job)
    return job["pause"]


@app.post("/api/jobs/{job_id}/retry", status_code=202)
async def retry_download(job_id: str) -> dict[str, Any]:
    async with _jobs_lock:
        job = _lookup_job(job_id)
        if not job or job["status"] not in {"paused", "partial", "error"}:
            raise HTTPException(409, "Il download non è in pausa o parziale.")
        if job["status"] in {"partial", "error"}:
            return await _retry_partial_download(job)
        job["pause"] = _current_pause(job)
        if not job["pause"]["can_retry"]:
            raise HTTPException(409, "Riprova quando la pausa è terminata.")
        if job["format"] == "atmos" and not job.get("pause_reason"):
            job.pop("resume_provider", None)
        _reset_retry(job)
        job.pop("recovered_providers", None)
        job.pop("automatic_resume", None)
        job.pop("automatic_resume_count", None)
        _reserve_retry(job)
        _queue_wakeup.set()
        return {"id": job_id, "job": job}


def _reserve_retry(job):
    try:
        free_bytes = None
        if "storage" in job:
            count = len(job.get("retry_track_numbers") or job["track_numbers"])
            _check_job_storage(job, count)
            job["reserved_bytes"] = _storage_minimum(count)
            free_bytes = _storages()[job["storage"]].free(job["_mount_fingerprint"])
        _download_queue().save(job, reserve=True, free_bytes=free_bytes)
    except ReservationConflict as exc:
        raise _reservation_error(exc.conflict) from exc
    except (StorageUnavailable, InsufficientSpace) as exc:
        raise HTTPException(409, "Destinazione offline o spazio già prenotato.") from exc


async def _retry_partial_download(job):
    """Recheck the original edition while holding the job queue lock."""
    job_id = job["id"]
    record = _download_queue().get(job_id)
    candidate = record[1] if record else None
    if not candidate:
        raise HTTPException(409, "Edizione originale non più disponibile.")
    tracks = mornye_service.download_tracks(candidate)
    missing = [
        track for track in tracks
        if str(track["number"]) in job["tracks"]
        and job["tracks"][str(track["number"])]["phase"] != "complete"
    ]
    ownership, _ = await asyncio.to_thread(_confirmed_track_ownership, candidate["preview"], missing)
    audio_format = job.get("format", "flac")
    owned = {track["number"] for track in ownership if track["ownership"]["status"] == "present"
             and audio_format in track["ownership"].get("formats", [audio_format])}
    sources = (mornye_service.atmos_individual_sources(tracks) if audio_format == "atmos"
               else mornye_service.flac_individual_sources(tracks))
    pending = [track["number"] for track in missing if track["number"] not in owned]
    requested = [number for number in pending if number in sources]
    if candidate["service"] != "proxi-mornye":
        requested = [number for number in pending if number in candidate["track_urls"]]
    if pending and not requested:
        raise HTTPException(409, "Nessun riferimento individuale univoco per i brani mancanti.")
    if requested and candidate["service"] == "amazon" and provider_limits.until("amazon"):
        raise HTTPException(409, "Amazon temporaneamente sospeso.")
    if requested and candidate["service"] == "proxi-mornye" and mornye_service.suspended_sources(audio_format)["blocked"]:
        raise HTTPException(409, "Tutte le sorgenti per questo formato sono temporaneamente sospese.")

    _reset_retry(job)
    job.pop("automatic_resume_count", None)
    job.pop("resume_provider", None)
    job.pop("recovered_providers", None)
    for track in missing:
        number = track["number"]
        phase = "owned" if number in owned else "queued" if number in requested else "error"
        status = {"owned": "Già presente in libreria", "queued": "In attesa", "error": "File non pubblicato"}
        job["tracks"][str(number)].update(phase=phase, status=status[phase], progress=None)
    if requested:
        job["retry_track_numbers"] = requested
        _reserve_retry(job)
        _queue_wakeup.set()
    else:
        job.pop("atmos_outcome", None)
        job.update(status="complete", error=None)
        job["logs"].append("Tutti i brani mancanti sono già presenti in libreria.")
        _download_queue().save(job)
    return {"id": job_id, "job": _job_status_payload(job)}


@app.post("/api/jobs/{job_id}/cancel", status_code=202)
async def cancel_download(job_id: str) -> dict[str, Any]:
    async with _jobs_lock:
        job = _lookup_job(job_id)
        if not job:
            raise HTTPException(404, "Download non trovato.")
        status = job["status"]
        if status == "cancelling":
            return _job_status_payload(job)
        if status in _FINISHED_DOWNLOADS:
            raise HTTPException(409, "Il download è già terminato.")
        control = _job_controls.get(job_id)
        if control and not control.request_cancel():
            raise HTTPException(409, "Pubblicazione finale in corso. Attendi il completamento.")
        if status in ("paused", "queued"):
            task = _job_tasks.pop(job_id, None)
            if task is not None:
                task.cancel()
            _mark_cancelled(job)
            if job.get("format") == "atmos" and re.fullmatch(r"[a-zA-Z0-9_-]+", job_id):
                shutil.rmtree(mornye_service._atmos_workspace(job_id), ignore_errors=True)
            _job_controls.pop(job_id, None)
            _job_candidates.pop(job_id, None)
            _jobs.pop(job_id, None)
        else:
            job["status"] = "cancelling"
            job.pop("manual_verification_requested", None)
            if job is _mornye_browser_job:
                _job_tasks[job_id].cancel()
        _download_queue().save(job)
        _queue_wakeup.set()
        return _job_status_payload(job)


@app.delete("/api/jobs/{job_id}", status_code=204)
async def remove_download(job_id: str) -> Response:
    async with _jobs_lock:
        job = _lookup_job(job_id)
        if not job:
            return Response(status_code=204)
        if job["status"] not in _FINISHED_DOWNLOADS:
            raise HTTPException(409, "Annulla prima il download.")
        _download_queue().remove(job_id)
    return Response(status_code=204)


@app.get("/api/recent")
async def recent_downloads() -> dict[str, list[dict[str, Any]]]:
    """Return the latest completed downloads, newest first."""
    _ensure_storage()
    with sqlite3.connect(DATABASE_FILE) as connection:
        connection.row_factory = sqlite3.Row
        rows = connection.execute(
            "SELECT * FROM downloads ORDER BY created_at DESC LIMIT 12"
        ).fetchall()
    downloads = [
            {
                "id": row["id"],
                "title": row["title"],
                "artist": row["artist"],
                "album": row["album"],
                "kind": row["kind"],
                "service": row["service"],
                "files": json.loads(row["files"]),
                "artwork_url": row["artwork_url"],
                "created_at": row["created_at"],
                "requester_name": row["requester_name"],
            }
            for row in rows
        ]
    artwork_limit = asyncio.Semaphore(4)

    async def fill_missing_artwork(item: dict[str, Any]) -> None:
        """Look up missing historical cover art and cache successful matches."""
        if item["artwork_url"]:
            return
        item["artwork_url"] = await _candidate_artwork(
            item, item["kind"], "", [], [], artwork_limit
        )
        if item["artwork_url"]:
            with sqlite3.connect(DATABASE_FILE) as connection:
                connection.execute(
                    "UPDATE downloads SET artwork_url = ? WHERE id = ?",
                    (item["artwork_url"], item["id"]),
                )

    await asyncio.gather(*(fill_missing_artwork(item) for item in downloads))
    return {"downloads": downloads}
