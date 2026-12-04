"""Monochrome (HiFi API / QQDL) music provider for Proxi Library."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote, urlencode

import httpx

logger = logging.getLogger("proxi-library.monochrome")

API_INSTANCES = [
    "https://wolf.qqdl.site",
    "https://maus.qqdl.site",
    "https://vogel.qqdl.site",
    "https://katze.qqdl.site",
    "https://hund.qqdl.site",
    "https://tidal.kinoplus.online",
]

QUALITY_HI_RES = "HI_RES_LOSSLESS"
QUALITY_LOSSLESS = "LOSSLESS"

TIMEOUT = 15.0


@dataclass
class MonochromeResult:
    """A single search result from the Monochrome API."""

    id: str
    kind: str  # "album" or "track"
    title: str
    artist: str
    album: str
    album_id: str | None = None
    track_id: str | None = None
    artwork_url: str = ""


@dataclass
class MonochromeTrack:
    """A single track from an album detail response."""

    number: int
    title: str
    artist: str
    album: str
    track_id: str
    duration: float = 0.0
    available: bool = True


@dataclass
class MonochromeAlbum:
    """Album metadata and tracklist from the Monochrome API."""

    id: str
    title: str
    artist: str
    album_artist: str
    tracks: list[MonochromeTrack] = field(default_factory=list)
    artwork_url: str = ""
    total_tracks: int = 0


class MonochromeError(Exception):
    """Raised when the Monochrome provider fails."""


def _parse_data(payload: Any) -> Any:
    """Unwrap the 'data' envelope if present."""
    if isinstance(payload, dict) and "data" in payload:
        return payload["data"]
    return payload


def _parse_track_item(raw: Any) -> dict[str, Any]:
    """Normalize a track entry that may be a dict or {'item': {...}}."""
    if isinstance(raw, dict):
        if "item" in raw and isinstance(raw["item"], dict):
            return raw["item"]
        return raw
    return {}


def _extract_name(value: Any) -> str:
    """Extract a readable name from a string, dict, or list of dicts."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("name", "title", "artist", "album"):
            if key in value:
                return _extract_name(value[key])
        return ""
    if isinstance(value, list):
        for item in value:
            name = _extract_name(item)
            if name:
                return name
        return ""
    return ""


def _extract_album_name(value: Any) -> str:
    """Extract an album name from a string, dict, or list of dicts."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("title", "name", "album"):
            if key in value:
                return _extract_name(value[key])
        return ""
    if isinstance(value, list):
        for item in value:
            name = _extract_album_name(item)
            if name:
                return name
        return ""
    return ""


def _extract_cover_url(value: Any) -> str:
    """Extract a cover URL, converting Tidal UUIDs to resource URLs."""
    if value is None:
        return ""
    if isinstance(value, str):
        url = value.strip()
        if not url:
            return ""
        # Check if it's a Tidal UUID (32 hex chars, possibly with dashes)
        cleaned = url.replace("-", "")
        if re.match(r"^[a-f0-9]{32}$", cleaned, re.IGNORECASE):
            return f"https://resources.tidal.com/images/{url.replace('-', '/')}/1280x1280.jpg"
        return url
    if isinstance(value, dict):
        for key in ("url", "src", "cover", "artwork", "image"):
            if key in value:
                return _extract_cover_url(value[key])
        return ""
    return ""


def _extract_tracks_from_items(items: list[Any]) -> list[MonochromeTrack]:
    """Parse the items list from an album detail response into MonochromeTrack objects."""
    tracks: list[MonochromeTrack] = []
    for index, raw in enumerate(items, 1):
        track_data = _parse_track_item(raw)
        if not track_data:
            continue
        track_id = str(track_data.get("id") or track_data.get("track_id") or "")
        if not track_id:
            continue
        tracks.append(
            MonochromeTrack(
                number=index,
                title=_extract_name(track_data.get("title")),
                artist=_extract_name(track_data.get("artist") or track_data.get("artists")),
                album=_extract_album_name(track_data.get("album")),
                track_id=track_id,
                duration=float(track_data.get("duration") or 0.0),
                available=True,
            )
        )
    return tracks


class MonochromeClient:
    """Async client for the Monochrome (HiFi API / QQDL) provider."""

    def __init__(self) -> None:
        self._client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> "MonochromeClient":
        self._client = httpx.AsyncClient(
            timeout=TIMEOUT,
            follow_redirects=True,
            headers={"User-Agent": "ProxiLibrary/1.0 (monochrome)"},
        )
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        if self._client:
            await self._client.aclose()

    async def _request(self, path: str, params: dict[str, str] | None = None) -> Any:
        """GET a path with failover across API instances."""
        assert self._client is not None
        last_error: Exception | None = None
        for base in API_INSTANCES:
            url = f"{base}{path}"
            try:
                response = await self._client.get(url, params=params)
                if response.status_code >= 500:
                    last_error = RuntimeError(f"HTTP {response.status_code} from {base}")
                    continue
                response.raise_for_status()
                return _parse_data(response.json())
            except (httpx.HTTPError, httpx.ConnectError, httpx.TimeoutException, json.JSONDecodeError) as exc:
                last_error = exc
                logger.debug("Monochrome instance %s failed: %s", base, exc)
                continue
        if last_error:
            raise MonochromeError(f"All API instances failed: {last_error}")
        raise MonochromeError("No API instances available.")

    async def search_tracks(self, query: str) -> list[MonochromeResult]:
        """Search for tracks."""
        data = await self._request("/search/", {"s": query})
        results: list[MonochromeResult] = []
        items = data.get("items") or [] if isinstance(data, dict) else (data if isinstance(data, list) else [])
        for raw in items[:15]:
            track_data = _parse_track_item(raw)
            if not track_data:
                continue
            track_id = str(track_data.get("id") or track_data.get("track_id") or "")
            if not track_id:
                continue
            results.append(
                MonochromeResult(
                    id=track_id,
                    kind="track",
                    title=_extract_name(track_data.get("title")),
                    artist=_extract_name(track_data.get("artist") or track_data.get("artists")),
                    album=_extract_album_name(track_data.get("album")),
                    track_id=track_id,
                    artwork_url=_extract_cover_url(track_data.get("cover") or track_data.get("artwork")),
                )
            )
        return results

    async def search_albums(self, query: str) -> list[MonochromeResult]:
        """Search for albums."""
        data = await self._request("/search/", {"al": query})
        results: list[MonochromeResult] = []
        items = data.get("items") or [] if isinstance(data, dict) else (data if isinstance(data, list) else [])
        for raw in items[:15]:
            album_data = _parse_track_item(raw)
            if not album_data:
                continue
            album_id = str(album_data.get("id") or album_data.get("album_id") or "")
            if not album_id:
                continue
            results.append(
                MonochromeResult(
                    id=album_id,
                    kind="album",
                    title=_extract_name(album_data.get("title")),
                    artist=_extract_name(album_data.get("artist") or album_data.get("artists")),
                    album=_extract_album_name(album_data.get("album") or album_data.get("title")),
                    album_id=album_id,
                    artwork_url=_extract_cover_url(album_data.get("cover") or album_data.get("artwork")),
                )
            )
        return results

    async def get_album(self, album_id: str) -> MonochromeAlbum:
        """Fetch album details and tracklist."""
        data = await self._request("/album/", {"id": album_id})
        if not isinstance(data, dict):
            raise MonochromeError("Invalid album response.")
        items = data.get("items") or []
        tracks = _extract_tracks_from_items(items)
        return MonochromeAlbum(
            id=album_id,
            title=_extract_name(data.get("title")),
            artist=_extract_name(data.get("artist") or data.get("artists")),
            album_artist=_extract_name(data.get("album_artist") or data.get("artist") or data.get("artists")),
            tracks=tracks,
            artwork_url=_extract_cover_url(data.get("cover") or data.get("artwork")),
            total_tracks=len(tracks),
        )

    async def get_track_info(self, track_id: str) -> dict[str, Any]:
        """Fetch metadata for a single track."""
        data = await self._request("/info/", {"id": track_id})
        if not isinstance(data, dict):
            raise MonochromeError("Invalid track info response.")
        return data

    async def get_track_manifest(self, track_id: str) -> str:
        """Fetch the stream manifest (Base64-encoded) for a track."""
        data = await self._request("/track/", {"id": track_id, "quality": QUALITY_HI_RES})
        if not isinstance(data, dict):
            raise MonochromeError("Invalid track manifest response.")
        manifest_b64 = data.get("manifest") or (data.get("data") or {}).get("manifest", "") if isinstance(data.get("data"), dict) else data.get("manifest", "")
        if not manifest_b64:
            # Fallback to LOSSLESS quality
            data = await self._request("/track/", {"id": track_id, "quality": QUALITY_LOSSLESS})
            if not isinstance(data, dict):
                raise MonochromeError("Invalid track manifest response (LOSSLESS).")
            manifest_b64 = data.get("manifest") or (data.get("data") or {}).get("manifest", "") if isinstance(data.get("data"), dict) else data.get("manifest", "")
        if not manifest_b64:
            raise MonochromeError("No manifest in response.")
        return manifest_b64


def _decode_manifest(manifest_b64: str) -> str:
    """Decode the Base64 manifest and return the decoded text."""
    try:
        return base64.b64decode(manifest_b64).decode("utf-8")
    except (ValueError, UnicodeDecodeError) as exc:
        raise MonochromeError(f"Failed to decode manifest: {exc}") from exc


def _is_dash_mpd(decoded: str) -> bool:
    """Check if the decoded manifest is a DASH MPD XML."""
    stripped = decoded.strip()
    return stripped.startswith("<mpd") or stripped.startswith("<?xml") or "mpd" in stripped.lower()[:50]


async def _download_flac_from_manifest(
    manifest_b64: str,
    output_path: Path,
    progress_callback: Callable[[int], None] | None = None,
) -> None:
    """Download a FLAC file from a manifest (JSON with URLs or DASH MPD)."""
    decoded = _decode_manifest(manifest_b64)

    if _is_dash_mpd(decoded):
        await _download_from_mpd(decoded, output_path, progress_callback)
    else:
        await _download_from_json_manifest(decoded, output_path, progress_callback)


async def _download_from_json_manifest(
    manifest_text: str,
    output_path: Path,
    progress_callback: Callable[[int], None] | None = None,
) -> None:
    """Download FLAC from a JSON manifest with a 'urls' list."""
    try:
        manifest = json.loads(manifest_text)
    except json.JSONDecodeError as exc:
        raise MonochromeError(f"Invalid JSON manifest: {exc}") from exc

    urls = manifest.get("urls") or []
    if not urls:
        raise MonochromeError("No URLs in manifest.")

    url = urls[0]
    if not isinstance(url, str) or not url:
        raise MonochromeError("Invalid URL in manifest.")

    async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as client:
        async with client.stream("GET", url) as response:
            response.raise_for_status()
            total = int(response.headers.get("content-length", 0))
            downloaded = 0
            with open(output_path, "wb") as f:
                async for chunk in response.iter_bytes(65536):
                    f.write(chunk)
                    downloaded += len(chunk)
                    if progress_callback and total > 0:
                        percent = round(downloaded * 100 / total)
                        progress_callback(percent)


async def _download_from_mpd(
    mpd_text: str,
    output_path: Path,
    progress_callback: Callable[[int], None] | None = None,
) -> None:
    """Download FLAC from a DASH MPD manifest using ffmpeg."""
    if not shutil.which("ffmpeg"):
        raise MonochromeError("ffmpeg is not installed.")

    with tempfile.NamedTemporaryFile(mode="w", suffix=".mpd", delete=False) as tmp:
        tmp.write(mpd_text)
        tmp_path = tmp.name

    try:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-y",
            "-i", tmp_path,
            "-c", "copy",
            str(output_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()
        if proc.returncode != 0:
            raise MonochromeError(f"ffmpeg failed: {stderr.decode('utf-8', errors='replace')}")
        if progress_callback:
            progress_callback(100)
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def _write_flac_metadata(
    flac_path: Path,
    title: str,
    artist: str,
    album: str,
    album_artist: str,
    track_number: int,
    total_tracks: int,
    disc_number: int = 1,
    date: str = "",
    isrc: str = "",
    cover_path: Path | None = None,
) -> None:
    """Write Vorbis comments and embedded cover art to a FLAC file."""
    try:
        import mutagen.flac
        from mutagen.flac import Picture
    except ImportError:
        logger.warning("mutagen not available; skipping metadata writing.")
        return

    audio = mutagen.flac.FLAC(str(flac_path))
    audio["TITLE"] = title
    audio["ARTIST"] = artist
    audio["ALBUM"] = album
    audio["ALBUMARTIST"] = album_artist
    audio["TRACKNUMBER"] = str(track_number)
    audio["TOTALTRACKS"] = str(total_tracks)
    audio["DISCNUMBER"] = str(disc_number)
    if date:
        audio["DATE"] = date
    if isrc:
        audio["ISRC"] = isrc

    if cover_path and cover_path.exists():
        try:
            with open(cover_path, "rb") as f:
                picture = Picture(
                    data=f.read(),
                    type=3,
                    mime="image/jpeg",
                    desc="Cover (Front)",
                )
            audio.add_picture(picture)
        except Exception as exc:
            logger.warning("Failed to embed cover art: %s", exc)

    audio.save()


async def _download_cover(
    artwork_url: str,
    cover_path: Path,
) -> bool:
    """Download cover art to a local file. Returns True on success."""
    if not artwork_url:
        return False
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as client:
            response = await client.get(artwork_url)
            response.raise_for_status()
            content = response.content
            if len(content) > 5 * 1024 * 1024:
                return False
            with open(cover_path, "wb") as f:
                f.write(content)
            return True
    except Exception as exc:
        logger.debug("Failed to download cover art: %s", exc)
        return False


def _organize_path(
    destination: Path,
    artist: str,
    album: str,
    track_number: int,
    title: str,
) -> Path:
    """Build the organized file path: Artists/<Artist Name>/<Album Title>/NN - Track Title.flac"""
    safe_artist = re.sub(r'[\\/:*?"<>|]', "_", artist.strip()) or "Unknown Artist"
    safe_album = re.sub(r'[\\/:*?"<>|]', "_", album.strip()) or "Unknown Album"
    safe_title = re.sub(r'[\\/:*?"<>|]', "_", title.strip()) or "Unknown Track"
    number = f"{track_number:02d}"
    return destination / safe_artist / safe_album / f"{number} - {safe_title}.flac"


async def search_monochrome(query: str) -> list[MonochromeResult]:
    """Search for tracks and albums using the Monochrome provider."""
    async with MonochromeClient() as client:
        tracks = await client.search_tracks(query)
        albums = await client.search_albums(query)
        return albums + tracks


async def get_monochrome_album(album_id: str) -> MonochromeAlbum:
    """Fetch album details and tracklist."""
    async with MonochromeClient() as client:
        return await client.get_album(album_id)


async def download_monochrome_track(
    track_id: str,
    destination: Path,
    title: str,
    artist: str,
    album: str,
    album_artist: str,
    track_number: int,
    total_tracks: int,
    progress_callback: Callable[[int], None] | None = None,
) -> Path:
    """Download a single track as FLAC with metadata and cover art."""
    async with MonochromeClient() as client:
        info = await client.get_track_info(track_id)
        manifest_b64 = await client.get_track_manifest(track_id)

    output_path = _organize_path(destination, artist, album, track_number, title)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    cover_path = output_path.with_suffix(".cover.jpg")
    cover_url = _extract_cover_url(info.get("cover") or info.get("artwork") or "")
    has_cover = await _download_cover(cover_url, cover_path)

    def _progress(percent: int) -> None:
        if progress_callback:
            progress_callback(percent)

    await _download_flac_from_manifest(manifest_b64, output_path, _progress)

    _write_flac_metadata(
        flac_path=output_path,
        title=title,
        artist=artist,
        album=album,
        album_artist=album_artist,
        track_number=track_number,
        total_tracks=total_tracks,
        cover_path=cover_path if has_cover else None,
    )

    if cover_path.exists():
        try:
            cover_path.unlink()
        except OSError:
            pass

    return output_path


async def get_monochrome_track_info(track_id: str) -> dict[str, Any]:
    """Fetch metadata for a single track from the Monochrome provider."""
    async with MonochromeClient() as client:
        return await client.get_track_info(track_id)


async def download_monochrome_album(
    album_id: str,
    destination: Path,
    progress_callback: Callable[[int], None] | None = None,
) -> list[Path]:
    """Download all tracks from an album as FLAC with metadata and cover art."""
    async with MonochromeClient() as client:
        album = await client.get_album(album_id)

    files: list[Path] = []
    for track in album.tracks:
        output_path = _organize_path(destination, album.artist, album.title, track.number, track.title)
        output_path.parent.mkdir(parents=True, exist_ok=True)

        cover_path = output_path.with_suffix(".cover.jpg")
        cover_url = album.artwork_url
        has_cover = await _download_cover(cover_url, cover_path)

        def _progress(percent: int) -> None:
            if progress_callback:
                progress_callback(percent)

        manifest_b64 = await client.get_track_manifest(track.track_id)
        await _download_flac_from_manifest(manifest_b64, output_path, _progress)

        _write_flac_metadata(
            flac_path=output_path,
            title=track.title,
            artist=album.artist,
            album=album.title,
            album_artist=album.album_artist,
            track_number=track.number,
            total_tracks=album.total_tracks,
            cover_path=cover_path if has_cover else None,
        )

        if cover_path.exists():
            try:
                cover_path.unlink()
            except OSError:
                pass

        files.append(output_path)

    return files
