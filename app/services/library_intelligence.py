"""Read-only audio inspection and persistent library ownership."""
import json
import logging
import os
import re
import sqlite3
import stat
import subprocess
import threading
import time
import unicodedata
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

from app.services.library_storage import matches_identity

logger = logging.getLogger("proxi-library.index")
EXTENSIONS = {".flac", ".mp3", ".m4a", ".mp4", ".aac", ".ogg", ".opus", ".wav", ".alac", ".aiff", ".eac3"}
SKIP = {"__pycache__", "node_modules", "venv", "@eaDir", "#recycle"}
VARIANT = re.compile(
    r"\b(remix|mix|live|acoustic|instrumental|karaoke|clean|explicit|remaster(?:ed)?|radio edit|"
    r"edit|demo|sped up|slowed|mono|stereo|version)\b"
)
FEATURE = re.compile(r"\s+[\[(]?\s*(?:feat\.?|ft\.?|featuring)\s+(.+)$", re.I)
BRACKET_FEATURE = re.compile(r"\s*[\[(]\s*(?:feat\.?|ft\.?|featuring)\s+([^\])]+)[\])]", re.I)


# Normalized aliases are used only when comparing library ownership.
ARTIST_ALIASES = {"tha supreme": "thasup"}


def artist_identity(name):
    return ARTIST_ALIASES.get(name, name)


def equivalent_artist_names(name):
    canonical = artist_identity(name)
    return (canonical, *(alias for alias, target in ARTIST_ALIASES.items() if target == canonical))


def normalized(value):
    return " ".join("".join(
        c if c.isalnum() else " " for c in unicodedata.normalize("NFKC", str(value or "")).casefold()
    ).split())


def first(value):
    if isinstance(value, (list, tuple)):
        value = value[0] if value else ""
    if hasattr(value, "text"):
        return first(value.text)
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else value


def positive(value):
    try:
        return max(0, int(str(value).split("/")[0]))
    except (ValueError, TypeError):
        return 0


def duration_ms(value, multiplier=1):
    try:
        return max(0, round(float(value) * multiplier))
    except (ValueError, TypeError, OverflowError):
        return 0


def mbid(value):
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError):
        return ""


def reference(url, kind):
    try:
        parsed = urlsplit(str(url or ""))
        path = parsed.path.strip("/").split("/")
        host = (parsed.hostname or "").removeprefix("www.")
    except ValueError:
        return ""
    if parsed.scheme == "spotify":
        parts = parsed.path.split(":")
        return f"spotify:{kind}:{parts[1]}" if len(parts) == 2 and parts[0] == kind and re.fullmatch(r"[a-zA-Z0-9]{22}", parts[1]) else ""
    if parsed.scheme != "https":
        return ""
    providers = {
        "open.spotify.com": "spotify", "music.apple.com": "apple", "tidal.com": "tidal",
        "listen.tidal.com": "tidal", "qobuz.com": "qobuz", "play.qobuz.com": "qobuz",
        "deezer.com": "deezer",
    }
    if re.fullmatch(r"music\.amazon\.(?:com|ca|it|fr|de|es|co\.uk|co\.jp|com\.au|com\.br|in|com\.mx)", host) and len(path) >= 2:
        entity = {"track": "tracks", "album": "albums", "artist": "artists"}.get(kind)
        if path[-2] == entity and re.fullmatch(r"[A-Z0-9]{10}", path[-1]):
            return f"amazon:{kind}:{path[-1]}"
    if host not in providers or len(path) < 2:
        return ""
    # Apple track URLs can point to an album with a track selector.
    if host == "music.apple.com" and kind == "track" and "album" in path:
        track = parse_qs(parsed.query).get("i", [""])[0]
        return f"apple:track:{track}" if track.isdecimal() else ""
    if path[-2] == kind and re.fullmatch(r"[a-zA-Z0-9]+", path[-1]):
        return f"{providers[host]}:{kind}:{path[-1]}"
    if host == "music.apple.com" and len(path) >= 3 and path[-3] == kind and path[-1].isdecimal():
        return f"apple:{kind}:{path[-1]}"
    return ""


def describe(item, kind="track"):
    raw = item.get("raw") or {}
    metadata = item.get("ownership_metadata")
    if not isinstance(metadata, dict):
        metadata = {}
    fields = {}
    for source in (raw, item, metadata):
        if isinstance(source, dict):
            if isinstance(source.get("external_ids"), dict):
                fields.update({k: v for k, v in source["external_ids"].items() if v})
            fields.update({k: v for k, v in source.items() if v is not None and v != ""})
    title = str(fields.get("title") or fields.get("name") or "")
    credits = fields.get("artists") or fields.get("artist") or ""
    if isinstance(credits, list):
        credits = [str(a.get("name") or "") if isinstance(a, dict) else str(a) for a in credits]
    else:
        credits = re.split(r",\s+", str(credits))
    featured = BRACKET_FEATURE.search(title)
    if featured:
        credits.extend(re.split(r",\s+|\s+&\s+", featured[1]))
        title = title[:featured.start()] + title[featured.end():]
    else:
        featured = FEATURE.search(title)
        if featured:
            credits.extend(re.split(r",\s+|\s+&\s+", featured[1].rstrip(")]")))
            title = title[:featured.start()]
    primary_feature = FEATURE.search(credits[0]) if credits else None
    if primary_feature:
        credits.extend(re.split(r",\s+|\s+&\s+", primary_feature[1].rstrip(")]")))
        credits[0] = credits[0][:primary_feature.start()]
    names = list(dict.fromkeys(filter(None, map(normalized, credits))))
    names = [name for name in names if name not in {"artista sconosciuto", "unknown", "unknown artist"}]
    title_key = normalized(re.sub(r"[’'ʼ]", "", title))
    qualifier = ""
    if kind == "track":
        suffix = re.search(r"(?:\s*[-–—]\s*|\s*[([])([^()\[\]]+)[])]?\s*$", title)
        if suffix and VARIANT.search(normalized(suffix[1])):
            title_key, qualifier = normalized(re.sub(r"[’'ʼ]", "", title[:suffix.start()])), normalized(suffix[1])
        if (fields.get("explicit") is True or fields.get("is_explicit") is True) and not re.search(
            r"\b(?:explicit|clean)\b", qualifier
        ):
            qualifier = " ".join(filter(None, (qualifier, "explicit")))
    isrc = re.sub(r"[\s-]", "", str(fields.get("isrc") or "")).upper()
    album = fields.get("album") or fields.get("album_title") or fields.get("album_name")
    if isinstance(raw, dict) and isinstance(raw.get("album"), dict) and not metadata.get("album"):
        album = raw["album"]
    if isinstance(album, dict):
        album = album.get("title") or album.get("name")
    album_key = normalized(title if kind == "album" else album)
    refs = {ref for key in ("url", "external_url", "album_url", "artist_url")
            for entity in ("track", "album", "artist")
            if (ref := reference(fields.get(key), entity))}
    supplied = str(fields.get("catalog") or "")
    if re.fullmatch(rf"(?:apple|spotify|tidal|qobuz|deezer|amazon):{kind}:[a-zA-Z0-9]+", supplied):
        refs.add(supplied)
    catalog = next(iter(sorted(r for r in refs if r.split(":")[1] == kind)), "")
    barcode = str(fields.get("barcode") or fields.get("upc") or fields.get("ean") or "")
    barcode = barcode.strip()
    duration = duration_ms(fields.get("duration_ms") or fields.get("durationMs"))
    if not duration:
        duration = duration_ms(fields.get("duration_seconds") or fields.get("duration"), 1000)
        if duration > 24 * 60 * 60 * 1000:
            duration = 0
    return {
        "barcode": barcode.zfill(14) if barcode.isascii() and barcode.isdecimal() and len(barcode) in {8, 12, 13, 14} else "",
        "title": title_key, "credits": names, "artist": names[0] if names else "",
        "version": qualifier, "album": album_key,
        "album_artist": normalized(fields.get("album_artist") or fields.get("albumArtist")),
        "isrc": isrc if kind == "track" and re.fullmatch(r"[A-Z]{2}[A-Z0-9]{3}[0-9]{7}", isrc) else "",
        "recording": mbid(fields.get("musicbrainz_recording_id") or fields.get("recording_mbid") or fields.get("musicbrainzRecordingId")) if kind == "track" else "",
        "release": mbid(fields.get("musicbrainz_release_id") or fields.get("MUSICBRAINZ_ALBUMID")),
        "catalog": catalog, "references": sorted(refs),
        "duration": duration,
        "disc": positive(fields.get("disc_number") or fields.get("discNumber")),
        "track": positive(fields.get("track_number") or fields.get("trackNumber")),
    }


def probe(*args):
    try:
        result = subprocess.run(args, capture_output=True, timeout=4, check=True)
        return json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


def inspect_audio(path):
    import mutagen

    try:
        audio = mutagen.File(path)
    except (OSError, ValueError, mutagen.MutagenError):
        return {}, "unreadable"
    tags = getattr(audio, "tags", None) or {}
    mapped = {k.casefold(): v for k, v in tags.items()}

    def tag(*keys):
        return next((first(mapped[k]) for k in keys if k in mapped), "")

    item = {
        "title": tag("title", "©nam", "tit2"), "artist": tag("artist", "©art", "tpe1"),
        "album": tag("album", "©alb", "talb"), "album_artist": tag("albumartist", "aart", "tpe2"),
        "genre": tag("genre", "©gen", "tcon"), "isrc": tag("isrc", "----:com.apple.itunes:isrc", "tsrc"),
        "musicbrainz_recording_id": tag("musicbrainz_trackid", "----:com.apple.itunes:musicbrainz track id",
                                       "musicbrainz_recordingid"),
        "musicbrainz_release_id": tag("musicbrainz_albumid", "----:com.apple.itunes:musicbrainz album id",
                                     "txxx:musicbrainz album id"),
        "barcode": tag("barcode", "upc", "----:com.apple.itunes:barcode", "txxx:barcode"),
        "url": tag("url", "website", "source", "wxxx:", "----:com.apple.itunes:url"),
        "track_number": tag("tracknumber", "trkn", "trck"),
        "disc_number": tag("discnumber", "disk", "tpos"),
    }
    rating = str(tag("rtng", "itunesadvisory", "txxx:itunesadvisory")).casefold()
    if rating in {"1", "4", "explicit"}:
        item["explicit"] = True
    elif rating in {"2", "clean"}:
        item["title"] = f'{item["title"]} (Clean)' if item["title"] else ""
    ufid = mapped.get("ufid:http://musicbrainz.org")
    if ufid:
        item["musicbrainz_recording_id"] = first(ufid.data)
    for key in ("track_number", "disc_number"):
        if isinstance(item[key], tuple):
            item[key] = item[key][0]
    info = getattr(audio, "info", None)
    audio_type = type(audio).__name__.lower()
    codec = getattr(info, "codec", "") or {
        "flac": "flac", "mp3": "mp3", "oggvorbis": "vorbis", "oggopus": "opus",
    }.get(audio_type, "")
    container = audio_type if audio is not None else ""
    channels = getattr(info, "channels", 0)
    item["duration_seconds"] = getattr(info, "length", 0)
    if (not codec or codec in {"ec-3", "eac3"}) and path.suffix.lower() in {".alac", ".m4a", ".mp4", ".eac3", ".aac", ".wav", ".aiff"}:
        data = probe("ffprobe", "-v", "error", "-protocol_whitelist", "file",
                     "-select_streams", "a", "-show_streams", "-show_format", "-of", "json", str(path))
        container = data.get("format", {}).get("format_name") or container
        stream = next(iter(data.get("streams", [])), {})
        codec = stream.get("codec_name") or codec
        channels = stream.get("channels") or channels
        item["duration_seconds"] = stream.get("duration") or item["duration_seconds"]
        if codec == "eac3" and len(data.get("streams", [])) == 1:
            technical = str(stream.get("profile") or "")
            if not re.search(r"\b(?:JOC|Dolby Atmos)\b", technical, re.I):
                media = probe("mediainfo", "--ParseSpeed=0.3", "--Output=JSON", str(path))
                audio_info = next((t for t in media.get("media", {}).get("track", []) if t.get("@type") == "Audio"), {})
                technical = " ".join(str(audio_info.get(k, "")) for k in (
                    "Format_Profile", "Format_AdditionalFeatures", "Format_Commercial_IfAny",
                ))
            if re.search(r"\b(?:JOC|Dolby Atmos)\b", technical, re.I):
                item.update(format="atmos", evidence=technical)
    item.update(codec=codec, container=container, channels=channels)
    item.setdefault("format", "flac" if codec == "flac" else "other" if codec else "")
    item.setdefault("evidence", codec)
    return item, "ok" if audio is not None or codec else "unreadable"


def ownership(status, formats=(), reason=""):
    return {"status": status, "formats": sorted(set(filter(None, formats))), "reason": reason}


def album_coverage(tracks, complete):
    counts = {fmt: 0 for fmt in ("flac", "atmos", "other")}
    present = uncertain = 0
    positions = set()
    recordings = set()
    for track in tracks:
        position = (track["disc"], track["track"]) if track["disc"] and track["track"] else None
        if position and position in positions:
            complete = False
            continue
        if position:
            positions.add(position)
        match = track["ownership"]
        recording = track.get("recording")
        if match["status"] == "present" and recording:
            if recording in recordings:
                uncertain += 1
                continue
            recordings.add(recording)
        present += match["status"] == "present"
        uncertain += match["status"] == "uncertain"
        for fmt in match["formats"]:
            counts[fmt] += 1
    total = len(tracks) if complete and tracks else None
    state = ("complete" if total and present == total else "partial" if present else
             "unknown" if not total or uncertain else "absent")
    result = ownership(state, (f for f, n in counts.items() if total and n == total))
    result.update(total=total, present=present, uncertain=uncertain, by_format=counts)
    return result


class LibraryIndex:
    def __init__(self, path, roots, path_hints, reader=inspect_audio, root_identity=None):
        self.path = path
        self.roots = roots
        self.path_hints = path_hints
        self.reader = reader
        self.stop = threading.Event()
        self.root_identity = root_identity or self._root_identity
        self.revision = uuid4().hex
        self.scan_progress = {"state": "idle"}

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                db.execute("""
                    CREATE TABLE files (
                        path TEXT PRIMARY KEY, root TEXT, size INTEGER, mtime INTEGER,
                        dev INTEGER, inode INTEGER, status TEXT, data TEXT,
                        title TEXT, artist TEXT, album TEXT, format TEXT
                    )
                """)
                db.execute("CREATE TABLE file_ids (path TEXT, kind TEXT, value TEXT, PRIMARY KEY(path, kind, value))")
                db.execute("CREATE INDEX file_ids_value ON file_ids(kind, value)")
                db.execute("CREATE INDEX files_title ON files(title, artist)")
                db.execute("CREATE INDEX files_album ON files(album)")
                db.execute("CREATE INDEX files_inode ON files(root, dev, inode)")
                db.execute("""
                    CREATE TABLE scan_state (
                        root TEXT PRIMARY KEY, ready INTEGER, checked INTEGER, dev INTEGER, inode INTEGER
                    )
                """)
                db.execute("PRAGMA user_version=1")
            elif version != 1:
                raise sqlite3.DatabaseError("Unsupported library index version")
            db.execute("CREATE TABLE IF NOT EXISTS scan_volumes (root TEXT PRIMARY KEY, volume TEXT NOT NULL)")
            db.execute("""
                CREATE TABLE IF NOT EXISTS album_editions (
                    id INTEGER PRIMARY KEY, title TEXT NOT NULL, artist TEXT NOT NULL, data TEXT NOT NULL
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS album_editions_name ON album_editions(title, artist)")

    def connect(self, write=False):
        db = sqlite3.connect(self.path if write else self.path.as_uri() + "?mode=ro",
                             uri=not write, timeout=5 if write else 0.2)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def signature(stat):
        return stat.st_size, stat.st_mtime_ns, stat.st_dev, stat.st_ino

    @staticmethod
    def _root_identity(root):
        state = root.stat()
        return {"root": str(root), "inode": state.st_ino}, [state.st_dev, state.st_ino]

    @staticmethod
    def _scan_states(db, root=None):
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='scan_volumes'").fetchone():
            query = "SELECT scan_state.*,scan_volumes.volume FROM scan_state LEFT JOIN scan_volumes USING(root)"
        else:
            query = "SELECT *,NULL AS volume FROM scan_state"
        if root is not None:
            return db.execute(query + " WHERE root=?", (str(root),))
        return db.execute(query)

    @staticmethod
    def _same_volume(state, volume):
        if state["inode"] != volume["inode"]:
            return False
        saved = state["volume"]
        try:
            return saved is None or matches_identity(json.loads(saved), volume)
        except (TypeError, ValueError):
            return False

    def _available(self, root, expected):
        try:
            return self.root_identity(root) == expected
        except OSError:
            return False

    def _remember_root(self, db, root, previous, snapshot):
        """Rebase file devices on the root filesystem without refreshing their tags."""
        volume, (dev, inode) = snapshot
        if previous is None:
            db.execute("INSERT INTO scan_state VALUES (?,2,unixepoch(),?,?)", (str(root), dev, inode))
        elif previous["dev"] != dev:
            db.execute("UPDATE files SET dev=? WHERE root=? AND dev=?", (dev, str(root), previous["dev"]))
            db.execute("UPDATE scan_state SET dev=? WHERE root=?", (dev, str(root)))
        serialized = json.dumps(volume)
        if previous is None or previous["volume"] != serialized:
            db.execute("INSERT OR REPLACE INTO scan_volumes VALUES (?,?)", (str(root), serialized))

    def update_file(self, db, root, path):
        if path.suffix.lower() not in EXTENSIONS:
            return False
        state = path.lstat()
        if not stat.S_ISREG(state.st_mode):
            return False
        signature = self.signature(state)
        row = db.execute("SELECT size,mtime,dev,inode,status,root FROM files WHERE path=?", (str(path),)).fetchone()
        if row and tuple(row)[:4] == signature and row["status"] != "retry" and row["root"] == str(root):
            return True
        moved = db.execute(
            "SELECT path,data,status FROM files WHERE root=? AND size=? AND mtime=? AND dev=? AND inode=? LIMIT 2",
            (str(root), *signature),
        ).fetchall() if signature[3] else []
        if len(moved) == 1 and moved[0]["status"] == "ok" and not Path(moved[0]["path"]).exists():
            item, status = json.loads(moved[0]["data"])["tags"], "ok"
        else:
            try:
                item, status = self.reader(path)
            except Exception:
                logger.debug("Audio metadata unreadable for %s", path, exc_info=True)
                item, status = {}, "unreadable"
        if self.signature(path.lstat()) != signature:
            item, status = {}, "retry"
        artist, album, title = self.path_hints(path.relative_to(root).parts)
        desc = describe(item)
        hints = describe({"artist": artist, "album": album, "title": title})
        data = {**desc, "tags": item, "hints": hints, "display_artist": item.get("artist") or artist}
        db.execute("INSERT OR REPLACE INTO files VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
            str(path), str(root), *signature, status, json.dumps(data), desc["title"] or hints["title"],
            desc["artist"] or hints["artist"], desc["album"] or hints["album"], item.get("format", ""),
        ))
        db.execute("DELETE FROM file_ids WHERE path=?", (str(path),))
        db.executemany("INSERT INTO file_ids VALUES (?,?,?)", (
            (str(path), key, desc[key]) for key in ("isrc", "recording", "catalog") if desc[key]
        ))
        return True

    def reconcile(self, paths=None):
        started = time.monotonic()
        if paths is None:
            self.scan_progress = {"state": "enumerating", "processed": 0, "started": started}
        try:
            self._reconcile(paths, started)
        except (OSError, sqlite3.Error):
            self.scan_progress = {"state": "error"}
            raise

    def _reconcile(self, paths, started):
        self.initialize()
        roots = self.roots()
        with closing(self.connect(write=True)) as db:
            if paths is not None:
                for path in paths:
                    path = Path(path).absolute()
                    try:
                        root = next((r for r in roots if path.is_relative_to(r) and path.resolve() == path), None)
                        if root and not any(p.startswith(".") or p in SKIP for p in path.relative_to(root).parts):
                            with db:
                                db.execute("BEGIN IMMEDIATE")
                                previous = self._scan_states(db, root).fetchone()
                                snapshot = self.root_identity(root)
                                if previous is not None and not self._same_volume(previous, snapshot[0]):
                                    continue
                                if previous is not None:
                                    self._remember_root(db, root, previous, snapshot)
                                self.update_file(db, root, path)
                                if not self._available(root, snapshot):
                                    db.rollback()
                    except OSError:
                        continue
                self.revision = uuid4().hex
                return
            processed = 0
            ready = bool(roots)
            for root in roots:
                if self.stop.is_set():
                    break
                count, root_ready = self.scan_root(db, root, set(roots) - {root}, processed, len(roots) == 1)
                processed += count
                ready = ready and root_ready
            if not self.stop.is_set():
                counts = db.execute(
                    "SELECT COUNT(*), COUNT(NULLIF(json_extract(data,'$.title'),'')),"
                    " COUNT(NULLIF(json_extract(data,'$.artist'),'')),"
                    " COUNT(NULLIF(json_extract(data,'$.isrc'),'')),"
                    " SUM(json_extract(data,'$.duration') > 0), SUM(status <> 'ok') FROM files"
                ).fetchone()
                logger.info("Library index: files=%d tagged_titles=%d tagged_artists=%d isrc=%d duration=%d "
                            "read_errors=%d elapsed=%.1fs", *[n or 0 for n in counts], time.monotonic() - started)
                self.revision = uuid4().hex
                self.scan_progress = {"state": "idle" if ready else "error"}

    def progress_status(self):
        progress = self.scan_progress
        if progress["state"] in {"enumerating", "indexing"} and time.monotonic() - progress["started"] >= 2:
            return {key: value for key, value in progress.items() if key != "started"}
        return {"state": "error" if progress["state"] == "error" else "idle"}

    def scan_root(self, db, root, seen_roots, processed, single_root):
        started = self.scan_progress["started"]
        self.scan_progress = {"state": "enumerating", "processed": processed, "started": started}
        db.execute("CREATE TEMP TABLE IF NOT EXISTS scan_queue (path TEXT PRIMARY KEY)")
        db.execute("DELETE FROM scan_queue")
        db.execute("CREATE TEMP TABLE IF NOT EXISTS seen (path TEXT PRIMARY KEY)")
        db.execute("DELETE FROM seen")
        db.commit()
        with db:
            db.execute("BEGIN IMMEDIATE")
            previous = self._scan_states(db, root).fetchone()
            try:
                snapshot = self.root_identity(root)
            except OSError:
                db.execute("UPDATE scan_state SET ready=0 WHERE root=?", (str(root),))
                logger.warning("Library index: root unavailable: %s", root)
                return 0, False
            if previous is not None and not self._same_volume(previous, snapshot[0]):
                db.execute("UPDATE scan_state SET ready=0 WHERE root=?", (str(root),))
                return 0, False
            self._remember_root(db, root, previous, snapshot)
        directory_errors = 0
        file_errors = 0

        def on_error(_):
            nonlocal directory_errors
            directory_errors += 1

        # Spool paths in SQLite during the only filesystem walk. Their exact
        # count is known before metadata processing begins.
        count = 0
        for directory, subdirs, names in os.walk(root, onerror=on_error, followlinks=False):
            if self.stop.is_set():
                db.rollback()
                return 0, False
            subdirs[:] = [d for d in subdirs if not d.startswith(".") and d not in SKIP
                          and Path(directory, d) not in seen_roots]
            batch = [(str(Path(directory, name)),) for name in names
                     if not name.startswith(".") and Path(name).suffix.lower() in EXTENSIONS]
            db.executemany("INSERT INTO scan_queue VALUES (?)", batch)
            count += len(batch)
        db.commit()

        progress = {"state": "indexing", "started": started, "total": count if single_root else None}
        self.scan_progress = {**progress, "processed": processed}
        paths = db.execute("SELECT path FROM scan_queue")
        for number, (path,) in enumerate(paths, 1):
            if self.stop.is_set() or (number % 64 == 1 and not self._available(root, snapshot)):
                db.rollback()
                return number - 1, False
            try:
                if self.update_file(db, root, Path(path)):
                    db.execute("INSERT INTO seen VALUES (?)", (path,))
            except FileNotFoundError:
                # An external rename or delete can race enumeration.
                pass
            except OSError:
                file_errors += 1
                db.execute("UPDATE files SET status='retry' WHERE path=?", (path,))
            if number % 64 == 0:
                if not self._available(root, snapshot):
                    db.rollback()
                    return number, False
                db.commit()
            self.scan_progress = {**progress, "processed": processed + number}
        if not self._available(root, snapshot):
            db.rollback()
            return count, False
        with db:
            has_files = db.execute("SELECT 1 FROM seen LIMIT 1").fetchone()
            ready = not directory_errors and not file_errors
            state = 1 if ready else 3 if has_files else 0
            if state == 3:
                # A partially enumerated root can still verify files that were seen.
                db.execute("UPDATE files SET status='retry' WHERE root=? AND path NOT IN (SELECT path FROM seen)",
                           (str(root),))
            if ready:
                db.execute("DELETE FROM files WHERE root=? AND path NOT IN (SELECT path FROM seen)", (str(root),))
                db.execute("DELETE FROM file_ids WHERE path NOT IN (SELECT path FROM files)")
            db.execute("UPDATE scan_state SET ready=?,checked=unixepoch() WHERE root=?", (state, str(root)))
            if not self._available(root, snapshot):
                db.rollback()
                return count, False
        logger.info("Library index: root=%s state=%s candidates=%d directory_errors=%d file_errors=%d",
                    root, {0: "unavailable", 1: "ready", 3: "partial"}[state], count,
                    directory_errors, file_errors)
        return count, ready

    def summary(self):
        try:
            with closing(self.connect()) as db:
                roots = tuple(map(str, self.roots()))
                marks = ",".join("?" for _ in roots)
                rows = db.execute("SELECT artist, json_extract(data, '$.display_artist') AS name,"
                                  f" COUNT(*) AS count FROM files WHERE root IN ({marks}) AND artist <> '' GROUP BY artist"
                                  " ORDER BY count DESC, name COLLATE NOCASE", roots).fetchall()
                count = db.execute(f"SELECT COUNT(*) FROM files WHERE root IN ({marks})", roots).fetchone()[0]
            return {"artists": [{"norm": row["artist"], "name": row["name"], "count": row["count"]} for row in rows],
                    "artist_names": [row["name"] for row in rows], "scanned_files": count}
        except sqlite3.Error:
            return {"artists": [], "artist_names": [], "scanned_files": 0}

    def match_many(self, items):
        try:
            with closing(self.connect()) as db:
                db.execute("BEGIN")
                states = {row["root"]: row for row in self._scan_states(db)}
                configured = set(map(str, self.roots()))
                verified = set()
                for root in configured:
                    if root not in states or states[root]["ready"] not in (1, 2, 3):
                        continue
                    try:
                        volume, _ = self.root_identity(Path(root))
                        if self._same_volume(states[root], volume):
                            verified.add(root)
                    except OSError:
                        continue
                ready = bool(configured) and all(root in verified and states[root]["ready"] == 1 for root in configured)
                return [self.match(db, describe(item, kind), kind, verified, ready)
                        for item, kind in items]
        except sqlite3.Error:
            return [ownership("uncertain", reason="index_unavailable") for _ in items]

    def match(self, db, query, kind, ready_roots, ready):
        if kind == "album":
            if not query["album"]:
                return ownership("unknown")
            names = equivalent_artist_names(query["artist"])
            slots = ",".join("?" for _ in names)
            rows = db.execute(
                f"""SELECT root FROM files WHERE album=? AND (artist IN ({slots})
                    OR json_extract(data, '$.album_artist') IN ({slots}))""",
                (query["album"], *names, *names),
            )
            if any(row["root"] in ready_roots for row in rows):
                return ownership("unknown", reason="album_metadata_needed")
            return ownership("absent" if ready else "unknown")
        rows = {}
        for key in ("isrc", "recording", "catalog"):
            if query[key]:
                rows.update((row["path"], row) for row in db.execute(
                    "SELECT files.* FROM file_ids JOIN files USING(path) WHERE kind=? AND value=?", (key, query[key])
                ))
        if query["title"]:
            rows.update((row["path"], row) for row in db.execute(
                "SELECT * FROM files WHERE title=?", (query["title"],)
            ))
        strongest = 0
        matches = []
        plausible = False
        needs_metadata = False
        conflicts = False
        for row in rows.values():
            if row["root"] not in ready_roots or row["status"] == "retry":
                plausible = True
                continue
            local = json.loads(row["data"])
            # Retain version qualifiers after older, bracketed featuring tags without re-reading audio.
            if BRACKET_FEATURE.search(str(local["tags"].get("title") or "")):
                local.update(describe(local["tags"]))
            rank, possible, conflict = track_evidence(query, local)
            plausible |= possible
            needs_metadata |= possible
            conflicts |= conflict
            if rank and rank >= strongest:
                if rank > strongest:
                    matches.clear()
                strongest = rank
                matches.append((local, row["format"]))
        variants = {recording_variant(local["version"]) for local, _ in matches if local["version"]}
        credits = {frozenset(map(artist_identity, local["credits"])) for local, _ in matches if local["credits"]}
        if conflicts or len(variants) > 1 or (strongest <= 3 and not compatible_credit_group(credits)):
            return ownership("uncertain", reason="conflicting_metadata")
        if matches:
            if any(len({local[key] for local, _ in matches if local[key]}) > 1 for key in ("isrc", "recording")):
                return ownership("uncertain", reason="multiple_recordings")
            durations = [local["duration"] for local, _ in matches if local["duration"]]
            positions = {(local["disc"] or 1, local["track"]) for local, _ in matches if local["track"]}
            shared_identifier = any(
                matches[0][0][key] and all(local[key] == matches[0][0][key] for local, _ in matches)
                for key in ("isrc", "recording")
            )
            different_editions = any(
                len({local[key] for local, _ in matches if local[key]}) > 1 for key in ("release", "barcode")
            )
            if strongest <= 3 and ((durations and max(durations) - min(durations) > 4000)
                                    or (strongest == 1 and not shared_identifier
                                        and (len(positions) > 1 or different_editions))):
                return ownership("uncertain", reason="multiple_recordings")
            return ownership("present", (fmt for _, fmt in matches),
                             ("", "album_metadata", "edition_position", "duration", "catalog_id", "recording_id", "isrc")[strongest])
        return ownership("uncertain" if plausible or not ready or not query["artist"] else "absent",
                         reason="track_metadata_needed" if needs_metadata else
                         "insufficient_evidence" if plausible or not ready else "")


def same_artist_credits(left, right):
    if not left or not right:
        return False
    if set(left) == set(right):
        return True
    # Compare a flattened credit against the full structured credit, without
    # splitting artist names such as bands into individual artists.
    return (len(left) == 1 or len(right) == 1) and " ".join(left) == " ".join(right)


def compatible_credit_group(groups):
    if len(groups) <= 1:
        return True
    expanded = [group for group in groups if len(group) > 1]
    return len(expanded) == 1 and all(group <= expanded[0] for group in groups)


def recording_variant(version):
    # Explicit advisory can be missing locally. Keep a known clean version
    # distinct, as well as mix, performance and edit qualifiers.
    return "" if version == "explicit" else version.removesuffix(" explicit")


def track_evidence(query, local):
    left, right = (list(dict.fromkeys(map(artist_identity, track["credits"]))) for track in (query, local))
    artists = same_artist_credits(left, right) or bool(left and right and left[0] == right[0])
    credits = same_artist_credits(left, right) or (artists and min(len(left), len(right)) == 1)
    same_title = bool(query["title"] and query["title"] == local["title"])
    variants = recording_variant(query["version"]) == recording_variant(local["version"])
    equal = [key for key in ("isrc", "recording", "catalog") if query[key] and query[key] == local[key]]
    identity_conflict = any(query[k] and local[k] and query[k] != local[k] for k in ("isrc", "recording"))
    both_durations = query["duration"] and local["duration"]
    drift = abs(query["duration"] - local["duration"])
    if equal:
        if (identity_conflict or (left and right and not credits)
                or (query["version"] and local["version"] and not variants)
                or (both_durations and drift > max(8000, query["duration"] * 0.05))):
            return 0, True, True
        return 6 - ("isrc", "recording", "catalog").index(equal[0]), True, False
    if not (same_title and artists and credits and variants) or identity_conflict:
        hints = local["hints"]
        plausible = (same_title and (artists or not local["artist"] or not query["artist"])) or (
            query["title"] == hints["title"] and (not hints["artist"] or artist_identity(hints["artist"]) == artist_identity(query["artist"]))
            and (not local["title"] or not local["artist"])
        )
        return 0, plausible, False
    same_edition = any(query[key] and query[key] == local[key] for key in ("release", "barcode"))
    position_keys = ("disc", "track")
    same_position = all(query[k] and query[k] == local[k] for k in position_keys)
    position_conflict = any(query[k] and local[k] and query[k] != local[k] for k in position_keys)
    short = len(query["title"].replace(" ", "")) <= 2
    same_album = bool(query["album"] and query["album"] == local["album"])
    album_variant_conflict = not same_album and bool(
        query["album"] and local["album"] and
        (VARIANT.search(query["album"]) or VARIANT.search(local["album"]))
    )
    track_position = bool(query["track"] and query["track"] == local["track"] and not position_conflict)
    if both_durations:
        if not album_variant_conflict and drift <= min(4000, max(2000, query["duration"] * 0.01)) and (
            not short or same_edition and same_position or same_album and track_position
        ):
            return 3, True, False
        return 0, True, False
    if same_edition and same_position:
        return 2, True, False
    edition_conflict = any(query[key] and local[key] and query[key] != local[key] for key in ("release", "barcode"))
    album_artist_conflict = (
        query["album_artist"] and local["album_artist"]
        and artist_identity(query["album_artist"]) != artist_identity(local["album_artist"])
    )
    if same_album and not (position_conflict or edition_conflict or album_artist_conflict) and (
        not short or track_position
    ):
        return 1, True, False
    return 0, True, False
