"""Resolve verified TIDAL Atmos tracks without changing the source edition."""

import re
from contextlib import closing

from app.services import amazon_edition as identity, library_intelligence as lib


def native_id(value):
    match = re.fullmatch(r"(?:tidal:)?([0-9]+)", str(value or ""))
    return match[1] if match else ""


def track_url(identifier):
    return f"https://tidal.com/browse/track/{identifier}"


def _matches(source, native):
    if not native_id(native.get("tidal_id") or native.get("id")):
        return False
    if not any(native.get(key) == "DOLBY_ATMOS" or
               isinstance(native.get(key), list) and "DOLBY_ATMOS" in native[key]
               for key in ("audio_modes", "audioModes")):
        return False
    left, right = lib.describe(source), lib.describe(native)
    if not left["album"] or left["album"] != right["album"]:
        return False
    if left["recording"] and right["recording"] and left["recording"] != right["recording"]:
        return False
    conflict = identity._track_conflict(source, native)
    if conflict is None and left["isrc"] and left["isrc"] == right["isrc"]:
        return True
    # TIDAL can assign a separate ISRC to the Atmos master. Require
    # independent release evidence in addition to recording similarity.
    if conflict not in (None, "isrc") or not (left["isrc"] and right["isrc"]):
        return False
    same_release = any(left[key] and left[key] == right[key] for key in ("release", "barcode"))
    return bool(same_release and left["disc"] and left["disc"] == right["disc"]
                and left["track"] and left["track"] == right["track"]
                and left["duration"] and right["duration"]
                and abs(left["duration"] - right["duration"]) <= 1000
                and isinstance(source.get("explicit"), bool)
                and source["explicit"] == native.get("explicit"))


def resolve(candidate, tracks, original, cancelled):
    """Return one verified native row per unambiguous track, with bounded lookups."""
    from mornye.extensions.provider import JSExtensionProvider

    evidence = candidate.get("atmos_evidence") or {}
    if not evidence:
        return {}
    preview = candidate["preview"]
    tags = (candidate.get("album_edition") or {}).get("tags") or {}
    observations = [entry for entry in evidence.get("observations", ())
                    if entry.get("provider") == "tidal-web"]
    album_title = preview.get("album") or preview.get("title")
    rows = []
    album_ids = []
    for entry in observations:
        if entry.get("kind") == "album":
            row = entry.get("result") or {}
            identifier = native_id(row.get("id"))
            if identifier and lib.normalized(row.get("title")) == lib.normalized(album_title):
                album_ids.append(identifier)

    single = candidate["kind"] == "track"
    remaining_queries = 4
    with closing(JSExtensionProvider("tidal-web", timeout_s=5, signed_requests=False)) as provider:
        if not single and not album_ids and album_title and preview.get("artist") and not cancelled.is_set():
            albums = provider.custom_search(f"{preview['artist']} {album_title}", {"filter": "album", "limit": 5})
            album_ids.extend(native_id(row.get("id")) for row in albums if isinstance(row, dict)
                             and lib.normalized(row.get("name")) == lib.normalized(album_title))
        for identifier in list(dict.fromkeys(filter(None, album_ids)))[:2]:
            if cancelled.is_set():
                return {}
            album = provider.get_album(identifier)
            if isinstance(album, dict) and native_id(album.get("id")) == identifier:
                rows.extend({**row, "upc": album.get("upc") or row.get("upc"),
                             "album": album.get("name") or row.get("album_name")}
                            for row in album.get("tracks", ()) if isinstance(row, dict))

        selected = {}
        for track in tracks:
            if cancelled.is_set():
                return {}
            source = {"album": album_title, "barcode": tags.get("BARCODE")}
            if single:
                for key in ("source", "search", "resolved"):
                    source.update({k: v for k, v in evidence.get(key, {}).items() if v is not None and v != ""})
            source.update({k: v for k, v in track.items() if v is not None and v != ""})
            source.update(track.get("ownership_metadata") or {})
            source.update((candidate.get("album_edition") or {}).get("tracks", {}).get(track["number"], {}))
            possibilities = list(rows)
            current = original.get(track["number"])
            ref = lib.reference(current, "track")
            if ref.startswith("tidal:track:"):
                native = provider.get_track(ref.split(":")[-1])
                if isinstance(native, dict) and native_id(native.get("tidal_id") or native.get("id")) == ref.split(":")[-1]:
                    possibilities.append(native)
            elif not any(_matches(source, row) for row in possibilities) and remaining_queries:
                remaining_queries -= 1
                found = provider.custom_search(f"{source['artist']} {source['title']}", {"filter": "track", "limit": 8})
                possibilities.extend(row for row in found if isinstance(row, dict))

            verified = {native_id(row.get("tidal_id") or row.get("id")): row
                        for row in possibilities if _matches(source, row)}
            if len(verified) == 1:
                identifier, row = next(iter(verified.items()))
                selected[track["number"]] = (identifier, lib.describe(row)["isrc"])

    identifiers = [identifier for identifier, _ in selected.values()]
    return {number: match for number, match in selected.items() if identifiers.count(match[0]) == 1}
