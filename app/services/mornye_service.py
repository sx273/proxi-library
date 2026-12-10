"""Mornye-Python integration for Proxi-Mornye search, Atmos detection, and downloads."""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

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
ATMOS_SERVICES = ["ext:tidal-web", "ext:amazon"]
FLAC_SERVICES = ["ext:qobuz-web", "ext:apple-music", "ext:deezer", "ext:tidal-web"]

logger = logging.getLogger("proxi-library")


def configure_mornye_env() -> None:
    """Ensure MORNYE_REGISTRIES and MORNYE_DATA_DIR are configured."""
    os.environ.setdefault("MORNYE_REGISTRIES", MORNYE_REGISTRY_URL)
    os.environ.setdefault("MORNYE_DATA_DIR", "/data/mornye")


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


def _normalize_item(raw: Any, kind: str) -> dict[str, Any]:
    """Convert a Mornye search/metadata result into the dashboard item schema."""
    title = str(_extract_attr(raw, "title", "name", default="")).strip()
    artist = _format_artists(_extract_attr(raw, "artist", "artists", "artist_name", default=""))
    album = str(_extract_attr(raw, "album", "album_title", "album_name", default="")).strip()
    if kind == "album" and not album:
        album = title
    url = str(_extract_attr(raw, "url", "uri", "link", "id", default="")).strip()
    artwork = str(
        _extract_attr(raw, "artwork_url", "cover_url", "cover", "image", "thumbnail", default="")
    ).strip()
    isrc = str(_extract_attr(raw, "isrc", default="")).strip()
    ext_id = str(_extract_attr(raw, "extension", "source", "service", "provider", default="")).strip()
    raw_tracks = _extract_attr(raw, "tracks", "items", default=None)
    qualities = _extract_attr(raw, "qualities", "available_qualities", "formats", default=[])
    return {
        "title": title or "Titolo sconosciuto",
        "artist": artist or "Artista sconosciuto",
        "album": album,
        "url": url,
        "artwork_url": artwork,
        "isrc": isrc,
        "source_ext": ext_id,
        "qualities": list(qualities) if isinstance(qualities, (list, tuple, set)) else [],
        "dolby_atmos": bool(_extract_attr(raw, "dolby_atmos", "atmos", "is_atmos", default=False)),
        "tracks": list(raw_tracks) if isinstance(raw_tracks, (list, tuple)) else [],
        "raw": raw if isinstance(raw, dict) else {},
    }


def _call_with_supported_kwargs(callable_obj: Any, **kwargs: Any) -> Any:
    """Invoke a callable passing only keyword arguments present in its signature."""
    try:
        sig = inspect.signature(callable_obj)
        params = sig.parameters
        if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
            return callable_obj(**kwargs)
        filtered = {k: v for k, v in kwargs.items() if k in params and v is not None}
        return callable_obj(**filtered)
    except (TypeError, ValueError):
        return callable_obj(**{k: v for k, v in kwargs.items() if v is not None})


def _installed_extension_ids(em: Any) -> set[str]:
    """Read installed extension IDs across Mornye ExtensionManager versions."""
    for method_name in ("list_installed", "installed", "list_extensions", "list"):
        method = getattr(em, method_name, None)
        if not callable(method):
            continue
        try:
            entries = method()
        except Exception:
            continue
        ids: set[str] = set()
        if isinstance(entries, dict):
            ids.update(str(k) for k in entries.keys())
        elif isinstance(entries, (list, tuple, set)):
            for entry in entries:
                if isinstance(entry, str):
                    ids.add(entry)
                else:
                    ext_id = str(_extract_attr(entry, "id", "name", "slug", default="")).strip()
                    if ext_id:
                        ids.add(ext_id)
        if ids:
            return ids
    return set()


def _install_extensions_sync() -> dict[str, Any]:
    """Verify and install required Mornye extensions from the unified registry."""
    configure_mornye_env()
    from mornye.extensions import ExtensionManager

    em = _call_with_supported_kwargs(
        ExtensionManager,
        registries=[MORNYE_REGISTRY_URL],
        registry_url=MORNYE_REGISTRY_URL,
    )
    installed = _installed_extension_ids(em)
    newly_installed: list[str] = []
    failed: dict[str, str] = {}

    for ext_id in REQUIRED_EXTENSIONS:
        if ext_id in installed:
            continue
        try:
            install_fn = getattr(em, "install")
            _call_with_supported_kwargs(
                install_fn,
                ext_id=ext_id,
                extension_id=ext_id,
                name=ext_id,
                registry_url=MORNYE_REGISTRY_URL,
                registries=[MORNYE_REGISTRY_URL],
            )
            newly_installed.append(ext_id)
        except TypeError:
            try:
                em.install(ext_id, registry_url=MORNYE_REGISTRY_URL)
                newly_installed.append(ext_id)
            except Exception as exc:
                failed[ext_id] = str(exc)
        except Exception as exc:
            failed[ext_id] = str(exc)

    return {
        "ok": len(failed) == 0,
        "installed": sorted(installed | set(newly_installed)),
        "newly_installed": newly_installed,
        "failed": failed,
    }


async def ensure_extensions_installed() -> dict[str, Any]:
    """Install missing Mornye extensions at startup without blocking FastAPI."""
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
        if result["failed"]:
            logger.warning(
                "⚠  Mornye extensions partial failure: %s",
                result["failed"],
            )
        elif not result["newly_installed"]:
            logger.info(
                "✔  Mornye extensions ready (%d)",
                len(result["installed"]),
            )
        return result
    except ImportError as exc:
        logger.warning("⚠  mornye package not available: %s", exc)
        return {"ok": False, "installed": [], "newly_installed": [], "failed": {"mornye": str(exc)}}
    except Exception as exc:
        logger.warning("⚠  Mornye extension setup skipped (network/runtime): %s", exc)
        return {"ok": False, "installed": [], "newly_installed": [], "failed": {"startup": str(exc)}}


async def _open_mornye(
    output_dir: str | None = None,
    services: list[str] | None = None,
    quality: str | None = None,
    allow_fallback: bool | None = None,
    transcode: str | None = None,
) -> Any:
    """Create an AsyncMornye client with configured registry and options."""
    configure_mornye_env()
    from mornye import AsyncMornye

    if not output_dir:
        default_dir = Path(os.environ.get("MORNYE_DATA_DIR", "/data/mornye")) / "tmp"
        default_dir.mkdir(parents=True, exist_ok=True)
        output_dir = str(default_dir)

    kwargs: dict[str, Any] = {
        "registries": [MORNYE_REGISTRY_URL],
        "services": services,
        "output_dir": output_dir,
        "quality": quality,
        "allow_fallback": allow_fallback,
        "transcode": transcode,
    }
    return _call_with_supported_kwargs(AsyncMornye, **kwargs)


async def search_mornye(query: str, limit: int = 15) -> dict[str, list[dict[str, Any]]]:
    """Search tracks and albums via AsyncMornye."""
    albums: list[dict[str, Any]] = []
    tracks: list[dict[str, Any]] = []

    client = await _open_mornye(services=SEARCH_SERVICES)
    async with client:
        raw_results = await _call_with_supported_kwargs(
            client.search,
            query=query,
            limit=limit,
            services=SEARCH_SERVICES,
        )

    if isinstance(raw_results, dict):
        for item in (raw_results.get("albums") or [])[:limit]:
            norm = _normalize_item(item, "album")
            if norm["title"]:
                albums.append(norm)
        for item in (raw_results.get("tracks") or [])[:limit]:
            norm = _normalize_item(item, "track")
            if norm["title"]:
                tracks.append(norm)
    elif isinstance(raw_results, (list, tuple)):
        for item in raw_results:
            raw_type = str(_extract_attr(item, "type", "kind", default="track")).lower()
            kind = "album" if "album" in raw_type else "track"
            norm = _normalize_item(item, kind)
            if not norm["title"]:
                continue
            if kind == "album" and len(albums) < limit:
                albums.append(norm)
            elif kind == "track" and len(tracks) < limit:
                tracks.append(norm)

    return {"albums": albums, "tracks": tracks}


def _has_atmos_marker(obj: Any) -> bool:
    """Inspect metadata dicts/objects for explicit Dolby Atmos indicators."""
    if obj is None:
        return False
    if isinstance(obj, dict):
        if obj.get("dolby_atmos") or obj.get("atmos") or obj.get("is_atmos"):
            return True
        for key in ("quality", "audio_quality", "format", "codec"):
            val = str(obj.get(key) or "").upper()
            if "ATMOS" in val or "EC3" in val or "EAC3" in val:
                return True
        for key in ("qualities", "available_qualities", "formats", "audio_modes", "tags"):
            vals = obj.get(key)
            if isinstance(vals, (list, tuple, set)):
                for v in vals:
                    if "ATMOS" in str(v).upper():
                        return True
        return False
    if _extract_attr(obj, "dolby_atmos", "atmos", "is_atmos", default=False):
        return True
    for key in ("qualities", "available_qualities", "formats", "audio_modes"):
        vals = _extract_attr(obj, key, default=None)
        if isinstance(vals, (list, tuple, set)):
            if any("ATMOS" in str(v).upper() for v in vals):
                return True
    return False


async def _probe_atmos_availability(item: dict[str, Any], kind: str) -> bool:
    """Check whether Dolby Atmos is available via tidal-web / amazon with a safe timeout."""
    if _has_atmos_marker(item) or _has_atmos_marker(item.get("raw")):
        return True
    url = str(item.get("url") or "").strip()
    query = f"{item.get('artist', '')} {item.get('title', '')}".strip()

    async def _check() -> bool:
        client = await _open_mornye(services=ATMOS_SERVICES, quality="DOLBY_ATMOS")
        async with client:
            if url and hasattr(client, "resolve"):
                try:
                    resolved = await _call_with_supported_kwargs(
                        client.resolve,
                        url=url,
                        services=ATMOS_SERVICES,
                        quality="DOLBY_ATMOS",
                    )
                    if _has_atmos_marker(resolved):
                        return True
                except Exception:
                    pass
            if query and hasattr(client, "search"):
                res = await _call_with_supported_kwargs(
                    client.search,
                    query=query,
                    services=ATMOS_SERVICES,
                    limit=5,
                )
                candidates: list[Any] = []
                if isinstance(res, dict):
                    key = "albums" if kind == "album" else "tracks"
                    candidates = list(res.get(key) or [])
                elif isinstance(res, (list, tuple)):
                    candidates = list(res)
                for cand in candidates:
                    if _has_atmos_marker(cand):
                        return True
        return False

    try:
        return await asyncio.wait_for(_check(), timeout=8.0)
    except Exception:
        return False


async def preview_mornye(item: dict[str, Any], kind: str) -> dict[str, Any]:
    """Resolve track list and Dolby Atmos availability for a Mornye candidate."""
    title = str(item.get("title") or "Titolo sconosciuto")
    artist = str(item.get("artist") or "Artista sconosciuto")
    album = str(item.get("album") or (title if kind == "album" else ""))
    artwork_url = str(item.get("artwork_url") or "")
    url = str(item.get("url") or "").strip()

    resolved: Any = None
    if url:
        try:
            client = await _open_mornye(services=SEARCH_SERVICES)
            async with client:
                if kind == "album" and hasattr(client, "get_album"):
                    resolved = await asyncio.wait_for(client.get_album(url), timeout=15.0)
                elif kind == "track" and hasattr(client, "get_track"):
                    resolved = await asyncio.wait_for(client.get_track(url), timeout=15.0)
                elif hasattr(client, "resolve"):
                    resolved = await asyncio.wait_for(client.resolve(url), timeout=15.0)
        except Exception as exc:
            logger.debug("Mornye preview resolve fallback for %s: %s", url, exc)

    if resolved is not None:
        title = str(_extract_attr(resolved, "title", "name", default=title) or title)
        resolved_artist = _format_artists(
            _extract_attr(resolved, "artist", "artists", "artist_name", default="")
        )
        if resolved_artist:
            artist = resolved_artist
        resolved_album = str(
            _extract_attr(resolved, "album", "album_title", "album_name", default="")
        ).strip()
        if resolved_album:
            album = resolved_album
        resolved_art = str(
            _extract_attr(resolved, "artwork_url", "cover_url", "cover", default="")
        ).strip()
        if resolved_art:
            artwork_url = resolved_art

    raw_tracks = _extract_attr(resolved, "tracks", "items", default=None)
    if not raw_tracks:
        raw_tracks = item.get("tracks") or []

    tracks_out: list[dict[str, Any]] = []
    if kind == "album" and raw_tracks:
        for idx, tr in enumerate(raw_tracks, 1):
            tr_title = str(_extract_attr(tr, "title", "name", default=f"Traccia {idx}")).strip()
            tr_artist = (
                _format_artists(_extract_attr(tr, "artist", "artists", default="")) or artist
            )
            tr_url = str(_extract_attr(tr, "url", "uri", "link", "id", default=url)).strip()
            tracks_out.append(
                {
                    "number": idx,
                    "title": tr_title,
                    "artist": tr_artist,
                    "url": tr_url or url,
                    "available": bool(tr_url or url),
                    "artwork_url": artwork_url,
                }
            )
    else:
        tracks_out.append(
            {
                "number": 1,
                "title": title,
                "artist": artist,
                "url": url,
                "available": bool(url or title),
                "artwork_url": artwork_url,
            }
        )

    dolby_atmos = _has_atmos_marker(resolved) or await _probe_atmos_availability(item, kind)

    return {
        "title": title,
        "artist": artist,
        "album": album,
        "artwork_url": artwork_url,
        "tracks": tracks_out,
        "dolby_atmos": bool(dolby_atmos),
    }


def _collect_audio_files(root: Path) -> list[Path]:
    """Return all downloaded media files in a temporary Mornye directory."""
    if not root.exists():
        return []
    return sorted(
        p
        for p in root.rglob("*")
        if p.is_file() and p.suffix.lower() in {".flac", ".m4a", ".mp4", ".mp3", ".aac", ".opus", ".ogg", ".wav"}
    )


async def download_mornye(
    candidate: dict[str, Any],
    selected_numbers: list[int],
    destination: Path,
    audio_format: str,
    reporter: Any,
) -> list[str]:
    """Download selected tracks via AsyncMornye and place them under /music/Artists/<Artist>/<Album>/."""
    preview = candidate["preview"]
    item = candidate["item"]
    kind = candidate["kind"]
    fmt = "atmos" if audio_format == "atmos" else "flac"

    if fmt == "atmos":
        services = ATMOS_SERVICES
        quality = "DOLBY_ATMOS"
        allow_fallback = False
        transcode = None
    else:
        services = FLAC_SERVICES
        quality = "HI_RES_LOSSLESS"
        allow_fallback = True
        transcode = "flac"

    selected_tracks = [
        tr for tr in preview["tracks"] if tr["number"] in set(selected_numbers)
    ]
    if not selected_tracks:
        raise RuntimeError("Nessuna traccia selezionata per il download.")

    for tr in selected_tracks:
        key = str(tr["number"])
        reporter.start(key, f"{tr['number']:02d}. {tr['title']}")
        reporter.status(key, f"Mornye ({'Dolby Atmos' if fmt == 'atmos' else 'FLAC'})")

    saved_files: list[str] = []
    with tempfile.TemporaryDirectory(prefix="mornye_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        client = await _open_mornye(
            output_dir=str(tmp_path),
            services=services,
            quality=quality,
            allow_fallback=allow_fallback,
            transcode=transcode,
        )

        async with client:
            download_all_album = (
                kind == "album"
                and len(selected_tracks) == len(preview["tracks"])
                and bool(item.get("url"))
                and hasattr(client, "download_album")
            )

            if download_all_album:
                reporter.log(f"Avvio download album Mornye ({quality}): {preview['title']}")
                await _call_with_supported_kwargs(
                    client.download_album,
                    url=item["url"],
                    output_dir=str(tmp_path),
                    services=services,
                    quality=quality,
                    allow_fallback=allow_fallback,
                    transcode=transcode,
                )
            else:
                for tr in selected_tracks:
                    key = str(tr["number"])
                    target_url = str(tr.get("url") or item.get("url") or "").strip()
                    if not target_url:
                        target_url = f"{tr['artist']} - {tr['title']}"
                    reporter.status(key, "Download in corso...")
                    reporter.progress(key, 10, 100)
                    try:
                        if hasattr(client, "download_track"):
                            await _call_with_supported_kwargs(
                                client.download_track,
                                url=target_url,
                                query=target_url,
                                output_dir=str(tmp_path),
                                services=services,
                                quality=quality,
                                allow_fallback=allow_fallback,
                                transcode=transcode,
                            )
                        elif hasattr(client, "download"):
                            await _call_with_supported_kwargs(
                                client.download,
                                target_url,
                                output_dir=str(tmp_path),
                                services=services,
                                quality=quality,
                                allow_fallback=allow_fallback,
                                transcode=transcode,
                            )
                        else:
                            await _call_with_supported_kwargs(
                                client.download_batch,
                                [target_url],
                                output_dir=str(tmp_path),
                                services=services,
                                quality=quality,
                                allow_fallback=allow_fallback,
                                transcode=transcode,
                            )
                        reporter.progress(key, 100, 100)
                        reporter.finish(key, True, f"Completata: {tr['title']}")
                    except Exception as exc:
                        reporter.finish(key, False, f"Errore {tr['title']}: {exc}")
                        raise

        downloaded = _collect_audio_files(tmp_path)
        if not downloaded:
            raise RuntimeError(
                "Mornye non ha prodotto alcun file audio."
                + (" (Dolby Atmos non disponibile)" if fmt == "atmos" else "")
            )

        artist_dir = _safe_filename(preview.get("artist") or "Unknown Artist", "Unknown Artist")
        album_dir = _safe_filename(
            preview.get("album") or preview.get("title") or "Singles",
            "Singles",
        )
        target_dir = destination / "Artists" / artist_dir / album_dir
        target_dir.mkdir(parents=True, exist_ok=True)

        for src in downloaded:
            dest_file = target_dir / src.name
            shutil.move(str(src), str(dest_file))
            saved_files.append(str(dest_file))

        if download_all_album:
            for tr in selected_tracks:
                key = str(tr["number"])
                reporter.progress(key, 100, 100)
                reporter.finish(key, True, f"Completata: {tr['title']}")

    return saved_files
