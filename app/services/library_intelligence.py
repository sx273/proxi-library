"""Read-only audio inspection and persistent library ownership."""
import json
import logging
import os
import re
import sqlite3
import stat
import subprocess
import threading
import unicodedata
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

logger = logging.getLogger(__name__)
EXTENSIONS = {".flac", ".mp3", ".m4a", ".mp4", ".aac", ".ogg", ".opus", ".wav", ".alac", ".aiff", ".eac3"}
SKIP = {"__pycache__", "node_modules", "venv", "@eaDir", "#recycle"}
VARIANT = re.compile(
    r"\b(remix|mix|live|acoustic|instrumental|karaoke|clean|explicit|remaster(?:ed)?|radio edit|"
    r"edit|demo|sped up|slowed|mono|stereo|version)\b"
)
FEATURE = re.compile(r"\s+[\[(]?\s*(?:feat\.?|ft\.?|featuring)\s+(.+)$", re.I)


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
    fields = {}
    for source in (raw, item):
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
        if "explicit" in fields and isinstance(fields["explicit"], bool):
            explicit = "explicit" if fields["explicit"] else ""
            if explicit and explicit not in qualifier.split():
                qualifier = " ".join(filter(None, (qualifier, explicit)))
    isrc = re.sub(r"[\s-]", "", str(fields.get("isrc") or "")).upper()
    album = fields.get("album")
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
    return {
        "barcode": barcode.zfill(14) if barcode.isascii() and barcode.isdecimal() and len(barcode) in {8, 12, 13, 14} else "",
        "title": title_key, "credits": names, "artist": names[0] if names else "",
        "version": qualifier, "album": album_key,
        "album_artist": normalized(fields.get("album_artist") or fields.get("albumArtist")),
        "isrc": isrc if kind == "track" and re.fullmatch(r"[A-Z]{2}[A-Z0-9]{3}[0-9]{7}", isrc) else "",
        "recording": mbid(fields.get("musicbrainz_recording_id") or fields.get("recording_mbid") or fields.get("musicbrainzRecordingId")) if kind == "track" else "",
        "release": mbid(fields.get("musicbrainz_release_id") or fields.get("MUSICBRAINZ_ALBUMID")),
        "catalog": catalog, "references": sorted(refs),
        "duration": duration_ms(fields.get("duration_ms") or fields.get("durationMs"))
        or duration_ms(fields.get("duration_seconds") or fields.get("duration"), 1000),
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
    def __init__(self, path, roots, path_hints, reader=inspect_audio):
        self.path = path
        self.roots = roots
        self.path_hints = path_hints
        self.reader = reader
        self.stop = threading.Event()
        self.configured_roots = set()

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                db.executescript("""
                    BEGIN;
                    CREATE TABLE files (
                        path TEXT PRIMARY KEY, root TEXT, size INTEGER, mtime INTEGER,
                        dev INTEGER, inode INTEGER, status TEXT, data TEXT,
                        title TEXT, artist TEXT, album TEXT, format TEXT
                    );
                    CREATE TABLE file_ids (path TEXT, kind TEXT, value TEXT, PRIMARY KEY(path, kind, value));
                    CREATE INDEX file_ids_value ON file_ids(kind, value);
                    CREATE INDEX files_title ON files(title, artist);
                    CREATE INDEX files_album ON files(album);
                    CREATE INDEX files_inode ON files(root, dev, inode);
                    CREATE TABLE scan_state (
                        root TEXT PRIMARY KEY, ready INTEGER, checked INTEGER, dev INTEGER, inode INTEGER
                    );
                    PRAGMA user_version=1;
                    COMMIT;
                """)
            elif version != 1:
                raise sqlite3.DatabaseError("Unsupported library index version")

    def connect(self, write=False):
        db = sqlite3.connect(self.path if write else self.path.as_uri() + "?mode=ro",
                             uri=not write, timeout=0.2)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def signature(stat):
        return stat.st_size, stat.st_mtime_ns, stat.st_dev, stat.st_ino

    def update_file(self, db, root, path):
        if path.suffix.lower() not in EXTENSIONS:
            return False
        state = path.lstat()
        if not stat.S_ISREG(state.st_mode):
            return False
        signature = self.signature(state)
        row = db.execute("SELECT size,mtime,dev,inode,status FROM files WHERE path=?", (str(path),)).fetchone()
        if row and tuple(row)[:4] == signature and row["status"] != "retry":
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
        self.initialize()
        roots = self.roots()
        self.configured_roots = set(map(str, roots))
        with closing(self.connect(write=True)) as db:
            if paths is not None:
                for path in paths:
                    path = Path(path).absolute()
                    root = next((r for r in roots if path.is_relative_to(r) and path.resolve() == path), None)
                    if root and not any(p.startswith(".") or p in SKIP for p in path.relative_to(root).parts):
                        try:
                            with db:
                                self.update_file(db, root, path)
                        except OSError:
                            continue
                return
            seen_roots = set()
            for root in roots:
                if self.stop.is_set():
                    break
                self.scan_root(db, root, seen_roots)
                seen_roots.add(root)

    def scan_root(self, db, root, seen_roots):
        db.execute("CREATE TEMP TABLE IF NOT EXISTS seen (path TEXT PRIMARY KEY)")
        db.execute("DELETE FROM seen")
        db.commit()
        previous = db.execute("SELECT dev,inode FROM scan_state WHERE root=?", (str(root),)).fetchone()
        try:
            root_stat = root.stat()
        except OSError:
            with db:
                db.execute("UPDATE scan_state SET ready=0 WHERE root=?", (str(root),))
            return
        fingerprint = (root_stat.st_dev, root_stat.st_ino)
        db.execute("INSERT OR IGNORE INTO scan_state VALUES (?,2,unixepoch(),?,?)", (str(root), *fingerprint))
        db.commit()
        failed = False

        def on_error(_):
            nonlocal failed
            failed = True

        count = 0
        for directory, subdirs, names in os.walk(root, onerror=on_error, followlinks=False):
            if self.stop.is_set():
                db.rollback()
                return
            subdirs[:] = [d for d in subdirs if not d.startswith(".") and d not in SKIP
                          and Path(directory, d) not in seen_roots]
            for name in names:
                if self.stop.is_set():
                    db.rollback()
                    return
                path = Path(directory, name)
                if name.startswith(".") or path.suffix.lower() not in EXTENSIONS:
                    continue
                try:
                    if self.update_file(db, root, path):
                        db.execute("INSERT OR IGNORE INTO seen VALUES (?)", (str(path),))
                except OSError:
                    failed = True
                count += 1
                if count % 64 == 0:
                    db.commit()
        with db:
            try:
                current = root.stat()
                same_mount = (current.st_dev, current.st_ino) == fingerprint
            except OSError:
                same_mount = False
            has_files = db.execute("SELECT 1 FROM seen LIMIT 1").fetchone()
            ready = not failed and same_mount and (has_files or previous is None or tuple(previous) == fingerprint)
            if ready:
                db.execute("DELETE FROM files WHERE root=? AND path NOT IN (SELECT path FROM seen)", (str(root),))
                db.execute("DELETE FROM file_ids WHERE path NOT IN (SELECT path FROM files)")
            remembered = tuple(previous) if not ready and previous else fingerprint
            db.execute("INSERT OR REPLACE INTO scan_state VALUES (?,?,unixepoch(),?,?)",
                       (str(root), bool(ready), *remembered))

    def summary(self):
        try:
            with closing(self.connect()) as db:
                rows = db.execute("SELECT artist, json_extract(data, '$.display_artist') AS name,"
                                  " COUNT(*) AS count FROM files WHERE artist <> '' GROUP BY artist"
                                  " ORDER BY count DESC, name COLLATE NOCASE").fetchall()
                count = db.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            return {"artists": [{"norm": row["artist"], "name": row["name"], "count": row["count"]} for row in rows],
                    "artist_names": [row["name"] for row in rows], "scanned_files": count}
        except sqlite3.Error:
            return {"artists": [], "artist_names": [], "scanned_files": 0}

    def match_many(self, items):
        try:
            with closing(self.connect()) as db:
                db.execute("BEGIN")
                states = dict(db.execute("SELECT root, ready FROM scan_state"))
                configured = self.configured_roots
                active = configured or set(states)
                verified = {root for root in active if states.get(root) in (1, 2)}
                ready = bool(configured) and all(states.get(root) == 1 for root in configured)
                return [self.match(db, describe(item, kind), kind, verified, ready)
                        for item, kind in items]
        except sqlite3.Error:
            return [ownership("uncertain", reason="index_unavailable") for _ in items]

    def match(self, db, query, kind, ready_roots, ready):
        if kind == "album":
            if not query["album"]:
                return ownership("unknown")
            exists = db.execute("SELECT 1 FROM files WHERE album=? AND artist=? LIMIT 1",
                                (query["album"], query["artist"])).fetchone()
            return ownership("unknown" if exists or not ready else "absent")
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
        conflicts = False
        for row in rows.values():
            local = json.loads(row["data"])
            rank, possible, conflict = track_evidence(query, local)
            plausible |= possible
            conflicts |= conflict
            if rank and row["root"] not in ready_roots:
                plausible = True
                continue
            if rank and rank >= strongest:
                if rank > strongest:
                    matches.clear()
                strongest = rank
                matches.append((local, row["format"]))
        variants = {local["version"] for local, _ in matches if local["version"]}
        credits = {frozenset(local["credits"]) for local, _ in matches if local["credits"]}
        if conflicts or len(variants) > 1 or (strongest <= 2 and len(credits) > 1):
            return ownership("uncertain", reason="conflicting_metadata")
        if matches:
            if any(len({local[key] for local, _ in matches if local[key]}) > 1 for key in ("isrc", "recording")):
                return ownership("uncertain", reason="multiple_recordings")
            if strongest <= 2 and any(
                abs(local["duration"] - matches[0][0]["duration"]) > 4000
                for local, _ in matches if local["duration"] and matches[0][0]["duration"]
            ):
                return ownership("uncertain", reason="multiple_recordings")
            return ownership("present", (fmt for _, fmt in matches),
                             ("", "edition_position", "duration", "catalog_id", "recording_id", "isrc")[strongest])
        return ownership("uncertain" if plausible or not ready or not query["artist"] else "absent",
                         reason="insufficient_evidence" if plausible or not ready else "")


def track_evidence(query, local):
    same_credits = bool(query["credits"] and set(query["credits"]) == set(local["credits"]))
    artists = same_credits or bool(query["artist"] and query["artist"] == local["artist"])
    credits = same_credits or (
        artists and min(len(query["credits"]), len(local["credits"])) == 1
    )
    same_title = bool(query["title"] and query["title"] == local["title"])
    variants = query["version"] == local["version"]
    equal = [key for key in ("isrc", "recording", "catalog") if query[key] and query[key] == local[key]]
    identity_conflict = any(query[k] and local[k] and query[k] != local[k] for k in ("isrc", "recording"))
    both_durations = query["duration"] and local["duration"]
    drift = abs(query["duration"] - local["duration"])
    if equal:
        if (identity_conflict or (query["artist"] and local["artist"] and (not artists or not credits))
                or (query["version"] and local["version"] and not variants)
                or (both_durations and drift > max(8000, query["duration"] * 0.05))):
            return 0, True, True
        return 5 - ("isrc", "recording", "catalog").index(equal[0]), True, False
    if query["version"] and local["version"] and not variants:
        return 0, False, False
    if not (same_title and artists and credits and variants) or identity_conflict:
        hints = local["hints"]
        plausible = (same_title and (artists or not local["artist"] or not query["artist"])) or (
            query["title"] == hints["title"] and (not hints["artist"] or hints["artist"] == query["artist"])
            and (not local["title"] or not local["artist"])
        )
        return 0, plausible, False
    same_edition = any(query[key] and query[key] == local[key] for key in ("release", "barcode"))
    edition = same_edition and all(query[k] and query[k] == local[k] for k in ("disc", "track"))
    if both_durations and drift <= min(4000, max(2000, query["duration"] * 0.01)):
        if len(query["title"].replace(" ", "")) > 2 or edition:
            return 2, True, False
    if edition and not both_durations:
        return 1, True, False
    return 0, True, False
