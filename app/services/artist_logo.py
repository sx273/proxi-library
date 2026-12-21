"""Optional Apple artist logos, with isolated rate limiting and AppData cache."""

import asyncio
from contextlib import closing
from html.parser import HTMLParser
import json
import re
import sqlite3
import struct
import subprocess
import time
from urllib.parse import urlsplit

import httpx

from app.services.library_intelligence import normalized
from app.services.provider_limits import retry_seconds


LOGO_TTL = 28 * 86400
MISSING_TTL = 3 * 86400
TEMPORARY_TTL = 120
MAX_DOCUMENT = 6 * 1024 * 1024
MAX_PNG = 2 * 1024 * 1024
MAX_WIDTH = 1200
MAX_HEIGHT = 480


class LogoUnavailable(Exception):
    pass


class LogoCooldown(LogoUnavailable):
    pass


class EmbeddedData(HTMLParser):
    def __init__(self):
        super().__init__()
        self.documents = []
        self.reading = False

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            attrs = dict(attrs)
            self.reading = (attrs.get("id") in {"serialized-server-data", "__NEXT_DATA__"}
                            or attrs.get("type") == "application/json")

    def handle_endtag(self, tag):
        if tag == "script":
            self.reading = False

    def handle_data(self, data):
        if self.reading:
            try:
                self.documents.append(json.loads(data))
            except (ValueError, RecursionError):
                pass


def logo_url(document, artist_id, name):
    parser = EmbeddedData()
    parser.feed(document)
    urls = set()
    explicit_urls = set()
    stack = [(payload, None) for payload in parser.documents]
    while stack:
        node, owner = stack.pop()
        if isinstance(node, list):
            stack.extend((child, owner) for child in node)
        if not isinstance(node, dict):
            continue
        if node.get("type") in {"artist", "artists"} or "artistLogo" in node:
            identity = node.get("artistId") or node.get("adamId") or node.get("id")
            if re.fullmatch(r"[0-9]{1,20}", str(identity)):
                owner = str(identity)
        stack.extend((child, owner) for key, child in node.items()
                     if key != "artistLogo" and "related" not in key.lower() and "similar" not in key.lower())
        logo = node.get("artistLogo")
        logo_name = node.get("artistName") or node.get("name")
        if (not isinstance(logo, dict) or owner not in (None, artist_id)
                or isinstance(logo_name, str) and normalized(logo_name) != normalized(name)):
            continue
        info = logo.get("dictionary", logo)
        if not isinstance(info, dict):
            continue
        url = info.get("url")
        width, height = info.get("width", logo.get("width")), info.get("height", logo.get("height"))
        if not isinstance(url, str) or type(width) is not int or type(height) is not int or min(width, height) <= 0:
            continue
        scale = min(1, MAX_WIDTH / width, MAX_HEIGHT / height)
        url = (url.replace("{w}", str(max(1, round(width * scale))))
               .replace("{h}", str(max(1, round(height * scale))))
               .replace("{c}", "bb").replace("{f}", "png"))
        try:
            target = urlsplit(url)
            if (target.scheme == "https" and re.fullmatch(r"is[0-9]+(?:-ssl)?\.mzstatic\.com", target.netloc)
                    and target.path.endswith(".png") and not target.query and not target.fragment
                    and "{" not in url and "}" not in url and not any(char.isspace() for char in url)):
                (explicit_urls if owner else urls).add(url)
        except ValueError:
            continue
    candidates = explicit_urls or urls
    return next(iter(candidates)) if len(candidates) == 1 else None


def transparent_png(png):
    if (len(png) < 33 or not png.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
            or not png.endswith(b"\x00\x00\x00\x00IEND\xaeB\x60\x82")):
        return False
    width, height = struct.unpack_from(">II", png, 16)
    if not (0 < width <= MAX_WIDTH and 0 < height <= MAX_HEIGHT):
        return False
    try:
        decoded = subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-threads", "1",
             "-protocol_whitelist", "pipe", "-f", "png_pipe", "-i", "pipe:0",
             "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgba", "-threads", "1", "pipe:1"],
            input=png, capture_output=True, timeout=3, check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    if len(decoded) != width * height * 4:
        return False
    alpha = decoded[3::4]
    return min(alpha) < 255 and max(alpha) > 0


def _release_key(title):
    return normalized(re.sub(r"\s+-\s+(?:single|ep)$", "", str(title or ""), flags=re.I))


def _year(date):
    return str(date or "")[:4]


def match_artist(name, releases, candidates, albums):
    local = {}
    for item in releases:
        title = _release_key(item.get("title"))
        if title and title != normalized(name):
            local.setdefault(title, set()).add(_year(item.get("release_date")))
    scores = {}
    for row in albums:
        if not isinstance(row, dict) or row.get("collectionType") != "Album":
            continue
        artist_id = str(row.get("artistId"))
        if artist_id not in candidates or normalized(row.get("artistName") or "") != normalized(name):
            continue
        title = _release_key(row.get("collectionName"))
        if title in local and _year(row.get("releaseDate")) in local[title] - {""}:
            scores.setdefault(artist_id, set()).add(title)
    if len(scores) != 1:
        return None
    artist_id, matches = next(iter(scores.items()))
    return artist_id if len(matches) >= (2 if len(candidates) > 1 else 1) else None


class ArtistLogos:
    def __init__(self, path):
        self.path = path
        self.inflight = {}
        self.slots = asyncio.Semaphore(3)
        self.cooldown_until = 0

    def _cache(self, key, *, save=None, image=False):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS artist_logos (
                id TEXT PRIMARY KEY, expires REAL NOT NULL, png BLOB)""")
            if save:
                png, ttl = save
                db.execute("DELETE FROM artist_logos WHERE expires <= ?", (time.time(),))
                db.execute("""INSERT INTO artist_logos VALUES (?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET expires = excluded.expires, png = excluded.png
                    WHERE artist_logos.id != 'cooldown' OR excluded.expires > artist_logos.expires
                    """, (key, time.time() + ttl, png))
                return None
            value = "png" if image else "png IS NOT NULL"
            return db.execute(f"SELECT {value} FROM artist_logos WHERE id = ? AND expires > ?",
                              (key, time.time())).fetchone()

    async def image(self, native):
        try:
            row = await asyncio.to_thread(self._cache, native, image=True)
            return row[0] if row else None
        except (OSError, sqlite3.Error):
            return None

    async def get(self, native, load_evidence):
        try:
            cached = await asyncio.to_thread(self._cache, native)
            if cached and cached[0]:
                return True
            if await asyncio.to_thread(self._cache, f"v2:{native}") is not None:
                return False
            task = self.inflight.get(native)
            if task is None:
                if len(self.inflight) >= 4:
                    return False
                task = self.inflight[native] = asyncio.create_task(self._resolve(native, load_evidence))
            return await asyncio.shield(task)
        except (OSError, sqlite3.Error):
            return False

    async def _resolve(self, native, load_evidence):
        try:
            async with self.slots:
                if await asyncio.to_thread(self._cache, "cooldown") is not None:
                    return False
                try:
                    profile, releases = await load_evidence()
                    async with httpx.AsyncClient(timeout=httpx.Timeout(3), follow_redirects=False,
                                                 trust_env=False) as client:
                        png = await self._find(client, profile["name"], releases)
                except LogoCooldown:
                    return False
                except (httpx.HTTPError, LogoUnavailable, ValueError, RecursionError):
                    await asyncio.to_thread(self._cache, f"v2:{native}", save=(None, TEMPORARY_TTL))
                    return False
                await asyncio.to_thread(self._cache, native if png else f"v2:{native}",
                                        save=(png, LOGO_TTL if png else MISSING_TTL))
                return png is not None
        finally:
            self.inflight.pop(native, None)

    async def _read(self, client, url, *, params=None, limit=MAX_DOCUMENT):
        if self.cooldown_until > time.time() or await asyncio.to_thread(self._cache, "cooldown") is not None:
            raise LogoCooldown
        # Another request may have received a 429 while this one checked SQLite.
        if self.cooldown_until > time.time():
            raise LogoCooldown
        async with asyncio.timeout(5), client.stream("GET", url, params=params) as response:
            if response.status_code == 429:
                delay = retry_seconds(response.headers.get("Retry-After"), time.time())
                delay = 60 if delay is None else delay
                self.cooldown_until = max(self.cooldown_until, time.time() + delay)
                await asyncio.to_thread(self._cache, "cooldown", save=(None, delay))
                raise LogoCooldown
            response.raise_for_status()
            body = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=65536):
                body.extend(chunk)
                if len(body) > limit:
                    raise LogoUnavailable
            return bytes(body)

    async def _find(self, client, name, releases):
        storefront = {"country": "IT", "media": "music"}
        try:
            results = json.loads(await self._read(client, "https://itunes.apple.com/search", params={
                **storefront, "term": name, "entity": "musicArtist", "attribute": "artistTerm", "limit": 25,
            }))
            if not isinstance(results, dict) or not isinstance(results.get("results"), list):
                raise LogoUnavailable
            candidates = {}
            for row in results.get("results", []):
                if not isinstance(row, dict):
                    continue
                artist_id = str(row.get("artistId"))
                if re.fullmatch(r"[0-9]{1,20}", artist_id) and normalized(row.get("artistName") or "") == normalized(name):
                    candidates[artist_id] = row
            if not (1 <= len(candidates) <= 6):
                return None
            if len(candidates) == 1:
                artist_id = next(iter(candidates))
            else:
                catalog = json.loads(await self._read(client, "https://itunes.apple.com/lookup", params={
                    **storefront, "id": ",".join(candidates), "entity": "album", "limit": 40,
                }))
                if not isinstance(catalog, dict) or not isinstance(catalog.get("results"), list):
                    raise LogoUnavailable
                artist_id = match_artist(name, releases, candidates, catalog["results"])
                if not artist_id:
                    return None
            slug = re.sub(r"[^a-z0-9]+", "-", normalized(name)).strip("-") or "artist"
            link = urlsplit(str(candidates[artist_id].get("artistLinkUrl") or ""))
            if link.hostname == "music.apple.com" and (match := re.fullmatch(
                rf"/it/artist/([a-zA-Z0-9%-]+)/{artist_id}", link.path
            )):
                slug = match[1]
            document = await self._read(client, f"https://music.apple.com/it/artist/{slug}/{artist_id}")
            url = logo_url(document.decode("utf-8", errors="replace"), artist_id, name)
            if not url:
                return None
            png = await self._read(client, url, limit=MAX_PNG)
            return png if await asyncio.to_thread(transparent_png, png) else None
        except TimeoutError as exc:
            raise LogoUnavailable from exc
