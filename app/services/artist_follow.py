"""Follow Deezer artists with a durable cursor and notification deduplication."""

import asyncio
import json
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone

from app.services import artist_catalog, notifications, provider_limits

INTERVAL = 900


def day(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).date().isoformat()


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS followed_artists (
        id TEXT PRIMARY KEY, profile TEXT NOT NULL, followed_at REAL NOT NULL,
        next_check REAL NOT NULL, initialized INTEGER NOT NULL DEFAULT 0
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS followed_releases (
        artist_id TEXT NOT NULL, id TEXT NOT NULL, barcode TEXT NOT NULL,
        item TEXT NOT NULL, release_date TEXT NOT NULL, noticed_at REAL,
        PRIMARY KEY(artist_id, id)
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS follow_due ON followed_artists(next_check)")
    db.execute("CREATE INDEX IF NOT EXISTS follow_barcode ON followed_releases(artist_id, barcode)")


class ArtistFollow:
    def __init__(self, path):
        self.path = path

    def connect(self):
        return sqlite3.connect(self.path, timeout=5)

    def has(self, native):
        with closing(self.connect()) as db:
            return db.execute("SELECT 1 FROM followed_artists WHERE id=?", (native,)).fetchone() is not None

    def follow(self, profile):
        now = time.time()
        with closing(self.connect()) as db, db:
            db.execute("INSERT OR IGNORE INTO followed_artists VALUES (?,?,?,?,0)",
                       (profile["id"], json.dumps(profile, ensure_ascii=False), now, now))

    def unfollow(self, native):
        with closing(self.connect()) as db, db:
            db.execute("DELETE FROM followed_artists WHERE id=?", (native,))

    def feed(self):
        with closing(self.connect()) as db:
            rows = db.execute("""SELECT item FROM (
                                     SELECT r.*, ROW_NUMBER() OVER (PARTITION BY r.id ORDER BY r.noticed_at DESC) AS position
                                     FROM followed_releases r JOIN followed_artists a ON a.id=r.artist_id
                                     WHERE r.noticed_at >= a.followed_at
                                 ) WHERE position=1 ORDER BY release_date DESC, noticed_at DESC, id DESC LIMIT 20""").fetchall()
        return [json.loads(row[0]) for row in rows]

    def release(self, native, album):
        with closing(self.connect()) as db:
            row = db.execute("SELECT item FROM followed_releases WHERE artist_id=? AND id=? AND noticed_at IS NOT NULL",
                             (native, album)).fetchone()
        return json.loads(row[0]) if row else None

    def due(self, now):
        with closing(self.connect()) as db:
            return db.execute("""SELECT id, profile, followed_at, initialized FROM followed_artists
                                 WHERE next_check<=? ORDER BY next_check,id LIMIT 8""", (now,)).fetchall()

    def postpone(self, native, followed_at, deadline):
        with closing(self.connect()) as db, db:
            db.execute("UPDATE followed_artists SET next_check=? WHERE id=? AND followed_at=?",
                       (deadline, native, followed_at))

    def record(self, native, followed_at, items, now):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT initialized FROM followed_artists WHERE id=? AND followed_at=?",
                             (native, followed_at)).fetchone()
            if row is None:
                return
            initialized = bool(row[0])
            for release, barcode, item in items:
                date = item["release_date"]
                if not date or date < day(followed_at) or date > day(now):
                    continue
                if db.execute("""SELECT 1 FROM followed_releases WHERE artist_id=?
                                 AND (id=? OR (barcode<>'' AND barcode=?))""", (native, release, barcode)).fetchone():
                    continue
                noticed = now if initialized or date > day(followed_at) else None
                db.execute("INSERT INTO followed_releases VALUES (?,?,?,?,?,?)",
                           (native, release, barcode, json.dumps(item, ensure_ascii=False), date, noticed))
                if noticed is not None:
                    notifications.enqueue(db, "release:deezer:" + release, "artists",
                                          "Nuova uscita", f"{item['artist']} · {item['title']}",
                                          f"/#release?artist={native}&album={release}")
            db.execute("UPDATE followed_artists SET next_check=?,initialized=1 WHERE id=? AND followed_at=?",
                       (now + INTERVAL, native, followed_at))


async def scan_due(store, artwork_ok, describe):
    if provider_limits.until("deezer-catalog"):
        return
    for native, profile_json, followed_at, _ in store.due(time.time()):
        try:
            profile = json.loads(profile_json)
            items = []
            next_page = 0
            # Reuse the Artist Experience's cache and bound catalog work per artist.
            for _ in range(3):
                page, next_page = await artist_catalog.artist_part(native, "releases", next_page, artwork_ok, profile)
                for item in page:
                    if release := artist_catalog.reference(item["url"], "album").get("id"):
                        items.append((release, item.get("barcode") or "", describe(item)))
                if next_page is None or any(item["release_date"] and item["release_date"] < day(followed_at) for item in page):
                    break
            store.record(native, followed_at, items, time.time())
        except artist_catalog.CatalogError as exc:
            store.postpone(native, followed_at, max(time.time() + INTERVAL, provider_limits.until("deezer-catalog")))
            if exc.status == 429:
                break


async def worker(store, artwork_ok, describe):
    while True:
        await scan_due(store, artwork_ok, describe)
        await asyncio.sleep(20)
