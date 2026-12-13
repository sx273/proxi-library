"""Verify Amazon catalogue references for the current Atmos request."""

import re
from contextlib import closing
from urllib.parse import parse_qs, urlsplit

from app.services import library_intelligence as lib


def _title(value):
    # Amazon appends the parental advisory to some release titles.
    return lib.normalized(re.sub(r"\s*\[explicit\]\s*$", "", str(value or ""), flags=re.I))


def _asin(value):
    return value if isinstance(value, str) and re.fullmatch(r"B[A-Z0-9]{9}", value) else ""


def _url(row, kind):
    """Only reuse catalogue links whose entity and ASIN agree with the response."""
    identifier = _asin(row.get("id"))
    if not identifier or row.get("provider_id", "amazon") != "amazon":
        return ""
    links = row.get("external_urls") or row.get("external_url")
    if isinstance(links, dict):
        links = links.get("amazon")
    url = row.get("album_url") if kind == "album" else None
    url = url or links
    if not isinstance(url, str):
        return ""
    parsed = urlsplit(url)
    if not re.fullmatch(r"music\.amazon\.[a-z.]+", parsed.netloc):
        return ""
    selectors = [value for key, values in parse_qs(parsed.query).items()
                 if key.lower() == "trackasin" for value in values]
    if selectors:
        if (kind == "track" and selectors == [identifier] and _asin(row.get("album_id"))
                and lib.reference(url, "album") == f"amazon:album:{row['album_id']}"):
            return f"https://{parsed.netloc}/tracks/{identifier}"
        return ""
    if lib.reference(url, kind) == f"amazon:{kind}:{identifier}":
        return f"https://{parsed.netloc}/{kind}s/{identifier}"
    return ""


def _matches_track(source, native, same_barcode):
    left = lib.describe(source)
    title = re.sub(r"\s*\[explicit\]\s*$", "", native.get("name") or native.get("title") or "", flags=re.I)
    right = lib.describe({**native, "title": title})
    if not left["title"] or left["title"] != right["title"]:
        return False
    if not left["artist"] or left["artist"] != right["artist"]:
        return False
    if lib.recording_variant(left["version"]) != lib.recording_variant(right["version"]):
        return False
    if source.get("version") and _title(source["version"]) != _title(native.get("version")):
        return False
    if isinstance(source.get("explicit"), bool) and isinstance(native.get("explicit"), bool):
        if source["explicit"] != native["explicit"]:
            return False
    for key in ("disc", "track", "isrc"):
        if left[key] and right[key] and left[key] != right[key]:
            return False
    if left["duration"] and right["duration"] and abs(left["duration"] - right["duration"]) > 2000:
        return False
    if left["isrc"] and left["isrc"] == right["isrc"]:
        return True
    return bool(same_barcode and left["track"] and left["track"] == right["track"])


def _album_ids(rows, title, artist):
    return {
        row["id"] for row in rows
        if _asin(row.get("id")) and _title(row.get("title") or row.get("name")) == title
        and lib.describe(row, "album")["artist"] == artist
    }


def _verify_album(album, candidate, title, artist, barcode):
    if not _url(album, "album") or album["id"] not in _album_ids([album], title, artist):
        return {}
    native_barcode = lib.describe(album, "album")["barcode"]
    if barcode and native_barcode and barcode != native_barcode:
        return {}
    evidence = candidate["atmos_evidence"]
    release = evidence["resolved"].get("release_date") or evidence["search"].get("release_date")
    if release and album.get("release_date") and str(release)[:4] != str(album["release_date"])[:4]:
        return {}
    native_tracks = album.get("tracks") or []
    tracks = candidate["preview"]["tracks"]
    full_album = candidate["kind"] == "album"
    if full_album and (not candidate.get("complete_tracklist") or len(native_tracks) != len(tracks)
                       or int(album.get("total_tracks") or len(tracks)) != len(tracks)):
        return {}
    by_position = {}
    if full_album:
        for row in native_tracks:
            position = (int(row.get("disc_number") or 1), int(row.get("track_number") or 0))
            if not position[1] or position in by_position:
                return {}
            by_position[position] = row
    urls = {}
    used = set()
    for track in tracks:
        details = evidence["tracks"].get(track["number"], {}) if full_album else evidence["resolved"]
        source = {**track, **details}
        if not full_album:
            for key in ("isrc", "version", "explicit"):
                if key not in details and key in evidence["search"]:
                    source[key] = evidence["search"][key]
        rows = native_tracks
        if full_album:
            position = candidate["album_edition"]["tracks"][track["number"]]
            row = by_position.get((position["disc_number"], position["track_number"]))
            if not row:
                return {}
            rows = [row]
        matches = [
            row for row in rows
            if row.get("album_id") == album["id"]
            and _matches_track(source, row, bool(barcode and native_barcode))
        ]
        if len(matches) != 1:
            return {}
        url = _url(matches[0], "track")
        if not url or matches[0]["id"] in used:
            return {}
        used.add(matches[0]["id"])
        urls[track["number"]] = url
    return {"album": _url(album, "album"), "tracks": urls}


def resolve(candidate, cancelled):
    """At most one search and one album lookup, scoped to this candidate."""
    from mornye.extensions.provider import JSExtensionProvider

    evidence = candidate["atmos_evidence"]
    preview = candidate["preview"]
    sources = [evidence[key] for key in ("source", "search", "resolved")]
    tags = (candidate.get("album_edition") or {}).get("tags", {})
    title = preview.get("album") or preview.get("title")
    if candidate["kind"] == "track":
        title = evidence["resolved"].get("album") or evidence["search"].get("album") or title
    artist = tags.get("ALBUMARTIST") or evidence["resolved"].get("album_artist") or preview.get("artist")
    artist_key = lib.describe({"artist": artist}, "album")["artist"]
    title_key = _title(title)
    if not artist_key or not title_key:
        return {}
    barcodes = {lib.describe(row, "album")["barcode"] for row in [*sources, {"barcode": tags.get("BARCODE")}]}
    barcodes.discard("")
    if len(barcodes) > 1:
        return {}
    track_ids = {ref.split(":")[-1] for row in sources for ref in row.get("references", [])
                 if ref.startswith("amazon:track:") and _asin(ref.split(":")[-1])}
    ids = {ref.split(":")[-1] for row in sources for ref in row.get("references", [])
           if ref.startswith("amazon:album:") and _asin(ref.split(":")[-1])}
    for row in sources:
        if row.get("provider") in {"amazon", "ext:amazon"}:
            native = _asin(row.get("album_id") or (row.get("id") if candidate["kind"] == "album" else None))
            if native:
                ids.add(native)
    if not ids:
        ids = _album_ids([
            entry["result"] for entry in evidence["observations"]
            if entry.get("provider") == "amazon" and entry["kind"] == "album"
            and entry["method"] == "customSearch"
        ], title_key, artist_key)
    if len(ids) > 1 or len(track_ids) > 1 or cancelled.is_set():
        return {}
    with closing(JSExtensionProvider("amazon", timeout_s=8, signed_requests=False)) as provider:
        if cancelled.is_set():
            return {}
        if not ids and track_ids and candidate["kind"] == "track":
            native = provider.get_track(next(iter(track_ids)))
            if (native.get("id") not in track_ids or not _url(native, "track")
                    or _title(native.get("album_name")) != title_key
                    or not _asin(native.get("album_id")) or cancelled.is_set()):
                return {}
            ids.add(native["album_id"])
        if not ids:
            rows = provider.custom_search(f"{artist} {title}", {"filter": "albums", "limit": 5})
            if isinstance(rows, dict):
                rows = rows.get("albums") or rows.get("items") or []
            ids = _album_ids(rows, title_key, artist_key)
        if len(ids) != 1 or cancelled.is_set():
            return {}
        album_id = ids.pop()
        album = provider.get_album(album_id)
        if album.get("id") != album_id:
            return {}
        edition = _verify_album(album, candidate, title_key, artist_key, next(iter(barcodes), ""))
        if track_ids and edition and candidate["kind"] == "track":
            if next(iter(edition["tracks"].values())).split("/")[-1] not in track_ids:
                return {}
        return edition
