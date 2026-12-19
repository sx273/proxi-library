"""Album-level tags derived from the edition selected in the catalogue."""

import re
import unicodedata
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
        # As in newEngine, narrow ambiguous IDs by title then filename.
        # A conflicting known title cannot be repaired by the filename.
        candidates = by_isrc or by_title or by_filename or (tracks if bound and not title else [])
        if by_title:
            candidates = [t for t in candidates if t in by_title]
        if by_filename:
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
            if artist and expected_artist and artist != expected_artist:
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
        if mp4 and not track.get(number):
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
