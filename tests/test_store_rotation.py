import asyncio
from types import SimpleNamespace

from app import main


def test_store_refresh_rotates_and_persists(tmp_path, monkeypatch):
    service = ["proxi-mornye"]
    artist_names = [f"Artista {n}" for n in range(40)]
    queries = []
    pool = {
        group: [{"title": f"{group} {n}", "artist": f"Voce {n % 20}", "url": f"https://example.test/{group}/{n}"}
                for n in range(36)]
        for group in ("albums", "tracks")
    }

    async def library(force):
        return {"artist_names": artist_names, "artists": [], "scanned_files": 100}

    async def search(client, query, selected_service, sem):
        queries.append(query)
        return pool, None

    async def enrich(pairs, selected_service):
        return [{**item, "kind": kind, "id": item["url"]} for kind, item in pairs]

    async def artist(name, **kwargs):
        return {"name": name, "navigation_id": str(1 + artist_names.index(name))}

    async def open_client(name):
        async def close():
            pass
        return SimpleNamespace(aclose=close), "it"

    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    monkeypatch.setattr(main, "_store_cache", {})
    monkeypatch.setattr(main, "_read_settings", lambda: {"service": service[0]})
    monkeypatch.setattr(main, "_scan_store_library", library)
    monkeypatch.setattr(main, "_search_lucida_safe", search)
    monkeypatch.setattr(main, "_card_matches", lambda pairs: [
        {"status": "present" if item["title"].endswith(" 0") else "absent"} for _, item, _ in pairs
    ])
    monkeypatch.setattr(main, "_enrich_store_items", enrich)
    monkeypatch.setattr(main, "_fetch_deezer_artist_info", artist)
    monkeypatch.setattr(main, "_open_client", open_client)
    monkeypatch.setattr(main, "load_clearance", lambda: ("", "fixture"))

    async def charts():
        return {}

    monkeypatch.setattr(main, "_fetch_deezer_charts", charts)

    async def recommend(mode="taste", refresh=True):
        queries.clear()
        payload = await main._store_discover(mode, refresh, "", "recommended")
        cards = payload["recommended"]
        keys = {item["id"] for item in cards}
        assert len(cards) == len(keys) == 18
        assert {item["kind"] for item in cards} == {"album", "track"}
        assert all(not item["title"].endswith(" 0") for item in cards)
        assert len(queries) <= 10
        return keys, cards

    async def run():
        batches = [(await recommend())[0] for _ in range(3)]
        assert len(set.union(*batches)) == 54
        fourth, cards = await recommend()
        assert len(fourth.intersection(batches[0])) == 2
        assert fourth.isdisjoint(batches[1] | batches[2])
        monkeypatch.setattr(main, "_candidates", {item["id"]: {} for item in cards})
        monkeypatch.setattr(main, "_refresh_card_ownership", lambda items: items)
        assert (await recommend(refresh=False))[0] == fourth
        assert not queries
        main._store_cache.clear()
        fifth, _ = await recommend()
        assert fifth.isdisjoint(fourth)
        random_first, _ = await recommend("random")
        random_second, _ = await recommend("random")
        assert random_first.isdisjoint(random_second)
        service[0] = "tidal"
        await recommend("random")
        state = main.store_rotation.history(tmp_path / "store-rotation.json")
        assert len(state["recommended:proxi-mornye:taste"]) == 70
        assert len(state["recommended:proxi-mornye:random"]) == 36
        assert len(state["recommended:tidal:random"]) == 18

        first = await main._store_discover("taste", True, "", "artists")
        second = await main._store_discover("taste", True, "", "artists")
        a, b = ([card["name"] for card in value["artists"]] for value in (first, second))
        assert a[:3] == b[:3] == artist_names[:3]
        assert len(set(a)) == len(set(b)) == 8
        assert set(a[3:]).isdisjoint(b[3:])
        assert all(any(name in artist_names[20:] for name in batch) for batch in (a, b))
        del artist_names[2:]
        small = await main._store_discover("taste", True, "", "artists")
        assert [card["name"] for card in small["artists"]] == artist_names

    asyncio.run(run())
