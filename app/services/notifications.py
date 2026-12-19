"""Private-origin Web Push with a persistent outbox shared by Proxi features."""

import asyncio
import base64
import hashlib
import json
import logging
import os
import re
import sqlite3
import stat
import tempfile
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from app.services.provider_limits import retry_seconds

logger = logging.getLogger("proxi-library.push")
CATEGORIES = {"downloads", "artists"}
PUSH_HOSTS = {"fcm.googleapis.com", "updates.push.services.mozilla.com",
              "web.push.apple.com"}
TTL = 86400


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def endpoint_origin(endpoint):
    parsed = urlsplit(endpoint)
    host = parsed.hostname or ""
    if (parsed.scheme != "https" or parsed.username or parsed.password or parsed.fragment
            or parsed.port not in (443, None) or not parsed.path.strip("/")
            or not (host in PUSH_HOSTS or host.endswith(".push.apple.com")
                    or re.fullmatch(r"[a-z0-9-]+\.notify\.windows\.com", host))):
        raise ValueError("Servizio push non supportato.")
    # Reject ambiguous URL spellings before parsing the address in the HTTP stack.
    if parsed.netloc not in {host, f"{host}:443"} or re.search(r"[\\\x00-\x20\x7f]", endpoint):
        raise ValueError("Endpoint push non valido.")
    return f"https://{host}"


def subscription_id(endpoint):
    endpoint_origin(endpoint)
    return hashlib.sha256(endpoint.encode()).hexdigest()


def validate_keys(keys):
    from cryptography.hazmat.primitives.asymmetric import ec

    decoded = {}
    for key, size in (("p256dh", 65), ("auth", 16)):
        value = keys.get(key, "")
        if len(value) != (size * 8 + 5) // 6 or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
            raise ValueError("Chiavi push non valide.")
        data = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        if len(data) != size:
            raise ValueError("Chiavi push non valide.")
        decoded[key] = data
    ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), decoded["p256dh"])


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS push_subscriptions (
        id TEXT PRIMARY KEY, subscription TEXT NOT NULL, downloads INTEGER NOT NULL,
        artists INTEGER NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS notification_events (
        id TEXT PRIMARY KEY, category TEXT NOT NULL, payload TEXT NOT NULL, created REAL NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS notification_delivery (
        event_id TEXT NOT NULL, subscription_id TEXT NOT NULL, next_attempt REAL NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0, done INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(event_id, subscription_id)
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS notification_due ON notification_delivery(done, next_attempt)")


def enqueue(db, event_id, category, title, body, link):
    if category not in CATEGORIES:
        raise ValueError("Categoria di notifica non valida.")
    now = time.time()
    payload = json.dumps({"id": event_id, "title": title[:128], "body": body[:300], "url": link}, ensure_ascii=False)
    cursor = db.execute("INSERT OR IGNORE INTO notification_events VALUES (?,?,?,?)", (event_id, category, payload, now))
    if cursor.rowcount:
        deliveries = db.execute(f"""INSERT INTO notification_delivery(event_id, subscription_id, next_attempt)
                       SELECT ?, id, ? FROM push_subscriptions WHERE {category}=1""", (event_id, now))
        logger.info("push queued category=%s devices=%d", category, deliveries.rowcount)


def download_finished(db, job):
    outcome = {"complete": "Download completato", "partial": "Download parziale", "error": "Download non riuscito"}
    title = outcome.get(job["status"])
    if title:
        published = sum(track["phase"] == "complete" for track in job["tracks"].values())
        body = f"{job.get('title', '')} · {published}/{len(job['tracks'])} tracce pubblicate"
        name = (job.get("requester") or {}).get("name")
        if published and name:
            # Leave room for attribution within the outbox body limit.
            attribution = f"Scaricato da {name}"
            body = f"{body[:300 - len(attribution) - 1]}\n{attribution}"
        event_id = "download:" + job["id"]
        if job["status"] != "complete":
            event_id += ":" + job["status"]
        enqueue(db, event_id, "downloads", title, body, f"/#downloads?job={job['id']}")


class Notifications:
    def __init__(self, path):
        self.path = path

    def connect(self):
        return sqlite3.connect(self.path, timeout=5)

    def preferences(self, endpoint):
        with closing(self.connect()) as db:
            row = db.execute("SELECT downloads, artists FROM push_subscriptions WHERE id=?",
                             (subscription_id(endpoint),)).fetchone()
        return dict(zip(("downloads", "artists"), map(bool, row))) if row else None

    def subscribe(self, subscription, downloads, artists):
        key = subscription_id(subscription["endpoint"])
        validate_keys(subscription["keys"])
        with closing(self.connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO push_subscriptions VALUES (?,?,?,?)",
                       (key, json.dumps(subscription), downloads, artists))
            for category, allowed in (("downloads", downloads), ("artists", artists)):
                if not allowed:
                    db.execute("""UPDATE notification_delivery SET done=1 WHERE subscription_id=?
                                  AND event_id IN (SELECT id FROM notification_events WHERE category=?)""",
                               (key, category))

    def unsubscribe(self, endpoint):
        with closing(self.connect()) as db, db:
            self._remove(db, subscription_id(endpoint))

    @staticmethod
    def _remove(db, key):
        db.execute("DELETE FROM push_subscriptions WHERE id=?", (key,))
        db.execute("DELETE FROM notification_delivery WHERE subscription_id=?", (key,))

    def queue_test(self, endpoint):
        key = subscription_id(endpoint)
        now = time.time()
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM push_subscriptions WHERE id=?", (key,)).fetchone():
                raise LookupError
            if db.execute("""SELECT 1 FROM notification_delivery d JOIN notification_events e
                             ON e.id=d.event_id WHERE d.subscription_id=? AND e.category='test'
                             AND e.created>?""", (key, now - 30)).fetchone():
                return False
            event_id = "test:" + os.urandom(16).hex()
            payload = json.dumps({"id": event_id, "title": "Proxi Library",
                                  "body": "Notifica di prova ricevuta.", "url": "/"})
            db.execute("INSERT INTO notification_events VALUES (?,?,?,?)", (event_id, "test", payload, now))
            db.execute("INSERT INTO notification_delivery VALUES (?,?,?,0,0)", (event_id, key, now))
            logger.info("push queued category=test devices=1")
            return True

    async def dispatch(self, transport):
        now = time.time()
        with closing(self.connect()) as db, db:
            db.execute("""DELETE FROM notification_delivery WHERE event_id IN
                          (SELECT id FROM notification_events WHERE created < ?)""", (now - TTL,))
            rows = db.execute("""SELECT d.event_id, d.subscription_id, d.attempts, e.payload, s.subscription, e.category
                                 FROM notification_delivery d JOIN notification_events e ON e.id=d.event_id
                                 JOIN push_subscriptions s ON s.id=d.subscription_id
                                 WHERE d.done=0 AND d.next_attempt<=? ORDER BY d.next_attempt LIMIT 24""",
                              (now,)).fetchall()
        for event_id, key, attempts, payload, subscription, category in rows:
            with closing(self.connect()) as db:
                if not db.execute("SELECT 1 FROM notification_delivery WHERE event_id=? AND subscription_id=? AND done=0",
                                  (event_id, key)).fetchone():
                    continue
            try:
                status, retry_after = await transport(json.loads(subscription), payload, b64(hashlib.sha256(event_id.encode()).digest()[:24]))
            except Exception as exc:
                # WebPusher/VAPID errors can include the endpoint. Never log exception text.
                logger.warning("push failure category=%s type=%s", category, type(exc).__name__)
                status, retry_after = 503, None
            logger.info("push response category=%s attempt=%d status=%d", category, attempts + 1, status)
            with closing(self.connect()) as db, db:
                if status in {404, 410}:
                    self._remove(db, key)
                elif status == 429 or status >= 500:
                    now = time.time()
                    delay = retry_seconds(retry_after, now)
                    db.execute("""UPDATE notification_delivery SET attempts=attempts+1,next_attempt=?
                                  WHERE event_id=? AND subscription_id=?""",
                               (now + max(delay or 0, min(3600, 30 * 2**min(attempts, 7))), event_id, key))
                else:
                    db.execute("UPDATE notification_delivery SET done=1 WHERE event_id=? AND subscription_id=?",
                               (event_id, key))


class VapidTransport:
    def __init__(self, pem, subject):
        from py_vapid import Vapid
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

        self.vapid = Vapid.from_pem(pem)
        if not isinstance(self.vapid.public_key.curve, ec.SECP256R1):
            raise ValueError("La chiave VAPID deve usare la curva P-256.")
        self.subject = subject
        self.public_key = b64(self.vapid.public_key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint))

    async def __call__(self, subscription, payload, topic):
        from pywebpush import WebPusher

        endpoint = subscription["endpoint"]
        origin = endpoint_origin(endpoint)
        data = WebPusher(subscription).encode(payload, content_encoding="aes128gcm")["body"]
        headers = self.vapid.sign({"aud": origin, "sub": self.subject})
        headers.update({"Content-Type": "application/octet-stream", "Content-Encoding": "aes128gcm", "TTL": str(TTL), "Topic": topic})
        request = httpx.Request("POST", endpoint, content=data, headers=headers,
                                extensions={"timeout": httpx.Timeout(10).as_dict()})
        # Use the transport directly to avoid logging secret endpoints and following redirects.
        async with httpx.AsyncHTTPTransport(retries=0, trust_env=False) as transport:
            response = await transport.handle_async_request(request)
            try:
                return response.status_code, response.headers.get("Retry-After")
            finally:
                await response.aclose()


async def worker(store, transport):
    while True:
        try:
            await store.dispatch(transport)
        except Exception as exc:
            logger.error("push worker failure type=%s", type(exc).__name__)
        await asyncio.sleep(10)


def _create_vapid_key(path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    pem = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    )
    fd, temporary = tempfile.mkstemp(prefix=".vapid-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(pem)
            stream.flush()
            os.fsync(stream.fileno())
        # Publish the complete file without replacing a key created by another process.
        try:
            os.link(temporary, path)
        except FileExistsError:
            pass
    finally:
        os.unlink(temporary)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _load_vapid_transport(path, subject):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        _create_vapid_key(path)
        fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as stream:
        metadata = os.fstat(stream.fileno())
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError("Il percorso VAPID deve indicare un file regolare.")
        transport = VapidTransport(stream.read(), subject)
        mode = stat.S_IMODE(metadata.st_mode)
        if mode & ~0o600:
            os.fchmod(stream.fileno(), mode & 0o600)
        return transport


def configuration():
    origin = os.environ.get("PROXI_PUSH_ORIGIN", "").rstrip("/")
    if not origin:
        return None, None
    address = urlsplit(origin)
    if address.scheme != "https" or not address.hostname or address.path or address.username or address.password or address.query or address.fragment:
        raise ValueError("PROXI_PUSH_ORIGIN deve essere una singola origine HTTPS.")
    subject = os.environ.get("PROXI_VAPID_SUBJECT", "")
    if not subject.startswith(("mailto:", "https://")):
        raise ValueError("Configurare PROXI_VAPID_SUBJECT.")
    key_path = os.environ.get("PROXI_VAPID_KEY_FILE")
    if not key_path:
        raise ValueError("Configurare PROXI_VAPID_KEY_FILE.")
    return origin, _load_vapid_transport(Path(key_path), subject)
