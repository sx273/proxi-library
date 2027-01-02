"""Mornye-Python integration for Proxi-Mornye search, Atmos detection, and downloads."""

from __future__ import annotations

import asyncio
import contextlib
from contextvars import ContextVar, copy_context
import errno
import hashlib
import math
import json
import logging
import os
import re
import shutil
import sys
import threading
import tempfile
from datetime import datetime, timezone
from time import perf_counter, time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from app.services import download_limits
from app.services.download_queue import file_stamp_matches, publication_stamp
from app.services.timing import timed
from app.services import provider_limits
from app.services import amazon_edition, atmos_outcomes, library_intelligence as intelligence, tidal_edition
from app.services.audio_publication import Publication, recording_identity, title_variant, write_journal
from app.services.album_tags import AtmosIdentityError, apply_album_tags, canonical_edition, edition_fields, match_edition_tracks, normalize_artist_tags
from app.services.atmos_container import audio_packet_hash, finalize_container
from app.services.atmos_validation import _run as _run_audio_tool, validate_atmos_file

MORNYE_REGISTRY_URL = (
    "https://raw.githubusercontent.com/mornyeapp/Mornye-Extension/main/registry-unified.json"
)
REQUIRED_EXTENSIONS = (
    "utilities",
    "qobuz-web",
    "apple-music",
    "amazon",
    "tidal-web",
    "deezer",
)

SEARCH_SERVICES = [
    "ext:qobuz-web",
    "ext:apple-music",
    "ext:deezer",
    "ext:tidal-web",
    "ext:amazon",
]
ATMOS_SERVICES = ["ext:amazon", "ext:apple-music"]
FLAC_SERVICES = ["ext:qobuz-web", "ext:apple-music", "ext:deezer", "ext:tidal-web"]
AUDIO_EXTENSIONS = {
    ".flac",
    ".m4a",
    ".mp4",
    ".mp3",
    ".aac",
    ".opus",
    ".ogg",
    ".wav",
    ".ec3",
    ".eac3",
    ".eac3",
    ".ac4",
    ".ac3",
}

logger = logging.getLogger("proxi-library")


def _find_chrome_binary() -> str:
    """Locate a Chromium/Chrome binary in Playwright directories or PATH."""
    browser_roots: list[Path] = []
    pw_env = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "").strip()
    if pw_env:
        browser_roots.append(Path(pw_env))
    browser_roots.append(Path("/ms-playwright"))

    for root in browser_roots:
        if not root.is_dir():
            continue
        for name in ("chrome", "chromium", "headless_shell"):
            try:
                for match in root.rglob(name):
                    if match.is_file() and os.access(match, os.X_OK):
                        return str(match)
            except OSError:
                continue

    for cmd in ("chromium", "chromium-browser", "google-chrome"):
        found = shutil.which(cmd)
        if found:
            return found
    return ""


def _ensure_valid_registry_settings() -> Path:
    """Ensure MORNYE_DATA_DIR/registry_settings.json exists and contains valid JSON."""
    data_dir = Path(os.environ.get("MORNYE_DATA_DIR", "/data/mornye"))
    reg_settings = data_dir / "registry_settings.json"
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        needs_reset = not reg_settings.exists() or reg_settings.stat().st_size == 0
        if not needs_reset:
            try:
                raw_text = reg_settings.read_text(encoding="utf-8").strip()
                if not raw_text:
                    needs_reset = True
                else:
                    json.loads(raw_text)
            except (ValueError, OSError):
                needs_reset = True
        if needs_reset:
            fd, tmp_name = tempfile.mkstemp(
                prefix=".registry_settings_",
                suffix=".tmp",
                dir=str(data_dir),
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write("{}")
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp_name, reg_settings)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(tmp_name)
                raise
    except OSError as exc:
        logger.debug("Could not initialize %s: %s", reg_settings, exc)
    return reg_settings


def configure_mornye_env() -> None:
    """Ensure CHROME_PATH, MORNYE_REGISTRIES, MORNYE_DATA_DIR, and registry_settings.json exist."""
    os.environ.setdefault("MORNYE_EXT_ALLOW_ANY_WRITE", "0")
    os.environ.setdefault("MORNYE_REGISTRIES", MORNYE_REGISTRY_URL)
    os.environ.setdefault("MORNYE_DATA_DIR", "/data/mornye")
    if not os.environ.get("CHROME_PATH"):
        chrome_path = _find_chrome_binary()
        if chrome_path:
            os.environ["CHROME_PATH"] = chrome_path

    _ensure_valid_registry_settings()


def _safe_filename(value: str, fallback: str = "Unknown") -> str:
    """Sanitize a path component for /music/Artists/<Artist>/<Album>/."""
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", (value or "").strip())
    cleaned = cleaned.strip(". ")
    return cleaned or fallback


def _extract_attr(obj: Any, *names: str, default: Any = "") -> Any:
    """Read a field from either a dict or an arbitrary object."""
    for name in names:
        if isinstance(obj, dict):
            if name in obj and obj[name] is not None:
                return obj[name]
        elif hasattr(obj, name):
            val = getattr(obj, name)
            if val is not None:
                return val
    return default


def _extract_url_value(value: Any) -> str:
    """Normalize a string or dict of URLs into a single URL string."""
    if isinstance(value, dict):
        for preferred in ("spotify", "tidal", "qobuz", "apple", "appleMusic", "amazon", "deezer"):
            if value.get(preferred):
                return str(value[preferred]).strip()
        for v in value.values():
            if v:
                return str(v).strip()
        return ""
    return str(value or "").strip()


def _format_artists(raw: Any) -> str:
    """Normalize artist strings or lists into a display string."""
    if isinstance(raw, str):
        return raw.strip()
    if isinstance(raw, (list, tuple)):
        parts: list[str] = []
        for entry in raw:
            if isinstance(entry, str) and entry.strip():
                parts.append(entry.strip())
            elif isinstance(entry, dict):
                name = str(entry.get("name") or entry.get("title") or "").strip()
                if name:
                    parts.append(name)
            else:
                name = str(_extract_attr(entry, "name", "title", default="")).strip()
                if name:
                    parts.append(name)
        return ", ".join(parts)
    if isinstance(raw, dict):
        return str(raw.get("name") or raw.get("title") or "").strip()
    return str(_extract_attr(raw, "name", "title", default="")).strip()


_ATMOS_FLAGS = ("dolby_atmos", "atmos", "is_atmos", "has_atmos", "dolbyAtmos", "isAtmos", "hasAtmos")


def _positive_atmos_flag(value):
    if isinstance(value, (list, tuple, set)):
        return any(_positive_atmos_flag(entry) for entry in value)
    return str(value).strip().casefold() in {"true", "1", "yes"} or _has_atmos_marker(value)


def _has_atmos_marker(obj: Any) -> bool:
    """Inspect metadata dicts, TrackMetadata, extra_info, and status for Dolby Atmos."""
    if obj is None:
        return False
    if isinstance(obj, str):
        upper = obj.upper().replace("DOLBYATMOS", "DOLBY_ATMOS")
        return bool(re.search(r"(?<![A-Z0-9])(?:ATMOS|JOC)(?![A-Z0-9])", upper)
                    and not re.search(r"\b(?:NO|NOT|WITHOUT|NON|SENZA)[ _-]+(?:DOLBY[ _-]+)?(?:ATMOS|JOC)|UNAVAILABLE|(?:ATMOS|JOC)[ _:=!-]+(?:FALSE|NO|OFF|DISABLED|NOT[ _-]+AVAILABLE)\b", upper))
    if isinstance(obj, (list, tuple, set)):
        return any(_has_atmos_marker(item) for item in obj)
    if isinstance(obj, dict):
        if any(_positive_atmos_flag(obj.get(key)) for key in _ATMOS_FLAGS):
            return True
        for key in (
            "quality",
            "audio_quality",
            "audioQuality",
            "audio_modes",
            "audioModes",
            "audio_mode",
            "audioMode",
            "max_quality",
            "format",
            "codec",
            "status",
        ):
            val = obj.get(key)
            if val is not None and _has_atmos_marker(val):
                return True
        for key in (
            "qualities",
            "available_qualities",
            "formats",
            "audio_traits",
            "audioTraits",
            "tags",
            "extra_info",
            "mediaMetadata",
        ):
            val = obj.get(key)
            if val is not None and _has_atmos_marker(val):
                return True
        return False

    if any(_positive_atmos_flag(getattr(obj, key, None)) for key in _ATMOS_FLAGS):
        return True
    for attr_name in (
        "status",
        "extra_info",
        "qualities",
        "available_qualities",
        "formats",
        "audio_modes",
        "audio_quality",
    ):
        val = _extract_attr(obj, attr_name, default=None)
        if val is not None and _has_atmos_marker(val):
            return True
    return False


def _ownership_track_metadata(raw: Any) -> dict[str, Any]:
    """Project optional catalogue evidence for the dashboard's matcher."""
    external_ids = _extract_attr(raw, "external_ids", "externalIds", default={})
    album = _extract_attr(raw, "album", "album_title", "album_name")
    if not isinstance(album, str):
        album = _extract_attr(album, "title", "name")
    fields = {
        "album": album,
        "album_artist": _format_artists(_extract_attr(raw, "album_artist", "albumArtist")),
        "isrc": _extract_attr(raw, "isrc") or _extract_attr(external_ids, "isrc"),
        "duration_ms": _extract_attr(raw, "duration_ms", "durationMs"),
        "duration_seconds": _extract_attr(raw, "duration_seconds", "duration"),
        "musicbrainz_recording_id": _extract_attr(raw, "musicbrainz_recording_id", "musicbrainzRecordingId", "recording_mbid")
        or _extract_attr(external_ids, "musicbrainz_recording_id", "musicbrainzRecordingId", "recording_mbid"),
        "musicbrainz_release_id": _extract_attr(raw, "musicbrainz_release_id", "MUSICBRAINZ_ALBUMID")
        or _extract_attr(external_ids, "musicbrainz_release_id", "MUSICBRAINZ_ALBUMID"),
        "barcode": _extract_attr(raw, "barcode", "upc", "ean") or _extract_attr(external_ids, "barcode", "upc", "ean"),
        "disc_number": _positive_int(_extract_attr(raw, "disc_number", "discNumber", "disc")),
        "track_number": _positive_int(_extract_attr(raw, "track_number", "trackNumber", "position")),
        "explicit": _extract_attr(raw, "explicit", "is_explicit") is True,
    }
    return {key: value for key, value in fields.items() if value and value != "Unknown"}


def _normalize_item(raw: Any, kind: str) -> dict[str, Any]:
    """Convert a Mornye search/metadata result into the dashboard item schema."""
    title = str(_extract_attr(raw, "title", "name", default="")).strip()
    artist = _format_artists(
        _extract_attr(raw, "artists", "artist", "artist_name", "album_artist", default="")
    )
    album = str(_extract_attr(raw, "album", "album_title", "album_name", default="")).strip()
    if kind == "album" and not album:
        album = title

    external_url = _extract_url_value(
        _extract_attr(raw, "external_url", "external_urls", default="")
    )
    album_url = _extract_url_value(_extract_attr(raw, "album_url", default=""))
    fallback_url = _extract_url_value(_extract_attr(raw, "url", "uri", "link", default=""))
    raw_id = str(_extract_attr(raw, "id", default="")).strip()

    if kind == "album":
        primary_url = album_url or external_url or fallback_url
    else:
        primary_url = external_url or fallback_url or album_url
    if not primary_url and raw_id.startswith(("http://", "https://", "spotify:")):
        primary_url = raw_id
    elif not primary_url and raw_id and ":" not in raw_id and len(raw_id) == 22:
        primary_url = f"https://open.spotify.com/{kind}/{raw_id}"

    cover_raw = _extract_attr(
        raw, "cover_url", "artwork_url", "cover", "images", "image", "thumbnail", default=""
    )
    if isinstance(cover_raw, list) and cover_raw:
        first_img = cover_raw[0]
        cover_url = (
            str(first_img.get("url") or "")
            if isinstance(first_img, dict)
            else str(first_img or "")
        ).strip()
    else:
        cover_url = str(cover_raw or "").strip()

    isrc = str(_extract_attr(raw, "isrc", default="")).strip()
    ext_id = str(
        _extract_attr(raw, "extension", "source", "service", "provider", "provider_id", default="")
    ).strip()
    extra_info = _extract_attr(raw, "extra_info", default={})
    if not isinstance(extra_info, dict):
        extra_info = {}
    status = str(_extract_attr(raw, "status", default="") or "").strip()
    raw_tracks = _extract_attr(raw, "tracks", "items", default=None)
    qualities = _extract_attr(raw, "qualities", "available_qualities", "formats", default=[])

    raw_dict = (
        raw
        if isinstance(raw, dict)
        else (raw.model_dump() if hasattr(raw, "model_dump") else {})
    )

    return {
        "id": raw_id,
        "title": title or "Titolo sconosciuto",
        "artist": artist or "Artista sconosciuto",
        "album": album,
        "url": primary_url,
        "external_url": external_url or primary_url,
        "album_url": album_url or (primary_url if kind == "album" else ""),
        "cover_url": cover_url,
        "artwork_url": cover_url,
        "isrc": isrc,
        "source_ext": ext_id,
        "qualities": list(qualities) if isinstance(qualities, (list, tuple, set)) else [],
        "extra_info": extra_info,
        "status": status,
        "dolby_atmos": _has_atmos_marker(raw),
        "tracks": list(raw_tracks) if isinstance(raw_tracks, (list, tuple)) else [],
        "raw": raw_dict,
        "atmos_search_evidence": _catalog_evidence(raw, kind),
        "ownership_metadata": _ownership_track_metadata(raw) if kind == "track" else {},
    }


def _installed_extension_versions(em: Any) -> dict[str, str]:
    """Read installed extension IDs and versions from ExtensionManager.list_installed()."""
    try:
        entries = em.list_installed()
    except Exception:
        return {}
    versions: dict[str, str] = {}
    for entry in entries or []:
        if isinstance(entry, str):
            versions[entry] = ""
        else:
            ext_id = str(_extract_attr(entry, "name", "id", "slug", default="")).strip()
            if ext_id:
                versions[ext_id] = str(_extract_attr(entry, "version", default="")).strip()
    return versions


def _installed_extension_ids(em: Any) -> set[str]:
    """Read installed extension IDs from ExtensionManager.list_installed()."""
    return set(_installed_extension_versions(em))


def _install_extensions_sync() -> dict[str, Any]:
    """Verify, update, and install required Mornye extensions from the unified registry."""
    configure_mornye_env()
    from mornye.extensions import ExtensionManager

    em = ExtensionManager(auto_install_downloads=False)
    installed = _installed_extension_ids(em)
    newly_installed: list[str] = []
    updated: dict[str, str] = {}
    failed: dict[str, str] = {}

    # Update already-installed extensions only when registry version/sha256 differs.
    if installed and hasattr(em, "update_all"):
        try:
            update_status = em.update_all(registry_url=MORNYE_REGISTRY_URL) or {}
            for ext_id, status in update_status.items():
                status_str = str(status)
                if status_str.startswith("updated"):
                    updated[ext_id] = status_str
                elif status_str.startswith("error:"):
                    failed[ext_id] = status_str.removeprefix("error:").strip()
        except Exception as exc:
            failed["update_all"] = str(exc)

    for ext_id in REQUIRED_EXTENSIONS:
        if ext_id in installed:
            continue
        try:
            em.install(ext_id, registry_url=MORNYE_REGISTRY_URL)
            newly_installed.append(ext_id)
        except Exception as exc:
            failed[ext_id] = str(exc)

    versions = _installed_extension_versions(em)
    return {
        "ok": len(failed) == 0,
        "installed": sorted(installed | set(newly_installed)),
        "versions": versions,
        "newly_installed": newly_installed,
        "updated": updated,
        "failed": failed,
    }


async def ensure_extensions_installed() -> dict[str, Any]:
    """Install missing and update stale Mornye extensions at startup without blocking FastAPI."""
    configure_mornye_env()
    try:
        result = await asyncio.wait_for(
            asyncio.to_thread(_install_extensions_sync),
            timeout=90.0,
        )
        if result["newly_installed"]:
            logger.info(
                "✔  Mornye extensions installed: %s",
                ", ".join(result["newly_installed"]),
            )
        if result.get("updated"):
            logger.info(
                "✔  Mornye extensions updated: %s",
                ", ".join(f"{k} ({v})" for k, v in sorted(result["updated"].items())),
            )
        if result["failed"]:
            logger.warning(
                "⚠  Mornye extensions partial failure: %s",
                result["failed"],
            )
        elif not result["newly_installed"] and not result.get("updated"):
            versions = result.get("versions") or {}
            ver_summary = ", ".join(
                f"{k}={v or '?'}" for k, v in sorted(versions.items())
            )
            logger.info(
                "✔  Mornye extensions ready (%d%s)",
                len(result["installed"]),
                f": {ver_summary}" if ver_summary else "",
            )
        return result
    except ImportError as exc:
        logger.warning("⚠  mornye package not available: %s", exc)
        return {"ok": False, "installed": [], "newly_installed": [], "failed": {"mornye": str(exc)}}
    except Exception as exc:
        logger.warning("⚠  Mornye extension setup skipped (network/runtime): %s", exc)
        return {"ok": False, "installed": [], "newly_installed": [], "failed": {"startup": str(exc)}}


@timed("mornye_client_open")
async def _open_mornye(
    output_dir: str | None = None,
    services: list[str] | None = None,
    quality: str | None = None,
    allow_fallback: bool | None = None,
    transcode_to: str | None = None,
    *,
    use_track_numbers: bool = False,
    use_album_track_numbers: bool = False,
    filename_format: str = "{title} - {artist}",
    dolby_to_ac3: bool = True,
) -> Any:
    """Create an AsyncMornye client with exact verified constructor arguments."""
    configure_mornye_env()
    from mornye import AsyncMornye

    if not output_dir:
        default_dir = Path(os.environ.get("MORNYE_DATA_DIR", "/data/mornye")) / "tmp"
        default_dir.mkdir(parents=True, exist_ok=True)
        output_dir = str(default_dir)

    return AsyncMornye(
        output_dir=output_dir,
        services=services,
        allow_fallback=True if allow_fallback is None else allow_fallback,
        quality=quality or "LOSSLESS",
        transcode_to=transcode_to,
        use_track_numbers=use_track_numbers,
        use_album_track_numbers=use_album_track_numbers,
        filename_format=filename_format,
        dolby_to_ac3=dolby_to_ac3,
        **({} if quality == "DOLBY_ATMOS" else {"track_max_retries": 0}),
        sync_extensions=False,
        registries=[MORNYE_REGISTRY_URL],
        # Verification enables INFO on its filtered emitters in app.main.
        # Mornye applies this level to its process-wide parent logger.
        log_level=logging.WARNING,
    )


async def _search_extensions_fallback(query: str, limit: int) -> dict[str, list[dict[str, Any]]]:
    """Query installed Mornye search extensions independently when primary search is empty."""
    from mornye.api_mixins.search import search_metadata_async

    sources = ("qobuz-web", "apple-music", "deezer", "tidal-web", "amazon")

    async def _query_one(src: str) -> dict[str, list]:
        try:
            return await asyncio.wait_for(
                search_metadata_async(query, limit=min(limit, 8), source=src),
                timeout=12.0,
            )
        except Exception as exc:
            logger.debug("Mornye extension search skipped (%s): %s", src, exc)
            return {}

    responses = await asyncio.gather(*(_query_one(src) for src in sources))
    albums: list[dict[str, Any]] = []
    tracks: list[dict[str, Any]] = []
    seen_albums: set[tuple[str, str]] = set()
    seen_tracks: set[tuple[str, str]] = set()

    for res in responses:
        if not isinstance(res, dict):
            continue
        for item in res.get("albums") or []:
            norm = _normalize_item(item, "album")
            key = (norm["title"].casefold(), norm["artist"].casefold())
            if norm["title"] and norm["url"] and key not in seen_albums:
                seen_albums.add(key)
                albums.append(norm)
                if len(albums) >= limit:
                    break
        for item in res.get("tracks") or []:
            norm = _normalize_item(item, "track")
            key = (norm["title"].casefold(), norm["artist"].casefold())
            if norm["title"] and norm["url"] and key not in seen_tracks:
                seen_tracks.add(key)
                tracks.append(norm)
                if len(tracks) >= limit:
                    break

    return {"albums": albums[:limit], "tracks": tracks[:limit]}


async def search_mornye(query: str, limit: int = 15) -> dict[str, list[dict[str, Any]]]:
    """Search tracks and albums via AsyncMornye with safe extension fallback."""
    albums: list[dict[str, Any]] = []
    tracks: list[dict[str, Any]] = []
    raw_results: Any = None

    try:
        client = await _open_mornye(services=SEARCH_SERVICES)
        async with client:
            raw_results = await asyncio.wait_for(
                client.search(query, limit=limit),
                timeout=20.0,
            )
    except Exception as exc:
        logger.debug("AsyncMornye.search failed, trying extension fallback: %s", exc)

    if isinstance(raw_results, dict):
        for item in (raw_results.get("albums") or [])[:limit]:
            norm = _normalize_item(item, "album")
            if norm["title"] and norm["url"]:
                albums.append(norm)
        for item in (raw_results.get("tracks") or [])[:limit]:
            norm = _normalize_item(item, "track")
            if norm["title"] and norm["url"]:
                tracks.append(norm)
    elif isinstance(raw_results, (list, tuple)):
        for item in raw_results:
            raw_type = str(_extract_attr(item, "type", "kind", "item_type", default="track")).lower()
            kind = "album" if "album" in raw_type else "track"
            norm = _normalize_item(item, kind)
            if not norm["title"] or not norm["url"]:
                continue
            if kind == "album" and len(albums) < limit:
                albums.append(norm)
            elif kind == "track" and len(tracks) < limit:
                tracks.append(norm)

    if not albums and not tracks:
        return await _search_extensions_fallback(query, limit)

    return {"albums": albums, "tracks": tracks}


def _catalog_evidence(raw: Any, kind: str) -> dict[str, Any]:
    """Keep catalogue identity apart from ownership, transport and playback data."""
    extra = _extract_attr(raw, "extra_info", default={})
    metadata = _ownership_track_metadata(raw)
    if extra:
        metadata = {**_ownership_track_metadata(extra), **metadata}
    data = {key: value for key, value in metadata.items()
            if isinstance(value, (str, int, float)) and key != "explicit"}
    for key, names in {
        "id": ("id",), "track_id": ("track_id", "trackId"), "album_id": ("album_id", "albumId"),
        "tidal_id": ("tidal_id",), "spotify_id": ("spotify_id",), "amazon_id": ("amazon_id",),
        "artist_id": ("artist_id", "artistId"), "asin": ("asin", "ASIN"),
        "provider": ("source_extension", "provider_id", "source_ext", "extension", "provider", "source"),
        "title": ("title", "name"), "release_date": ("release_date", "releaseDate", "date"),
        "version": ("version", "edition"), "album_type": ("album_type", "albumType"),
        "upc": ("upc",),
    }.items():
        value = _extract_attr(raw, *names, default=None)
        if value is None or value == "":
            value = _extract_attr(extra, *names, default=None)
        if isinstance(value, (str, int)) and value != "" and "://" not in str(value):
            data[key] = value
    # Mornye may materialize is_explicit=False when a provider omits it.
    # A raw boolean or a positive model flag can carry the advisory.
    for entry in (raw, extra):
        explicit = _extract_attr(entry, "explicit", "is_explicit", default=None)
        if explicit is True or (isinstance(entry, dict) and explicit is False):
            data["explicit"] = explicit
            break
    artists = _format_artists(_extract_attr(raw, "artists", "artist", "artist_name"))
    if artists:
        data["artist"] = artists
    refs = set()
    for source in (raw, extra):
        for field in ("external_urls", "external_url", "url", "uri", "album_url", "amazon_url"):
            value = _extract_attr(source, field)
            for url in value.values() if isinstance(value, dict) else (value,):
                if not url:
                    continue
                ref = _atmos_track_reference(str(url)) if kind == "track" else ""
                ref = ref or intelligence.reference(url, "album")
                if ref:
                    refs.add(ref)
    if refs:
        data["references"] = sorted(refs)
    data["atmos_marker"] = _has_atmos_marker(raw)
    if data["atmos_marker"]:
        data["marker_fields"] = [
            field for field in ("audio_modes", "audioModes", "quality", "qualities", "status", "extra_info",
                                "audio_quality", "audioQuality", "audio_traits", "audioTraits", "dolby_atmos",
                                "has_atmos", "is_atmos", "atmos", "format", "codec", "tags", "mediaMetadata")
            if _has_atmos_marker({field: _extract_attr(raw, field, default=None)})
        ]
    return data


def _atmos_probe_error(error):
    message = str(error).casefold()
    if "suspended" in message or "retry-after" in message or "429" in message or "rate_limit" in message or "rate limit" in message:
        return "suspended"
    return "timeout" if isinstance(error, TimeoutError) or "timeout" in message else "unknown"


def atmos_probe_status(available, observations):
    if available:
        return "available"
    outcomes = {row["probe_status"] for row in observations if "probe_status" in row}
    if "suspended" in outcomes:
        return "suspended"
    if "timeout" in outcomes:
        return "timeout"
    return "unavailable" if outcomes == {"unavailable"} else "unknown"


def _atmos_title_identity(value):
    value = str(value)
    variant = title_variant(value)
    suffix = re.search(r"(?:\s*[-–—]\s*|\s*[([])([^()\[\]]+)[])]?\s*$", value)
    if suffix and re.fullmatch(
        r"(?:\d{4} )?(?:remaster(?:ed)?|deluxe)(?: (?:edition|version|\d{4}))*",
        intelligence.normalized(suffix[1]),
    ):
        return intelligence.normalized(value[:suffix.start()]), ""
    return intelligence.normalized(value), variant

def _probe_extension_atmos_sync(
    ext_id: str,
    title: str,
    artist: str,
    isrc: str,
    kind: str,
    album: str = "",
    observations: list[dict] | None = None,
) -> bool:
    """Inspect ext:apple-music / ext:tidal-web / ext:amazon metadata synchronously for Dolby Atmos support."""
    from mornye.extensions.provider import JSExtensionProvider

    def observe(method, response, marker, candidate=None):
        if observations is None or not isinstance(response, dict):
            return
        # A search hit or a resolved ID alone does not establish edition equivalence.
        with contextlib.suppress(Exception):
            entry = {"provider": ext_id, "kind": kind, "method": method,
                     "atmos_marker": marker, "result": _catalog_evidence(response, kind)}
            if candidate is not None:
                entry["candidate"] = _catalog_evidence(candidate, kind)
            if isinstance(response.get("available"), bool):
                entry["available"] = response["available"]
            if entry not in observations:
                observations.append(entry)

    def record_error(error):
        if provider_limits.until(ext_id) or any(
            row["provider"] == f"ext:{ext_id.removeprefix('ext:')}" for row in suspended_sources("atmos")["sources"]
        ):
            return
        if observations is not None:
            observations.append({"provider": ext_id, "kind": kind, "error_status": _atmos_probe_error(error)})
        provider_limits.observe(ext_id, error, reported=True)

    def check_direct(*, candidate=None, **request):
        try:
            avail = provider.check_availability(**request)
        except Exception as exc:
            record_error(exc)
            return False
        if isinstance(avail, dict):
            error = " ".join(str(avail.get(key, "")) for key in
                             ("status", "code", "error", "reason", "status_code", "statusCode"))
            status = _atmos_probe_error(error)
            if status != "unknown" or re.search(
                r"temporar|network|gateway|\b5\d\d\b|authenticat|connection", error, re.I
            ):
                if observations is not None:
                    observations.append({"provider": ext_id, "kind": kind, "error_status": status})
                return False
        marker = (isinstance(avail, dict) and avail.get("available") is not False
                  and _has_atmos_marker(avail))
        observe("checkAvailability", avail, marker, candidate)
        return marker

    provider = JSExtensionProvider(ext_id, timeout_s=8, signed_requests=False)
    try:
        if kind == "track" and check_direct(isrc=isrc, track_name=title, artist_name=artist, options={}):
            return True
        if provider_limits.until(ext_id):
            return False

        queries: list[str] = []
        for q in (
            " ".join(part for part in (artist, title) if part).strip(),
            " ".join(part for part in (title, album) if part).strip()
            if album and album.casefold() != title.casefold()
            else "",
            " ".join(part for part in (artist, album) if part).strip()
            if kind == "album" and album and album.casefold() != title.casefold()
            else "",
        ):
            if q and q not in queries:
                queries.append(q)

        if not queries:
            return False

        if ext_id == "tidal-web":
            filt = "album" if kind == "album" else "track"
        else:
            filt = "albums" if kind == "album" else "songs"

        for query in queries:
            if provider_limits.until(ext_id):
                return False
            search_res = provider._call("customSearch", query, {"filter": filt, "limit": 5})
            if isinstance(search_res, dict):
                candidates = (
                    search_res.get("albums" if kind == "album" else "tracks")
                    or (search_res.get("songs") if kind == "track" else None)
                    or search_res.get("items")
                    or []
                )
            elif isinstance(search_res, list):
                candidates = search_res
            else:
                candidates = []

            for cand in candidates:
                marker = _has_atmos_marker(cand) and not (isinstance(cand, dict) and cand.get("available") is False)
                observe("customSearch", cand, marker)
                if marker:
                    return True

            if kind == "track":
                for cand in candidates[:3]:
                    if provider_limits.until(ext_id):
                        return False
                    if not isinstance(cand, dict):
                        continue
                    tid = str(cand.get("tidal_id") or cand.get("id") or "").split(":")[-1].strip()
                    if not tid:
                        continue
                    opts = (
                        {"tidal_id": tid}
                        if (ext_id == "tidal-web" and tid)
                        else ({"id": tid} if tid else {})
                    )
                    if check_direct(
                        candidate=cand, isrc=str(cand.get("isrc") or isrc or ""),
                        track_name=str(cand.get("name") or cand.get("title") or title or ""),
                        artist_name=_format_artists(cand.get("artists") or cand.get("artist")) or artist,
                        options=opts,
                    ):
                        return True
                    if provider_limits.until(ext_id):
                        return False
        return False
    except Exception as exc:
        record_error(exc)
        logger.debug("Atmos probe failed on %s", ext_id)
        return False
    finally:
        with contextlib.suppress(Exception):
            provider.close()


@timed("atmos_catalog_probe")
async def _probe_atmos_availability(item: dict[str, Any], kind: str, observations: list[dict] | None = None) -> bool:
    """Check whether Dolby Atmos is available via metadata and apple-music / amazon with a safe timeout."""
    if observations is None:
        observations = []
    for field in ("item", "raw", "extra_info", "status"):
        if _has_atmos_marker(item if field == "item" else item.get(field)):
            observations.append({"method": field, "kind": kind, "atmos_marker": True})
            return True

    title = str(item.get("title") or "").strip()
    artist = str(item.get("artist") or "").strip()
    album = str(item.get("album") or "").strip()
    isrc = str(item.get("isrc") or "").strip()
    if not title and not isrc:
        return False

    async def _probe_ext(
        ext_id: str,
        probe_title: str,
        probe_artist: str,
        probe_isrc: str,
        probe_kind: str,
        probe_album: str,
        number: int | None = None,
    ) -> bool:
        if provider_limits.until(ext_id):
            observations.append({"provider": ext_id, "probe_status": "suspended"})
            return False
        # A timed-out worker can finish after the preview has been cached.
        local: list[dict] = []
        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(
                    _probe_extension_atmos_sync,
                    ext_id,
                    probe_title,
                    probe_artist,
                    probe_isrc,
                    probe_kind,
                    probe_album,
                    local,
                ),
                timeout=7.0,
            )
            for entry in local:
                if number is not None:
                    entry["number"] = number
                observations.append(entry)
            if not result:
                status = (
                    "suspended" if provider_limits.until(ext_id) or any(row.get("error_status") == "suspended" for row in local)
                    else "timeout" if any(row.get("error_status") == "timeout" for row in local)
                    else "unavailable" if any(row.get("available") is False for row in local)
                         and not any(row.get("error_status") for row in local)
                    else "unknown"
                )
                observations.append({"provider": ext_id, "probe_status": status})
            return result
        except Exception as exc:
            observations.append({"provider": ext_id, "probe_status": _atmos_probe_error(exc)})
            return False

    for service in ATMOS_SERVICES:
        ext_id = service.removeprefix("ext:")
        if await _probe_ext(ext_id, title, artist, isrc, kind, album):
            return True

    if kind == "album":
        sample_tracks = (item.get("sample_tracks") or item.get("tracks") or [])[:3]
        for tr in sample_tracks:
            if not isinstance(tr, dict):
                continue
            if _has_atmos_marker(tr):
                observations.append({"method": "sample", "kind": "track", "number": tr.get("number"),
                                     "atmos_marker": True})
                return True
            tr_title = str(tr.get("title") or tr.get("name") or "").strip()
            tr_artist = str(tr.get("artist") or artist or "").strip()
            tr_isrc = str(tr.get("isrc") or "").strip()
            if not tr_title and not tr_isrc:
                continue
            for service in ATMOS_SERVICES:
                ext_id = service.removeprefix("ext:")
                if await _probe_ext(
                    ext_id,
                    tr_title,
                    tr_artist,
                    tr_isrc,
                    "track",
                    album or title,
                    tr.get("number"),
                ):
                    return True
    return False


def _positive_int(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


@timed("mornye_preview")
async def preview_mornye(item: dict[str, Any], kind: str, *, defer_probe=False) -> dict[str, Any]:
    """Resolve full track list and Dolby Atmos availability for a Mornye candidate."""
    _ensure_valid_registry_settings()
    title = str(item.get("title") or "Titolo sconosciuto").strip()
    artist = str(item.get("artist") or "Artista sconosciuto").strip()
    album = str(item.get("album") or (title if kind == "album" else "")).strip()
    artwork_url = str(item.get("cover_url") or item.get("artwork_url") or "").strip()
    target_url = (
        str(item.get("album_url") or item.get("external_url") or item.get("url") or "").strip()
        if kind == "album"
        else str(item.get("external_url") or item.get("url") or item.get("album_url") or "").strip()
    )

    resolved_tracks: list[Any] = []
    resolved_info: dict[str, Any] = {}
    resolved_track_meta: Any = None

    if target_url:
        try:
            client = await _open_mornye(services=SEARCH_SERVICES)
            async with client:
                if kind == "album":
                    info, tracks_list = await asyncio.wait_for(
                        client.get_playlist(target_url),
                        timeout=20.0,
                    )
                    if isinstance(info, dict):
                        resolved_info = info
                    if isinstance(tracks_list, list):
                        resolved_tracks = tracks_list
                else:
                    resolved_track_meta = await asyncio.wait_for(
                        client.get_track_metadata(target_url),
                        timeout=15.0,
                    )
        except Exception as exc:
            logger.debug("Mornye preview resolve fallback for %s: %s", target_url, exc)

    if resolved_info:
        info_name = str(resolved_info.get("name") or "").strip()
        if info_name:
            title = info_name
            if kind == "album":
                album = info_name
        info_cover = str(resolved_info.get("cover") or "").strip()
        if info_cover:
            artwork_url = info_cover

    if resolved_track_meta is not None:
        meta_title = str(_extract_attr(resolved_track_meta, "title", "name", default="") or "").strip()
        if meta_title and meta_title != "Unknown":
            title = meta_title
        meta_artist = _format_artists(
            _extract_attr(resolved_track_meta, "artists", "artist", default="")
        )
        if meta_artist and meta_artist != "Unknown":
            artist = meta_artist
        meta_album = str(_extract_attr(resolved_track_meta, "album", default="") or "").strip()
        if meta_album and meta_album != "Unknown":
            album = meta_album
        meta_cover = str(_extract_attr(resolved_track_meta, "cover_url", default="") or "").strip()
        if meta_cover:
            artwork_url = meta_cover
        resolved_tracks = [resolved_track_meta]

    tracks_out: list[dict[str, Any]] = []
    observations = []
    evidence = {
        "source": _catalog_evidence(item, kind),
        "search": item.get("atmos_search_evidence", _catalog_evidence(item.get("raw") or {}, kind)),
        "resolved": _catalog_evidence(resolved_info if kind == "album" else resolved_track_meta, kind),
        "tracks": {},
        "observations": observations,
    }
    requested_album = str(item.get("title") or "") if kind == "album" else ""
    resolved_album = str(resolved_info.get("name") or resolved_info.get("title") or "")
    conflicting_album = bool(requested_album and resolved_album
                             and _atmos_title_identity(requested_album) != _atmos_title_identity(resolved_album))
    atmos_from_tracks = not conflicting_album and _has_atmos_marker(resolved_info)
    probe_isrc = str(item.get("isrc") or "").strip()

    edition = None
    if kind == "album":
        source_tracks = resolved_tracks or (item.get("tracks") or [])
        evidence["track_origin"] = "get_playlist" if resolved_tracks else "search"
        if resolved_tracks:
            first_meta = resolved_tracks[0]
            first_artist = _format_artists(
                _extract_attr(first_meta, "album_artist", "artists", "artist", default="")
            )
            if first_artist and first_artist != "Unknown":
                artist = first_artist
            first_album = str(_extract_attr(first_meta, "album", default="") or "").strip()
            if first_album and first_album != "Unknown" and not album:
                album = first_album
            first_cover = str(_extract_attr(first_meta, "cover_url", default="") or "").strip()
            if first_cover and not artwork_url:
                artwork_url = first_cover

        raw_album = item.get("raw") or {}
        album_sources = [item, raw_album, resolved_info]
        album_sources = [
            {**(source.get("external_ids") if isinstance(source.get("external_ids"), dict) else {}), **source}
            for source in album_sources if isinstance(source, dict)
        ]
        disc_counts: dict[int, int] = {}
        disc_last_track: dict[int, int] = {}
        positions = {}
        dates = set()
        for idx, tr in enumerate(source_tracks, 1):
            disc = _positive_int(_extract_attr(tr, "disc_number", "discNumber", "disc")) or 1
            disc_counts[disc] = disc_counts.get(disc, 0) + 1
            number = _positive_int(_extract_attr(tr, "track_number", "trackNumber", "position"))
            number = number or disc_counts[disc]
            disc_last_track[disc] = max(disc_last_track.get(disc, 0), number)
            positions[idx] = {"track_number": number, "disc_number": disc}
            dates.add(str(_extract_attr(tr, "release_date", "releaseDate", default="")).strip())
            tr_title = str(_extract_attr(tr, "title", "name", default=f"Traccia {idx}")).strip()
            tr_artist = (
                _format_artists(_extract_attr(tr, "artists", "artist", default="")) or artist
            )
            tr_ext_url = _extract_url_value(
                _extract_attr(tr, "external_url", "external_urls", "url", default="")
            )
            tr_album_url = _extract_url_value(_extract_attr(tr, "album_url", default=""))
            tr_isrc = str(_extract_attr(tr, "isrc", default="")).strip()
            if not probe_isrc and tr_isrc:
                probe_isrc = tr_isrc
            tr_cover = str(_extract_attr(tr, "cover_url", "artwork_url", default="") or "").strip()
            tr_extra = _extract_attr(tr, "extra_info", default={})
            tr_status = str(_extract_attr(tr, "status", default="") or "").strip()
            track_evidence = _catalog_evidence(tr, "track")
            evidence["tracks"][idx] = track_evidence
            if conflicting_album:
                track_evidence["atmos_marker"] = False
            elif _has_atmos_marker(tr) or _has_atmos_marker(tr_extra) or _has_atmos_marker(tr_status):
                track_evidence["atmos_marker"] = True
                atmos_from_tracks = True
            tr_url = tr_ext_url or target_url
            tracks_out.append(
                {
                    "ownership_metadata": _ownership_track_metadata(tr),
                    "number": idx,
                    "atmos_hint": bool(track_evidence.get("atmos_marker")),
                    "title": tr_title,
                    "artist": tr_artist,
                    "url": tr_url,
                    "external_url": tr_ext_url or tr_url,
                    "album_url": tr_album_url or target_url,
                    "isrc": tr_isrc,
                    "available": bool(tr_url),
                    "artwork_url": tr_cover or artwork_url,
                }
            )
        if tracks_out:
            declared_tracks = max(
                (_positive_int(_extract_attr(source, "total_tracks", "track_count", "trackCount", "totalTracks"))
                 for source in album_sources), default=0,
            )
            declared_discs = max(
                (_positive_int(_extract_attr(source, "total_discs", "disc_count", "discCount", "totalDiscs"))
                 for source in album_sources), default=0,
            )
            complete_tracklist = bool(resolved_tracks) and len(source_tracks) >= declared_tracks
            disc_total = max(declared_discs, max(disc_counts))
            for position in positions.values():
                disc = position["disc_number"]
                position["disc_total"] = disc_total if complete_tracklist or declared_discs else 0
                position["track_total"] = (
                    max(disc_counts[disc], disc_last_track[disc]) if complete_tracklist
                    else max(declared_tracks, disc_last_track[disc]) if declared_tracks and declared_discs == 1
                    else 0
                )
            album_artist = next((
                formatted for source in reversed(album_sources)
                if (formatted := _format_artists(_extract_attr(source, "album_artist", "albumArtist", default="")))
                and formatted != "Unknown"
            ), str(item.get("artist") or artist))
            edition = {
                "tags": edition_fields(album_sources, album=album, artist=album_artist,
                                       date=next(iter(dates)) if len(dates) == 1 else ""),
                "tracks": {tr["number"]: {**positions[tr["number"]], "isrc": tr["isrc"]}
                           for tr in tracks_out},
            }
    if not tracks_out:
        tr_ext_url = _extract_url_value(
            _extract_attr(resolved_track_meta, "external_url", default="")
        ) or str(item.get("external_url") or target_url).strip()
        tr_album_url = _extract_url_value(
            _extract_attr(resolved_track_meta, "album_url", default="")
        ) or str(item.get("album_url") or "").strip()
        tr_isrc = str(_extract_attr(resolved_track_meta, "isrc", default="") or probe_isrc).strip()
        if tr_isrc:
            probe_isrc = tr_isrc
        if resolved_track_meta is not None and _has_atmos_marker(resolved_track_meta):
            atmos_from_tracks = True
        tracks_out.append(
            {
                "number": 1,
                "ownership_metadata": _ownership_track_metadata(resolved_track_meta),
                "title": title,
                "artist": artist,
                "url": tr_ext_url or target_url,
                "external_url": tr_ext_url or target_url,
                "album_url": tr_album_url,
                "isrc": tr_isrc,
                "available": bool(tr_ext_url or target_url or title),
                "artwork_url": artwork_url,
            }
        )

    probe_item = {
        **item,
        "title": title,
        "artist": artist,
        "album": album,
        "isrc": probe_isrc,
        "url": target_url,
        "extra_info": _extract_attr(resolved_track_meta, "extra_info", default=item.get("extra_info") or {}),
        "status": str(
            _extract_attr(resolved_track_meta, "status", default=item.get("status") or "") or ""
        ),
        "sample_tracks": [] if conflicting_album else tracks_out[:3],
    }
    if conflicting_album:
        probe_item.update(title=requested_album, album=requested_album, tracks=[])
    dolby_atmos = atmos_from_tracks or _has_atmos_marker(item)
    if not dolby_atmos and not defer_probe:
        dolby_atmos = await _probe_atmos_availability(probe_item, kind, observations)

    return {
        "title": title,
        "artist": artist,
        "album": album,
        "artwork_url": artwork_url,
        "tracks": tracks_out,
        "dolby_atmos": bool(dolby_atmos),
        "atmos_status": atmos_probe_status(dolby_atmos, observations),
        "atmos_evidence": evidence,
        "pending_probe": probe_item if defer_probe and not dolby_atmos else None,
        "album_edition": edition,
        "complete_tracklist": bool(edition and complete_tracklist and len(source_tracks) == len(resolved_tracks)
                                   and all(_extract_attr(tr, "title", "name", default="") for tr in source_tracks)),
    }


_WORD_TIMESTAMP_RE = re.compile(r"<[0-9]+:[0-5][0-9](?:\.[0-9]{1,3})?>")
_LRC_TIMED_LINE_RE = re.compile(r"^[\ufeff \t]*\[[0-9]+:[0-5][0-9](?:\.[0-9]{1,3})?\]")


def _clean_word_level_lyrics(text: str) -> str:
    """Strip Enhanced LRC markers from timed lines, preserving all other text."""
    if "<" not in text:
        return text
    return "".join(
        _WORD_TIMESTAMP_RE.sub("", line) if _LRC_TIMED_LINE_RE.match(line) else line
        for line in text.splitlines(keepends=True)
    )


def _clean_lrc_file(path: Path) -> None:
    """Clean inline word-level timestamps in a sidecar .lrc file."""
    try:
        with path.open(encoding="utf-8", newline="") as stream:
            original = stream.read()
    except (OSError, UnicodeDecodeError):
        return
    cleaned = _clean_word_level_lyrics(original)
    if cleaned != original:
        with contextlib.suppress(OSError):
            with path.open("w", encoding="utf-8", newline="") as stream:
                stream.write(cleaned)


def _prepare_audio_tags(
    path: Path, *, strict: bool = False, album_tags: dict | None = None, track: dict | None = None
) -> Any:
    """Strip inline word-level timestamps from embedded lyrics tags via mutagen."""
    try:
        import mutagen
    except ImportError:
        if strict:
            raise
        return

    try:
        audio = mutagen.File(str(path))
    except Exception:
        if strict:
            raise
        return
    if audio is None:
        if album_tags is not None:
            raise ValueError(f"Tag audio illeggibili: {path.name}")
        return
    changed = album_tags is not None and track is not None and apply_album_tags(audio, album_tags, track)
    changed = normalize_artist_tags(audio) or changed
    tags = audio.tags
    if tags is None:
        return

    # VorbisComments / FLAC / Ogg / Opus: LYRICS, UNSYNCEDLYRICS
    # MP4 / M4A: ©lyr (\xa9lyr)
    for key in list(tags.keys()):
        upper_key = str(key).upper()
        if upper_key in ("LYRICS", "UNSYNCEDLYRICS") or key == "\xa9lyr":
            val = tags.get(key)
            if isinstance(val, list):
                new_list: list[Any] = []
                list_changed = False
                for entry in val:
                    if isinstance(entry, str):
                        cleaned = _clean_word_level_lyrics(entry)
                        if cleaned != entry:
                            list_changed = True
                        new_list.append(cleaned)
                    else:
                        new_list.append(entry)
                if list_changed:
                    tags[key] = new_list
                    changed = True
            elif isinstance(val, str):
                cleaned = _clean_word_level_lyrics(val)
                if cleaned != val:
                    tags[key] = cleaned
                    changed = True

    # ID3 (MP3 / AIFF / etc.): USLT frames and TXXX:LYRICS / TXXX:UNSYNCEDLYRICS
    if hasattr(tags, "getall"):
        for frame in tags.getall("USLT"):
            frame_text = getattr(frame, "text", None)
            if isinstance(frame_text, str):
                cleaned = _clean_word_level_lyrics(frame_text)
                if cleaned != frame_text:
                    frame.text = cleaned
                    changed = True
        for frame in tags.getall("TXXX"):
            desc = str(getattr(frame, "desc", "") or "").upper()
            if desc in ("LYRICS", "UNSYNCEDLYRICS") and isinstance(getattr(frame, "text", None), list):
                new_texts: list[str] = []
                tx_changed = False
                for entry in frame.text:
                    if isinstance(entry, str):
                        cleaned = _clean_word_level_lyrics(entry)
                        if cleaned != entry:
                            tx_changed = True
                        new_texts.append(cleaned)
                    else:
                        new_texts.append(entry)
                if tx_changed:
                    frame.text = new_texts
                    changed = True

    return audio if changed else None


def _clean_audio_file_lyrics(
    path: Path, *, strict: bool = False, album_tags: dict | None = None, track: dict | None = None
) -> None:
    audio = _prepare_audio_tags(path, strict=strict, album_tags=album_tags, track=track)
    if audio is not None:
        try:
            audio.save()
        except Exception:
            if strict:
                raise


def _collect_audio_files(root: Path) -> list[Path]:
    """Return all downloaded media files in a temporary Mornye directory."""
    if not root.exists():
        return []
    return sorted(
        p
        for p in root.rglob("*")
        if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS
    )


def _unique_destination(target_dir: Path, filename: str, *, reserve_lrc: bool = False) -> Path:
    """Choose one free stem for the audio and its optional lyrics sidecar."""
    dest = target_dir / filename
    stem, suffix = dest.stem, dest.suffix
    counter = 1
    while dest.exists() or (reserve_lrc and dest.with_suffix(".lrc").exists()):
        dest = target_dir / f"{stem} ({counter}){suffix}"
        counter += 1
    return dest


class AtmosFinalizationError(ValueError):
    """Failure after source validation during MP4 or tag finalization."""


@timed("atmos_validation_and_container")
def _finalize_atmos_track(src: Path, album_tags: dict | None = None, track: dict | None = None) -> Path:
    started = perf_counter()
    path = validate_atmos_file(src)
    reference = audio_packet_hash(path)
    if path != src and audio_packet_hash(src) != reference:
        raise ValueError("Il remux ha modificato i pacchetti E-AC-3")
    decoded = perf_counter()

    def prepare_tags(source: Path):
        audio = _prepare_audio_tags(source, strict=True, album_tags=album_tags, track=track)
        return audio.save if audio is not None else None

    try:
        result = finalize_container(path, prepare_tags=prepare_tags, reference=reference)
    except (OSError, ValueError, RuntimeError) as exc:
        raise AtmosFinalizationError(str(exc)) from exc
    logger.info(
        "Atmos %s: verifica e hash sorgente %.2fs, finalizzazione e verifica MP4 %.2fs",
        src.name, decoded - started, perf_counter() - decoded,
    )
    return result


async def _finalize_atmos_files(
    edition: dict | None, matched: dict[Path, dict], provider: str, reporter: Any, *, issues=None, rejected=None,
) -> dict[int, Path]:
    started = perf_counter()
    downloaded = list(matched)
    validated = {}
    width = download_limits.setting("PROXI_DOWNLOAD_VALIDATION", 2, 8)
    for offset in range(0, len(downloaded), width):
        paths = downloaded[offset:offset + width]
        workers = asyncio.gather(*(
            download_limits.validate(_finalize_atmos_track, src, edition["tags"], matched[src])
            if edition else download_limits.validate(_finalize_atmos_track, src)
            for src in paths
        ), return_exceptions=True)
        try:
            results = await asyncio.shield(workers)
        except asyncio.CancelledError:
            await workers
            raise
        for src, result in zip(paths, results):
            if isinstance(result, Exception):
                if issues is not None:
                    code = "invalid_joc" if re.search(
                        r"JOC|Codec non conforme|AC-4 rilevato|multicanale non confermato", str(result), re.I,
                    ) else "validation"
                    if isinstance(result, AtmosFinalizationError):
                        code = "finalization"
                    disk = result.__cause__ or result
                    if (isinstance(disk, OSError) and disk.errno in {
                            errno.EIO, errno.ENOSPC, errno.EDQUOT, errno.EROFS, errno.ENODEV, errno.ESTALE
                        }) or "Validatore mancante" in str(result):
                        code = "local_io"
                    elif code == "validation" and isinstance(result, ValueError):
                        code = "integrity"
                    elif not isinstance(result, (ValueError, AtmosFinalizationError)):
                        code = "finalization"
                    if rejected is not None:
                        rejected[matched[src]["number"]] = code
                    issues.append({"code": code, "http": None})
                reporter.status(str(matched[src]["number"]), "Validazione non riuscita")
                reporter.log(f"{provider}: {src.name} — {result}")
                continue
            if isinstance(result, BaseException):
                raise result
            validated[matched[src]["number"]] = result
            reporter.status(str(matched[src]["number"]), "Validata")

    reporter.log(f"Validazione e finalizzazione Atmos: {len(validated)} tracce in {perf_counter() - started:.2f} s")
    return validated


def _match_atmos_successes(
    report: Any, attempt: Path, tracks: list[dict], pending: set[int], kind: str, reporter: Any,
    *, tidal_tracks=None, tidal_paths=None, strict_single=False, album_scan=False, rejected=None,
) -> dict[Path, dict]:
    root = attempt.resolve()
    tracks_by_number = {track["number"]: track for track in tracks}
    tidal_tracks = tidal_tracks or {}
    replacements = {identifier: (tracks_by_number[number], isrc)
                    for number, (identifier, isrc) in tidal_tracks.items()}
    original_tracks = [track for track in tracks if track["number"] not in tidal_tracks]
    by_number: dict[int, list[Path]] = {}
    seen_paths: set[Path] = set()
    results = getattr(report, "succeeded", None) or []
    skipped = getattr(report, "skipped", None) or []
    excluded = {Path(r.file_path) for r in skipped if getattr(r, "file_path", None)}
    excluded.update(Path(r.file_path) for r in results if r.file_path and getattr(r, "skipped", False))
    paths = [Path(r.file_path) for r in results if r.file_path and Path(r.file_path) not in excluded]

    # Post-processing can fail after a complete transfer. The report alone
    # cannot establish which files survived. Never trust a file without validation.
    def candidates():
        yield from paths
        # A stale path or an unmatchable success can hide another valid file.
        # Enumerate staging at most once and only for unresolved results.
        if album_scan and pending.difference(by_number):
            yield from _collect_audio_files(attempt)

    for path in candidates():
        try:
            src = path.resolve(strict=True)
            if src in seen_paths:
                continue
            seen_paths.add(src)
            if path.is_symlink() or not src.is_relative_to(root) or not src.is_file():
                raise ValueError("File non valido nella directory del tentativo")
            if (tidal_paths or {}).get(src) in replacements:
                original, native_isrc = replacements[tidal_paths[src]]
                # The actual native ID identifies the verified candidate.
                # Independently reject conflicting tags before applying source tags.
                match_edition_tracks([src], [{**original, "isrc": native_isrc}], bound=True)
                track = original
            elif kind == "album" or tidal_tracks or strict_single:
                track = match_edition_tracks([src], original_tracks)[src]
            else:
                track = match_edition_tracks([src], tracks, bound=True)[src]
        except (ValueError, OSError) as exc:
            if isinstance(exc, AtmosIdentityError):
                def public(text):
                    return re.sub(r"https?://\S+", "[URL]", str(text))[:160]
                metadata = {k: public(v) if isinstance(v, str) else v for k, v in exc.metadata.items()}
                choices = [{"number": tr["number"], "title": public(tr["title"]),
                            "artist": public(tr.get("artist", "")),
                            "isrc": intelligence.describe(tr)["isrc"],
                            "duration_ms": intelligence.describe(tr)["duration"]}
                           for tr in tracks if tr["number"] in pending]
                diagnostic = json.dumps({"file": metadata, "pending": choices}, ensure_ascii=False)
                reporter.log(f"Atmos non associato: {diagnostic}")
                logger.info("Atmos non associato: %s", diagnostic)
            else:
                reporter.log(f"Risultato Atmos ignorato: {exc}")
            if rejected is not None:
                title = re.sub(r"^\d+(?:-\d+)?[. _-]+", "", path.stem)
                numbers = [t["number"] for t in tracks if intelligence.normalized(t["title"]) ==
                           intelligence.normalized(title)]
                if len(numbers) == 1 and numbers[0] in pending:
                    rejected[numbers[0]] = "identity" if isinstance(exc, ValueError) else "missing_file"
            continue
        if track["number"] in pending:
            by_number.setdefault(track["number"], []).append(src)

    matched = {}
    for number, paths in by_number.items():
        if len(paths) == 1:
            matched[paths[0]] = tracks_by_number[number]
        else:
            if rejected is not None:
                rejected[number] = "ambiguous_identity"
            reporter.log(f"Risultati Atmos ambigui per la traccia {number}")
    return matched


def _atmos_track_reference(url: str) -> str:
    ref = intelligence.reference(url, "track")
    if ref:
        return ref
    song = re.fullmatch(r"https://music\.apple\.com/[a-z]{2}/song/(?:[^/?#]+/)?(\d+)/?(?:[?#].*)?", url)
    return f"apple:track:{song[1]}" if song else ""


def atmos_individual_sources(tracks: list[dict]) -> dict[int, str]:
    sources = {}
    counts: dict[str, int] = {}
    for track in tracks:
        url = str(track.get("external_url") or track.get("url") or "").strip()
        ref = _atmos_track_reference(url)
        if ref:
            sources[track["number"]] = (url, ref)
            counts[ref] = counts.get(ref, 0) + 1
    return {number: url for number, (url, ref) in sources.items() if counts[ref] == 1}


def download_tracks(candidate):
    sources = candidate.get("mornye_sources", {})
    return [{**track, **sources.get(str(track["number"]), {})} for track in candidate["preview"]["tracks"]]


async def _await_flac_finalization(files, root, tracks, selected, edition, reporter, tier, direct, uncertain,
                                   quality_fallback=False):
    async def finalize():
        # Decode independently within the global validation budget. File names,
        # identity conflicts and sidecars must still be resolved as one batch.
        streams = await asyncio.gather(*(
            download_limits.validate(_validate_lossless, path, root, tier) for path in files
        ), return_exceptions=True)
        return await download_limits.validate(
            _finalize_flac_results, files, root, tracks, selected, edition, reporter, tier,
            direct, uncertain, dict(zip(files, streams)), quality_fallback,
        )

    task = asyncio.create_task(finalize())
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise


def _flac_single_result_path(report, sources, files, root):
    """Trust only a unique successful report for the exact requested track."""
    results = getattr(report, "succeeded", None) or []
    if len(sources) != 1 or len(results) != 1 or len(files) != 1:
        return None
    result = results[0]
    source = _atmos_track_reference(sources[0])
    if (not source or getattr(result, "success", None) is not True
            or getattr(result, "skipped", False)
            or source != _atmos_track_reference(getattr(result, "source", None) or "")
            or not getattr(result, "file_path", None)):
        return None
    path = Path(result.file_path).resolve()
    return path if path == files[0].resolve() and path.is_relative_to(root.resolve()) else None


def _flac_report_tracks(report, files, root, tracks):
    by_reference = {}
    for track in tracks:
        url = track.get("external_url") or track.get("url") or ""
        if ref := _atmos_track_reference(url):
            by_reference.setdefault(ref, []).append(track)
    reported = {}
    paths = {path.resolve() for path in files}
    for result in getattr(report, "succeeded", None) or []:
        source = _atmos_track_reference(getattr(result, "source", None) or "")
        matches = by_reference.get(source, [])
        filename = getattr(result, "file_path", None)
        if (len(matches) != 1 or not filename or getattr(result, "success", None) is not True
                or getattr(result, "skipped", False)):
            continue
        path = Path(filename).resolve()
        if path in paths and path.is_relative_to(root.resolve()):
            reported.setdefault(path, []).append(matches[0])
    counts = {}
    for matches in reported.values():
        for track in matches:
            counts[track["number"]] = counts.get(track["number"], 0) + 1
    return {path: matches[0] for path, matches in reported.items()
            if len(matches) == 1 and counts[matches[0]["number"]] == 1}


_EXPLICIT_FLAC_CEILINGS = {
    "ext:qobuz-web": "No hi-res on Qobuz (max 16-bit)",
    "ext:tidal-web": "No hi-res on TIDAL",
}


def _flac_ceiling_requests(tracks, sources):
    if os.getenv("PROXI_FLAC_HIRES_CACHE", "1") == "0":
        return {}
    album = intelligence.reference(sources[0], "album") if len(sources) == 1 else ""
    if album:
        # A receipt for an entire album is not track evidence, but an album
        # can reuse ceilings previously verified on all of its tracks.
        sources = [track.get("external_url") or track.get("url") or "" for track in tracks]
    if len(tracks) != len(sources):
        return {}
    requests = {}
    isrcs = set()
    for track, url in zip(tracks, sources):
        ref = _atmos_track_reference(url)
        isrc = intelligence.describe(track)["isrc"]
        if not ref or ref in requests or isrc in isrcs or not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{3}\d{7}", isrc):
            return {}
        release = album or intelligence.reference(track.get("album_url"), "album") or ref
        requests[ref] = (isrc, release)
        isrcs.add(isrc)
    return requests


def _flac_ceiling_evidence(report, requests, services):
    delivered = {
        _atmos_track_reference(getattr(result, "source", "") or "")
        for field in ("succeeded", "skipped") for result in getattr(report, field, ()) or ()
    }
    if "" in delivered:
        return set()
    evidence = set()
    for failure in getattr(report, "failed", ()) or ():
        ref = _atmos_track_reference(getattr(failure, "source", "") or "")
        if ref not in requests or ref in delivered:
            continue
        response = getattr(failure, "response", None)
        status = getattr(response, "status_code", None) or getattr(failure, "status_code", None)
        if str(status) in {"429", "502", "503", "504"} or getattr(failure, "retry_after", None) is not None:
            continue
        isrc, release = requests[ref]
        native = getattr(failure, "track", None)
        # A source URL and its ISRC identify what was requested. The extension
        # can match on title/artist, so the ceiling also needs the matched ISRC.
        if native is None or intelligence.describe(_ownership_track_metadata(native))["isrc"] != isrc:
            continue
        reason = str(getattr(failure, "reason", "")).strip()
        provider = str(getattr(failure, "provider", "") or "").removeprefix("ext:")
        if provider in {"", "none"}:
            aggregate = re.fullmatch(r"All providers failed after \d+ attempt\(s\) — (.+)", reason)
            errors = [part.partition(": ") for part in aggregate[1].split("; ")] if aggregate else ()
            rows = ((name, detail) for name, separator, detail in errors if separator)
        else:
            plain = re.sub(r"^(?:Not found|Download failed) on [^:\n]+: ", "", reason)
            rows = ((provider, plain),)
        for name, detail in rows:
            service = "ext:" + name.removeprefix("ext:")
            detail = detail.removeprefix("Track not available: ").removeprefix("Quality below requested: ")
            if service in services and detail == _EXPLICIT_FLAC_CEILINGS.get(service):
                evidence.add((service, isrc, release))
    return evidence


class FlacIdentityConflict(ValueError):
    """The delivered audio contradicts the requested recording."""


def _flac_file_identity(path, stream):
    import mutagen
    from mutagen.mp4 import MP4

    audio = mutagen.File(path)
    tags = audio.tags if audio is not None and audio.tags is not None else {}
    mp4 = isinstance(audio, MP4)

    def values(mp4_key, vorbis_key):
        return [v.decode("utf-8", "replace") if isinstance(v, bytes) else str(v)
                for v in tags.get(mp4_key if mp4 else vorbis_key, [])]

    return {"title": next(iter(values("©nam", "title")), ""),
            "artist": ", ".join(values("©ART", "artist")),
            "isrc": next(iter(values("----:com.apple.iTunes:ISRC", "isrc")), ""),
            "album": next(iter(values("©alb", "album")), ""),
            "duration_seconds": stream.get("duration")}


def _version_markers(title):
    # A version suffix can follow an unbracketed featuring credit.
    title = intelligence.normalized(title)
    return ({word for word in intelligence.VARIANT.findall(title) if word != "explicit"}
            | set(re.findall(r"\bjam\b", title)))


def _flac_identity_score(delivered, track, *, direct=False):
    requested, found = map(intelligence.describe, (track, delivered))
    title = delivered["title"]
    left, _, credits, _ = amazon_edition._track_identity(track, track["title"])
    right, _, received, _ = amazon_edition._track_identity(delivered, title)
    credits = [intelligence.artist_identity(name) for name in credits]
    received = [intelligence.artist_identity(name) for name in received]
    same_isrc = bool(requested["isrc"] and requested["isrc"] == found["isrc"])
    if title and ((left["title"], left["version"]) != (right["title"], right["version"])
                  or title_variant(track["title"]) != title_variant(title)
                  or _version_markers(track["title"]) != _version_markers(title)):
        raise FlacIdentityConflict("Titolo o versione diversa dalla traccia richiesta")
    album = track.get("album")
    if (isinstance(album, str) and album and delivered["album"] and
            title_variant(album) != title_variant(delivered["album"])):
        raise FlacIdentityConflict("Variante dell’album incompatibile con la registrazione richiesta")
    if requested["isrc"] and found["isrc"] and not same_isrc:
        raise FlacIdentityConflict("ISRC del file diverso dalla traccia richiesta")
    if credits and received and set(credits).isdisjoint(received):
        raise FlacIdentityConflict("Artisti del file incompatibili con la traccia richiesta")
    if requested["duration"] and found["duration"]:
        if abs(found["duration"] - requested["duration"]) > max(3000, requested["duration"] * .02):
            raise FlacIdentityConflict("Durata incompatibile con la traccia richiesta")
    if direct:
        return 3
    if same_isrc:
        return 2
    if title and requested["artist"] and found["artist"] and credits and received and credits[0] == received[0]:
        return 1
    return 0


def _match_flac_identity(path, stream, tracks, direct):
    delivered = _flac_file_identity(path, stream)
    if direct:
        _flac_identity_score(delivered, direct, direct=True)
        return direct, 3

    matches = []
    found = intelligence.describe(delivered)
    for track in tracks:
        # A conflicting title cannot be rescued by matching credits.
        requested = intelligence.describe(track)
        if (found["title"] and requested["title"] != found["title"]
                and not (found["isrc"] and found["isrc"] == requested["isrc"])
                and not re.search(r"feat|ft\.|explicit", delivered["title"] + track["title"], re.I)):
            continue
        try:
            score = _flac_identity_score(delivered, track)
        except FlacIdentityConflict:
            # Reject an explicitly contradictory file if its ISRC or its
            # title and artist identify the conflicting catalogue entry.
            if ((requested["isrc"] and requested["isrc"] == found["isrc"]) or
                    (requested["title"] == found["title"] and requested["artist"] and
                     requested["artist"] == found["artist"])):
                matches.append((-1, track))
        else:
            if score:
                matches.append((score, track))
    highest = max((score for score, _ in matches), default=0)
    if highest < 0:
        raise FlacIdentityConflict("Metadati incompatibili con la registrazione richiesta")
    best = [track for score, track in matches if score == highest]
    if len(best) != 1:
        raise ValueError("Identità della traccia non determinabile")
    return best[0], highest


@timed("validation")
def _validate_lossless(path, root, tier):
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("Percorso esterno alla directory del tentativo")
    probe = json.loads(_run_audio_tool(
        "ffprobe", "-v", "error", "-protocol_whitelist", "file",
        "-select_streams", "a", "-show_streams", "-of", "json", str(path),
    ))["streams"]
    if len(probe) != 1 or probe[0]["codec_name"] not in ("flac", "alac"):
        raise ValueError("Sorgente senza un flusso FLAC o ALAC")
    stream = probe[0]
    bits = int(stream.get("bits_per_raw_sample") or 0)
    rate = int(stream.get("sample_rate") or 0)
    if tier == "HI_RES_LOSSLESS" and bits <= 16 and rate <= 48000:
        raise ValueError("Sorgente Lossless senza risoluzione Hi-Res")
    _run_audio_tool("ffmpeg", "-nostdin", "-v", "error", "-xerror", "-err_detect",
                    "explode", "-protocol_whitelist", "file", "-i", str(path),
                    "-map", "0:a:0", "-f", "null", "-")
    return stream


@timed("flac_conversion_and_tags")
def _finalize_flac_results(downloaded, root, tracks, selected_numbers, edition, reporter, tier, direct_path=None, unassociated=None,
                           streams=None, quality_fallback=False):
    """Match and validate each FLAC independently before any library write."""
    from mutagen.flac import FLAC

    matched = {}

    def preserve(path, reason):
        if unassociated is not None:
            unassociated.append(path)
        reporter.log(f"Associazione FLAC incerta ({path.name}): {reason}. Metadati del file conservati.")

    for path in downloaded:
        try:
            stream = streams[path] if streams is not None else _validate_lossless(path, root, tier)
            if isinstance(stream, BaseException):
                raise stream
            identity_path = path
            codec = stream["codec_name"]
            bits = int(stream.get("bits_per_raw_sample") or 0)
            rate = int(stream.get("sample_rate") or 0)
            if codec == "alac":
                converted = path.with_suffix(".flac")
                if converted.exists():
                    converted = _unique_destination(path.parent, converted.name, reserve_lrc=True)
                source_track = (direct_path.get(identity_path.resolve()) if isinstance(direct_path, dict)
                                else tracks[0] if len(tracks) == 1 else None)
                if source_track:
                    reporter.status(str(source_track["number"]), "Conversione ALAC")
                timed("conversion")(_run_audio_tool)("ffmpeg", "-nostdin", "-v", "error", "-xerror", "-n",
                                "-protocol_whitelist", "file", "-i", str(path), "-map", "0:a:0",
                                "-map_metadata", "0", "-c:a", "flac", str(converted))
                if source_track:
                    reporter.status(str(source_track["number"]), "Finalizzazione e validazione")
                output_info = FLAC(converted).info
                if output_info.sample_rate != rate or output_info.bits_per_sample < bits:
                    raise ValueError("Conversione ALAC con perdita di risoluzione")
                lrc = path.with_suffix(".lrc")
                if lrc.is_file() and not lrc.is_symlink() and lrc != converted.with_suffix(".lrc"):
                    shutil.copyfile(lrc, converted.with_suffix(".lrc"))
                path = converted
            elif path.suffix.lower() != ".flac":
                raise ValueError("Estensione FLAC non valida")
            if FLAC(path).info.length <= 0:
                raise ValueError("Durata FLAC non valida")
            try:
                if isinstance(direct_path, dict):
                    direct = direct_path.get(identity_path.resolve())
                else:
                    direct = tracks[0] if len(tracks) == 1 and identity_path.resolve() == direct_path else None
                track, score = _match_flac_identity(identity_path, stream, tracks, direct)
            except FlacIdentityConflict:
                raise
            except ValueError as exc:
                preserve(path, exc)
                continue
            number = track["number"]
            if number not in selected_numbers:
                continue
            matched.setdefault(number, []).append((score, path, track))
            if os.environ.get("PROXI_FLAC_TRACE") == "1":
                logger.info("FLAC trace stage=validated codec=%s bits=%s rate=%s", codec, bits, rate)
        except Exception as exc:
            reporter.log(f"Risultato FLAC ignorato ({path.name}): {exc or type(exc).__name__}")
    validated = {}
    for number, choices in matched.items():
        for _, path, track in sorted(choices, key=lambda row: -row[0]):
            try:
                _clean_audio_file_lyrics(path, strict=True,
                                         album_tags=edition["tags"] if edition else None, track=track)
            except Exception as exc:
                reporter.log(f"Risultato FLAC ignorato ({path.name}): {exc or type(exc).__name__}")
                continue
            validated[number] = path
            info = FLAC(path).info
            hires = info.bits_per_sample > 16 or info.sample_rate > 48000
            label = f"{'Hi-Res' if hires else 'Lossless'} · {info.bits_per_sample} bit / {info.sample_rate / 1000:g} kHz"
            if not hires and quality_fallback:
                label += " · qualità inferiore al tentativo Hi-Res"
            if note_quality := getattr(reporter, "audio_quality", None):
                note_quality(str(number), label)
            reporter.log(f"Traccia {number}: {label}")
            reporter.status(str(number), "Validata")
            break
    return validated


def flac_individual_sources(tracks: list[dict]) -> dict[int, str]:
    sources = {}
    counts: dict[str, int] = {}
    for track in tracks:
        url = str(track.get("external_url") or track.get("url") or "").strip()
        if url and not (intelligence.reference(url, "album") and not _atmos_track_reference(url)):
            ref = _atmos_track_reference(url) or url
            sources[track["number"]] = (url, ref)
            counts[ref] = counts.get(ref, 0) + 1
    return {number: url for number, (url, ref) in sources.items() if counts[ref] == 1}


def _publish_atmos_files(
    downloaded: list[Path], target_dir: Path, begin_commit=None, check_cancelled=None
) -> list[str]:
    return _publish_audio_files(downloaded, target_dir, begin_commit, check_cancelled, suffix=".m4a")


@timed("publish_audio")
def _publish_audio_files(
    downloaded: list[Path], target_dir: Path, begin_commit=None, check_cancelled=None, *,
    suffix: str, publication=None, identities=None,
) -> list[str]:
    target_dir = target_dir.resolve()
    publisher = publication or Publication(target_dir)
    identities = identities or {}
    return publisher.publish(
        [(path, identities.get(path)) for path in downloaded],
        target_dir, suffix, lambda path: _safe_filename(path.stem, "Track"),
        _clean_lrc_file, begin_commit, check_cancelled,
    )


def _recover_unassociated_flacs(paths, destination):
    """Retain technically valid, unidentified files outside the indexed roots."""
    data = Path(os.environ.get("DASHBOARD_DATA", "/data/dashboard")).resolve()
    root = data / ".flac-recovery"
    if root.resolve().is_relative_to(destination.resolve()):
        raise ValueError("Area di recupero FLAC interna alla libreria")
    root.mkdir(parents=True, exist_ok=True)
    recovery = Path(tempfile.mkdtemp(prefix="flac-", dir=root))
    for path in paths:
        target = _unique_destination(recovery, _safe_filename(path.stem, "Track") + ".flac",
                                     reserve_lrc=True)
        shutil.copy2(path, target)
        lyrics = path.with_suffix(".lrc")
        if lyrics.is_file() and not lyrics.is_symlink():
            shutil.copyfile(lyrics, target.with_suffix(".lrc"))
    return recovery.name


def _progress_key(metadata, tracks):
    """Use a unique recording reference, never a queue position or title alone."""
    ref = _atmos_track_reference(getattr(metadata, "external_url", "") or "")
    native = str(getattr(metadata, "id", "") or "")
    isrc = str(getattr(metadata, "isrc", "") or "").upper()
    exact, names = set(), set()
    for track in tracks:
        key = str(track["number"])
        refs = {r for r in track.get("references") or () if isinstance(r, str) and r}
        for field in ("external_url", "url"):
            value = _atmos_track_reference(track.get(field) or "")
            if value:
                refs.add(value)
        if ref and ref not in refs and any(r.partition(":")[0] == ref.partition(":")[0] for r in refs):
            continue
        code = str(track.get("isrc") or "").upper()
        if code and isrc and code != isrc:
            continue
        if (ref and ref in refs or code and code == isrc or
                native and any(r.rsplit(":", 1)[-1] == native for r in refs)):
            exact.add(key)
        elif (track.get("title") and track.get("artist")
              and intelligence.normalized(track["title"]) == intelligence.normalized(metadata.title)
              and intelligence.normalized(track["artist"]) == intelligence.normalized(metadata.artists)):
            names.add(key)
    matches = exact or names
    return next(iter(matches)) if len(matches) == 1 else None


@contextlib.contextmanager
def _relay_mornye_progress(reporter, selected_tracks):
    """Mornye 2.3.6 shares providers across workers. Bind each callback before
    the first await, keeping the real runtime pool and its counters on the owner.
    Installed only inside the exclusive native request, never on preview calls.
    """
    from copy import copy
    from mornye.extensions.provider import JSExtensionProvider as provider
    from mornye.application.download_engine import MornyeDownloader

    original_set = provider.set_progress_callback
    original_download = provider.download_track_async
    resolve = MornyeDownloader._resolve_metadata_async
    callback = ContextVar("mornye_callback", default=None)
    scope = ContextVar("mornye_request", default=False)
    token = scope.set(True)
    active = {}

    def bind(owner, cb):
        if not scope.get():
            return original_set(owner, cb)
        callback.set((owner, cb))

    async def download(owner, metadata, *args, **kwargs):
        bound = callback.get()
        if not scope.get() or not bound or bound[0] is not owner:
            return await original_download(owner, metadata, *args, **kwargs)
        local = copy(owner)
        loop = asyncio.get_running_loop()
        key = _progress_key(metadata, selected_tracks)
        attempt = object()
        if key:
            active[key] = attempt
            reporter.begin_transfer(key, owner.name)
        last = -1
        last_sent = 0.0
        closed = False

        def deliver(written, total):
            if key and active.get(key) is attempt:
                reporter.progress(key, written, total)

        def progress(written, total):
            nonlocal last, last_sent
            if closed or written < last or (key and active.get(key) is not attempt):
                return
            last = written
            now = perf_counter()
            if key and not loop.is_closed() and (now - last_sent >= 0.1 or (total and written >= total)):
                last_sent = now
                loop.call_soon_threadsafe(deliver, written, total)
            return bound[1](written, total)

        original_set(local, progress)

        def call(method, *params, **options):
            if method == "download":
                # Mornye otherwise infers a size from the extension's fraction.
                adapter = options.get("progress_cb")
                if adapter:
                    def measured(fraction, bytes_received=None, bytes_total=None):
                        adapter(fraction if bytes_total else 0, bytes_received, bytes_total)
                    options["progress_cb"] = measured
                return transfer(method, *params, **options)
            if method == "checkAvailability":
                return availability(method, *params, **options)
            return owner._call(method, *params, **options)

        transfer = timed("transfer")(owner._call)
        availability = timed("availability")(owner._call)
        local._call = call
        try:
            result = await original_download(local, metadata, *args, **kwargs)
            if key and active.get(key) is attempt:
                reporter.status(key, "Trasferimento completato" if result.success else "Verifica esito del provider")
            return result
        finally:
            closed = True
            if key and active.get(key) is attempt:
                del active[key]

    try:
        provider.set_progress_callback = bind
        provider.download_track_async = download
        MornyeDownloader._resolve_metadata_async = timed("resolution")(resolve)
        yield
    finally:
        active.clear()
        scope.reset(token)
        provider.set_progress_callback = original_set
        provider.download_track_async = original_download
        MornyeDownloader._resolve_metadata_async = resolve


@contextlib.asynccontextmanager
async def _amazon_native_progress(reporter, tracks):
    """Observe the native worker as newEngine did, including its track outcomes."""
    events = {}
    try:
        from mornye.core.progress import DownloadBroadcaster
    except ImportError:
        yield events
        return
    from types import SimpleNamespace

    broadcaster = DownloadBroadcaster()
    queue = asyncio.Queue()
    active = set()

    def consume(snapshot):
        for row in snapshot.get("downloads", ()):
            metadata = SimpleNamespace(id=row.get("id"), external_url=row.get("spotify_id")
                                       if str(row.get("spotify_id", "")).startswith(("https://", "spotify:")) else "",
                                       title=row.get("track_name"), artists=row.get("artist_name"))
            key = _progress_key(metadata, tracks)
            if not key or key in events:
                continue
            status = row.get("status")
            if status == "downloading":
                if key not in active:
                    active.add(key)
                    if begin := getattr(reporter, "begin_transfer", None):
                        begin(key, "ext:amazon")
                # The native broadcaster reports MiB and may estimate total size.
                # Use measured bytes for speed, without presenting an estimated percent.
                reporter.progress(key, round(max(0, row.get("progress") or 0) * 1024**2), None)
            elif status == "completed":
                events[key] = {"transferred": True}
                reporter.status(key, "Trasferimento completato")
            elif status == "failed":
                events[key] = {
                    "transferred": False,
                    "issue": atmos_outcomes.classify(row.get("error_message")),
                }
                reporter.status(key, "Verifica esito del provider")

    async def listen():
        while True:
            snapshot = await queue.get()
            if snapshot is None:
                return
            consume(snapshot)

    await broadcaster.subscribe(queue)
    task = asyncio.create_task(listen())
    try:
        yield events
    finally:
        await broadcaster.unsubscribe(queue)
        queue.put_nowait(None)
        await task


def _is_apple_music_source(url_or_id: str) -> bool:
    """Return True if the URL or identifier already points to Apple Music."""
    lowered = (url_or_id or "").strip().lower()
    return "music.apple.com" in lowered or lowered.startswith("apple-music:")


def _extract_numeric_apple_id(raw_id: Any) -> str:
    """Extract a bare numeric Apple Music catalog ID from an id string."""
    val = str(raw_id or "").strip()
    if ":" in val:
        val = val.split(":")[-1].strip()
    if val.lower().startswith("apple_"):
        val = val[6:].strip()
    return val if val.isdigit() else ""


_APPLE_ENTITY_TYPES = {
    "song": "track", "songs": "track", "track": "track", "tracks": "track",
    "album": "album", "albums": "album", "artist": "artist", "artists": "artist",
    "playlist": "playlist", "playlists": "playlist", "music-video": "video", "music-videos": "video",
}


def _apple_url_entity(value):
    from mornye.core.apple_music_metadata import parse_apple_music_url

    if not isinstance(value, str):
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme == "https" and parsed.netloc == "music.apple.com":
            return parse_apple_music_url(value)
    except Exception:
        pass
    return None


def _apple_entity_evidence(row, kind):
    raw = row.get("id") or row.get(f"{kind}_id")
    identifier = _extract_numeric_apple_id(raw)
    declarations = [row.get(key) for key in ("type", "kind", "entity_type", "entityType")]
    declarations.extend(str(raw or "").split(":")[:-1])
    declared = {_APPLE_ENTITY_TYPES[value.casefold()] for value in declarations
                if isinstance(value, str) and value.casefold() in _APPLE_ENTITY_TYPES}
    if _extract_numeric_apple_id(row.get("artist_id") or row.get("artistId")) == identifier and identifier:
        declared.add("artist")
    urls = []
    for value in (row.get("external_urls"), row.get("external_url"),
                  row.get("album_url") if kind == "album" else None, row.get("url")):
        if isinstance(value, dict):
            value = value.get("apple-music") or value.get("apple")
        entity = _apple_url_entity(value)
        if entity and identifier and entity["id"] == identifier:
            declared.add(entity["type"])
            if entity["type"] == kind:
                urls.append(value)
    return identifier, declared, urls


def _apple_native_url(row: dict, kind: str) -> str:
    _, declared, urls = _apple_entity_evidence(row, kind)
    return urls[0] if declared == {kind} and urls else ""


def _apple_candidate_url(row, kind, permissive=False):
    identifier, declared, urls = _apple_entity_evidence(row, kind)
    if not identifier or declared != {kind}:
        return ""
    if urls:
        return urls[0]
    if permissive:
        segment = "album" if kind == "album" else "song"
        return f"https://music.apple.com/us/{segment}/release/{identifier}"
    return ""


def _apple_confirm_entity(provider, row, kind):
    identifier, declared, _ = _apple_entity_evidence(row, kind)
    if not identifier or (declared and declared != {kind}):
        return None
    if declared:
        return row
    if provider_limits.until("apple-music"):
        return None
    # A bare ID from checkAvailability or search does not establish its type.
    lookup = provider.get_track if kind == "track" else provider.get_album
    native = lookup(identifier)
    if not isinstance(native, dict):
        return None
    actual, types, _ = _apple_entity_evidence(native, kind)
    if actual != identifier or (types and types != {kind}):
        return None
    if not types and not (native.get("isrc") if kind == "track" else isinstance(native.get("tracks"), (list, dict))):
        return None
    return {**row, **native, "id": identifier, "type": kind}


def _log_apple_resolution(url, origin, row=None):
    if entity := _apple_url_entity(url):
        logger.info("Apple catalogue origin=%s id=%s entity=%s storefront=%s evidence=%s",
                    origin, entity["id"], entity["type"], entity["storefront"], _apple_atmos_traits(row))


def _apple_release_title(value: str) -> str:
    title = re.sub(r"\s+-\s+(?:Single|EP)$", "", value or "", flags=re.I)
    return amazon_edition._title(amazon_edition._FEATURE.sub(" ", title))


def _pick_apple_music_url(candidates, title, artist, kind, *, album="", isrc="", duration_ms=0, metadata=None,
                          permissive=False):
    """Select a uniquely supported Apple recording or release."""
    source = {**(metadata or {}), "title": title, "artist": artist, "isrc": isrc, "duration_ms": duration_ms}
    ranked = {}
    first_url = ""
    for raw in candidates:
        row = raw if isinstance(raw, dict) else getattr(raw, "model_dump", lambda: {})()
        url = _apple_candidate_url(row, kind, permissive=True)
        if not url:
            continue
        native = intelligence.describe(row, kind)
        if permissive:
            first_url = first_url or url
            expected_title, expected_artist = map(intelligence.normalized, (title, artist))
            found_title = intelligence.normalized(row.get("title") or row.get("name"))
            found_artist = native["artist"]
            if (found_title and expected_title and (expected_title in found_title or found_title in expected_title)
                    and (not expected_artist or (found_artist and
                         (expected_artist in found_artist or found_artist in expected_artist)))):
                return url
            continue
        if kind == "track":
            if album and _apple_release_title(row.get("album_name") or row.get("album") or "") != _apple_release_title(album):
                continue
            # A position is relative to an edition, which is not established by its title.
            if not amazon_edition._compatible_track(source, row):
                continue
            same_isrc = bool(isrc and intelligence.describe(source)["isrc"] == native["isrc"])
            if not same_isrc and not (album and duration_ms and native["duration"]):
                continue
        else:
            if (_apple_release_title(row.get("name") or row.get("title") or "") != _apple_release_title(title)
                    or native["artist"] != intelligence.describe(source, "album")["artist"]):
                continue
            same_isrc = False
        key = _extract_numeric_apple_id(row.get("id") or row.get(f"{kind}_id"))
        rank = (same_isrc, _has_atmos_marker(row) if kind == "track" else False)
        if key not in ranked or rank > ranked[key][0]:
            ranked[key] = rank, url
    if not ranked:
        return first_url
    best = max(rank for rank, _ in ranked.values())
    urls = [url for rank, url in ranked.values() if rank == best]
    return urls[0] if len(urls) == 1 else ""


def _search_apple_music_extension_sync(
    query: str, kind: str, *, title="", artist="", isrc="", album="", duration_ms=0, metadata=None,
    quality="DOLBY_ATMOS", apple_album_url="",
) -> list[Any]:
    from mornye.extensions.provider import JSExtensionProvider

    provider = JSExtensionProvider("apple-music", timeout_s=15, signed_requests=True)
    exact = bool(kind == "track" and intelligence.describe({"isrc": isrc})["isrc"])
    def select(rows):
        if exact:
            rows = [row for row in rows if isinstance(row, dict)
                    and intelligence.describe(row)["isrc"] == isrc.upper()]
        return _pick_apple_music_url(rows, title, artist, kind, album=album, isrc=isrc,
                                     duration_ms=duration_ms, metadata=metadata, permissive=not exact)

    try:
        if kind == "track" and (isrc or title):
            with contextlib.suppress(Exception):
                avail = provider.check_availability(
                    isrc, title or query, artist,
                    options={"quality": quality, "requestedQuality": quality,
                             "allowFallback": False, "album_name": album, "duration_ms": duration_ms},
                )
                if isinstance(avail, dict) and avail.get("available"):
                    track = (avail.get("prepared_context") or {}).get("track") or {}
                    raw_id = avail.get("track_id") or avail.get("id")
                    identifier, declared, _ = _apple_entity_evidence({**avail, "id": raw_id}, "track")
                    if identifier and (not declared or declared == {"track"}):
                        if str(track.get("id")) == identifier:
                            row = track
                        else:
                            url = _extract_url_value(avail.get("external_urls") or avail.get("external_url") or avail.get("url"))
                            row = {"id": identifier, "title": title or query, "artist": artist, "url": url}
                            for key in ("type", "kind", "entity_type", "entityType", "artist_id", "artistId"):
                                if key in avail:
                                    row[key] = avail[key]
                        row = _apple_confirm_entity(provider, row, "track")
                        if row and select([row]):
                            return [row]
        methods = [("customSearch", (query, {"filter": filt, "limit": 5}))
                   for filt in (("albums",) if kind == "album" else ("tracks", "songs"))]
        if kind == "track":
            methods.insert(0, ("searchTracks", (isrc if exact else query, 5)))
        for method, args in methods:
            if provider_limits.until("apple-music"):
                break
            with contextlib.suppress(Exception):
                response = provider._call(method, *args)
                items = (response.get("albums" if kind == "album" else "tracks") or response.get("items") or []
                         if isinstance(response, dict) else response)
                if isinstance(items, list):
                    if select(items):
                        return items
                    verified = []
                    for row in items[:5]:
                        row = row if isinstance(row, dict) else getattr(row, "model_dump", lambda: {})()
                        with contextlib.suppress(Exception):
                            if resolved := _apple_confirm_entity(provider, row, kind):
                                verified.append(resolved)
                    if select(verified):
                        return verified
        if kind == "track":
            logger.info("Apple catalogue unresolved stage=track_search")
        if kind == "track" and album and not provider_limits.until("apple-music"):
            source = {**(metadata or {}), "title": title, "artist": artist, "album": album, "isrc": isrc}
            if entity := _apple_url_entity(apple_album_url):
                if entity["type"] == "album":
                    if row := _apple_track_from_album(provider, entity["id"], source):
                        return [row]
            album_artist = source.get("album_artist") or artist
            try:
                result = provider._call("customSearch", f"{album} {album_artist}",
                                        {"filter": "albums", "limit": 5})
            except Exception:
                logger.info("Apple catalogue unresolved stage=album_default")
                raise
            albums = (result.get("albums") or result.get("items") or [] if isinstance(result, dict) else result)
            url = _pick_apple_music_url(albums or [], album, album_artist, "album")
            if entity := _apple_url_entity(url):
                if row := _apple_track_from_album(provider, entity["id"], source):
                    return [row]
        if kind == "album" or album:
            logger.info("Apple catalogue unresolved stage=album_default")
        return []
    finally:
        provider.close()


def _apple_edition_track(album, album_id, source):
    if not isinstance(album, dict):
        return None
    identifier, declared, _ = _apple_entity_evidence(album, "album")
    if identifier != album_id or (declared and declared != {"album"}):
        return None
    if _apple_release_title(album.get("title") or album.get("name")) != _apple_release_title(source.get("album")):
        return None
    tracks = album.get("tracks") or []
    if isinstance(tracks, dict):
        tracks = tracks.get("items") or tracks.get("data") or []
    expected = intelligence.describe(source)
    position = expected["track"] or source.get("number")
    title = _apple_release_title(source.get("title"))
    if not position or not title:
        return None
    matched = []
    for track in tracks:
        if not isinstance(track, dict):
            continue
        row = {**track, **_ownership_track_metadata(track)}
        actual = intelligence.describe(row)
        name = row.get("title") or row.get("name")
        if (actual["track"] != position or (actual["disc"] or 1) != (expected["disc"] or 1)
                or _apple_release_title(name) != title or title_variant(name or "") != title_variant(source["title"])):
            continue
        track_id, types, _ = _apple_entity_evidence(row, "track")
        if not track_id or track_id == album_id or (types and types != {"track"}):
            continue
        album_url = _apple_native_url(album, "album") or f"https://music.apple.com/it/album/release/{album_id}"
        anchored = urlsplit(album_url)._replace(query=f"i={track_id}", fragment="").geturl()
        row.update(id=track_id, type="track", external_urls=anchored, _proxi_album_anchor=True)
        matched.append(row)
    return matched[0] if len(matched) == 1 else None


async def _apple_album_it(album_id):
    from mornye.core.apple_music_metadata import AppleMusicMetadataClient

    async with AppleMusicMetadataClient(storefront="it") as client:
        album, tracks = await asyncio.wait_for(client.get_album_tracks(album_id, storefront="it"), timeout=6)
    return {"id": album.get("id"), "type": album.get("type"), **(album.get("attributes") or {}),
            "tracks": [{**track.model_dump(), "type": "track"} for track in tracks]}


def _apple_track_from_album(provider, album_id, source):
    if provider_limits.until("apple-music"):
        return None
    try:
        album = provider.get_album(album_id)
    except Exception as exc:
        provider_limits.observe("apple-music", exc, reported=True)
        album = None
    row = _apple_edition_track(album, album_id, source)
    if row or provider_limits.until("apple-music"):
        return row
    if isinstance(album, dict) and album:
        entity = _apple_url_entity(_apple_native_url(album, "album"))
        if (entity and entity["storefront"] == "it") or (entity is None and album.get("tracks")):
            return None
    try:
        return _apple_edition_track(asyncio.run(_apple_album_it(album_id)), album_id, source)
    except Exception as exc:
        provider_limits.observe("apple-music", exc, reported=True)
        return None


def _apple_atmos_traits(row):
    if not row:
        return None
    fields = ("audioTraits", "audio_traits", "audio_modes", "audioModes", "quality", "codec")
    values = set()
    for field in fields:
        value = _extract_attr(row, field)
        for token in value if isinstance(value, (list, tuple, set)) else (value,):
            match = re.fullmatch(r"dolby[-_ ]?atmos|eac3(?:[-_]joc)?|ec-3|spatial|lossless|hi[-_ ]?res[-_ ]?lossless|stereo|aac|ac3",
                                 str(token), re.I)
            if match:
                values.add(match[0].lower())
    return {"atmos_marker": _has_atmos_marker(row), "traits": sorted(values)}


def _resolve_apple_retry_sync(album_id, source):
    from mornye.extensions.provider import JSExtensionProvider

    if provider_limits.until("apple-music"):
        return None
    provider = JSExtensionProvider("apple-music", timeout_s=10, signed_requests=True)
    try:
        try:
            row = _apple_track_from_album(provider, album_id, source)
        except Exception as exc:
            provider_limits.observe("apple-music", exc, reported=True)
            row = None
        if row:
            return row
        isrc = intelligence.describe(source)["isrc"]
        if not isrc or provider_limits.until("apple-music"):
            return None
        response = provider._call("searchTracks", isrc, 5)
        rows = (response.get("tracks") or response.get("items") or []
                if isinstance(response, dict) else response)
        rows = [row for row in (rows or []) if isinstance(row, dict)
                and intelligence.describe(row)["isrc"] == isrc]
        match = _pick_apple_music_url(rows, source["title"], source.get("artist", ""), "track",
                                      album=source.get("album", ""), isrc=isrc,
                                      duration_ms=intelligence.describe(source)["duration"],
                                      metadata=source)
        return next((row for row in rows if match and _apple_native_url(row, "track") == match), None)
    finally:
        provider.close()


async def _search_apple_album_it(title, album_artist, include_tracks):
    """Last-resort catalogue discovery, with one search and one optional tracklist lookup."""
    from mornye.core.apple_music_metadata import AppleMusicMetadataClient

    expected_title = _apple_release_title(title)
    expected_artist = intelligence.artist_identity(intelligence.normalized(album_artist))
    if not expected_title or not expected_artist:
        return None
    async with AppleMusicMetadataClient(storefront="it") as client:
        albums = await client.search_by_type_async(f"{title} {album_artist}", "album", limit=10, storefront="it")
        matches = {}
        for album in albums:
            if not isinstance(album, dict):
                continue
            row = {**album, "type": album.get("type") or album.get("item_type") or "album"}
            identifier, declared, _ = _apple_entity_evidence(row, "album")
            artist = intelligence.artist_identity(intelligence.describe(row, "album")["artist"])
            if (identifier and declared == {"album"} and artist == expected_artist
                    and _apple_release_title(row.get("title") or row.get("name")) == expected_title):
                matches[identifier] = row
        if len(matches) != 1 or provider_limits.until("apple-music"):
            return None
        album_id, row = next(iter(matches.items()))
        url = _apple_native_url(row, "album")
        if not url or _apple_url_entity(url)["storefront"] != "it":
            url = f"https://music.apple.com/it/album/release/{album_id}"
        if not include_tracks:
            return {**row, "external_urls": url}
        album, tracks = await client.get_album_tracks(album_id, storefront="it")
        if str(album.get("id") or "") != album_id:
            return None
        return {"id": album_id, "type": album.get("type"), **(album.get("attributes") or {}),
                "external_urls": url, "tracks": [{**track.model_dump(), "type": "track"} for track in tracks]}


async def _resolve_apple_music_url(
    title: str,
    artist: str,
    kind: str,
    album: str = "",
    isrc: str = "",
    duration_ms: int = 0,
    metadata: dict | None = None,
    quality: str = "DOLBY_ATMOS",
    apple_album_url: str = "",
    apple_it_cache: dict | None = None,
    allow_album_it: bool = True,
) -> str:
    """Resolve a verified Apple catalogue URL for the requested audio tier."""
    query = " ".join(part for part in (title, artist) if part).strip()
    if not query and album:
        query = " ".join(part for part in (album, artist) if part).strip()
    if not query and not isrc:
        return ""

    exact = bool(kind == "track" and intelligence.describe({"isrc": isrc})["isrc"])
    def select(items):
        for row in items:
            if isinstance(row, dict) and row.get("_proxi_album_anchor"):
                url = _apple_native_url(row, "track")
                _log_apple_resolution(url, "album_position", row)
                return url
        if exact:
            items = [row for row in items if isinstance(row, dict)
                     and intelligence.describe(row)["isrc"] == isrc.upper()]
        url = _pick_apple_music_url(items, title or album, artist, kind, album=album, isrc=isrc,
                                    duration_ms=duration_ms, metadata=metadata, permissive=not exact)
        if url:
            row = next((row for row in items if isinstance(row, dict) and _apple_native_url(row, kind) == url), None)
            _log_apple_resolution(url, "search", row)
        return url

    try:
        items = await asyncio.wait_for(
            asyncio.to_thread(
                _search_apple_music_extension_sync,
                query,
                kind,
                title=title or album,
                artist=artist,
                isrc=isrc, album=album, duration_ms=duration_ms, metadata=metadata,
                quality=quality, apple_album_url=apple_album_url,
            ),
            timeout=18.0,
        )
        matched = select(items)
        if matched:
            return matched
    except Exception as exc:
        logger.debug("Apple Music extension resolve skipped (%s)", type(exc).__name__)

    if provider_limits.until("apple-music"):
        return ""
    try:
        from mornye.api_mixins.search import search_metadata_async

        res = await asyncio.wait_for(
            search_metadata_async(isrc if exact else query, limit=5, source="apple-music"),
            timeout=12.0,
        )
        if isinstance(res, dict):
            items = list(res.get("albums" if kind == "album" else "tracks") or [])
            matched = select(items)
            if matched:
                return matched
    except Exception as exc:
        logger.debug("Apple Music metadata resolve skipped (%s)", type(exc).__name__)

    if allow_album_it:
        return await _resolve_apple_it_url(title, artist, kind, album, isrc, metadata, apple_it_cache)
    return ""


async def _resolve_apple_it_url(title, artist, kind, album, isrc, metadata, apple_it_cache):
    if not provider_limits.until("apple-music"):
        source = None
        album_title = title or album
        album_artist = artist
        if kind == "track":
            source = {**(metadata or {}), "title": title, "artist": artist, "album": album, "isrc": isrc}
            album_title = album
            ownership = source.get("ownership_metadata")
            album_artist = (
                (ownership.get("album_artist") if isinstance(ownership, dict) else "")
                or source.get("album_artist")
                or intelligence.describe(source)["artist"]
            )
        key = (kind, _apple_release_title(album_title), intelligence.normalized(album_artist))
        cache = {} if apple_it_cache is None else apple_it_cache
        if key not in cache:
            try:
                cache[key] = await asyncio.wait_for(
                    _search_apple_album_it(album_title, album_artist, include_tracks=source is not None), timeout=12,
                )
            except Exception as exc:
                cache[key] = None
                provider_limits.observe("apple-music", exc, reported=True)
        if native := cache[key]:
            row = _apple_edition_track(native, native["id"], source) if source else native
            if row and (matched := _apple_native_url(row, kind)):
                _log_apple_resolution(matched, "album_it", row)
                return matched
        logger.info("Apple catalogue unresolved stage=album_it storefront=it")
    return ""


def _apple_catalog_miss(reason):
    return bool(re.search(r"no matching Apple Music recording|no verified Apple Music track match",
                          str(reason), re.I))


def _apple_storefront_retry(url, reasons, used):
    entity = _apple_url_entity(url)
    if not entity or entity["type"] not in {"album", "track"} or entity["storefront"] not in {"it", "us"}:
        return ""
    key = entity["type"], entity["id"]
    if key in used or not any(
        _apple_catalog_miss(reason)
        or re.search(r"not (?:available|found) in (?:this |the |your )?(?:storefront|country|region)"
                     r"|(?:track|song|album|catalog(?:ue)?) (?:not found|unavailable)|storefront.*(?:unavailable|not found)"
                     r"|^(?:track|song|album) not available\.?$",
                     str(reason), re.I)
        or atmos_outcomes.classify(reason)["code"] == "not_found"
        for reason in reasons
    ):
        return ""
    used.add(key)
    target = "us" if entity["storefront"] == "it" else "it"
    parsed = urlsplit(url)
    path = re.sub(r"^/[^/]+/", f"/{target}/", parsed.path, count=1)
    query = f"i={entity['id']}" if entity["type"] == "track" and "/album/" in path else ""
    alternative = parsed._replace(path=path, query=query, fragment="").geturl()
    _log_apple_resolution(alternative, "storefront_retry")
    return alternative


def _sanitize_log_url(url: str) -> str:
    """Strip query/fragment from a URL before logging so tokens or credentials never leak."""
    raw = str(url or "").strip()
    if not raw:
        return ""
    return raw.split("?", 1)[0].split("#", 1)[0]


def _signed_session_scope(provider: str) -> tuple[str, str] | None:
    root = Path(os.environ.get("MORNYE_DATA_DIR", "/data/mornye"))
    manifest = root / "extensions" / provider.removeprefix("ext:") / "manifest.json"
    try:
        session = json.loads(manifest.read_text(encoding="utf-8"))["signedSession"]
        namespace, gateway = session["namespace"], session["baseUrl"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if isinstance(namespace, str) and isinstance(gateway, str) and namespace and gateway:
        return namespace, gateway.rstrip("/").lower()
    return None


def flac_provider_order(preferred=None) -> list[str]:
    aliases = {"qobuz": "ext:qobuz-web", "apple": "ext:apple-music",
               "apple-music": "ext:apple-music", "deezer": "ext:deezer",
               "tidal": "ext:tidal-web"}
    ordered = []
    for name in preferred if isinstance(preferred, list) else []:
        if not isinstance(name, str):
            continue
        provider = aliases.get(name.removeprefix("ext:"), name)
        if provider in FLAC_SERVICES and provider not in ordered:
            ordered.append(provider)
    return ordered + [provider for provider in FLAC_SERVICES if provider not in ordered]



def suspended_sources(audio_format: str, flac_providers=None) -> dict[str, Any]:
    """Read the same local diagnostic used by --signed-sessions."""
    providers = ATMOS_SERVICES if audio_format == "atmos" else flac_provider_order(flac_providers)
    now = datetime.now(timezone.utc)
    root = Path(os.environ.get("MORNYE_DATA_DIR", "/data/mornye"))
    try:
        from mornye.core.signed_session_status import list_signed_sessions

        rows = list_signed_sessions(directory=root / "signed_sessions", ext_dir=root / "extensions", now=now)
        known = True
    except (ImportError, OSError, ValueError, TypeError, RuntimeError):
        rows = []
        known = False
    by_provider = {
        f"ext:{ext}": row for row in rows if row.get("kind") == "gateway"
        for ext in row.get("extensions", [])
    }
    sources = []
    available = []
    relevant = [p for p in providers if (root / "extensions" / p.removeprefix("ext:") / "manifest.json").is_file()]
    for provider in relevant:
        row = by_provider.get(provider)
        until = None
        scope = _signed_session_scope(provider)
        if scope:
            # Use the absolute shared gateway deadline even if a session row
            # reports rounded seconds or the extension has no session yet.
            namespace, gateway = scope
            if not re.fullmatch(r"[a-zA-Z0-9._-]+", namespace):
                continue
            digest = hashlib.sha256(gateway.encode()).hexdigest()[:12]
            try:
                path = root / "signed_sessions" / f".{namespace}-{digest}.auth-backoff.json"
                until = float(json.loads(path.read_text())["not_before"])
            except (OSError, ValueError, KeyError, TypeError):
                pass
        if until is None and row:
            until = now.timestamp() + (row.get("auth_paused_s") or 0)
        if until is None:
            if audio_format == "flac":
                available.append(provider)
            continue
        if math.isfinite(until):
            if until > now.timestamp():
                sources.append({"provider": provider, "until": until})
            else:
                available.append(provider)
    deadlines = {row["provider"]: row["until"] for row in sources}
    reasons = {p: "verification" for p in deadlines}
    scopes = {p: "gateway" for p in deadlines}
    global_limit = provider_limits.until("global")
    for provider in providers:
        deadline = provider_limits.until(provider)
        circuit = mornye_circuit_remaining(provider)
        if deadline > deadlines.get(provider, 0):
            reasons[provider] = "rate_limited"
            scopes[provider] = "global" if global_limit and global_limit + .001 >= deadline else "provider"
        if circuit and circuit > 0 and now.timestamp() + circuit > max(deadline, deadlines.get(provider, 0)):
            reasons[provider], scopes[provider] = "circuit", "provider"
        if circuit and circuit > 0:
            deadline = max(deadline, now.timestamp() + circuit)
        if deadline > now.timestamp():
            deadlines[provider] = max(deadlines.get(provider, 0), deadline)
    return {
        "sources": [{"provider": provider, "until": deadline} for provider, deadline in deadlines.items()],
        "verification_until": {row["provider"]: row["until"] for row in sources},
        "reasons": reasons, "scopes": scopes,
        "retry_details": {p: provider_limits.retry_details(p, deadline) for p, deadline in deadlines.items()
                          if reasons.get(p) == "rate_limited"},
        "blocked": all(provider in deadlines for provider in (relevant or providers)),
        "known": known, "available": [p for p in available if p not in deadlines],
        "installed": relevant, "installation_known": (root / "extensions").is_dir(), "global_until": global_limit,
    }


class VerificationPaused(RuntimeError):
    def __init__(self, detail: str, providers: list[str], reason="verification"):
        super().__init__(detail)
        self.providers = providers
        self.reason = reason


def _shared_flac_verification_pause(provider, ordered, snapshot):
    verification = snapshot.get("verification_until", {})
    if provider not in verification or not (scope := _signed_session_scope(provider)):
        return None
    affected = [other for other in ordered if other in verification and _signed_session_scope(other) == scope]
    if len(affected) > 1:
        return VerificationPaused("Sessione Mornye sospesa per il gateway condiviso.", affected, "shared_verification")
    return None


def _format_mornye_failures(report: Any, fallback_msg: str) -> str:
    """Build a concise provider: reason summary from a Mornye DownloadReport."""
    failures = getattr(report, "failed", None) if report is not None else None
    reasons = [
        f"{getattr(f, 'provider', None) or 'mornye'}: {getattr(f, 'reason', '')}"
        for f in (failures or [])
        if getattr(f, "reason", None)
    ]
    return "; ".join(reasons) or fallback_msg


def _log_mornye_report_details(
    report: Any,
    *,
    services: list[str],
    quality: str,
    allow_fallback: bool,
    urls: list[str],
    reporter: Any,
) -> None:
    """Emit structured, credential-safe diagnostic logs for Mornye skipped/failed items."""
    if report is None:
        return
    for skipped in getattr(report, "skipped", None) or []:
        provider = getattr(skipped, "provider", None) or "mornye"
        reason = getattr(skipped, "reason", None) or "già presente"
        if quality == "DOLBY_ATMOS":
            provider = services[0]
            reason = atmos_outcomes.classify(reason)["code"]
        reporter.log(f"Saltata ({provider}): {reason}")
        logger.debug(
            "Mornye skipped [services=%s quality=%s provider=%s]: %s",
            services,
            quality,
            provider,
            reason,
        )
    for failure in getattr(report, "failed", None) or []:
        provider = getattr(failure, "provider", None) or "mornye"
        reason = getattr(failure, "reason", None) or "download non riuscito"
        if quality == "DOLBY_ATMOS":
            provider = services[0]
        if services == ["ext:tidal-web"] and quality == "DOLBY_ATMOS":
            reason = _tidal_failure(reason)
        elif quality == "DOLBY_ATMOS" and reason != "download_failed":
            reason = atmos_outcomes.classify(reason)["code"]
        attempts = getattr(failure, "attempts", None)
        retryable = getattr(failure, "retryable", None)
        source = "omitted" if quality == "DOLBY_ATMOS" else _sanitize_log_url(getattr(failure, "source", None) or (urls[0] if urls else ""))
        reporter.log(f"Errore ({provider}): {reason}")
        logger.warning(
            "Mornye download failure [services=%s quality=%s allow_fallback=%s provider=%s attempts=%s retryable=%s source=%s]: %s",
            services,
            quality,
            allow_fallback,
            provider,
            attempts,
            retryable,
            source,
            reason,
        )


_AMAZON_TRACE_ENV = "PROXI_AMAZON_ATMOS_TRACE"
_AMAZON_TRACE_PROVIDER = "mornye.extensions.provider"
_AMAZON_TRACE_RUNTIME = "mornye.extensions.runtime"
_AMAZON_TRACE_LOCK = threading.Lock()
_TRACE_ASIN = r"B[A-Z0-9]{9}"
_TRACE_CODEC = r"eac3|ec-3|ac4|flac|opus|aac|mp3|dolby_atmos"


def _amazon_trace_frame(module: str, function: str) -> dict[str, Any]:
    """Recover the provider/runtime identity omitted by Mornye log records."""
    frame = sys._getframe(1)
    while frame is not None:
        if frame.f_globals.get("__name__") == module and frame.f_code.co_name == function:
            return frame.f_locals
        frame = frame.f_back
    return {}


class _AmazonAtmosTrace(logging.Filter):
    def __init__(self, directory: Path, previous_levels: dict[str, int], single=True):
        super().__init__()
        self.directory = directory.resolve()
        self.previous_levels = previous_levels
        self.single = single
        self.provider = self.runtime = None
        self.initial = self.effective = self.codec = None
        self.last_phase = "risoluzione iniziale"
        self.last_error = None
        self.lock = threading.Lock()

    def write(self, phase, *, replacement=None, http=None, category=None, message=None):
        logger.info(
            "Amazon Atmos trace fase=%s asin_iniziale=%s asin_effettivo=%s "
            "sostituzione=%s codec=%s http=%s categoria=%s messaggio=%s",
            phase, self.initial, self.effective, replacement, self.codec, http, category, message,
        )

    def failure(self, reason):
        # Only known vocabulary and a three-digit HTTP status leave this filter.
        text = str(reason or "")[:4096]
        status = re.search(r"\bHTTP\s+([45]\d\d)\b", text, re.I)
        http = int(status[1]) if status else None
        phase = None
        category = "errore non classificato"
        message = "Mornye non ha fornito un dettaglio riconosciuto"
        for pattern, known_phase in (
            (r"failed to download file|endpoint transfer failed", "trasferimento file"),
            (r"for /tickets\b|signed ticket|download ticket", "rilascio ticket"),
            (r"for /dl/amazeamazeamaze\b|download API failed", "richiesta media"),
            (r"checkAvailability|track not available", "risoluzione ASIN"),
            (r"quality below requested|validation failed|wrong track|no usable audio", "controllo del risultato"),
        ):
            if re.search(pattern, text, re.I):
                phase = known_phase
                break
        for pattern, code, label in (
            (r"verification required|verify_required|captcha|cloudflare", "verifica", "Verifica richiesta dal provider"),
            (r"session.*(?:missing|unavailable|expired|failed)|signed session|provider_auth_failed|\bHTTP\s+40[13]\b",
             "accesso", "Errore di sessione o autorizzazione"),
            (r"rate.limit|\bHTTP\s+429\b", "limite richieste", "Limite di richieste del provider"),
            (r"timeout|timed out|deadline", "timeout", "Tempo di attesa esaurito"),
            (r"cancelled|canceled", "annullato", "Tentativo annullato"),
            (r"quality below requested|quality_unavailable|codec.*unavailable", "qualità", "Qualità richiesta non disponibile o non conforme"),
            (r"not found|not available|no track_id", "riferimento", "Riferimento non risolto o indisponibile"),
            (r"connection|network|ECONN|ENOTFOUND|socket", "rete", "Errore di rete"),
        ):
            if re.search(pattern, text, re.I):
                category, message = code, label
                if code == "verifica":
                    phase = "autorizzazione"
                break
        else:
            if http:
                category, message = "HTTP", f"HTTP {http}"
        if self.last_error and text.strip().lower() in {"download_failed", "download failed"}:
            return
        event = (phase or f"fallimento dopo {self.last_phase} (fase esatta ignota)", http, category, message)
        if event != self.last_error:
            self.last_error = event
            self.write(event[0], http=http, category=category, message=message)

    def filter(self, record):
        try:
            with self.lock:
                if record.name == _AMAZON_TRACE_PROVIDER:
                    self.capture_provider(record)
                elif record.name == _AMAZON_TRACE_RUNTIME:
                    self.capture_runtime(record)
        except Exception:
            # Inspection is best-effort, including on an unsupported Mornye build.
            pass
        return record.levelno >= self.previous_levels.get(record.name, logging.NOTSET)

    def capture_provider(self, record):
        args = record.args
        if not isinstance(args, tuple) or not args or args[0] != "ext:amazon":
            return
        # Mornye 2.3.6 logs from the inner method, which owns output_path.
        context = _amazon_trace_frame(record.name, "_do_download_async")
        provider = context.get("self")
        if provider is None:
            return
        if "Download starting:" in record.msg and len(args) == 6:
            target = context.get("output_path")
            if not isinstance(target, Path) or not target.resolve().is_relative_to(self.directory):
                return
            if not re.fullmatch(_TRACE_ASIN, str(args[4])):
                return
            if self.single and self.provider is not None and provider is not self.provider:
                return
            metadata = context.get("metadata")
            options = context.get("availability_options") or {}
            if metadata is not None:
                isrc = str(metadata.isrc or "").upper()
                linked = str(options.get("amazon_id") or "")
                own = (metadata.extra_info or {}).get("source_extension") == "amazon"
                logger.info("Amazon Atmos trace recording %s", json.dumps({
                    "track": _atmos_track_reference(metadata.external_url or ""),
                    "album": intelligence.reference(metadata.album_url, "album"),
                    "disc": metadata.disc_number, "position": metadata.track_number,
                    "isrc": isrc if re.fullmatch(r"[A-Z]{2}[A-Z0-9]{3}[0-9]{7}", isrc) else "",
                    "duration_ms": metadata.duration_ms,
                    "origin": "native_link_resolver" if re.fullmatch(_TRACE_ASIN, linked) else
                    "amazon_catalog" if own else "native_availability",
                    "linked_asin": linked if re.fullmatch(_TRACE_ASIN, linked) else "",
                    "selected_asin": args[4], "quality": args[3] if re.fullmatch(_TRACE_CODEC, str(args[3]), re.I) else "",
                    "allow_fallback": context.get("allow_fallback") is True,
                }, sort_keys=True))
            if not self.single:
                return
            self.provider = provider
            self.initial = str(args[4])
            self.last_phase = "ASIN iniziale"
            self.write(self.last_phase)
        elif provider is self.provider and "Download FAILED for" in record.msg:
            self.failure(args[-1])

    def capture_runtime(self, record):
        if self.provider is None or record.msg != "[EXT stderr] %s" or not record.args:
            return
        # The stderr reader runs in another thread. Accept only the runtime
        # owned by the provider that started inside this attempt's output path.
        runtime = _amazon_trace_frame(record.name, "_drain_stderr").get("self")
        if runtime is None or not any(runtime is rt for rt in getattr(self.provider, "_all_runtimes", ())):
            return
        if self.runtime is not None and runtime is not self.runtime:
            return
        match = re.fullmatch(r"\[EXT (?:INFO|WARN|ERROR)\] \[Amazon\] (.*)", str(record.args[0]))
        if not match:
            return
        text = match[1]
        call = re.fullmatch(
            rf"(Downloading ASIN|Calling v2 signed download API for ASIN|Calling custom endpoint for ASIN): "
            rf"({_TRACE_ASIN}) codec: ({_TRACE_CODEC})", text, re.I,
        )
        if call:
            self.runtime = runtime
            self.effective, self.codec = call[2].upper(), call[3].lower()
            self.last_phase = {
                "downloading asin": "preparazione media",
                "calling custom endpoint for asin": "richiesta endpoint personalizzato",
            }.get(call[1].lower(), "richiesta media")
            self.write(self.last_phase)
            return
        if self.runtime is not runtime:
            return
        change = re.fullmatch(rf"Retrying resolved catalog ASIN after 404: ({_TRACE_ASIN}) -> ({_TRACE_ASIN})", text)
        if change:
            self.effective = change[1]
            self.write("recupero canonico", replacement=change[2], http=404)
        elif text.startswith("Catalog recovery stopped:"):
            self.write("recupero canonico senza sostituzione", http=404)
        elif re.fullmatch(rf"Download complete for ASIN: {_TRACE_ASIN}", text):
            self.last_phase = "trasferimento completato"
            self.write(self.last_phase)
        elif text.startswith(("Non-retryable error:", "Custom endpoint failed,", "Custom endpoint transfer failed,")):
            self.failure(text)


@contextlib.contextmanager
def _observe_amazon_atmos(directory: Path, single: bool):
    if os.environ.get(_AMAZON_TRACE_ENV) != "1":
        yield None
        return
    if not _AMAZON_TRACE_LOCK.acquire(blocking=False):
        logger.info("Amazon Atmos trace stato=non_attivato motivo=osservatore_gia_attivo")
        yield None
        return
    runtime = logging.getLogger(_AMAZON_TRACE_RUNTIME)
    provider = logging.getLogger(_AMAZON_TRACE_PROVIDER)
    levels = runtime.level, provider.level
    trace = None
    try:
        trace = _AmazonAtmosTrace(directory, {log.name: log.getEffectiveLevel() for log in (runtime, provider)}, single)
        if single:
            runtime.addFilter(trace)
            runtime.setLevel(min(logging.DEBUG, runtime.getEffectiveLevel()))
        provider.addFilter(trace)
        provider.setLevel(min(logging.INFO, provider.getEffectiveLevel()))
        # The app logger already writes to stdout. Mornye's propagation
        # settings do not affect capture on its own logger filters.
        logger.info(
            "Amazon Atmos trace stato=attivato provider_info=%s runtime_debug=%s",
            provider.isEnabledFor(logging.INFO), runtime.isEnabledFor(logging.DEBUG),
        )
        yield trace
    finally:
        if trace is not None:
            runtime.setLevel(levels[0])
            provider.setLevel(levels[1])
            runtime.removeFilter(trace)
            provider.removeFilter(trace)
        try:
            if trace is not None:
                logger.info(
                    "Amazon Atmos trace stato=disattivato provider_correlato=%s runtime_correlato=%s",
                    trace.provider is not None, trace.runtime is not None,
                )
        finally:
            _AMAZON_TRACE_LOCK.release()


def _apple_trace_error(reason) -> dict:
    message = str(reason or "")[:4096]
    if message.casefold().strip() in {"download_failed", "no_atmos_stream", "atmos_unavailable"}:
        return {"category": message.casefold().strip(), "stage": "delivery", "http": None}
    for pattern, category, stage in (
        (r"SUPPORTER_REQUIRED|supporter.only|supporter.*required", "SUPPORTER_REQUIRED", "authorization"),
        (r"APPLE_CODEC_UNAVAILABLE|codec.*unavailable", "APPLE_CODEC_UNAVAILABLE", "media_preparation"),
        (r"quality_unavailable|quality below requested", "quality_unavailable", "media_preparation"),
        (r"verification_required|verification required|cloudflare", "verification_required", "authentication"),
        (r"verification paused|backoff", "suspended", "authentication"),
        (r"invalid.url|url not recognized", "invalid_url", "metadata"),
        (r"no (valid )?(providers|extensions) found|extension .*not installed",
         "provider_initialization_failed", "initialization"),
        (r"no session_handler configured|signed requests? (are )?unavailable",
         "session_unavailable", "authentication"),
        (r"checkAvailability returned no track_id|track not available",
         "catalog_check_failed", "availability"),
        (r"rate.limit|HTTP\s+429", "rate_limit", "unknown"),
        (r"provider_unavailable|HTTP\s+503", "provider_unavailable", "unknown"),
        (r"Bridge timeout for session\.signedFetch", "bridge_timeout", "signed_request"),
        (r"Turnstile automatico fallito", "authentication_failed", "authentication"),
        (r"APPLE_STILL_PREPARING|still preparing this song", "still_preparing", "media_preparation"),
        (r"APPLE_PROVIDER_TIMEOUT|Apple Music download timed out", "provider_timeout", "media_preparation"),
        (r"download timeout|segment timeout", "transfer_timeout", "transfer"),
        (r"Timeout \(\d+(?:\.\d+)?s\) calling download", "runtime_timeout", "extension_download"),
        (r"RESOLUTION_TIMEOUT|ReadTimeout|ConnectTimeout|PoolTimeout|WriteTimeout",
         "gateway_timeout", "signed_request"),
        (r"timeout|timed out", "timeout", "unknown"),
        (r"transfer failed|expired stream", "transfer_failed", "transfer"),
    ):
        if re.search(pattern, message, re.I):
            break
    else:
        category, stage = "unknown", "unknown"
    http = re.search(r"\bHTTP\s+([45]\d{2})\b", message, re.I)
    return {"category": category, "stage": stage, "http": int(http[1]) if http else None}


_TIDAL_TRACE_ENV = "PROXI_TIDAL_ATMOS_TRACE"


def _tidal_trace_error(reason) -> dict:
    result = _apple_trace_error(reason)
    message = str(reason or "")[:4096]
    if result["http"] == 502:
        result["category"] = "bad_gateway"
    elif result["http"] in (401, 403):
        result["category"] = "access_denied"
    elif re.search(r"ATMOS_UNAVAILABLE|no_atmos_stream|did not report EAC3_JOC|returned lower tier", message, re.I):
        result.update(category="quality_unavailable", stage="media_preparation")
    elif re.search(r"Atmos manifest (payload|URI)", message, re.I):
        result.update(category="invalid_manifest", stage="media_preparation")
    return result


@contextlib.contextmanager
def _observe_apple_atmos(directory, urls, enabled, *, flac_quality=None, tidal=False, tidal_paths=None):
    flag = _TIDAL_TRACE_ENV if tidal else "PROXI_FLAC_TRACE" if flac_quality else "PROXI_APPLE_ATMOS_TRACE"
    label = "TIDAL Atmos trace" if tidal else "FLAC trace" if flac_quality else "Apple Atmos trace"
    tracked_services = (("ext:tidal-web",) if tidal else
                        ("ext:qobuz-web", "ext:apple-music") if flac_quality else ("ext:apple-music",))
    tracing = enabled and os.environ.get(flag) == "1"
    if not tracing and tidal_paths is None:
        yield None
        return
    if not _AMAZON_TRACE_LOCK.acquire(blocking=False):
        if tracing:
            logger.info("%s stage=observer outcome=busy", label)
        yield None
        return
    target = directory.resolve()
    provider = logging.getLogger(_AMAZON_TRACE_PROVIDER)
    factory = logging.getLogger("mornye.application.provider_factory")

    signed = logging.getLogger("mornye.core.signed_session_mobile")
    levels = {log: (log.level, log.getEffectiveLevel()) for log in (signed, provider, factory)}
    started = perf_counter()
    owners = set()

    def emit(stage, **fields):
        if tracing:
            logger.info("%s stage=%s elapsed_s=%.3f %s", label, stage, perf_counter() - started, fields)

    def capture_signed(record):
        try:
            ctx = _amazon_trace_frame(_AMAZON_TRACE_PROVIDER, "_session_signed_fetch_handler")
            if ctx.get("self") not in owners:
                return record.levelno >= levels[signed][1]
            path = urlsplit(ctx.get("path", "")).path
            body = ctx.get("body")
            tidal_manifest = tidal and isinstance(body, dict) and body.get("endpoint") == "manifests"
            phase = ("authorization" if path == "/tickets" else
                     "media_preparation" if path.startswith("/dl/app/status/") else
                     "enqueue" if path == "/dl/app/download" else
                     "media_preparation" if tidal_manifest else
                     "signed_request")
            msg = record.getMessage()
            if "verification paused" in msg.lower():
                emit("authentication", outcome="suspended")
            elif "turnstile automatico fallito" in msg.lower() or "automatic turnstile verification failed" in msg.lower():
                emit("authentication", outcome="failed")
            elif msg.startswith("[signed_session] verification required:"):
                emit("authentication", outcome="manual_required")
            elif "Ticket requested" in msg or "Fetching audio" in msg:
                emit(phase, outcome="request", session="authenticated")
            elif "Ticket returned" in msg:
                emit("authorization", outcome="granted")
            elif match := re.search(r"(?:responded|NOT returned —) HTTP (\d{3})", msg):
                emit(phase, outcome="response", http=int(match[1]))
            elif "audio timeout" in msg:
                emit(phase, outcome="gateway_timeout")
        except Exception:
            pass
        return record.levelno >= levels[signed][1]

    def capture_initialization(record):
        try:
            ctx = _amazon_trace_frame(record.name, "build_providers_for_name")
            options = ctx.get("options")
            if (getattr(options, "output_dir", None)
                    and Path(options.output_dir).resolve() == target):
                if (record.msg == "Added JS provider (primary): %s" and isinstance(record.args, tuple)
                        and len(record.args) == 1 and f"ext:{record.args[0]}" in tracked_services):
                    emit("extension_initialized", provider=record.args[0])
                elif record.msg.startswith(("JS extension not available", "Failed to resolve providers")):
                    emit("initialization", outcome="provider_setup_error")
        except Exception:
            pass
        return record.levelno >= levels[factory][1]

    def capture(record):
        try:
            args = record.args
            if isinstance(args, tuple) and args and args[0] in tracked_services:
                ctx = _amazon_trace_frame(record.name, "_do_download_async")
                output = ctx.get("output_path")
                if isinstance(output, Path) and output.resolve().is_relative_to(target):
                    if "Download starting:" in record.msg and len(args) == 6:
                        if tidal:
                            listing = ctx.get("avail", {}).get("quality", {})
                            marker = listing.get("has_atmos")
                            emit("availability", outcome="matched",
                                 effective_id=str(args[4]) if re.fullmatch(r"[0-9]+", str(args[4])) else None,
                                 requested_quality="DOLBY_ATMOS",
                                 catalog_stereo_quality=listing.get("max_quality") if listing.get("max_quality") in
                                 ("DOLBY_ATMOS", "HI_RES_LOSSLESS", "LOSSLESS", "HIGH", "LOW") else None,
                                 atmos_marker=marker if isinstance(marker, bool) else None)
                        elif not flac_quality:
                            logger.info("Apple Atmos trace stage=availability outcome=matched id=%s",
                                        _extract_numeric_apple_id(args[4]))
                        owners.add(ctx["self"])
                        emit("extension_download", provider=args[0])
                    elif "Download FAILED for" in record.msg:
                        failure = _tidal_trace_error(args[-1]) if tidal else _apple_trace_error(args[-1])
                        emit("extension_download", provider=args[0], failure=failure)
                    elif tidal and "Download finished:" in record.msg:
                        actual = Path(ctx["actual_path"]).resolve()
                        identifier = tidal_edition.native_id(ctx.get("track_id"))
                        if tidal_paths is not None and actual.is_relative_to(target):
                            previous = tidal_paths.get(actual, identifier)
                            tidal_paths[actual] = identifier if previous == identifier else ""
                        codec = str(ctx.get("dl_result", {}).get("audio_codec", "")).lower()
                        emit("transfer", outcome="extension_returned_file",
                             codec=codec if re.fullmatch(_TRACE_CODEC, codec) else None)
        except Exception:
            pass
        return record.levelno >= levels[provider][1]

    references = _trace_catalog_refs(urls)
    storefronts = [match[1] for url in urls if
                   (match := re.match(r"https://music\.apple\.com/([a-z]{2})/", url))]
    if tidal:
        emit("request", quality="DOLBY_ATMOS", references=references)
    elif flac_quality:
        emit("request", quality=flac_quality)
    else:
        logger.info("Apple Atmos trace stage=request quality=DOLBY_ATMOS references=%s storefronts=%s",
                    references, storefronts)
    provider.addFilter(capture)
    if tracing:
        factory.addFilter(capture_initialization)
        signed.addFilter(capture_signed)
    try:
        for log, level in ((signed, logging.DEBUG), (provider, logging.INFO), (factory, logging.DEBUG)):
            if tracing or log is provider:
                log.setLevel(min(level, levels[log][1]))
        yield tracing
    finally:
        for log, (level, _) in levels.items():
            log.setLevel(level)
        signed.removeFilter(capture_signed)
        factory.removeFilter(capture_initialization)
        provider.removeFilter(capture)
        _AMAZON_TRACE_LOCK.release()


_CIRCUIT_WAIT_LOGGER = "mornye.application.download_engine"
_CIRCUIT_WAIT_PATTERN = re.compile(
    r"\[circuit\] \[#\d+\] every service is failing \(([^)]+)\): waiting (\d+) s"
)
_circuit_wait_owner = ContextVar("proxi_circuit_wait_owner", default=None)
_circuit_wait_lock = threading.Lock()
_circuit_wait_scopes = 0


def mornye_circuit_remaining(provider: str) -> float | None:
    """Read the circuit deadline without taking a half-open probe."""
    try:
        from mornye.core import provider_circuit

        remaining = provider_circuit.open_remaining(provider)
        return remaining if math.isfinite(remaining) else None
    except (ImportError, AttributeError, ValueError, TypeError):
        return None


class _CircuitWaitFilter(logging.Filter):
    def filter(self, record):
        try:
            if reporter := _circuit_wait_owner.get():
                match = _CIRCUIT_WAIT_PATTERN.fullmatch(record.getMessage())
                if match:
                    providers = tuple(match[1].split(", "))
                    if all(re.fullmatch(r"(?:ext:)?[a-z][a-z0-9-]*", provider) for provider in providers):
                        remaining = float(match[2])
                        if len(providers) == 1:
                            actual = mornye_circuit_remaining(providers[0])
                            if actual is not None:
                                remaining = actual
                        if remaining > 0:
                            reporter.mornye_circuit_wait(providers, remaining)
        except Exception:
            # Observing an upstream wait must never interrupt a transfer.
            pass
        return record.levelno >= self.previous_effective_level


_circuit_wait_filter = _CircuitWaitFilter()


@contextlib.contextmanager
def _observe_flac_circuit(reporter, enabled):
    global _circuit_wait_scopes
    if not enabled or not callable(getattr(reporter, "mornye_circuit_wait", None)):
        yield
        return

    engine = logging.getLogger(_CIRCUIT_WAIT_LOGGER)
    with _circuit_wait_lock:
        if _circuit_wait_scopes == 0:
            _circuit_wait_filter.previous_level = engine.level
            _circuit_wait_filter.previous_effective_level = engine.getEffectiveLevel()
            engine.addFilter(_circuit_wait_filter)
            engine.setLevel(min(logging.INFO, engine.getEffectiveLevel()))
        _circuit_wait_scopes += 1
    token = _circuit_wait_owner.set(reporter)
    try:
        yield
    finally:
        _circuit_wait_owner.reset(token)
        try:
            clear = getattr(reporter, "clear_mornye_circuit_wait", None)
            if clear is not None:
                clear()
        finally:
            with _circuit_wait_lock:
                _circuit_wait_scopes -= 1
                if _circuit_wait_scopes == 0:
                    engine.setLevel(_circuit_wait_filter.previous_level)
                    engine.removeFilter(_circuit_wait_filter)


@contextlib.contextmanager
def bind_verification_to_bridge(attempt_var: ContextVar, attempt: object):
    """Carry the native attempt through the JS bridge's dedicated reader thread."""
    from mornye.extensions.runtime import JSRuntime

    original_call = JSRuntime.call

    def call(runtime, *args, **kwargs):
        handler = runtime.session_handler
        if handler is None or attempt_var.get() is not attempt:
            return original_call(runtime, *args, **kwargs)

        # JSExtensionProvider checks out each runtime for the duration of a call.
        # Its signedFetch callback runs on the reader's separate asyncio loop.
        context = copy_context()

        async def signed_fetch(*request):
            return await asyncio.create_task(handler(*request), context=context.copy())

        runtime.session_handler = signed_fetch
        try:
            return original_call(runtime, *args, **kwargs)
        finally:
            runtime.session_handler = handler

    JSRuntime.call = call
    try:
        yield
    finally:
        JSRuntime.call = original_call


@timed("mornye_attempt_total")
async def _run_mornye_download_request(**kwargs):
    reporter = kwargs["reporter"]
    services = kwargs["services"]
    # The bridge, browser verification and native hooks are process-wide.
    # Track workers run concurrently here; validation happens outside this scope.
    async with download_limits.pool("mornye-native", 1), contextlib.AsyncExitStack() as slots:
        acquired = set()
        for provider in sorted(set(services)):
            if not provider_limits.until(provider):
                await slots.enter_async_context(download_limits.provider_slot(provider))
                acquired.add(provider)
        available = [service for service in services if service in acquired and not provider_limits.until(service)]
        if not available:
            raise VerificationPaused("Sorgenti temporaneamente sospese.", services, "suspended")
        if kwargs.get("quality") == "DOLBY_ATMOS":
            if any(row["provider"] == available[0] for row in suspended_sources("atmos")["sources"]):
                raise VerificationPaused("Sorgente temporaneamente sospesa.", available, "suspended")
            if started := getattr(reporter, "atmos_request_started", None):
                started(available[0])
        elif kwargs.get("quality") in ("HI_RES_LOSSLESS", "LOSSLESS"):
            snapshot = suspended_sources("flac", available)
            if any(row["provider"] == available[0] for row in snapshot["sources"]):
                raise VerificationPaused("Sorgente temporaneamente sospesa.", available, "suspended")
        scope = getattr(reporter, "mornye_transfer_scope", contextlib.nullcontext)
        with scope():
            return await _execute_mornye_download_request(**{**kwargs, "services": available})


async def _atmos_requests(download, request, provider, check_cancelled):
    """Keep one Apple request and recheck suspensions between other native requests."""
    from mornye import DownloadRequest

    if provider == "ext:apple-music":
        report = await download(request)
        for failure in getattr(report, "failed", None) or []:
            provider_limits.observe(provider, failure, reported=True)
        return report
    report = None
    for index, url in enumerate(request.sources):
        if index:
            if check_cancelled:
                check_cancelled()
            if any(row["provider"] == provider for row in suspended_sources("atmos")["sources"]):
                break
        result = await download(request if len(request.sources) == 1 else
                                DownloadRequest(sources=[url], config=request.config))
        if report is None:
            report = result
        else:
            for field in ("succeeded", "failed", "skipped"):
                getattr(report, field).extend(getattr(result, field))
        for failure in getattr(result, "failed", None) or []:
            provider_limits.observe(provider, failure, reported=True)
    return report


class _FlacCircuitFinish:
    def __init__(self, provider: str, alternatives: tuple[str, ...]):
        self.provider = provider
        self.alternatives = alternatives

    def is_set(self) -> bool:
        if not (mornye_circuit_remaining(self.provider) or 0) > 0:
            return False
        ordered = flac_provider_order([self.provider, *self.alternatives])
        snapshot = suspended_sources("flac", ordered)
        if _shared_flac_verification_pause(self.provider, ordered, snapshot):
            return True
        suspended = {row["provider"] for row in snapshot["sources"]}
        return any(provider not in suspended for provider in self.alternatives)


async def _execute_mornye_download_request(
    *,
    urls: list[str],
    tmp_path: Path,
    services: list[str],
    quality: str,
    allow_fallback: bool,
    transcode_to: str | None,
    selected_tracks: list[dict[str, Any]],
    reporter: Any,
    log_label: str,
    tidal_paths: dict[Path, str] | None = None,
    flac_alternatives: tuple[str, ...] = (),
) -> tuple[Any, list[Path]]:
    """Execute a single AsyncMornye.download_request attempt and collect produced audio files."""
    from mornye import DownloadRequest

    check_cancelled = getattr(reporter, "check_cancelled", None)
    if check_cancelled is not None:
        check_cancelled()
    begin_attempt = getattr(reporter, "begin_mornye_attempt", None)
    if begin_attempt is not None:
        if quality in ("DOLBY_ATMOS", "HI_RES_LOSSLESS", "LOSSLESS"):
            begin_attempt([track["number"] for track in selected_tracks])
        else:
            begin_attempt()
    if len(services) == 1 and (provider := getattr(reporter, "provider", None)):
        for track in selected_tracks:
            provider(str(track["number"]), services[0])
    apple_atmos = services == ["ext:apple-music"] and quality == "DOLBY_ATMOS"
    flac = quality in ("HI_RES_LOSSLESS", "LOSSLESS")
    client_services = (
        ["apple" if service == "ext:apple-music" else service for service in services]
        if flac or apple_atmos else services
    )
    tidal = services == ["ext:tidal-web"] and quality == "DOLBY_ATMOS"
    label = "TIDAL Atmos trace" if tidal else "FLAC trace" if flac else "Apple Atmos trace"
    trace_error = _tidal_trace_error if tidal else _apple_trace_error
    with _observe_apple_atmos(tmp_path, urls, apple_atmos or flac or tidal,
                             flac_quality=quality if flac else None, tidal=tidal, tidal_paths=tidal_paths) as trace:
        try:
            amazon = services == ["ext:amazon"] and quality == "DOLBY_ATMOS"
            if amazon:
                configure_mornye_env()
            client = contextlib.nullcontext() if amazon else await _open_mornye(
                output_dir=str(tmp_path),
                services=client_services,
                quality=quality,
                allow_fallback=allow_fallback,
                transcode_to=transcode_to,
                use_track_numbers=True,
                use_album_track_numbers=True,
                filename_format="{title}",
                dolby_to_ac3=False,
            )
        except Exception as exc:
            if trace:
                logger.info("%s stage=client_initialization failure=%s", label, trace_error(exc))
            raise
        if trace:
            logger.info("%s stage=client_initialized services=%s", label, client_services)

        progress_tracks = selected_tracks
        if len(urls) == len(selected_tracks):
            progress_tracks = [
                {**track, "references": [*(track.get("references") or ()), _atmos_track_reference(url)]}
                for track, url in zip(selected_tracks, urls)
            ]
        progress = contextlib.nullcontext() if amazon else _relay_mornye_progress(reporter, progress_tracks)
        with progress:
            async with client:
                reporter.log(log_label)
                if amazon:
                    from mornye import DownloadOptions, MornyeConfig
                    from mornye.application import DownloadService

                    options = DownloadOptions(
                        output_dir=str(tmp_path), services=services, quality=quality,
                        extension_quality={"amazon": "eac3"}, allow_fallback=False,
                        fallback_services=False, dolby_to_ac3=False, transcode_to=None,
                        filename_format="{title}", use_track_numbers=True,
                        use_album_track_numbers=True, create_playlist_subfolders=False,
                    )
                    req = DownloadRequest(sources=urls, config=MornyeConfig.from_legacy_options(options))
                    if os.environ.get(_AMAZON_TRACE_ENV) == "1":
                        from importlib.metadata import version

                        manifest = Path(os.environ["MORNYE_DATA_DIR"]) / "extensions/amazon/manifest.json"
                        extension = ""
                        with contextlib.suppress(OSError, ValueError, AttributeError):
                            extension = str(json.loads(manifest.read_text()).get("version", ""))
                        logger.info("Amazon Atmos trace runtime mornye=%s python=%s amazon=%s quality=%s "
                                    "retries=%s concurrency=%s request_fallback=false",
                                    version("mornye"), sys.version.split()[0],
                                    extension if re.fullmatch(r"[0-9A-Za-z.+-]{1,32}", extension) else "unknown",
                                    options.extension_quality["amazon"], options.track_max_retries,
                                    options.max_concurrent_downloads)
                    async with _amazon_native_progress(reporter, progress_tracks) as events:
                        with _observe_amazon_atmos(tmp_path, len(selected_tracks) == 1) as trace:
                            report = await _atmos_requests(DownloadService.from_legacy_options(options).download,
                                                           req, services[0], check_cancelled)
                    if report is not None:
                        report._proxi_amazon_events = events
                    if trace:
                        logger.info("Amazon Atmos trace native_outcomes=%s", json.dumps(events, sort_keys=True))
                else:
                    config = client.application_config()
                    if flac:
                        config.download.max_concurrent = min(download_limits.tracks(service) for service in services)
                    req = DownloadRequest(sources=urls, config=config)
                    if flac:
                        # Mornye 2.3.6 copies these legacy options into its scoped
                        # engine. Its finish signal keeps in-flight results and
                        # releases workers waiting on a newly opened circuit.
                        client._opts.finish_event = _FlacCircuitFinish(services[0], flac_alternatives)
                    with _observe_flac_circuit(reporter, flac):
                        if flac:
                            report = await client.download_request(req)
                        else:
                            report = await _atmos_requests(client.download_request, req, services[0], check_cancelled)
                    if trace:
                        logger.info("%s stage=report transferred=%s failures=%s", label,
                                    len(report.succeeded), [trace_error(f.reason) for f in report.failed])
    if check_cancelled is not None:
        check_cancelled()
    failures = getattr(report, "failed", []) if flac else []
    for failure in failures or []:
        source = getattr(failure, "provider", "") or ""
        if len(services) == 1:
            source = services[0]
        if source and re.fullmatch(r"(?:ext:)?[a-zA-Z0-9_-]+", source):
            provider_limits.observe(source, failure, reported=True)
    _log_mornye_report_details(
        report,
        services=services,
        quality=quality,
        allow_fallback=allow_fallback,
        urls=urls,
        reporter=reporter,
    )

    # Atmos associates and validates candidates separately from FLAC.
    if not flac:
        return report, []
    downloaded = _collect_audio_files(tmp_path)
    if report is not None:
        seen_paths = {p.resolve() for p in downloaded}
        for res in report.succeeded:
            if res.file_path:
                p = Path(res.file_path)
                if p.is_file() and p.resolve().is_relative_to(tmp_path.resolve()) and p.resolve() not in seen_paths:
                    downloaded.append(p)
                    seen_paths.add(p.resolve())

    return report, downloaded


def _trace_catalog_refs(urls):
    return [
        _atmos_track_reference(url) or intelligence.reference(url, "album") or "unrecognized"
        for url in urls
    ]


async def _resolve_tidal_tracks(candidate, tracks, individual_refs):
    stopped = threading.Event()
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(tidal_edition.resolve, candidate, tracks, individual_refs, stopped), timeout=12,
        )
    except Exception as exc:
        logger.debug("TIDAL: verifica edizione non riuscita (%s)", type(exc).__name__)
        return {}
    finally:
        stopped.set()


def _tidal_is_suspended():
    try:
        return any(row["provider"] == "ext:tidal-web" for row in suspended_sources("atmos")["sources"])
    except RuntimeError:
        # Without the optional diagnostic module Mornye still enforces the backoff.
        return False


def _tidal_failure(reason):
    error = _tidal_trace_error(reason)
    labels = {
        "bad_gateway": "servizio remoto non riuscito",
        "rate_limit": "limite temporaneo di richieste",
        "access_denied": "accesso negato",
        "quality_unavailable": "formato Atmos non disponibile",
        "invalid_manifest": "risposta manifest non valida",
        "catalog_check_failed": "identità TIDAL non verificata",
        "verification_required": "verifica richiesta",
        "suspended": "verifica sospesa",
        "timeout": "tempo di attesa esaurito",
    }
    message = labels.get(error["category"], "trasferimento Atmos non riuscito")
    return f"{message} (HTTP {error['http']})" if error["http"] else message


async def _amazon_atmos_sources(candidate, tracks, original, use_album_source):
    trace = {} if os.environ.get(_AMAZON_TRACE_ENV) == "1" else None
    started = perf_counter()
    selected = original
    stopped = threading.Event()
    try:
        evidence = candidate.get("atmos_evidence")
        if not evidence or all(str(url).startswith("https://music.amazon.") for url in original):
            if trace is not None:
                trace.update(reason="missing_identity" if not evidence else "already_native")
            return original
        if candidate["kind"] == "album" and not candidate.get("complete_tracklist"):
            if trace is not None:
                trace.update(reason="track_mismatch", detail="source_tracklist_incomplete")
            return original
        cached = candidate.get("_amazon_edition")
        if cached and time() - cached[0] < 600:
            edition = cached[1]
            if trace is not None:
                trace.update(origin="cache", reason="verified" if edition["complete"] else "track_mismatch",
                             matched=len(edition["tracks"]))
        else:
            try:
                snapshot = suspended_sources("atmos")
                if snapshot["blocked"] or any(s["provider"] == "ext:amazon" for s in snapshot["sources"]):
                    if trace is not None:
                        trace.update(reason="provider_suspended")
                    return original
                edition = await asyncio.wait_for(
                    asyncio.to_thread(amazon_edition.resolve, candidate, stopped, trace), timeout=12,
                )
            except Exception as exc:
                if trace is not None:
                    # Freeze diagnostics if a timed-out worker is still running.
                    trace = {**trace, "reason": "timeout" if isinstance(exc, TimeoutError) else "provider_error",
                             "error_type": type(exc).__name__}
                logger.debug("Amazon: verifica edizione non riuscita (%s)", type(exc).__name__)
                return original
            finally:
                stopped.set()
            if not edition:
                return original
            candidate["_amazon_edition"] = (time(), edition)
        if trace is not None:
            trace["asin"] = intelligence.reference(edition["album"], "album").rsplit(":", 1)[-1]
        if use_album_source and edition["complete"]:
            selected = [edition["album"]]
        elif not use_album_source and len(original) == len(tracks):
            selected = [edition["tracks"].get(track["number"], url) for track, url in zip(tracks, original)]
        return selected
    except asyncio.CancelledError:
        if trace is not None:
            trace = {**trace, "reason": "cancelled"}
        raise
    finally:
        if trace is not None:
            logger.info("Amazon Atmos trace resolver %s", json.dumps({
                **trace, "source": _trace_catalog_refs(original),
                "selected": _trace_catalog_refs(selected), "requested": len(tracks),
                "elapsed_ms": round((perf_counter() - started) * 1000),
            }, sort_keys=True))


def download_publication(destination, preview, tracks, check_storage=None):
    artist = _safe_filename(preview.get("artist") or "Unknown Artist", "Unknown Artist")
    album = _safe_filename(preview.get("album") or preview.get("title") or "Singles", "Singles")
    target = destination / "Artists" / artist / album
    publication = Publication(destination, check_storage)
    identities = {track["number"]: recording_identity(track, target.relative_to(destination)) for track in tracks}
    return publication, target, identities


class LocalPublicationError(RuntimeError):
    """The provider is done. Only local work can remedy this failure."""


def _atmos_workspace(job_id):
    return Path(os.environ.get("DASHBOARD_DATA", "/data/dashboard")) / ".atmos-recovery" / job_id


@contextlib.contextmanager
def _download_workspace(job_id):
    if not job_id:
        with tempfile.TemporaryDirectory(prefix="mornye_") as folder:
            yield Path(folder)
        return
    root = _atmos_workspace(job_id)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        yield root
    finally:
        if not (root / "validated.json").exists():
            shutil.rmtree(root, ignore_errors=True)


async def _publish_atmos_batch(verified, publication, target, identities, reporter, root, provider):
    # The per-job staging directory survives a restart. The volume's existing
    # publication journal remains the authority for committed files.
    manifest = root / "validated.json"
    files = {path: identities[n] for n, path in verified.items()}
    for n in verified:
        reporter.status(str(n), "Pubblicazione")

    @timed("atmos_publication")
    def commit():
        if not manifest.exists():
            record = {"provider": provider, "paths": {
                n: [str(path.relative_to(root)), publication_stamp(path)] for n, path in verified.items()}}
            write_journal(manifest, record)
        for retry in range(2):
            try:
                _publish_audio_files(list(files), target, getattr(reporter, "begin_publication", None),
                                     getattr(reporter, "check_cancelled", None), suffix=".m4a",
                                     publication=publication, identities=files)
                saved = publication.existing({n: identities[n] for n in verified}, ".m4a", target)
                if saved.keys() != verified.keys():
                    raise LocalPublicationError("Ricevute di pubblicazione incomplete")
                manifest.unlink()
                return saved
            except OSError:
                if retry:
                    raise

    task = asyncio.create_task(asyncio.to_thread(commit))
    try:
        saved = await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise
    except Exception as exc:
        # Propagate storage guards without reclassifying them as provider errors.
        if check := getattr(reporter, "check_cancelled", None):
            check()
        logger.warning("Atmos provider=%s pubblicazione locale sospesa tracce=%s errore=%s",
                       provider, sorted(verified), type(exc).__name__)
        raise LocalPublicationError("Pubblicazione locale sospesa") from exc
    finally:
        if end := getattr(reporter, "end_publication", None):
            end()
    if note := getattr(reporter, "note_published", None):
        note(saved)
    for n in saved:
        title = re.sub(r"^\d+[. _-]+", "", verified[n].stem)
        reporter.finish(str(n), True, f"Completata: {title}")
    return saved


async def _publish_flac_batch(verified, publication, target, identities, reporter):
    batch_identities = {number: identities[number] for number in sorted(verified)}
    paths = {verified[number]: identity for number, identity in batch_identities.items()}
    for number in batch_identities:
        reporter.status(str(number), "Pubblicazione")

    def commit():
        _publish_audio_files(
            list(paths), target, getattr(reporter, "begin_publication", None),
            getattr(reporter, "check_cancelled", None),
            suffix=".flac", publication=publication, identities=paths,
        )
        return publication.existing(batch_identities, ".flac", target)

    def record(published):
        if note := getattr(reporter, "note_published", None):
            note(published)
        for number in published:
            reporter.finish(str(number), True, "File pubblicato")

    task = asyncio.create_task(asyncio.to_thread(commit))
    try:
        published = await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        if not task.cancelled() and task.exception() is None:
            record(task.result())
        raise
    finally:
        if end := getattr(reporter, "end_publication", None):
            end()
    record(published)
    if published.keys() != verified.keys():
        raise RuntimeError("Ricevute di pubblicazione FLAC incomplete")
    return published


async def download_mornye(
    candidate: dict[str, Any],
    selected_numbers: list[int],
    destination: Path,
    audio_format: str,
    reporter: Any,
    *,
    individual_only: bool = False,
    flac_providers: list[str] | None = None,
) -> list[str]:
    """Download selected tracks via AsyncMornye.download_request and move to /music/Artists/<Artist>/<Album>/."""
    _ensure_valid_registry_settings()
    preview = candidate["preview"]
    item = candidate["item"]
    kind = candidate["kind"]
    fmt = "atmos" if audio_format == "atmos" else "flac"

    quality = "DOLBY_ATMOS" if fmt == "atmos" else "HI_RES_LOSSLESS"

    source_tracks = download_tracks(candidate)
    selected_set = set(selected_numbers)
    selected_tracks = [
        tr for tr in source_tracks if tr["number"] in selected_set
    ]
    if not selected_tracks:
        raise RuntimeError("Nessuna traccia selezionata per il download.")

    edition = candidate.get("album_edition") if kind == "album" else None
    suffix = ".m4a" if fmt == "atmos" else ".flac"
    index = getattr(reporter, "album_index", None)
    if isinstance(index, intelligence.LibraryIndex):
        edition = await asyncio.to_thread(canonical_edition, index, candidate)
    publication_preview = {**preview, **edition.get("path", {})} if edition else preview
    publication, target_dir, identities = download_publication(
        destination, publication_preview, selected_tracks, getattr(reporter, "check_storage", None),
    )
    job_id = getattr(reporter, "atmos_job_id", None) if fmt == "atmos" else None
    if not isinstance(job_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", job_id):
        job_id = None
    resume = getattr(reporter, "resume_provider", None)
    if job_id and (manifest := _atmos_workspace(job_id) / "validated.json").exists():
        record = json.loads(manifest.read_text())
        recovered = {}
        workspace = manifest.parent.resolve()
        for key, (relative, stamp) in record["paths"].items():
            relative = Path(relative)
            path = workspace / relative
            if (int(key) not in identities or relative.is_absolute() or ".." in relative.parts
                    or not file_stamp_matches(path, stamp)):
                raise LocalPublicationError("Recupero locale non associabile al job")
            recovered[int(key)] = path
        await _publish_atmos_batch(recovered, publication, target_dir, identities, reporter,
                                   manifest.parent, record["provider"])
        resume = record["provider"]
        shutil.rmtree(manifest.parent, ignore_errors=True)
    already = await asyncio.to_thread(publication.existing, identities, suffix, target_dir)
    note_published = getattr(reporter, "note_published", None)
    if note_published and already:
        note_published(already)
    for number in already:
        reporter.finish(str(number), True, "File già pubblicato")
    if already:
        selected_tracks = [tr for tr in selected_tracks if tr["number"] not in already]
        selected_set = {tr["number"] for tr in selected_tracks}
        if not selected_tracks:
            return list(dict.fromkeys(map(str, already.values())))
        individual_only = True

    for tr in selected_tracks:
        key = str(tr["number"])
        reporter.start(key, f"{tr['number']:02d}. {tr['title']}")
        reporter.status(key, "In attesa")

    album_url = str(
        item.get("album_url") or item.get("external_url") or item.get("url") or ""
    ).strip()
    download_all_album = (
        kind == "album"
        and not individual_only
        and len(selected_tracks) == len(preview["tracks"])
        and bool(album_url)
    )
    if individual_only or (fmt == "flac" and kind == "album" and not download_all_album):
        individual_sources = (atmos_individual_sources(source_tracks) if fmt == "atmos"
                              else flac_individual_sources(source_tracks))
        if any(tr["number"] not in individual_sources for tr in selected_tracks):
            if fmt != "flac" or kind != "album" or not album_url:
                raise RuntimeError("Servono riferimenti individuali univoci per i brani mancanti.")
            urls = [album_url]
        else:
            urls = [individual_sources[tr["number"]] for tr in selected_tracks]
    elif download_all_album:
        urls = [album_url]
    else:
        urls = [
            str(tr.get("external_url") or tr.get("url") or item.get("external_url") or item.get("url") or "").strip()
            for tr in selected_tracks
        ]
        if (fmt == "atmos" or individual_only) and (not all(urls) or len(set(urls)) != len(selected_tracks)):
            raise RuntimeError("Servono URL distinti per tutte le tracce selezionate.")
        urls = [url for url in urls if url]

    if not urls:
        for tr in selected_tracks:
            reporter.finish(str(tr["number"]), False, f"URL mancante per {tr['title']}")
        raise RuntimeError("Nessun URL valido disponibile per il download Mornye.")

    apple_it_cache = {}
    source_by_number = {tr["number"]: tr for tr in selected_tracks}
    with _download_workspace(job_id) as tmp_path:
        if fmt == "atmos":
            album_tracks = [
                {**tr, "album": preview.get("album") or preview.get("title"),
                 **(edition["tracks"].get(tr["number"], {}) if edition else {})}
                for tr in source_tracks
            ]
            pending = {tr["number"] for tr in selected_tracks}
            track_sources = atmos_individual_sources(album_tracks)
            failures = []
            attempts = []
            published = {}
            paused_providers = {}
            paused_scopes = {}
            wait_for_apple = False
            apple_album_id = ""
            last_missing = None
            start = (ATMOS_SERVICES.index(resume) if resume in ATMOS_SERVICES
                     and not (resume == "ext:apple-music" and getattr(reporter, "automatic_resume", False) is True)
                     else 0)
            providers = ATMOS_SERVICES[start:]
            storefront_retried = set()
            apple_it_pending = set()
            apple_it_attempted = set()
            plan = [(provider, None, "") for provider in providers]
            for attempt_index, (provider, only_number, storefront_url) in enumerate(plan):
                if not pending:
                    break
                if only_number is not None and only_number not in pending:
                    continue
                scope = _signed_session_scope(provider)
                tidal = provider == "ext:tidal-web"
                apple = provider == "ext:apple-music"
                outcome = {"provider": provider, "issues": [], "confirmed": False}
                snapshot = suspended_sources("atmos")
                if snapshot.get("global_until"):
                    raise VerificationPaused("Sospensione globale", providers, "rate_limited")
                if (snapshot.get("installed") or snapshot.get("installation_known")) and provider not in snapshot["installed"]:
                    if not tidal:
                        reason = f"{provider}: estensione non installata"
                        failures.append(reason)
                        outcome["issues"].append({"code": "not_installed", "http": None})
                        attempts.append(outcome)
                        reporter.log(reason)
                        logger.warning("Atmos job=%s %s", job_id, reason)
                    continue
                if (any(row["provider"] == provider for row in snapshot["sources"])
                        or scope in paused_scopes or (tidal and _tidal_is_suspended())):
                    paused_providers[provider] = snapshot.get("reasons", {}).get(
                        provider, paused_scopes.get(scope, "suspended"))
                    if apple and kind == "album" and (published or already) and any(
                        row["provider"] == provider and row["until"] for row in snapshot["sources"]
                    ):
                        wait_for_apple = True
                        break
                    continue
                if storefront_url:
                    if only_number in apple_it_attempted:
                        reporter.log("Apple Music: nuovo tentativo dal catalogo italiano")
                    else:
                        reporter.log("Apple Music: nuovo tentativo nello storefront alternativo")
                elif only_number is not None:
                    reporter.log(f"{provider}: richiesta individuale della traccia {only_number}")
                elif last_missing is not None:
                    reporter.log(f"Fallback su {provider}: {last_missing}")
                    logger.info("Atmos job=%s fallback=%s motivi=%s", job_id, provider, last_missing)
                if observe := getattr(reporter, "select_atmos_provider", None):
                    observe(provider)
                attempts.append(outcome)
                report = None
                reported_failures = []
                request_error = None
                rejected = {}
                label = "eac3" if provider == "ext:amazon" else quality
                attempt = Path(tempfile.mkdtemp(prefix=provider.removeprefix("ext:") + "-", dir=tmp_path))
                tidal_tracks, tidal_paths = {}, {}
                resolved_traits = {}
                apple_unresolved = set()
                try:
                    attempt_tracks = selected_tracks
                    sources = list(urls)
                    use_album_source = download_all_album and not published
                    if only_number is not None:
                        attempt_tracks = [tr for tr in selected_tracks if tr["number"] == only_number]
                        sources = [storefront_url or track_sources[only_number]]
                        use_album_source = False
                    elif apple and kind == "album" and album_url and (published or already):
                        attempt_tracks = [tr for tr in selected_tracks if tr["number"] in pending]
                        sources = [album_url]
                        use_album_source = True
                    elif published:
                        attempt_tracks = [
                            tr for tr in selected_tracks
                            if tr["number"] in pending and tr["number"] in track_sources
                        ]
                        if not attempt_tracks:
                            raise ValueError("Nessun riferimento individuale univoco per le tracce mancanti")
                        sources = [track_sources[tr["number"]] for tr in attempt_tracks]
                    if provider == "ext:amazon" and os.environ.get(_AMAZON_TRACE_ENV) == "1":
                        logger.info("Amazon Atmos trace input %s", json.dumps({
                            "origin": "native",
                            "sources": _trace_catalog_refs(sources),
                            "tracks": [{k: t[k] for k in ("number", "title", "isrc", "duration_ms") if k in t}
                                       for t in attempt_tracks],
                        }, ensure_ascii=False))
                    if storefront_url:
                        sources = [storefront_url]
                        use_album_source = _apple_url_entity(storefront_url)["type"] == "album"
                        attempt_tracks = [tr for tr in selected_tracks if tr["number"] in pending
                                          and (only_number is None or tr["number"] == only_number)]
                    if apple:
                        if only_number is not None and apple_album_id and not storefront_url:
                            album_track = next(tr for tr in album_tracks if tr["number"] == only_number)
                            try:
                                row = await asyncio.wait_for(asyncio.to_thread(
                                    _resolve_apple_retry_sync, apple_album_id, album_track,
                                ), timeout=12)
                            except Exception as exc:
                                provider_limits.observe(provider, exc, reported=True)
                                row = None
                            if row:
                                sources = [_apple_native_url(row, "track")]
                                resolved_traits[sources[0]] = _apple_atmos_traits(row)
                                _log_apple_resolution(sources[0], "individual_retry", row)
                        for i, url in enumerate(sources):
                            entity_kind = "album" if use_album_source else "track"
                            if not _apple_native_url({"id": _extract_numeric_apple_id(
                                    _atmos_track_reference(url) if entity_kind == "track" else intelligence.reference(url, "album")),
                                    "url": url}, entity_kind):
                                meta = preview if use_album_source else attempt_tracks[i]
                                resolved = await _resolve_apple_music_url(
                                    meta.get("title", ""), meta.get("artist") or preview.get("artist", ""),
                                    entity_kind,
                                    album=preview.get("album", ""), isrc=meta.get("isrc", ""),
                                    duration_ms=meta.get("duration_ms") or 0,
                                    metadata={**{key: meta[key] for key in
                                                  ("explicit", "version", "number", "track_number", "disc_number")
                                                  if key in meta},
                                              "album_artist": meta.get("album_artist") or preview.get("artist")},
                                    apple_album_url=album_url, allow_album_it=False,
                                )
                                if resolved and (use_album_source or not (published or individual_only or only_number is not None)
                                                 or _atmos_track_reference(resolved)):
                                    sources[i] = resolved
                                elif use_album_source:
                                    apple_unresolved.update(tr["number"] for tr in attempt_tracks)
                                else:
                                    apple_unresolved.add(attempt_tracks[i]["number"])
                    if not use_album_source and (published or individual_only or only_number is not None):
                        refs = [_atmos_track_reference(url) for url in sources]
                        if len(set(refs)) != len(refs):
                            sources = [track_sources[tr["number"]] for tr in attempt_tracks]
                    if tidal and candidate.get("atmos_evidence") and all(
                        tr["number"] in track_sources for tr in attempt_tracks
                    ):
                        tidal_tracks = await _resolve_tidal_tracks(candidate, attempt_tracks, track_sources)
                        if _tidal_is_suspended():
                            raise VerificationPaused("TIDAL: gateway sospeso", [provider], "suspended")
                        if tidal_tracks and _AMAZON_TRACE_LOCK.locked():
                            # A concurrent observer owns the shared logger.
                            # Keep the original route when the ID cannot be observed.
                            tidal_tracks = {}
                        if tidal_tracks:
                            replacements = [
                                tidal_edition.track_url(tidal_tracks[tr["number"]][0])
                                if tr["number"] in tidal_tracks else track_sources[tr["number"]]
                                for tr in attempt_tracks
                            ]
                            if len(set(map(_atmos_track_reference, replacements))) == len(replacements):
                                sources = replacements
                            else:
                                tidal_tracks = {}
                    if apple and use_album_source:
                        album_ref = intelligence.reference(sources[0], "album")
                        apple_album_id = album_ref.rsplit(":", 1)[-1] if album_ref.startswith("apple:album:") else ""
                    if apple and provider_limits.until(provider):
                        raise VerificationPaused("Sospensione Apple dopo la risoluzione", [provider], "rate_limited")
                    report, _ = await _run_mornye_download_request(
                        **({"tidal_paths": tidal_paths} if tidal_tracks else {}),
                        urls=sources, tmp_path=attempt, services=[provider], quality=quality,
                        allow_fallback=False, transcode_to=None, selected_tracks=attempt_tracks,
                        reporter=reporter, log_label=f"{provider}: richiesta {label}",
                    )
                    reported_failures = getattr(report, "failed", None) or []
                    for failure in reported_failures:
                        issue = atmos_outcomes.classify(failure.reason)
                        if issue not in outcome["issues"]:
                            outcome["issues"].append(issue)
                    if not use_album_source and len(attempt_tracks) == len(sources) == len(reported_failures) == 1:
                        source_ref = _atmos_track_reference(sources[0])
                        failure_ref = _atmos_track_reference(getattr(reported_failures[0], "source", None) or "")
                        native_catalog = {"ext:amazon": "amazon", "ext:apple-music": "apple", "ext:tidal-web": "tidal"}
                        outcome["confirmed"] = (
                            source_ref.startswith(f"{native_catalog[provider]}:track:")
                            and source_ref == failure_ref
                            and atmos_outcomes.classify(reported_failures[0].reason)["code"] == "confirmed_unavailable"
                            and not getattr(report, "succeeded", None) and not getattr(report, "skipped", None)
                        )
                except VerificationPaused as exc:
                    outcome["issues"].append({"code": exc.reason, "http": None})
                except Exception as exc:
                    if check := getattr(reporter, "check_cancelled", None):
                        check()
                    if isinstance(exc, OSError) and not isinstance(exc, (TimeoutError, ConnectionError)):
                        raise
                    provider_limits.observe(provider, exc, reported=True)
                    request_error = exc
                    outcome["issues"].append(atmos_outcomes.classify(exc))

                results = [("success", row) for row in (getattr(report, "succeeded", None) or [])]
                results.extend(("failure", row) for row in reported_failures)
                logger.info("Atmos delivery %s", json.dumps({
                    "job": job_id, "provider": provider, "request_kind": "album" if use_album_source else "track",
                    "references": _trace_catalog_refs(sources), "apple_album_id": apple_album_id if apple else "",
                    "apple_entities": [entity for url in sources if (entity := _apple_url_entity(url))],
                    "requested_numbers": [track["number"] for track in attempt_tracks],
                    "resolved_traits": [{"ref": _trace_catalog_refs([url])[0], **traits}
                                        for url, traits in resolved_traits.items()],
                    "results": [{"result": status, "refs": _trace_catalog_refs([getattr(row, "source", "") or ""]),
                                 "traits": _apple_atmos_traits(getattr(row, "track", None)),
                                 **(atmos_outcomes.classify(row.reason) if status == "failure" else {}),
                                 **({"provider_code": _apple_trace_error(row.reason)["category"]}
                                    if apple and status == "failure" else {})}
                                for status, row in results],
                    "issues": outcome["issues"],
                }, ensure_ascii=False))
                matched = _match_atmos_successes(
                    report, attempt, album_tracks,
                    {tr["number"] for tr in attempt_tracks} & pending, kind, reporter,
                    tidal_tracks=tidal_tracks, tidal_paths=tidal_paths,
                    strict_single=tidal and bool(candidate.get("atmos_evidence")),
                    album_scan=True, rejected=rejected,
                )
                for tr in matched.values():
                    reporter.status(str(tr["number"]), "Finalizzazione e validazione")
                if (not (apple and use_album_source and len(pending) < len(album_tracks))
                        and len(matched) < len(getattr(report, "succeeded", None) or [])):
                    outcome["issues"].append({"code": "resolution", "http": None})
                verified = await _finalize_atmos_files(edition, matched, provider, reporter, issues=outcome["issues"], rejected=rejected)
                if provider == "ext:apple-music" and os.environ.get("PROXI_APPLE_ATMOS_TRACE") == "1":
                    logger.info("Apple Atmos trace stage=validation matched=%s joc_validated=%s",
                                len(matched), len(verified))
                if provider == "ext:tidal-web" and os.environ.get(_TIDAL_TRACE_ENV) == "1":
                    logger.info("TIDAL Atmos trace stage=validation matched=%s joc_validated=%s",
                                len(matched), len(verified))
                # No provider exception handler around the local commit.
                if verified:
                    published.update(await _publish_atmos_batch(
                        verified, publication, target_dir, identities, reporter, tmp_path, provider))
                    pending.difference_update(published)
                native_events = getattr(report, "_proxi_amazon_events", {})
                individual = {int(key): [value["issue"]] for key, value in native_events.items() if "issue" in value}
                for issues in individual.values():
                    for issue in issues:
                        if issue not in outcome["issues"]:
                            outcome["issues"].append(issue)
                codes = {issue["code"] for issue in outcome["issues"]}
                reason = ",".join(sorted(codes)) or "nessun_file_associato"
                by_ref = {_atmos_track_reference(track_sources[n]): n for n in pending if n in track_sources}
                if not use_album_source:
                    by_ref.update({_atmos_track_reference(url): tr["number"] for url, tr in zip(sources, attempt_tracks)})
                for failure in reported_failures:
                    ref = _atmos_track_reference(getattr(failure, "source", "") or "")
                    number = by_ref.get(ref) if ref else None
                    if number is None and (metadata := getattr(failure, "track", None)) is not None:
                        isrc = intelligence.describe(_ownership_track_metadata(metadata))["isrc"]
                        matches = [t["number"] for t in attempt_tracks
                                   if isrc and intelligence.describe(t)["isrc"] == isrc]
                        if len(matches) == 1:
                            number = matches[0]
                    if number is None and not ref and not use_album_source and len(attempt_tracks) == len(reported_failures) == 1:
                        number = attempt_tracks[0]["number"]
                    if number is not None and not native_events.get(str(number), {}).get("issue"):
                        individual.setdefault(number, []).append(atmos_outcomes.classify(failure.reason))
                if outcome["confirmed"]:
                    individual[attempt_tracks[0]["number"]] = [{"code": "confirmed_unavailable", "http": None}]
                missing = {n: rejected.get(n) or ",".join(i["code"] for i in individual.get(n, []))
                           or ((last_missing or {}).get(n) if only_number is not None and n != only_number else None)
                           or "unknown" for n in sorted(pending)}
                last_missing = missing
                requested = sorted(t["number"] for t in (album_tracks if use_album_source else attempt_tracks))
                transfers = getattr(reporter, "native_transfers", None)
                confirmed = {int(key) for key in transfers} if isinstance(transfers, set) else set()
                confirmed.update(int(key) for key, event in native_events.items() if event["transferred"])
                confirmed.update(t["number"] for t in matched.values())
                outcome["tracks"] = {
                    n: {"code": missing[n] if n in missing else "published",
                        "issues": individual.get(n, []), "transferred": n in confirmed}
                    for n in sorted(t["number"] for t in attempt_tracks)
                }
                summary = (f"{provider} richieste={requested} trasferimenti_segnalati={sorted(confirmed)} "
                           f"successi_nativi={len(getattr(report, 'succeeded', []) or [])} "
                           f"identificate={sorted(t['number'] for t in matched.values())} "
                           f"validate={sorted(verified)} pubblicate={sorted(published)} "
                           f"presenti={sorted(already)} mancanti={missing}")
                reporter.log(summary)
                logger.info("Atmos job=%s %s", job_id, summary)
                if not pending:
                    break
                if "local_io" in codes:
                    raise RuntimeError("Errore locale di finalizzazione Atmos")
                detail = reason
                if tidal and reported_failures:
                    detail = _tidal_failure(reported_failures[0].reason)
                elif reported_failures and reported_failures[0].reason == "download_failed":
                    detail = "apple: download_failed" if provider == "ext:apple-music" else "download_failed"
                failures.append(f"{provider}: {detail}")
                paused = getattr(reporter, "mornye_verification_paused", None)
                snapshot = suspended_sources("atmos")
                deadline = next((row["until"] for row in snapshot["sources"] if row["provider"] == provider), None)
                if deadline or (scope and paused and paused(scope[0])):
                    cause = snapshot.get("reasons", {}).get(provider) or next(
                        (c for c in ("temporary_gateway", "rate_limited", "verification") if c in codes), "suspended")
                    paused_providers[provider] = cause
                    if scope and ((paused and paused(scope[0])) or
                                  snapshot.get("scopes", {}).get(provider) == "gateway"):
                        paused_scopes[scope] = cause
                    logger.info("Atmos job=%s provider=%s pausa_provider=%s in_attesa=%s",
                                job_id, provider, cause, sorted(pending))
                    if apple and deadline and kind == "album" and (published or already):
                        wait_for_apple = True
                        break
                elif apple and not storefront_url and not verified and len(sources) == 1 and (alternate := _apple_storefront_retry(
                        sources[0], [request_error, *(failure.reason for failure in reported_failures
                                                     if not getattr(failure, "source", None)
                                                     or _apple_url_entity(failure.source) == _apple_url_entity(sources[0]))],
                        storefront_retried)):
                    plan.insert(attempt_index + 1, (provider, only_number, alternate))
                elif only_number is None and kind == "album" and (use_album_source or len(attempt_tracks) > 1) and (
                        confirmed or individual or getattr(report, "succeeded", None)
                        or (apple and use_album_source and any(
                            atmos_outcomes.classify(failure.reason)["code"] == "delivery_failed"
                            for failure in reported_failures))):
                    # A batch receipt may omit a track or report a file that cannot be
                    # associated. Try each unresolved native reference once in isolation.
                    retry = [(provider, tr["number"], "") for tr in attempt_tracks
                             if tr["number"] in pending and tr["number"] in track_sources
                             and (missing[tr["number"]] in {"unknown", "identity", "ambiguous_identity", "delivery_failed"}
                                  or (tr["number"] in confirmed and tr["number"] not in rejected))]
                    plan[attempt_index + 1:attempt_index + 1] = retry
                if apple and not deadline and provider not in paused_providers:
                    if not storefront_url:
                        catalog_failed = "resolution" in codes or any(
                            _apple_catalog_miss(reason)
                            or _apple_trace_error(reason)["category"] == "catalog_check_failed"
                            for reason in (request_error, *(failure.reason for failure in reported_failures))
                        )
                        if catalog_failed:
                            apple_it_pending.update(apple_unresolved & pending)
                        apple_it_pending.difference_update(
                            tr["number"] for tr in attempt_tracks if tr["number"] not in apple_unresolved
                        )
                    if not any(provider == next_provider for next_provider, _, _ in plan[attempt_index + 1:]):
                        for tr in album_tracks:
                            number = tr["number"]
                            if number not in (apple_it_pending & pending) or number in apple_it_attempted:
                                continue
                            apple_it_attempted.add(number)
                            original = source_by_number[number]
                            resolved = await _resolve_apple_it_url(
                                original["title"], original.get("artist") or preview["artist"], "track",
                                original.get("album") or preview.get("album") or preview["title"],
                                original.get("isrc", ""),
                                {**original, "album_artist": original.get("album_artist") or preview["artist"]},
                                apple_it_cache,
                            )
                            if resolved:
                                plan.append((provider, number, resolved))
            note_outcome = getattr(reporter, "note_atmos_outcome", None)
            if note_outcome is not None and (pending or attempts):
                note_outcome(atmos_outcomes.aggregate(attempts, ATMOS_SERVICES, single=len(selected_numbers) == 1))
            if pending and suspended_sources("atmos").get("global_until"):
                raise VerificationPaused("Sospensione globale", providers, "rate_limited")
            if pending and paused_providers:
                detail = "; ".join(failures)
                waiting = ["ext:apple-music"] if wait_for_apple else list(paused_providers)
                raise VerificationPaused(f"Tracce sospese: {sorted(pending)}. {detail}".rstrip(), waiting,
                                         paused_providers[waiting[0]])
            if not published and not already:
                failure_reasons = "; ".join(failures)
                for tr in selected_tracks:
                    reporter.finish(str(tr["number"]), False, failure_reasons)
                raise RuntimeError(failure_reasons)
            for number in sorted(pending):
                reporter.finish(str(number), False, f"File non pubblicato: {number}")
            return list(dict.fromkeys(str(path) for n in selected_numbers
                                      if (path := published.get(n) or already.get(n))))

        else:
            ordered = flac_provider_order(flac_providers)
            saved_files = {}
            unassociated = []
            pending = set(selected_set)
            diagnostics = []
            all_tracks = [
                {"album": preview.get("album") or preview["title"], **tr,
                 **(edition["tracks"].get(tr["number"], {}) if edition else {})}
                for tr in source_tracks
            ]
            references = flac_individual_sources(source_tracks)
            saw_files = False
            # Exhaust the requested tier across the available providers before
            # asking for Lossless, even when the first tier produced no files.
            hires_check_incomplete = False
            storefront_retried = set()
            it_pending = set()
            tiers = [
                (tier, provider, None, {}, False)
                for tier in (quality, "LOSSLESS")
                for provider in ordered if tier != quality or provider != "ext:deezer"
            ]
            if "ext:apple-music" in ordered:
                tiers.extend((tier, "ext:apple-music", None, {}, True) for tier in (quality, "LOSSLESS"))
            lossless_announced = False
            for tier_index, (tier, provider, apple_retry, overrides, album_it) in enumerate(tiers):
                if not pending:
                    break
                if album_it:
                    if not (it_pending & pending):
                        continue
                    apple_retry = it_pending & pending
                snapshot = suspended_sources("flac", ordered)
                if pause := _shared_flac_verification_pause(provider, ordered, snapshot):
                    raise pause
                suspended = {row["provider"] for row in snapshot["sources"]}
                if provider in suspended:
                    hires_check_incomplete |= tier == quality
                    continue
                services = [provider]
                wanted = [tr for tr in selected_tracks if tr["number"] in pending]
                sources = urls
                if pending != selected_set:
                    # An album source covers every missing recording if even
                    # one has no unique track URL. Submit it once, and only
                    # associate/validate results against pending below.
                    sources = ([references[tr["number"]] for tr in wanted]
                               if all(tr["number"] in references for tr in wanted) else [album_url])
                if apple_retry is not None:
                    corrected = []
                    album_override = overrides.get(None)
                    for track in all_tracks:
                        if track["number"] not in (pending & apple_retry):
                            continue
                        if album_it:
                            original = source_by_number[track["number"]]
                            ref = await _resolve_apple_it_url(
                                original["title"], original.get("artist") or preview["artist"], "track",
                                original.get("album") or preview.get("album") or preview["title"],
                                original.get("isrc", ""),
                                {**original, "album_artist": original.get("album_artist") or preview["artist"]},
                                apple_it_cache,
                            )
                        else:
                            ref = album_override or overrides.get(track["number"]) or await _resolve_apple_music_url(
                                track["title"], track.get("artist") or preview["artist"], "track",
                                album=track["album"], isrc=track.get("isrc", ""),
                                duration_ms=intelligence.describe(track)["duration"],
                                metadata={**track, "album_artist": preview["artist"]},
                                quality=tier, apple_album_url=album_url, allow_album_it=False,
                            )
                            if ref:
                                it_pending.discard(track["number"])
                            else:
                                it_pending.add(track["number"])
                        if ref and ref != references.get(track["number"]):
                            corrected.append((track, ref))
                    if not corrected:
                        continue
                    wanted, sources = map(list, zip(*corrected))
                    if album_override:
                        sources = [album_override]
                if not sources or not all(sources):
                    continue
                remaining_providers = [
                    other for later_tier, other, retry, _, it in tiers[tier_index + 1:]
                    if later_tier == tier and other != provider and retry is None and not it
                    and other not in suspended
                    and (not snapshot.get("installation_known") or other in snapshot["installed"])
                ]
                ceiling_requests = {}
                if (tier == quality and apple_retry is None
                        and _EXPLICIT_FLAC_CEILINGS.keys() & {provider, *remaining_providers}):
                    ceiling_requests = _flac_ceiling_requests(wanted, sources)
                if ceiling_requests:
                    keys = {service: {(service, *identity) for identity in ceiling_requests.values()}
                            for service in {provider, *remaining_providers} & _EXPLICIT_FLAC_CEILINGS.keys()}
                    cached = await asyncio.to_thread(provider_limits.hires_ceilings, set().union(*keys.values()))
                    if provider in keys and keys[provider] <= cached:
                        continue
                    remaining_providers = [other for other in remaining_providers
                                           if other not in keys or not keys[other] <= cached]
                if tier == "LOSSLESS" and apple_retry is None and not lossless_announced:
                    lossless_announced = True
                    reason = ("Verifica Hi-Res incompleta per errori o sospensioni."
                              if hires_check_incomplete else "Nessun file Hi-Res valido ottenuto per queste tracce.")
                    reporter.log(f"Passaggio a Lossless per {len(wanted)} tracce mancanti. {reason}")
                attempt = tmp_path / f"{tier}-{tier_index}"
                attempt.mkdir()
                # Run Apple corrections after the regular providers of this
                # tier, as when Mornye handled their fallback in one request.
                retry_index = next((i for i in range(tier_index + 1, len(tiers))
                                    if tiers[i][0] != tier or tiers[i][-1]), len(tiers))

                try:
                    report, files = await _run_mornye_download_request(
                        urls=sources, tmp_path=attempt, services=services, quality=tier,
                        allow_fallback=False, transcode_to=None, selected_tracks=wanted,
                        reporter=reporter, log_label=f"Download FLAC {tier}: {preview['title']}",
                        flac_alternatives=tuple(remaining_providers),
                    )
                except Exception as exc:
                    check = getattr(reporter, "check_cancelled", None)
                    if check is not None:
                        check()
                    provider_limits.observe(provider, exc, reported=True)
                    if pause := _shared_flac_verification_pause(provider, ordered, suspended_sources("flac", ordered)):
                        raise pause from None
                    diagnostics.append(str(exc))
                    hires_check_incomplete = True
                    apple_error = provider == "ext:apple-music"
                    alternate = (_apple_storefront_retry(sources[0], [exc], storefront_retried)
                                 if not album_it and apple_error and len(sources) == 1 else "")
                    if alternate:
                        entity = _apple_url_entity(alternate)
                        key = None if entity["type"] == "album" else wanted[0]["number"]
                        tiers.insert(retry_index, (tier, provider, {tr["number"] for tr in wanted}, {key: alternate}, False))
                    elif apple_retry is None and apple_error and _apple_catalog_miss(exc):
                        tiers.insert(retry_index, (tier, provider, {tr["number"] for tr in wanted}, {}, False))
                    elif apple_retry is None and apple_error and _apple_trace_error(exc)["category"] == "catalog_check_failed":
                        it_pending.update(tr["number"] for tr in wanted)
                    continue
                diagnostics.append(_format_mornye_failures(report, ""))
                pause = _shared_flac_verification_pause(provider, ordered, suspended_sources("flac", ordered))
                if ceiling_requests and not pause:
                    evidence = _flac_ceiling_evidence(report, ceiling_requests, services)
                    if evidence:
                        await asyncio.to_thread(provider_limits.save_hires_ceilings, evidence)
                if tier == quality:
                    hires_check_incomplete |= any(
                        not re.fullmatch(r"quality_unavailable|track not available|no enabled provider offers.*",
                                         str(getattr(failure, "reason", "")), re.I)
                        for failure in getattr(report, "failed", []) or []
                    ) or any(provider_limits.until(service) for service in services)
                verified = {}
                if files:
                    saw_files = True
                    recovered = getattr(reporter, "mornye_transfer_recovered", None)
                    if recovered is not None:
                        recovered()
                    for tr in wanted:
                        reporter.status(str(tr["number"]), "Finalizzazione e validazione")
                    args = (files, attempt, all_tracks, pending, edition, reporter, tier)
                    if kind == "track":
                        direct = _flac_single_result_path(report, sources, files, attempt)
                    else:
                        direct = _flac_report_tracks(report, files, attempt, all_tracks)
                    uncertain = []
                    verified = await _await_flac_finalization(*args, direct, uncertain, tier == "LOSSLESS")
                    unassociated.extend(uncertain)
                    note_provider = getattr(reporter, "provider", None)
                    reported_providers = {
                        Path(result.file_path).resolve(): getattr(result, "provider", None)
                        for result in (getattr(report, "succeeded", None) or ())
                        if getattr(result, "file_path", None)
                    } if note_provider else {}
                    for number, path in verified.items():
                        if note_provider and (native_provider := reported_providers.get(path.resolve())):
                            note_provider(str(number), native_provider)
                    if verified:
                        published = await _publish_flac_batch(
                            verified, publication, target_dir, identities, reporter,
                        )
                        saved_files.update(published)
                        pending.difference_update(published)
                if not pending:
                    break
                if pause:
                    raise pause
                if not album_it and "ext:apple-music" in services:
                    failed = getattr(report, "failed", None) or []
                    by_source = ({_atmos_track_reference(url): tr["number"] for tr, url in zip(wanted, sources)}
                                 if len(wanted) == len(sources) else {})
                    alternatives = {}
                    album_alternative = ""
                    unresolved = set()
                    for failure in failed:
                        source = getattr(failure, "source", "") or ""
                        reason = getattr(failure, "reason", "") or ""
                        if not reason:
                            continue
                        if not source and len(sources) == 1:
                            source = sources[0]
                        number = by_source.get(_atmos_track_reference(source))
                        entity = _apple_url_entity(source)
                        if (not verified and len(sources) == 1 and entity
                                and entity["type"] == "album" and _apple_url_entity(sources[0]) == entity):
                            alternative = _apple_storefront_retry(source, [reason], storefront_retried)
                            if alternative:
                                album_alternative = alternative
                                continue
                        if number in pending:
                            alternative = _apple_storefront_retry(source, [reason], storefront_retried)
                            if alternative:
                                alternatives[number] = alternative
                                continue
                        if apple_retry is None and _apple_catalog_miss(reason):
                            unresolved.update({number} if number is not None else (tr["number"] for tr in wanted))
                        elif apple_retry is None and _apple_trace_error(reason)["category"] == "catalog_check_failed":
                            it_pending.update({number} if number is not None else (tr["number"] for tr in wanted))
                    if album_alternative:
                        tiers.insert(retry_index, (tier, provider, {tr["number"] for tr in wanted}, {None: album_alternative}, False))
                    elif remaining := ((unresolved | alternatives.keys()) & pending):
                        tiers.insert(retry_index, (tier, provider, remaining, alternatives, False))
            suspended = {row["provider"] for row in suspended_sources("flac", ordered)["sources"]}
            paused = [provider for provider in ordered if provider in suspended]
            if unassociated:
                recovery_id = await asyncio.to_thread(_recover_unassociated_flacs, unassociated, destination)
                reporter.log(f"{len(unassociated)} FLAC con identità incerta conservati nell’area di recupero ({recovery_id}).")
            if pending and paused:
                raise VerificationPaused("; ".join(filter(None, diagnostics)) or "Sorgenti FLAC sospese.",
                                         paused, "suspended")
            if not saved_files and not already:
                if unassociated:
                    reason = f"Nessun FLAC associato. File da verificare nell’area di recupero ({recovery_id})."
                else:
                    details = "; ".join(filter(None, diagnostics))
                    reason = "Nessun file FLAC valido associato." if saw_files else details or "Nessun file Lossless disponibile."
                for tr in selected_tracks:
                    reporter.finish(str(tr["number"]), False, reason)
                raise ValueError(reason)
            for tr in selected_tracks:
                if tr["number"] in pending:
                    reporter.finish(str(tr["number"]), False, f"File non pubblicato: {tr['title']}")

    return list(dict.fromkeys(str(path) for number in selected_numbers
                              if (path := saved_files.get(number) or already.get(number))))
