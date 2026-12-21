"""Verify Amazon catalogue references for the current Atmos request."""

import re
from collections import Counter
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


_FEATURE = re.compile(r"\s*[\[(]\s*(?:feat\.?|ft\.?|featuring)\s+([^\])]+)[\])]"
                      r"|\s+(?:feat\.?|ft\.?|featuring)\s+([^()\[\]]+)", re.I)
_ADVISORY = re.compile(r"\s*\[explicit\]\s*$", re.I)


def _track_identity(row, title):
    advisory = _ADVISORY.search(title)
    explicit = True if advisory else row.get("explicit")
    guests = []

    def remove_feature(match):
        guests.extend(re.split(r",\s*|\s+&\s+", match[1] or match[2]))
        return " "

    title = _FEATURE.sub(remove_feature, _ADVISORY.sub("", title))
    artists = row.get("artists") or row.get("artist") or ""
    if isinstance(artists, list):
        credits = [str(artist.get("name") or "") if isinstance(artist, dict) else str(artist)
                   for artist in artists]
    else:
        credits = re.split(r",\s*", _FEATURE.sub(remove_feature, str(artists)))
    names = [name for credit in [*credits, *guests] if (name := lib.normalized(credit))]
    # A joined string can represent several credited artists. Keep structured
    # names intact and only use the split form if the other catalogue agrees.
    expanded = names if isinstance(artists, list) else [
        part for credit in credits for segment in re.split(r"\s+&\s+", credit)
        if (part := lib.normalized(segment))
    ] + [name for guest in guests if (name := lib.normalized(guest))]
    return lib.describe({"title": title.strip()}), names, expanded, explicit


def _same_credits(left, right):
    left, right = tuple(map(lib.artist_identity, left or ())), tuple(map(lib.artist_identity, right or ()))
    return bool(left and right and left[0] == right[0] and set(left) == set(right))


def _track_conflict(source, native, *, compare_isrc=True):
    left = lib.describe(source)
    right = lib.describe(native)
    lt, lc, le, lx = _track_identity(source, source.get("title") or source.get("name") or "")
    rt, rc, expanded_right, rx = _track_identity(native, native.get("name") or native.get("title") or "")
    if not lt["title"] or lt["title"] != rt["title"]:
        return "title"
    if lt["version"] != rt["version"]:
        return "version"
    if not (_same_credits(lc, rc) or _same_credits(le, rc) or _same_credits(lc, expanded_right)):
        return 'artist'
    if _title(source.get("version")) != _title(native.get("version")):
        return 'version'
    if isinstance(lx, bool) and isinstance(rx, bool) and lx != rx:
        return 'explicit'
    for key in (("disc", "track", "isrc") if compare_isrc else ("disc", "track")):
        if left[key] and right[key] and left[key] != right[key]:
            return key
    if left["duration"] and right["duration"] and abs(left["duration"] - right["duration"]) > 2000:
        return 'duration'
    return None


def _compatible_track(source, native):
    return _track_conflict(source, native) is None


def _matches_track(source, native, same_barcode):
    if not _compatible_track(source, native):
        return False
    left, right = lib.describe(source), lib.describe(native)
    if left["isrc"] and left["isrc"] == right["isrc"]:
        return True
    return bool(same_barcode and left["track"] and left["track"] == right["track"])


def _album_ids(rows, title, artist):
    return {
        row["id"] for row in rows
        if _asin(row.get("id")) and _title(row.get("title") or row.get("name")) == title
        and lib.describe(row, "album")["artist"] == artist
    }


def _reject(trace, reason, detail):
    if trace is not None:
        trace.update(reason=reason, detail=detail)
    return {}


def _verify_album(album, candidate, title, artist, barcode, trace=None, *, get_track=None, cancelled=None):
    if not _url(album, "album"):
        return _reject(trace, "invalid_reference", "album_url")
    if album["id"] not in _album_ids([album], title, artist):
        return _reject(trace, "metadata_conflict", "album_title_or_artist")
    native_barcode = lib.describe(album, "album")["barcode"]
    if barcode and native_barcode and barcode != native_barcode:
        return _reject(trace, "metadata_conflict", "barcode")
    evidence = candidate["atmos_evidence"]
    tags = (candidate.get("album_edition") or {}).get("tags", {})
    release = evidence["resolved"].get("release_date") or evidence["search"].get("release_date") or tags.get("DATE")
    if release and album.get("release_date") and str(release)[:4] != str(album["release_date"])[:4]:
        return _reject(trace, "metadata_conflict", "release_year")
    native_tracks = album.get("tracks") or []
    tracks = candidate["preview"]["tracks"]
    if trace is not None:
        trace.update(expected=len(tracks), catalog_tracks=len(native_tracks), compared=0, matched=0)
    full_album = candidate["kind"] == "album"
    if full_album and (not candidate.get("complete_tracklist") or len(native_tracks) != len(tracks)
                       or int(album.get("total_tracks") or len(tracks)) != len(tracks)):
        return _reject(trace, "track_mismatch", "incomplete_tracklist")
    by_position = {}
    if full_album:
        for row in native_tracks:
            position = (int(row.get("disc_number") or 1), int(row.get("track_number") or 0))
            if not position[1] or position in by_position:
                return _reject(trace, "track_mismatch", "catalog_positions")
            by_position[position] = row
    date = str(release or "")[:10]
    same_date = bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", date)
                     and date == str(album.get("release_date") or "")[:10])
    urls = {}
    contextual = {}
    equivalent_isrcs = {}
    asin_counts = Counter(row.get("id") for row in native_tracks)
    failures = []
    for track in tracks:
        if trace is not None:
            trace.update(compared=trace["compared"] + 1, track=track["number"])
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
            rows = [row] if row else []
        eligible = [row for row in rows if row.get("album_id") == album["id"]
                    and _compatible_track(source, row)]
        matches = [row for row in eligible if _matches_track(source, row, bool(barcode and native_barcode))]
        if not full_album and not matches and len(eligible) == 1 and get_track:
            row = eligible[0]
            asin = row.get("id")
            if (_url(row, "track") and lib.describe(source)["isrc"] and not lib.describe(row)["isrc"]
                    and not cancelled.is_set()):
                if trace is not None:
                    trace["stage"] = "get_track_identity"
                detail = get_track(asin)
                if cancelled.is_set():
                    return _reject(trace, "cancelled", "after_track_identity")
                if trace is not None:
                    trace["stage"] = "verify_album"
                if (detail.get("id") == asin and detail.get("album_id") == album["id"]
                        and _url(detail, "track") and _matches_track(source, detail, False)):
                    matches = [row]
        row = matches[0] if len(matches) == 1 else None
        if row is None and full_album and (same_date or bool(barcode and native_barcode)):
            # An independently matched album and full positional context can
            # establish equivalence even with a separate native Atmos ISRC.
            possible = rows[0] if rows else None
            if (possible and possible.get("album_id") == album["id"]
                    and not _track_conflict(source, possible, compare_isrc=False)):
                left, right = lib.describe(source), lib.describe(possible)
                if (left["duration"] and right["duration"] and left["track"] == right["track"] != 0
                        and left["disc"] == right["disc"] != 0):
                    url = _url(possible, "track")
                    if url and asin_counts[possible["id"]] == 1:
                        contextual[track["number"]] = url
                        if right["isrc"]:
                            equivalent_isrcs[track["number"]] = right["isrc"]
                        continue
        if row is None:
            failures.append(("track_mismatch", "multiple_recordings" if matches else "recording_identity"))
            if trace is not None and not matches:
                conflicts = {_track_conflict(source, row) for row in rows if row.get("album_id") == album["id"]}
                trace.setdefault("identity_checks", {})[track["number"]] = sorted(
                    reason for reason in conflicts if reason
                ) or ["insufficient_identifiers"]
            continue
        url = _url(row, "track")
        if not url or asin_counts[row["id"]] != 1:
            failures.append(("invalid_reference", "track_url_or_duplicate_asin"))
            continue
        urls[track["number"]] = url
    if not failures and len(urls) + len(contextual) == len(tracks):
        urls.update(contextual)
    if trace is not None:
        trace["matched"] = len(urls)
        if failures:
            trace.update(reason=failures[0][0], detail=failures[0][1])
    if not urls:
        return {}
    result = {"album": _url(album, "album"), "tracks": urls, "complete": len(urls) == len(tracks)}
    if result["complete"] and equivalent_isrcs:
        result["equivalent_isrcs"] = equivalent_isrcs
    return result


def resolve(candidate, cancelled, trace=None):
    """Use one album lookup and at most one detail lookup for a single track."""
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
        return _reject(trace, "missing_identity", "album_title_or_artist")
    barcodes = {lib.describe(row, "album")["barcode"] for row in [*sources, {"barcode": tags.get("BARCODE")}]}
    barcodes.discard("")
    if len(barcodes) > 1:
        return _reject(trace, "metadata_conflict", "source_barcodes")
    track_ids = {ref.split(":")[-1] for row in sources for ref in row.get("references", [])
                 if ref.startswith("amazon:track:") and _asin(ref.split(":")[-1])}
    ids = {ref.split(":")[-1] for row in sources for ref in row.get("references", [])
           if ref.startswith("amazon:album:") and _asin(ref.split(":")[-1])}
    for row in sources:
        if row.get("provider") in {"amazon", "ext:amazon"}:
            native = _asin(row.get("album_id") or (row.get("id") if candidate["kind"] == "album" else None))
            if native:
                ids.add(native)
    origin = "source_metadata"
    if not ids:
        origin = "preview_observation"
        ids = _album_ids([
            entry["result"] for entry in evidence["observations"]
            if entry.get("provider") == "amazon" and entry["kind"] == "album"
            and entry["method"] == "customSearch"
        ], title_key, artist_key)
    if trace is not None:
        trace.update(origin=origin, candidate_asins=sorted(ids), stage="initialize")
    if len(ids) > 1 or len(track_ids) > 1:
        return _reject(trace, "ambiguous_album", "multiple_native_references")
    if cancelled.is_set():
        return _reject(trace, "cancelled", "before_initialize")
    with closing(JSExtensionProvider("amazon", timeout_s=8, signed_requests=False)) as provider:
        if cancelled.is_set():
            return _reject(trace, "cancelled", "after_initialize")
        native = None
        if not ids and track_ids and candidate["kind"] == "track":
            origin = "native_track"
            if trace is not None:
                trace.update(origin=origin, stage="get_track")
            native = provider.get_track(next(iter(track_ids)))
            if (native.get("id") not in track_ids or not _url(native, "track")
                    or _title(native.get("album_name")) != title_key
                    or not _asin(native.get("album_id")) or cancelled.is_set()):
                return _reject(trace, "invalid_reference", "native_track_context")
            ids.add(native["album_id"])
        if not ids:
            origin = "catalog_search"
            if trace is not None:
                trace.update(origin=origin, stage="custom_search")
            rows = provider.custom_search(f"{artist} {title}", {"filter": "albums", "limit": 5})
            if isinstance(rows, dict):
                rows = rows.get("albums") or rows.get("items") or []
            ids = _album_ids(rows, title_key, artist_key)
        if trace is not None:
            trace.update(origin=origin, candidate_asins=sorted(ids))
        if len(ids) != 1 or cancelled.is_set():
            reason = "cancelled" if cancelled.is_set() else "ambiguous_album" if ids else "no_candidate"
            return _reject(trace, reason, "catalog_selection")
        album_id = ids.pop()
        if trace is not None:
            trace.update(asin=album_id, stage="get_album")
        album = provider.get_album(album_id)
        if album.get("id") != album_id:
            return _reject(trace, "invalid_reference", "returned_album_asin")
        if trace is not None:
            trace["stage"] = "verify_album"
        def track_detail(asin):
            if native is not None:
                return native if native.get("id") == asin else {}
            if track_ids and asin not in track_ids:
                return {}
            return provider.get_track(asin)

        edition = _verify_album(album, candidate, title_key, artist_key, next(iter(barcodes), ""), trace,
                                get_track=track_detail, cancelled=cancelled)
        if track_ids and edition and candidate["kind"] == "track":
            if next(iter(edition["tracks"].values())).split("/")[-1] not in track_ids:
                return _reject(trace, "invalid_reference", "selected_track_asin")
        if edition and edition["complete"] and trace is not None:
            trace["reason"] = "verified"
        return edition
