"""Bounded AppData history and selection for the Store."""

import json
import random
from collections import Counter

from app.services.audio_publication import write_journal


def history(path):
    try:
        value = json.loads(path.read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def remember(path, bucket, keys):
    if not keys:
        return
    state = history(path)
    state[bucket] = list(dict.fromkeys([*keys, *state.get(bucket, [])]))[:240]
    path.parent.mkdir(parents=True, exist_ok=True)
    write_journal(path, state)


def weighted(names):
    # Later ranks still have a chance, with a bias towards the most listened.
    return sorted(names, key=lambda item: random.random() ** (1 + item[0] / 12), reverse=True)


def carousel(names, recent, refresh, normalize):
    anchors, secondary = names[:3], names[3:]
    shown = {key: index for index, key in enumerate(recent)}
    ordered = [name for _, name in weighted(list(enumerate(secondary)))] if refresh else secondary
    if recent:
        ordered.sort(key=lambda name: (
            (normalize(name) in shown, -shown.get(normalize(name), 0)) if refresh
            else (normalize(name) not in shown, shown.get(normalize(name), 0))
        ))
    chosen = ordered[:5]
    deep = set(names[20:])
    if refresh and deep and not deep.intersection(chosen):
        extra = next((name for name in ordered if name in deep and normalize(name) not in shown), None)
        if extra and (len(chosen) == 5 or not chosen):
            chosen = [*chosen[:4], extra]
    return [*anchors, *chosen]


def recommendations(pool, recent, limit=18):
    """Prefer unseen cards and alternate types while spreading artist and query."""
    previous = {key: index for index, key in enumerate(recent)}
    random.shuffle(pool)
    pool.sort(key=lambda row: (row[0] in previous, -previous.get(row[0], 0)))
    selected = []
    artists, queries = Counter(), Counter()
    seen = set()
    for unseen in (True, False):
        for capped in (True, False):
            while len(selected) < limit:
                eligible = [row for row in pool if row[0] not in seen
                            and (row[0] not in previous) == unseen
                            and (not capped or (artists[row[1]] < 3 and queries[row[2]] < 4))]
                if not eligible:
                    break
                kind = "track" if selected and selected[-1][0] == "album" else "album"
                # Preserve least-recent order when recycling cards.
                key, artist, query, pair = (next((r for r in eligible if r[3][0] == kind), eligible[0])
                                            if unseen else eligible[0])
                seen.add(key)
                artists[artist] += 1
                queries[query] += 1
                selected.append(pair)
    return selected
