"""Read-only artist catalogue and structured music navigation references."""

import asyncio
from collections import OrderedDict
from datetime import date
import re
import time

import httpx

from app.services import provider_limits

from app.services import library_intelligence as library


CATALOGS = {"deezer", "spotify", "tidal", "qobuz", "apple", "amazon"}
PARTS = {"profile": 1800, "releases": 600, "top": 900, "related": 1800}
PAGE_SIZE = 20
_cache = OrderedDict()
_inflight = {}
_slots = asyncio.Semaphore(2)
_retry_at = 0.0


class CatalogError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def identifier(value, catalog):
    pattern = {"amazon": r"[A-Z0-9]{10}", "spotify": r"[a-zA-Z0-9]{22}"}.get(catalog, r"[0-9]{1,20}")
    candidate = str(value or "")
    return candidate if catalog in CATALOGS and re.fullmatch(pattern, candidate) else ""


def reference(value, kind):
    ref = library.reference(value, kind)
    if ref:
        catalog, _, value = ref.split(":")
        if native := identifier(value, catalog):
            return {"catalog": catalog, "id": native}
    return {}


def _image(row, *fields, artwork_ok):
    return next((row[field] for field in fields
                 if isinstance(row.get(field), str) and artwork_ok(row[field])), "")


def person(row, artwork_ok, catalog="deezer"):
    if not isinstance(row, dict):
        return {}
    name = str(row.get("name") or row.get("title") or "").strip()
    if not name:
        return {}
    links = row.get("external_urls")
    links = links if isinstance(links, dict) else {}
    ref = reference(row.get("link") or row.get("url") or row.get("external_url") or row.get("uri")
                    or links.get(catalog), "artist")
    if not ref and catalog and (native := identifier(row.get("id"), catalog)):
        ref = {"catalog": catalog, "id": native}
    albums = row.get("nb_album")
    return {"name": name, **ref, "picture_url": _image(row, "picture_xl", "picture_big", artwork_ok=artwork_ok),
            **({"album_count": albums} if type(albums) is int and albums > 0 else {})}


def navigation(item, kind, artwork_ok):
    raw = item.get("raw")
    raw = raw if isinstance(raw, dict) else {}
    detail = item.get("ownership_metadata")
    detail = detail if isinstance(detail, dict) else {}
    refs = {entity: next((ref for key in ("url", "external_url", "album_url")
                          if (ref := reference(item.get(key), entity))), {})
            for entity in ("track", "album")}
    raw_album = raw.get("album")
    if not refs["album"] and isinstance(raw_album, dict):
        refs["album"] = reference(raw_album.get("link") or raw_album.get("url"), "album")
        catalog = refs[kind].get("catalog")
        if not refs["album"] and catalog and (native := identifier(raw_album.get("id"), catalog)):
            refs["album"] = {"catalog": catalog, "id": native}
    if not refs["album"] and refs[kind].get("catalog"):
        catalog = refs[kind]["catalog"]
        if native := identifier(raw.get("album_id"), catalog):
            refs["album"] = {"catalog": catalog, "id": native}
    credits = item.get("contributors") or raw.get("contributors") or raw.get("artists") or raw.get("artist")
    if isinstance(credits, dict):
        credits = [credits]
    catalog = refs[kind].get("catalog")
    artists = [artist for row in credits if (artist := person(row, artwork_ok, catalog))] if isinstance(credits, list) else []
    name = item.get("artist")
    if not artists and isinstance(name, str) and name:
        primary = person({"name": name, "id": raw.get("artist_id")}, artwork_ok, catalog)
        artists = [primary]
    album = item.get("album")
    if isinstance(raw_album, dict):
        album = raw_album.get("title") or raw_album.get("name") or album
    album = album if isinstance(album, str) else ""
    identity = library.describe(item, kind)
    return {
        "ref": refs[kind], "artists": artists,
        "album": {"kind": "album", "title": album, "artist": name, "navigation": {"ref": refs["album"]}}
        if album and kind == "track" else None,
        "version": str(raw.get("version") or detail.get("version") or ""),
        "isrc": identity["isrc"], "duration_ms": identity["duration"], "barcode": identity["barcode"],
        "explicit": detail.get("explicit") if isinstance(detail.get("explicit"), bool)
        else raw.get("explicit_lyrics") if isinstance(raw.get("explicit_lyrics"), bool) else None,
    }


def _release_date(value):
    try:
        return date.fromisoformat(value).isoformat() if len(value) == 10 else ""
    except (TypeError, ValueError):
        return ""


def deezer_item(row, kind, artwork_ok, artist=None):
    if not isinstance(row, dict) or not identifier(row.get("id"), "deezer") or not row.get("title"):
        return None
    artist = row.get("artist") or artist or {}
    if not isinstance(artist, dict):
        artist = {}
    album = row if kind == "album" else row.get("album") or {}
    if not isinstance(album, dict):
        album = {}
    album_id = identifier(album.get("id"), "deezer")
    album_url = f"https://www.deezer.com/album/{album_id}" if album_id else ""
    url = f"https://www.deezer.com/{kind}/{row['id']}"
    item = {
        "kind": kind, "title": str(row["title"]), "artist": str(artist.get("name") or ""),
        "album": str(album.get("title") or ""), "url": url, "external_url": url, "album_url": album_url,
        "artwork_url": _image(album, "cover_xl", "cover_big", "cover_medium", artwork_ok=artwork_ok),
        "isrc": str(row.get("isrc") or ""), "duration_seconds": row.get("duration"),
        "barcode": str(album.get("upc") or ""),
        "ownership_metadata": {"explicit": row.get("explicit_lyrics")},
        "release_date": _release_date(album.get("release_date")),
        "release_type": str(album.get("record_type") or "").casefold(),
        "raw": {**row, "artist": artist, "album": album},
    }
    return item


async def _fetch(path, params):
    global _retry_at
    async with _slots:
        if time.monotonic() < _retry_at or provider_limits.until("deezer-catalog"):
            raise CatalogError(429, "Catalogo artista temporaneamente sospeso.")
        try:
            async with httpx.AsyncClient(timeout=7) as client:
                response = await client.get("https://api.deezer.com" + path, params=params)
            if response.status_code == 429:
                _suspend(response)
            if response.status_code in (502, 503) or response.headers.get("Retry-After"):
                provider_limits.observe("deezer-catalog", response, reported=False, origin="http")
            response.raise_for_status()
            payload = response.json()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                return None
            raise CatalogError(502, "Catalogo artista temporaneamente non disponibile.") from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise CatalogError(502, "Catalogo artista temporaneamente non disponibile.") from exc
        if not isinstance(payload, dict):
            raise CatalogError(502, "Risposta del catalogo artista non valida.")
        if error := payload.get("error"):
            code = error.get("code") if isinstance(error, dict) else None
            if code == 800:
                return None
            if code == 4:
                _suspend(response)
            raise CatalogError(502, "Risposta del catalogo artista non disponibile.")
        return payload


def _suspend(response):
    global _retry_at
    delay = provider_limits.observe("deezer-catalog", response, status=429, reported=False, origin="http")
    _retry_at = max(_retry_at, time.monotonic() + delay)
    raise CatalogError(429, "Catalogo artista temporaneamente sospeso.")


async def _populate(key, path, params, ttl):
    try:
        result = await _fetch(path, params)
        fresh = ttl if result and result.get("data", True) else 60
        _cache[key] = (time.monotonic() + fresh, result)
        _cache.move_to_end(key)
        while len(_cache) > 400:
            _cache.popitem(last=False)
        return result
    finally:
        _inflight.pop(key, None)


def _observe_task(task):
    if not task.cancelled():
        task.exception()


async def _read(path, params=None, ttl=600):
    key = path, tuple(sorted((params or {}).items()))
    cached = _cache.get(key)
    if cached and time.monotonic() < cached[0]:
        _cache.move_to_end(key)
        return cached[1]
    task = _inflight.get(key)
    if task is None:
        if len(_inflight) >= 24:
            raise CatalogError(503, "Catalogo artista occupato. Riprova tra poco.")
        task = asyncio.create_task(_populate(key, path, params, ttl))
        task.add_done_callback(_observe_task)
        _inflight[key] = task
    return await asyncio.shield(task)


async def resolve_artist(name, artwork_ok):
    payload = await _read("/search/artist", {"q": name, "limit": 12}, 1800) or {}
    exact = {}
    target = library.normalized(name)
    for row in payload.get("data", []):
        artist = person(row, artwork_ok)
        if artist.get("id") and library.normalized(artist["name"]) == target:
            exact[artist["id"]] = artist
    return list(exact.values())


async def artist_part(native, part, page, artwork_ok, artist=None):
    path = f"/artist/{native}"
    if part == "profile":
        payload = await _read(path, ttl=PARTS[part])
        profile = person(payload, artwork_ok)
        if profile.get("id") != native:
            raise CatalogError(404, "Artista non trovato.")
        return profile
    suffix = "albums" if part == "releases" else part
    payload = await _read(f"{path}/{suffix}", {"limit": PAGE_SIZE, "index": page * PAGE_SIZE}, PARTS[part])
    data = (payload or {}).get("data") or []
    if part == "related":
        items = [value for row in data if (value := person(row, artwork_ok)) and value.get("id")]
    else:
        items = [value for row in data if
                 (value := deezer_item(row, "album" if part == "releases" else "track", artwork_ok, artist))]
    return items, page + 1 if (payload or {}).get("next") and data else None


async def collaborations(native, artwork_ok):
    payload = await _read(f"/artist/{native}/top", {"limit": PAGE_SIZE, "index": 0}, PARTS["top"]) or {}
    rows = [row for row in payload.get("data", []) if isinstance(row, dict)]
    advertised = []
    selected = []
    for row in rows:
        credits = _credited_artists(row)
        if native in credits and len(credits) > 1:
            selected.append(row)
        elif (identifier(row.get("id"), "deezer") and
              re.search(r"\b(?:feat\.?|featuring|with)\b", str(row.get("title") or ""), re.I)):
            advertised.append(str(row["id"]))
    # Title annotations only identify useful detail requests. Publication
    # requires structured credits and the requested artist's native ID.
    for track_id in advertised[:4]:
        row = await _read(f"/track/{track_id}", ttl=900)
        if row and identifier(row.get("id"), "deezer") == track_id:
            credits = _credited_artists(row)
            if native in credits and len(credits) > 1:
                selected.append(row)
    return [value for row in selected if (value := deezer_item(row, "track", artwork_ok))]


def _credited_artists(row):
    return {identifier(credit.get("id"), "deezer") for credit in row.get("contributors") or []
            if isinstance(credit, dict) and identifier(credit.get("id"), "deezer")
            and str(credit.get("role") or "main").casefold() in {"main", "featured", "artist", "featuring"}}


async def deezer_preview(native, refresh=False):
    path = f"/track/{native}"
    if refresh:
        _cache.pop((path, ()), None)
    row = await _read(path, ttl=600)
    if row and identifier(row.get("id"), "deezer") == native:
        return str(row.get("preview") or "")
    return ""


async def native_deezer(kind, native, artwork_ok):
    row = await _read(f"/{kind}/{native}", ttl=600)
    if not row or identifier(row.get("id"), "deezer") != native:
        return None
    item = deezer_item(row, kind, artwork_ok)
    if item and kind == "album":
        for key in ("numberOfTracks", "nb_tracks"):
            value = row.get(key)
            if isinstance(value, int) and value > 0:
                item["total_tracks"] = value
                break
        # The existing preview path uses the raw track list as a fallback.
        # Keep the native links, positions and credits from the verified release.
        tracks = row.get("tracks")
        if isinstance(tracks, dict) and isinstance(tracks.get("data"), list):
            item["tracks"] = [
                {**track, "name": track.get("title"), "external_url": f"https://www.deezer.com/track/{track_id}",
                 "album": item["title"], "album_url": item["url"],
                 "track_number": track.get("track_position"), "disc_number": track.get("disk_number")}
                for track in tracks["data"] if isinstance(track, dict)
                and (track_id := identifier(track.get("id"), "deezer"))
            ]
    return item


def same_publication(left, right, kind):
    a, b = library.describe(left, kind), library.describe(right, kind)
    if a["catalog"] and a["catalog"] == b["catalog"]:
        return True
    if not a["title"] or (a["title"], a["credits"], a["version"]) != (b["title"], b["credits"], b["version"]):
        return False
    if kind == "album":
        return bool(a["barcode"] and a["barcode"] == b["barcode"])
    if not a["album"] or a["album"] != b["album"] or not a["isrc"] or a["isrc"] != b["isrc"]:
        return False
    return not (a["duration"] and b["duration"] and abs(a["duration"] - b["duration"]) > 2000)
