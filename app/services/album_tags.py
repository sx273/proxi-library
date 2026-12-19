"""Album-level tags derived from the edition selected in the catalogue."""

import json
import re
import unicodedata
from contextlib import closing
from pathlib import Path
from uuid import UUID

import mutagen
from mutagen.mp4 import MP4

from app.services import library_intelligence as library
from app.services.audio_publication import title_variant

# Canonical Vorbis fields and their album-scoped aliases.
_FIELDS = {
    "ALBUM": (),
    "ALBUMARTIST": (),
    "DATE": ("year", "release_date", "releaseDate"),
    "ORIGINALDATE": ("originalyear", "original_date"),
    "MUSICBRAINZ_ALBUMID": ("MusicBrainz Album Id", "MusicBrainz Release Id", "mbid_album"),
    "MUSICBRAINZ_RELEASEGROUPID": ("MusicBrainz Release Group Id", "mbid_releasegroup"),
    "MUSICBRAINZ_ALBUMARTISTID": ("MusicBrainz Album Artist Id", "mbid_albumartist"),
    "BARCODE": ("upc", "ean"),
    "RELEASETYPE": ("MusicBrainz Album Type", "album_type"),
    "RELEASESTATUS": ("MusicBrainz Album Status",),
    "RELEASECOUNTRY": ("MusicBrainz Release Country", "MusicBrainz Album Release Country"),
    "CATALOGNUMBER": ("catalog_number",),
    "ASIN": (),
    "DISCOGS_RELEASE_ID": (),
    "ALBUMARTISTSORT": ("album_artist_sort",),
    "ALBUMSORT": ("album_sort",),
    "ALBUMVERSION": ("album_version",),
}
_MP4 = {
    "ALBUM": "©alb", "ALBUMARTIST": "aART", "DATE": "©day",
    "ALBUMARTISTSORT": "soaa", "ALBUMSORT": "soal",
}


def _key(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.casefold())


def edition_fields(sources: list[dict], *, album: str, artist: str, date: str = "") -> dict:
    catalogue = [
        {_key(k): v.strip() for k, v in source.items() if isinstance(v, str) and v.strip()}
        for source in reversed(sources)
    ]
    fields = {"ALBUM": album, "ALBUMARTIST": artist}
    for field, aliases in _FIELDS.items():
        if field in fields:
            continue
        keys = [_key(k) for k in (field, *aliases)]
        value = next((source[k] for source in catalogue for k in keys if k in source), "")
        if field.startswith("MUSICBRAINZ") and value:
            try:
                value = str(UUID(value))
            except ValueError:
                value = ""
        fields[field] = value or (date if field == "DATE" else "")
    return fields


def _text(value) -> str:
    if isinstance(value, list):
        value = value[0] if value else ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value or "")


def _track_key(value: str) -> str:
    return " ".join(re.sub(r"[\W_]+", " ", unicodedata.normalize("NFKC", value).casefold()).split())


def canonical_edition(index, candidate):
    """Freeze album tags separately from catalogue and recording metadata."""
    preview = candidate["preview"]
    item = candidate["item"]
    edition = candidate.get("album_edition")
    tracks = preview["tracks"]
    references = {ref for url in [item.get("album_url")] if (ref := library.reference(url, "album"))}
    if candidate["kind"] == "album":
        references.update(ref for key in ("url", "external_url")
                          if (ref := library.reference(item.get(key), "album")))
    elif len(tracks) == 1:
        track = tracks[0]
        source = candidate.get("mornye_sources", {}).get(str(track["number"]), {})
        ref = library.reference(source.get("album_url") or track.get("album_url"), "album")
        if ref:
            references.add(ref)
    fields = edition["tags"] if edition else {}
    title = _track_key(fields.get("ALBUM") or preview.get("album") or "")
    artist = _track_key(fields.get("ALBUMARTIST") or preview.get("artist") or "")
    date = fields.get("DATE", "")
    barcode = fields.get("BARCODE", "")
    barcode = barcode.zfill(14) if barcode.isdecimal() and len(barcode) in (8, 12, 13, 14) else ""
    positions = edition["tracks"] if edition else {}
    layout = [
        [positions[t["number"]].get("disc_number"), positions[t["number"]].get("track_number"),
         _track_key(t["title"]), _key(t.get("isrc") or "")]
        for t in tracks if t["number"] in positions
    ] if candidate.get("complete_tracklist") else []
    if not title or not (references or (artist and layout and (barcode or date))):
        return edition

    index.initialize()
    with closing(index.connect(write=True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        rows = db.execute(
            "SELECT id,data FROM album_editions WHERE title=?", (title,),
        )
        matches = []
        for row in rows:
            record = json.loads(row["data"])
            same_ref = bool(references.intersection(record["references"]))
            if not same_ref and (artist != record["artist"] or not layout or not record["layout"]):
                continue
            version = fields.get("ALBUMVERSION")
            recorded_version = record["tags"].get("ALBUMVERSION")
            if version and recorded_version and _track_key(version) != _track_key(recorded_version):
                continue
            if (layout and record["layout"] and
                    [t[:3] for t in layout] != [t[:3] for t in record["layout"]]):
                continue
            if date and record["date"] and not (date.startswith(record["date"]) or record["date"].startswith(date)):
                continue
            if barcode and record["barcode"] and barcode != record["barcode"]:
                continue
            if (same_ref or (barcode and barcode == record["barcode"]) or
                    (date and date == record["date"] and layout == record["layout"] and all(t[3] for t in layout))):
                matches.append((row["id"], record))
        if len(matches) == 1:
            row_id, record = matches[0]
            merged = sorted(references.union(record["references"]))
            if merged != record["references"]:
                record["references"] = merged
                db.execute("UPDATE album_editions SET data=? WHERE id=?", (json.dumps(record), row_id))
            return {"tags": record["tags"], "tracks": positions, "path": record["path"]}
        if fields and len(matches) == 0:
            # A syntactically valid UUID alone does not establish a release
            # identity. Keep provider metadata intact outside publication.
            tags = {**fields, **{key: "" for key in _FIELDS if key.startswith("MUSICBRAINZ")}}
            path = {"album": preview.get("album") or preview.get("title"),
                    "artist": preview.get("artist")}
            record = {"references": sorted(references), "artist": artist, "date": date, "barcode": barcode,
                      "layout": layout, "tags": tags, "path": path}
            db.execute("INSERT INTO album_editions(title,artist,data) VALUES (?,?,?)",
                       (title, artist, json.dumps(record)))
            return {"tags": tags, "tracks": positions, "path": path}
    return edition


def match_edition_tracks(
    paths: list[Path], tracks: list[dict], *, bound: bool = False
) -> dict[Path, dict]:
    """Associate Atmos files before container validation, without positional guesses."""
    matched = {}
    used = set()
    for path in paths:
        try:
            audio = mutagen.File(path)
        except mutagen.MutagenError:
            audio = None
        tags = audio.tags if audio is not None and audio.tags is not None else {}
        mp4 = isinstance(audio, MP4)
        title = _text((tags.get("©nam") if mp4 else None) or tags.get("title"))
        artist = _track_key(_text((tags.get("©ART") if mp4 else None) or tags.get("artist")))
        album_title = _text((tags.get("©alb") if mp4 else None) or tags.get("album"))
        album = _track_key(re.sub(r"\s*\[explicit\]$", "", album_title, flags=re.I))
        isrc = _key(_text((tags.get("----:com.apple.iTunes:ISRC") if mp4 else None) or tags.get("isrc")))
        name = re.sub(r"^\d+(?:-\d+)?[. _-]+", "", path.stem)
        by_isrc = [t for t in tracks if isrc and isrc in (_key(t.get("isrc") or ""), t.get("amazon_isrc"))]
        by_title = [t for t in tracks if title and _track_key(title) == _track_key(t["title"])]
        by_filename = [t for t in tracks if _track_key(name) == _track_key(t["title"])]
        strong = by_isrc[0] if len(by_isrc) == 1 and by_isrc[0] in by_title else None
        # As in newEngine, narrow ambiguous IDs by title then filename.
        # A conflicting known title cannot be repaired by the filename.
        candidates = by_isrc or by_title or by_filename or (tracks if bound and not title else [])
        if by_title:
            candidates = [t for t in candidates if t in by_title]
        if by_filename and strong is None:
            candidates = [t for t in candidates if t in by_filename]

        duration = library.duration_ms(getattr(getattr(audio, "info", None), "length", 0), 1000)
        compatible = []
        for track in candidates:
            expected_artist = _track_key(track.get("artist") or "")
            expected_album = _track_key(re.sub(r"\s*\[explicit\]$", "", track.get("album") or "", flags=re.I))
            expected_isrc = _key(track.get("isrc") or "")
            variant = title_variant(track["title"])
            if title and track not in by_title:
                # A numbered native title is also used as a filename by Mornye.
                bare = re.sub(r"^\d+(?:-\d+)?[. _-]+", "", title)
                if track not in by_filename or _track_key(bare) != _track_key(track["title"]):
                    continue
            if title_variant(name) and title_variant(name) != variant:
                continue
            if album and expected_album and title_variant(album_title) != title_variant(track["album"]):
                continue
            if track is not strong and artist and expected_artist and artist != expected_artist:
                continue
            expected_release = library.describe(track)["release"]
            actual_release = library.mbid(_text(tags.get(
                "----:com.apple.iTunes:MusicBrainz Album Id" if mp4 else "musicbrainz_albumid")))
            if expected_release and actual_release and expected_release != actual_release:
                continue
            if isrc and expected_isrc and isrc not in (expected_isrc, track.get("amazon_isrc")):
                expected_duration = library.describe(track)["duration"]
                # A stereo/Atmos ISRC change needs independent recording
                # evidence from the delivered file.
                if not (track in by_title and artist and artist == expected_artist and
                        (not album or album == expected_album) and duration and expected_duration and
                        abs(duration - expected_duration) <= 2000):
                    continue
            compatible.append(track)
        candidates = compatible
        if len(candidates) != 1 or candidates[0]["number"] in used:
            raise ValueError(f"Traccia non associabile con certezza all’edizione selezionata: {path.name}")
        track = candidates[0]
        used.add(track["number"])
        matched[path] = track
    return matched


def album_tag_field(key, mp4):
    if mp4 and key in _MP4.values():
        return next(field for field, atom in _MP4.items() if atom == key)
    if mp4 and not key.startswith("----:"):
        return None
    key = _key(key.rsplit(":", 1)[-1])
    return next((field for field, aliases in _FIELDS.items()
                 if key in {_key(name) for name in (field, *aliases)}), None)


def apply_album_tags(audio, fields: dict, track: dict) -> bool:
    """Apply the edition tags on an open FLAC or MP4 object, leaving track credits intact."""
    if audio.tags is None:
        audio.add_tags()
    tags = audio.tags
    mp4 = isinstance(audio, MP4)
    changed = False

    def assign(key, value):
        nonlocal changed
        if value:
            if tags.get(key) != value:
                tags[key] = value
                changed = True
        elif key in tags:
            del tags[key]
            changed = True

    for field, value in fields.items():
        aliases = {_key(k) for k in (field, *_FIELDS[field])}
        target = field
        if mp4:
            target = _MP4.get(field, "----:com.apple.iTunes:" + (
                _FIELDS[field][0] if field.startswith("MUSICBRAINZ") or field in
                ("RELEASETYPE", "RELEASECOUNTRY", "RELEASESTATUS") else field
            ))
        for key in list(tags.keys()):
            if key == target or (not mp4 and key.casefold() == target.casefold()):
                continue
            if (not mp4 or key.startswith("----:")) and _key(key.rsplit(":", 1)[-1]) in aliases:
                assign(key, None)
        assign(target, [value.encode("utf-8") if mp4 and target.startswith("----:") else value] if value else None)

    for number, total, atom in (("track_number", "track_total", "trkn"), ("disc_number", "disc_total", "disk")):
        if not track.get(number):
            # Keep native numbering when the catalogue omitted this position.
            continue
        current = track[number]
        count = track.get(total, 0)
        if mp4:
            assign(atom, [(current, count)])
        else:
            assign(number.replace("_", "").upper(), [str(current)])
            assign(total.replace("_", "").upper(), [str(count)] if count else None)
            assign("TOTALTRACKS" if atom == "trkn" else "TOTALDISCS", None)
    return changed
