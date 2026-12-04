"""Monochrome provider implementation using TIDAL API for metadata and Monochrome instances for streaming."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urljoin

import httpx
from mutagen.flac import FLAC, Picture

logger = logging.getLogger("proxi-library")

# ─── Constants ────────────────────────────────────────────────────────────────

TIDAL_AUTH_URL = "https://auth.tidal.com/v1/oauth2/token"
TIDAL_API_BASE = "https://api.tidal.com/v1"
TIDAL_OPENAPI_BASE = "https://openapi.tidal.com/v2"

# From /tmp/HiFi.ts
CLIENT_ID = "txNoH4kkV41MfH25"
CLIENT_SECRET = "dQjy0MinCEvxi1O4UmxvxWnDjt4cgHBPw8ll6nYBk98="

# Default streaming instances from /tmp/instances.json (streaming list)
DEFAULT_STREAM_INSTANCES = [
    "https://arran.monochrome.tf",
    "https://api.monochrome.tf",
    "https://eu-central.monochrome.tf",
    "https://us-west.monochrome.tf",
    "https://triton.squid.wtf",
    "https://hifi.p1nkhamster.xyz",
]

# Headers required by Monochrome instances
MONOCHROME_HEADERS = {
    "Origin": "https://monochrome.tf",
    "Referer": "https://monochrome.tf/",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
}

COUNTRY_CODE = "US"
TOKEN_BUFFER_SECONDS = 60  # Refresh token 60s before expiry

# ─── Exceptions ───────────────────────────────────────────────────────────────


class MonochromeError(Exception):
    """Base exception for Monochrome provider errors."""

    pass


class AuthenticationError(MonochromeError):
    """Failed to authenticate with TIDAL."""

    pass


class StreamError(MonochromeError):
    """Failed to retrieve or decode audio stream."""

    pass


class DownloadError(MonochromeError):
    """Failed to download or save track."""

    pass


# ─── Data Classes ─────────────────────────────────────────────────────────────


@dataclass
class SearchResult:
    """Unified search result item."""

    kind: str  # "album" or "track"
    title: str
    artist: str
    album: str
    id: str  # TIDAL ID (album or track)
    artwork_url: str = ""


@dataclass
class TrackInfo:
    """Detailed track information."""

    track_id: str
    title: str
    artist: str
    album: str
    album_artist: str
    track_number: int
    total_tracks: int
    duration: int  # seconds
    artwork_url: str = ""
    isrc: str = ""
    explicit: bool = False
    release_date: str = ""


@dataclass
class AlbumInfo:
    """Detailed album information with tracks."""

    album_id: str
    title: str
    artist: str
    artwork_url: str = ""
    release_date: str = ""
    total_tracks: int = 0
    tracks: list[TrackInfo] = field(default_factory=list)


@dataclass
class TokenCache:
    """In-memory OAuth2 token cache."""

    access_token: str = ""
    expires_at: float = 0.0
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def is_valid(self) -> bool:
        return self.access_token and time.time() < (self.expires_at - TOKEN_BUFFER_SECONDS)

    async def get_token(self, client: httpx.AsyncClient) -> str:
        async with self._lock:
            if self.is_valid():
                return self.access_token
            await self._refresh(client)
            return self.access_token

    async def _refresh(self, client: httpx.AsyncClient) -> None:
        auth = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
        headers = {
            "Authorization": f"Basic {auth}",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        data = {"grant_type": "client_credentials"}
        resp = await client.post(TIDAL_AUTH_URL, headers=headers, data=data, timeout=10.0)
        resp.raise_for_status()
        payload = resp.json()
        self.access_token = payload["access_token"]
        expires_in = payload.get("expires_in", 3600)
        self.expires_at = time.time() + expires_in


# ─── Global State ─────────────────────────────────────────────────────────────

_token_cache = TokenCache()
_stream_instances: list[str] = []
_instances_lock = asyncio.Lock()


def _get_stream_instances() -> list[str]:
    """Get streaming instances from env or defaults."""
    global _stream_instances
    if _stream_instances:
        return _stream_instances
    env_val = os.environ.get("MONOCHROME_STREAM_INSTANCES", "").strip()
    if env_val:
        _stream_instances = [u.strip() for u in env_val.split(",") if u.strip()]
    else:
        _stream_instances = DEFAULT_STREAM_INSTANCES.copy()
    return _stream_instances


# ─── Helper Functions ─────────────────────────────────────────────────────────


def _safe_filename(name: str, max_len: int = 200) -> str:
    """Sanitize string for use as filename."""
    # Remove/replace problematic characters
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    name = name.strip(". ")
    return name[:max_len]


def _parse_duration(duration_str: Optional[str]) -> int:
    """Parse ISO 8601 duration (PT1H2M3S) to seconds."""
    if not duration_str:
        return 0
    match = re.match(r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$", duration_str)
    if not match:
        return 0
    hours = int(match.group(1) or 0)
    minutes = int(match.group(2) or 0)
    seconds = int(match.group(3) or 0)
    return hours * 3600 + minutes * 60 + seconds


def _extract_artwork_url(album: dict[str, Any], size: int = 1280) -> str:
    """Extract artwork URL from TIDAL album object."""
    cover_id = album.get("cover") or album.get("coverArt", {}).get("id")
    if not cover_id:
        return ""
    # TIDAL image URL format: https://resources.tidal.com/images/{uuid}/{size}x{size}.jpg
    uuid_str = cover_id.replace("-", "/")
    return f"https://resources.tidal.com/images/{uuid_str}/{size}x{size}.jpg"


# ─── TIDAL API Client ─────────────────────────────────────────────────────────


class TidalClient:
    """Minimal TIDAL API client for metadata retrieval."""

    def __init__(self) -> None:
        self._client: Optional[httpx.AsyncClient] = None

    async def __aenter__(self) -> "TidalClient":
        self._client = httpx.AsyncClient(timeout=30.0, http2=True)
        return self

    async def __aexit__(self, *args: Any) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None

    @property
    def client(self) -> httpx.AsyncClient:
        if not self._client:
            raise RuntimeError("TidalClient not initialized. Use async context manager.")
        return self._client

    async def _auth_headers(self) -> dict[str, str]:
        token = await _token_cache.get_token(self.client)
        return {"Authorization": f"Bearer {token}"}

    async def _get(self, url: str, params: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        headers = await self._auth_headers()
        headers["Accept"] = "application/json"
        resp = await self.client.get(url, headers=headers, params=params)
        if resp.status_code == 401:
            # Token might have expired, force refresh once
            _token_cache.expires_at = 0
            token = await _token_cache.get_token(self.client)
            headers["Authorization"] = f"Bearer {token}"
            resp = await self.client.get(url, headers=headers, params=params)
        resp.raise_for_status()
        return resp.json()

    # ─── Search ────────────────────────────────────────────────────────────────

    async def search(self, query: str, limit: int = 20) -> list[SearchResult]:
        """Search TIDAL for tracks and albums."""
        # Try v2 search endpoint first
        url = f"{TIDAL_OPENAPI_BASE}/searchResults"
        params = {
            "filter[query]": query,
            "limit": limit,
            "offset": 0,
            "include": "tracks,tracks.artists,tracks.albums,tracks.albums.coverArt,albums,albums.artists,albums.coverArt,artists",
            "countryCode": COUNTRY_CODE,
        }
        try:
            data = await self._get(url, params)
            results = self._parse_search_results(data)
            if results:
                return results
            # Fall back to v1 search endpoint if v2 returned no results
            return await self._search_v1_fallback(query, limit)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                # Fall back to v1 search endpoint
                return await self._search_v1_fallback(query, limit)
            raise

    async def _search_v1_fallback(self, query: str, limit: int) -> list[SearchResult]:
        """Fallback to v1 search endpoint for tracks only."""
        url = f"{TIDAL_API_BASE}/search/tracks"
        params = {
            "query": query,
            "limit": limit,
            "offset": 0,
            "countryCode": COUNTRY_CODE,
        }
        data = await self._get(url, params)
        return self._parse_v1_search_results(data)

    def _parse_v1_search_results(self, data: dict[str, Any]) -> list[SearchResult]:
        """Parse v1 search/tracks response into SearchResult items."""
        results: list[SearchResult] = []
        items = data.get("items", [])
        for item in items:
            track = item.get("item", item)
            track_type = track.get("type")
            if track_type is not None and track_type not in ("track", "item"):
                continue
            track_id = str(track.get("id", ""))
            title = track.get("title", "Unknown Title")
            artists = track.get("artists", [])
            artist_names = [a.get("name", "") for a in artists]
            artist = ", ".join(artist_names) or "Unknown Artist"
            album = track.get("album", {})
            album_title = album.get("title", "")
            artwork_url = _extract_artwork_url(album)
            results.append(
                SearchResult(
                    kind="track",
                    title=title,
                    artist=artist,
                    album=album_title,
                    id=track_id,
                    artwork_url=artwork_url,
                )
            )
        return results

    def _parse_search_results(self, data: dict[str, Any]) -> list[SearchResult]:
        results: list[SearchResult] = []
        included = data.get("included", [])
        included_map = {f"{item['type']}:{item['id']}": item for item in included}

        def get_included(ref: dict[str, str]) -> Optional[dict[str, Any]]:
            return included_map.get(f"{ref['type']}:{ref['id']}")

        def get_artwork_url(album_data: dict[str, Any]) -> str:
            cover_ref = album_data.get("relationships", {}).get("coverArt", {}).get("data")
            if cover_ref:
                cover = get_included(cover_ref)
                if cover:
                    files = cover.get("attributes", {}).get("files", [])
                    if files:
                        href = files[0].get("href", "")
                        # Extract UUID from TIDAL URL
                        match = re.search(r"/images/([a-f0-9-]+)/", href)
                        if match:
                            uuid_str = match.group(1).replace("-", "/")
                            return f"https://resources.tidal.com/images/{uuid_str}/640x640.jpg"
            return ""

        # Parse tracks
        for rel in data.get("data", {}).get("relationships", {}).get("tracks", {}).get("data", []):
            track = get_included(rel)
            if not track:
                continue
            attrs = track.get("attributes", {})
            album_ref = track.get("relationships", {}).get("albums", {}).get("data", [{}])[0]
            album = get_included(album_ref) if album_ref else {}
            artists_refs = track.get("relationships", {}).get("artists", {}).get("data", [])
            artist_names = []
            for ar in artists_refs:
                artist = get_included(ar)
                if artist:
                    artist_names.append(artist.get("attributes", {}).get("name", ""))
            results.append(
                SearchResult(
                    kind="track",
                    title=attrs.get("title", "Unknown Title"),
                    artist=", ".join(artist_names) or "Unknown Artist",
                    album=album.get("attributes", {}).get("title", "") if album else "",
                    id=str(track["id"]),
                    artwork_url=get_artwork_url(album) if album else "",
                )
            )

        # Parse albums
        for rel in data.get("data", {}).get("relationships", {}).get("albums", {}).get("data", []):
            album = get_included(rel)
            if not album:
                continue
            attrs = album.get("attributes", {})
            artists_refs = album.get("relationships", {}).get("artists", {}).get("data", [])
            artist_names = []
            for ar in artists_refs:
                artist = get_included(ar)
                if artist:
                    artist_names.append(artist.get("attributes", {}).get("name", ""))
            results.append(
                SearchResult(
                    kind="album",
                    title=attrs.get("title", "Unknown Album"),
                    artist=", ".join(artist_names) or "Unknown Artist",
                    album=attrs.get("title", ""),
                    id=str(album["id"]),
                    artwork_url=get_artwork_url(album),
                )
            )

        return results

    # ─── Album ─────────────────────────────────────────────────────────────────

    async def get_album(self, album_id: str) -> AlbumInfo:
        """Fetch album with all tracks."""
        # Get album metadata
        album_url = f"{TIDAL_API_BASE}/albums/{album_id}"
        album_data = await self._get(album_url, {"countryCode": COUNTRY_CODE})
        album = album_data.get("album", album_data)

        # Get album tracks
        items_url = f"{TIDAL_API_BASE}/albums/{album_id}/items"
        items_data = await self._get(items_url, {"countryCode": COUNTRY_CODE, "limit": 500})
        items = items_data.get("items", [])

        artwork_url = _extract_artwork_url(album)
        artist_name = album.get("artist", {}).get("name")
        if not artist_name:
            artists = album.get("artists", [])
            if artists:
                artist_name = artists[0].get("name", "Unknown Artist")
            else:
                artist_name = "Unknown Artist"
        release_date = album.get("releaseDate", "")
        total_tracks = album.get("numberOfTracks", len(items))

        tracks: list[TrackInfo] = []
        for idx, item in enumerate(items, 1):
            track = item.get("item", item)
            # Be permissive: accept track if type is missing, "track", or unknown (v1 API quirks)
            track_type = track.get("type")
            if track_type is not None and track_type != "track":
                # Log but continue for non-track types (e.g., videos) in case they're playable
                pass
            track_artists = track.get("artists", [])
            artist_names = [a.get("name", "") for a in track_artists if a.get("name")]
            # Fallback chain for track artist: track artists -> album artist -> "Unknown Artist"
            track_artist = ", ".join(artist_names) if artist_names else artist_name
            # Fallback chain for album artist: track's album artist -> album artist -> track artist -> "Unknown Artist"
            album_artist = (
                track.get("album", {}).get("artist", {}).get("name")
                or artist_name
                or track_artist
                or "Unknown Artist"
            )
            # Ensure track_number is a clean 1..N integer
            raw_track_number = track.get("trackNumber", idx)
            try:
                track_number = int(raw_track_number)
                if track_number < 1:
                    track_number = idx
            except (TypeError, ValueError):
                track_number = idx
            # Ensure track_id exists
            track_id = track.get("id")
            if not track_id:
                continue  # Skip items without ID
            tracks.append(
                TrackInfo(
                    track_id=str(track_id),
                    title=track.get("title", f"Track {idx}"),
                    artist=track_artist,
                    album=album.get("title", ""),
                    album_artist=album_artist,
                    track_number=track_number,
                    total_tracks=total_tracks,
                    duration=int(track.get("duration", 0) or 0),
                    artwork_url=artwork_url,
                    isrc=track.get("isrc", ""),
                    explicit=track.get("explicit", False),
                    release_date=release_date,
                )
            )

        return AlbumInfo(
            album_id=album_id,
            title=album.get("title", "Unknown Album"),
            artist=artist_name,
            artwork_url=artwork_url,
            release_date=release_date,
            total_tracks=total_tracks,
            tracks=tracks,
        )

    # ─── Track ─────────────────────────────────────────────────────────────────

    async def get_track(self, track_id: str) -> TrackInfo:
        """Fetch single track metadata."""
        url = f"{TIDAL_API_BASE}/tracks/{track_id}"
        data = await self._get(url, {"countryCode": COUNTRY_CODE})
        track = data.get("track", data)

        album = track.get("album", {})
        artists = track.get("artists", [])
        artist_names = [a.get("name", "") for a in artists if a.get("name")]
        # Fallback chain for track artist: track artists -> album artist -> "Unknown Artist"
        track_artist = ", ".join(artist_names) if artist_names else album.get("artist", {}).get("name", "Unknown Artist")
        # Fallback chain for album artist: track's album artist -> album artist -> track artist -> "Unknown Artist"
        album_artist = (
            album.get("artist", {}).get("name")
            or track_artist
            or "Unknown Artist"
        )
        artwork_url = _extract_artwork_url(album)

        # Ensure track_number is a clean integer
        raw_track_number = track.get("trackNumber", 1)
        try:
            track_number = int(raw_track_number)
            if track_number < 1:
                track_number = 1
        except (TypeError, ValueError):
            track_number = 1

        # Ensure total_tracks is a clean integer
        raw_total_tracks = album.get("numberOfTracks", 1)
        try:
            total_tracks = int(raw_total_tracks)
            if total_tracks < 1:
                total_tracks = 1
        except (TypeError, ValueError):
            total_tracks = 1

        return TrackInfo(
            track_id=str(track.get("id", track_id)),
            title=track.get("title", "Unknown Title"),
            artist=track_artist,
            album=album.get("title", ""),
            album_artist=album_artist,
            track_number=track_number,
            total_tracks=total_tracks,
            duration=int(track.get("duration", 0) or 0),
            artwork_url=artwork_url,
            isrc=track.get("isrc", ""),
            explicit=track.get("explicit", False),
            release_date=album.get("releaseDate", ""),
        )


# ─── Monochrome Stream Client ─────────────────────────────────────────────────


class MonochromeStreamClient:
    """Client for fetching audio streams from Monochrome instances with failover."""

    def __init__(self) -> None:
        self._client: Optional[httpx.AsyncClient] = None
        self._instances = _get_stream_instances()

    async def __aenter__(self) -> "MonochromeStreamClient":
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(30.0, connect=10.0, read=60.0),
            headers=MONOCHROME_HEADERS,
            follow_redirects=True,
            http2=True,
        )
        return self

    async def __aexit__(self, *args: Any) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None

    @property
    def client(self) -> httpx.AsyncClient:
        if not self._client:
            raise RuntimeError("MonochromeStreamClient not initialized. Use async context manager.")
        return self._client

    async def get_stream_url(self, track_id: str, quality: str = "HI_RES_LOSSLESS") -> dict[str, Any]:
        """Get stream info from Monochrome instance with failover."""
        last_error: Optional[Exception] = None

        for instance in self._instances:
            try:
                url = urljoin(instance.rstrip("/") + "/", f"track/?id={track_id}&quality={quality}")
                resp = await self.client.get(url)
                if resp.status_code == 404:
                    continue
                resp.raise_for_status()
                data = resp.json()
                if data.get("url") or data.get("manifest"):
                    return data
            except (httpx.HTTPError, json.JSONDecodeError) as exc:
                last_error = exc
                continue

        # Fallback to LOSSLESS if HI_RES_LOSSLESS failed
        if quality == "HI_RES_LOSSLESS":
            return await self.get_stream_url(track_id, "LOSSLESS")

        raise StreamError(f"All Monochrome instances failed. Last error: {last_error}")

    async def download_manifest(self, manifest_url: str) -> bytes:
        """Download manifest content (Base64 JSON or MPD XML)."""
        resp = await self.client.get(manifest_url)
        resp.raise_for_status()
        content = resp.content
        logger.debug("Downloaded manifest from %s (%d bytes)", manifest_url, len(content))
        return content


# ─── Audio Processing ─────────────────────────────────────────────────────────


async def _decode_manifest(manifest_data: bytes) -> Optional[str]:
    """Decode manifest to get direct audio URL.
    Returns the direct FLAC audio URL, or None if manifest is MPD XML.
    """
    # Try Base64 JSON first (Monochrome format)
    try:
        decoded = base64.b64decode(manifest_data).decode("utf-8")
        manifest = json.loads(decoded)
        urls = manifest.get("urls", [])
        if urls:
            logger.debug("Decoded Base64 JSON manifest, found %d URL(s)", len(urls))
            return urls[0]
    except (base64.binascii.Error, json.JSONDecodeError, UnicodeDecodeError):
        pass

    # Try direct JSON (some instances return plain JSON)
    try:
        manifest = json.loads(manifest_data.decode("utf-8"))
        urls = manifest.get("urls", [])
        if urls:
            logger.debug("Decoded plain JSON manifest, found %d URL(s)", len(urls))
            return urls[0]
    except (json.JSONDecodeError, UnicodeDecodeError):
        pass

    # Check if it's MPD XML (DASH manifest)
    if manifest_data.strip().startswith(b"<?xml") or b"<MPD" in manifest_data[:200]:
        logger.debug("Detected MPD XML manifest")
        return None  # Signal that this is MPD XML

    # Assume it's an MPD (DASH manifest) - save to temp file and extract via ffmpeg
    # We'll handle MPD by letting ffmpeg process it directly in _download_audio
    raise StreamError("Unable to decode manifest: not Base64 JSON, plain JSON, or recognized format")


async def _download_audio(
    stream_client: MonochromeStreamClient,
    audio_url: str,
    output_path: Path,
    progress_callback: Optional[Callable[[int], None]] = None,
) -> None:
    """Download audio file with progress reporting."""
    # For direct URLs, use httpx with streaming
    # For MPD URLs, use ffmpeg
    if audio_url.endswith(".mpd") or "manifest.mpd" in audio_url:
        await _download_via_ffmpeg(stream_client, audio_url, output_path, progress_callback)
    else:
        await _download_direct(stream_client, audio_url, output_path, progress_callback)


async def _download_direct(
    stream_client: MonochromeStreamClient,
    url: str,
    output_path: Path,
    progress_callback: Optional[Callable[[int], None]] = None,
) -> None:
    """Direct HTTP download with progress."""
    async with stream_client.client.stream("GET", url) as resp:
        resp.raise_for_status()
        total = int(resp.headers.get("content-length", 0))
        downloaded = 0
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, "wb") as f:
            async for chunk in resp.aiter_bytes(chunk_size=8192):
                f.write(chunk)
                downloaded += len(chunk)
                if progress_callback and total > 0:
                    progress_callback(int(downloaded * 100 / total))


async def _download_via_ffmpeg(
    stream_client: MonochromeStreamClient,
    mpd_url: str,
    output_path: Path,
    progress_callback: Optional[Callable[[int], None]] = None,
) -> None:
    """Download and convert via ffmpeg from MPD manifest."""
    output_path.parent.mkdir(parents=True, exist_ok=True)

    # ffmpeg command: copy audio stream directly to FLAC container
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        mpd_url,
        "-c:a",
        "copy",
        "-f",
        "flac",
        str(output_path),
    ]

    logger.info("Starting ffmpeg download for %s -> %s", mpd_url, output_path)
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    # Monitor progress by checking file size (approximate)
    # Note: ffmpeg doesn't provide easy progress for MPD input
    # We'll simulate progress
    last_size = 0
    while proc.returncode is None:
        await asyncio.sleep(0.5)
        if output_path.exists():
            size = output_path.stat().st_size
            if progress_callback and size > last_size:
                # Rough estimate - we don't know total size for MPD
                progress_callback(min(99, int(size / 1024 / 1024 * 10)))  # ~10% per MB
            last_size = size

    stdout, stderr = await proc.communicate()
    if proc.returncode != 0:
        error_msg = stderr.decode("utf-8", errors="ignore") if stderr else "Unknown ffmpeg error"
        logger.error("ffmpeg failed for %s: %s", mpd_url, error_msg)
        raise DownloadError(f"ffmpeg failed: {error_msg}")

    logger.info("ffmpeg download completed: %s", output_path)
    if progress_callback:
        progress_callback(100)


# ─── Tag Writing ──────────────────────────────────────────────────────────────


async def _write_flac_tags(
    file_path: Path,
    track: TrackInfo,
    cover_data: Optional[bytes] = None,
) -> None:
    """Write FLAC tags using mutagen."""
    def _write() -> None:
        audio = FLAC(file_path)
        audio["title"] = track.title
        audio["artist"] = track.artist
        audio["album"] = track.album
        audio["albumartist"] = track.album_artist
        audio["tracknumber"] = str(track.track_number)
        audio["totaltracks"] = str(track.total_tracks)
        if track.isrc:
            audio["isrc"] = track.isrc
        if track.release_date:
            audio["date"] = track.release_date[:4]  # Year only
        if track.explicit:
            audio["explicit"] = "1"

        if cover_data:
            picture = Picture()
            picture.type = 3  # Cover (front)
            picture.mime = "image/jpeg"
            picture.desc = "Cover"
            picture.data = cover_data
            audio.clear_pictures()
            audio.add_picture(picture)

        audio.save()

    await asyncio.to_thread(_write)


async def _download_cover(artwork_url: str) -> Optional[bytes]:
    """Download cover image."""
    if not artwork_url:
        return None
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(artwork_url)
            resp.raise_for_status()
            return resp.content
    except Exception:
        return None


# ─── Public API Functions ─────────────────────────────────────────────────────


async def search_monochrome(query: str) -> list[SearchResult]:
    """Search Monochrome (via TIDAL API) for tracks and albums."""
    async with TidalClient() as client:
        return await client.search(query)


async def get_monochrome_album(item_id: str) -> AlbumInfo:
    """Get album details with all tracks."""
    async with TidalClient() as client:
        return await client.get_album(item_id)


async def get_monochrome_track_info(item_id: str) -> TrackInfo:
    """Get single track details."""
    async with TidalClient() as client:
        return await client.get_track(item_id)


async def download_monochrome_track(
    track_id: str,
    destination: Path,
    title: str,
    artist: str,
    album: str,
    album_artist: str,
    track_number: int,
    total_tracks: int,
    progress_callback: Optional[Callable[[int], None]] = None,
) -> Path:
    """Download a track from Monochrome instances and save as tagged FLAC."""
    # Get track metadata for tags and artwork
    track_info = await get_monochrome_track_info(track_id)

    # Override with provided metadata if different
    track_info.title = title or track_info.title
    track_info.artist = artist or track_info.artist
    track_info.album = album or track_info.album
    track_info.album_artist = album_artist or track_info.album_artist
    track_info.track_number = track_number or track_info.track_number
    track_info.total_tracks = total_tracks or track_info.total_tracks

    # Build output path: destination / Artists / safe_artist / safe_album / NN - Title.flac
    safe_artist = _safe_filename(track_info.album_artist)
    safe_album = _safe_filename(track_info.album)
    safe_title = _safe_filename(track_info.title)
    filename = f"{track_info.track_number:02d} - {safe_title}.flac"
    output_path = destination / "Artists" / safe_artist / safe_album / filename

    # Get stream info from Monochrome
    async with MonochromeStreamClient() as stream_client:
        stream_data = await stream_client.get_stream_url(track_id, "HI_RES_LOSSLESS")

        # Extract manifest/audio URL from stream data
        manifest_url = stream_data.get("url") or stream_data.get("manifest")
        if not manifest_url:
            raise StreamError("No manifest URL in stream response")

        logger.info("Got stream data for track %s: keys=%s", track_id, list(stream_data.keys()))

        # Handle different manifest types:
        # - HTTP URL: could be direct audio URL or manifest URL
        # - Base64 encoded JSON (Monochrome format)
        # - Raw JSON
        # - MPD XML (DASH manifest)
        audio_url = None
        manifest_data = None

        if isinstance(manifest_url, str) and (manifest_url.startswith("http://") or manifest_url.startswith("https://")):
            # It's a URL - download it to determine type
            manifest_data = await stream_client.download_manifest(manifest_url)
            # Try to decode as base64 JSON first
            audio_url = await _decode_manifest(manifest_data)
            if not audio_url:
                # If _decode_manifest didn't return a URL, it might be MPD XML
                # Check if it's XML (MPD)
                if manifest_data.strip().startswith(b"<?xml") or b"<MPD" in manifest_data[:200]:
                    # Write MPD to temp file and use ffmpeg
                    with tempfile.NamedTemporaryFile(suffix=".mpd", delete=False) as tmp:
                        tmp.write(manifest_data)
                        tmp_path = Path(tmp.name)
                    try:
                        logger.info("Processing MPD manifest via ffmpeg: %s", tmp_path)
                        await _download_via_ffmpeg(stream_client, tmp_path.as_uri(), output_path, progress_callback)
                    finally:
                        try:
                            tmp_path.unlink()
                        except Exception:
                            pass
                    # Audio downloaded via ffmpeg, skip direct download
                    audio_url = None
                else:
                    # Assume it's a direct audio URL
                    audio_url = manifest_url
        else:
            # Not a URL - treat as inline manifest data (base64 JSON, raw JSON, or MPD XML)
            manifest_data = manifest_url.encode() if isinstance(manifest_url, str) else manifest_url
            audio_url = await _decode_manifest(manifest_data)
            if not audio_url:
                # Check if it's MPD XML
                if manifest_data.strip().startswith(b"<?xml") or b"<MPD" in manifest_data[:200]:
                    with tempfile.NamedTemporaryFile(suffix=".mpd", delete=False) as tmp:
                        tmp.write(manifest_data)
                        tmp_path = Path(tmp.name)
                    try:
                        logger.info("Processing inline MPD manifest via ffmpeg: %s", tmp_path)
                        await _download_via_ffmpeg(stream_client, tmp_path.as_uri(), output_path, progress_callback)
                    finally:
                        try:
                            tmp_path.unlink()
                        except Exception:
                            pass
                    audio_url = None

        # Download audio if we have a direct URL
        if audio_url:
            logger.info("Downloading direct audio URL for track %s", track_id)
            await _download_audio(stream_client, audio_url, output_path, progress_callback)

    # Download and embed cover art (only after successful audio download)
    cover_data = await _download_cover(track_info.artwork_url)

    # Write FLAC tags
    await _write_flac_tags(output_path, track_info, cover_data)

    # Also save cover.jpg in album directory (only after successful download)
    if cover_data:
        cover_path = output_path.parent / "cover.jpg"
        try:
            cover_path.write_bytes(cover_data)
            logger.debug("Saved cover.jpg to %s", cover_path)
        except Exception as exc:
            logger.warning("Failed to save cover.jpg: %s", exc)

    return output_path
