"""User-driven mobile session validation. Utilities owns the session files."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import time
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit

from app.services import download_limits, mornye_service

RECORD_SECONDS = 240
_GRANT = re.compile(r"gr_[A-Za-z0-9_-]{6,1021}")
_private_http = ContextVar("mornye_manual_http", default=False)


def _public_http_log(_record):
    return not _private_http.get()


class ValidationError(Exception):
    """Fixed diagnostics safe to expose to the dashboard."""


@dataclass
class SessionRecord:
    providers: list[str]
    client: object
    utilities: object

    def deadline(self):
        now = time.time()
        remaining = self.utilities.auth_backoff_remaining(self.client)
        return now + remaining if remaining > 0 else None

    def challenge(self, url, callback):
        original = urlsplit(url)
        gateway = urlsplit(self.client.base_url)
        if (original.scheme != "https" or original.netloc.lower() != gateway.netloc.lower()
                or original.username or original.password):
            raise ValidationError("Indirizzo di verifica Mornye non valido.")
        query = parse_qsl(original.query, keep_blank_values=True)
        generated = self.client._build_challenge_url_with_callback(self.client.pending_challenge_id or "", callback)
        cb = parse_qs(urlsplit(generated).query)["cb"][0]
        return original._replace(query=urlencode([*(item for item in query if item[0] != "cb"), ("cb", cb)])).geturl()

    def auth_lock(self):
        return self.utilities._AsyncThreadLock(self.utilities._get_auth_lock(self.client.namespace))

    def reload(self):
        self.client._load()

    def confirm_saved(self):
        self.client._load()
        if not self.client.authenticated:
            raise ValidationError("Sessione Mornye non confermata su disco.")
        if self.deadline() is None:
            self.utilities._clear_auth_backoff(self.client)

    def record_failure(self, exc):
        self.utilities._record_auth_failure(self.client, self.utilities._retry_after_from(exc))

    async def close(self):
        await self.client.aclose()


def discover():
    root = Path(os.environ.get("MORNYE_DATA_DIR", "/data/mornye"))
    manifests = []
    for provider in mornye_service.FLAC_SERVICES:
        path = root / "extensions" / provider.removeprefix("ext:") / "manifest.json"
        if path.is_file():
            manifest = json.loads(path.read_text(encoding="utf-8"))
            if manifest.get("signedSession"):
                manifests.append((provider, manifest))
    if not manifests:
        return []
    if not (root / "extensions" / "utilities" / "manifest.json").is_file():
        raise ValidationError("Utilities Mornye non disponibile.")
    from mornye.extensions.runtime_features import supports
    from mornye.extensions.utilities import load_module

    mobile = load_module("signed_session_mobile")
    records = {}
    for provider, manifest in manifests:
        config = manifest["signedSession"]
        if not supports(manifest, "signedSession") or not re.fullmatch(r"[a-zA-Z0-9._-]+", config["namespace"]):
            raise ValidationError("Configurazione sessione Mornye non valida.")
        client = mobile.client_from_manifest(config, str(root / "signed_sessions"))
        key = client._session_path()
        if key in records:
            records[key].providers.append(provider)
        else:
            records[key] = SessionRecord([provider], client, mobile)
    return list(records.values())


def _latest_deadline(records):
    return max((deadline for record in records if (deadline := record.deadline())), default=None)


def _grant_value(value):
    value = value.strip().removeprefix("grant=").strip()
    return value if _GRANT.fullmatch(value) else None


@asynccontextmanager
async def callback_listener(namespace, offer):
    path = "/mornye-manual/" + secrets.token_urlsafe(24) + "/callback"
    clients = set()

    async def request(reader, writer):
        clients.add(writer)
        try:
            async with asyncio.timeout(3):
                header = await reader.readuntil(b"\r\n\r\n")
                method, target, _ = header.split(b"\r\n", 1)[0].decode("ascii").split(" ")
                url = urlsplit(target)
                params = parse_qs(url.query, max_num_fields=12)
                states = params.get("state", [])
                grants = params.get("grant", [])
                status = b"400 Bad Request"
                if (method == "GET" and not url.netloc and not url.scheme
                        and secrets.compare_digest(url.path.encode(), path.encode())
                        and len(states) == len(grants) == 1
                        and secrets.compare_digest(states[0].encode(), namespace.encode())
                        and offer(grants[0])):
                    status = b"200 OK"
                writer.write(b"HTTP/1.1 " + status + b"\r\nCache-Control: no-store\r\n"
                             b"Referrer-Policy: no-referrer\r\nContent-Type: text/plain\r\n"
                             b"Connection: close\r\n\r\nTorna alla dashboard Proxi Library.")
                await writer.drain()
        except (OSError, EOFError, ValueError, TimeoutError, asyncio.LimitOverrunError):
            pass
        finally:
            clients.discard(writer)
            writer.close()

    server = await asyncio.start_server(request, "127.0.0.1", 0, limit=4096)
    try:
        yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}{path}"
    finally:
        server.close()
        for writer in clients.copy():
            writer.close()
        await server.wait_closed()


class ManualValidation:
    def __init__(self):
        self.task = None
        self.run_id = None
        self.step = None
        self.waiter = None
        self.stage = "idle"
        self.results = {}
        self.current = []
        self.backoff_until = None
        self.record_until = None
        self.message = ""
        self.viewer = False

    @property
    def active(self):
        return self.task is not None and not self.task.done()

    def status(self):
        if not self.active:
            try:
                records = discover()
                self.backoff_until = _latest_deadline(records)
                self.results = {
                    provider: "valid" if record.client.authenticated else
                    ("failed" if self.results.get(provider) == "failed" else "pending")
                    for record in records for provider in record.providers
                }
            except Exception:
                self.results = {}
                self.backoff_until = None
                return self._snapshot("unavailable", "Stato della sessione Mornye non disponibile.")
            if not self.results:
                return self._snapshot("unavailable", "Nessuna sessione FLAC installata.")
            if self.backoff_until:
                return self._snapshot("backoff", self.message or "Sessione Mornye sospesa.")
            if all(result == "valid" for result in self.results.values()):
                return self._snapshot("valid", "Sessioni Mornye valide.")
        if not self.active and self.stage == "valid":
            return self._snapshot("idle", "Una o più sessioni Mornye sono da validare.")
        return self._snapshot(self.stage, self.message)

    def _snapshot(self, stage, message):
        return {
            "stage": stage, "message": message, "request_id": self.run_id,
            "step": self.step, "active": self.active, "viewer": self.viewer,
            "results": self.results.copy(), "current": self.current.copy(),
            "until": self.backoff_until, "record_until": self.record_until,
            "server_time": time.time(), "revision": time.monotonic_ns() // 1000,
        }

    def start(self, browser):
        if not self.active:
            status = self.status()
            if status["stage"] not in {"unavailable", "backoff", "valid"}:
                self.run_id = secrets.token_hex(16)
                self.stage = "queued"
                self.message = "In attesa del motore Mornye."
                self.task = asyncio.create_task(self._run(browser))
        return self.status()

    def offer(self, step, value):
        if step != self.step or self.waiter is None or self.waiter.done():
            return False
        if not (grant := _grant_value(value)):
            return False
        self.waiter.set_result(grant)
        return True

    async def cancel(self, request_id, *, shutdown=False):
        if self.active and request_id == self.run_id and (shutdown or self.stage != "exchange"):
            self.stage = "cancelled"
            self.message = "Validazione annullata."
            if not self.task.cancelling():
                self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    async def _run(self, browser):
        for name in ("httpx", "httpcore.connection", "httpcore.http11", "httpcore.http2", "httpcore.proxy",
                     "hpack.hpack", "hpack.table"):
            logging.getLogger(name).addFilter(_public_http_log)
        token = _private_http.set(True)
        try:
            async with AsyncExitStack() as stack:
                async with asyncio.timeout(30):
                    await stack.enter_async_context(download_limits.pool("mornye-native", 1))
                records = discover()
                if not records:
                    raise ValidationError("Nessuna sessione FLAC installata.")
                self.results = {provider: "valid" if row.client.authenticated else "pending"
                                for row in records for provider in row.providers}
                for record in records:
                    stack.push_async_callback(record.close)
                for record in records:
                    self.backoff_until = _latest_deadline(records)
                    if self.backoff_until:
                        self.stage = "backoff"
                        self.message = "Sessione Mornye sospesa."
                        return
                    if record.client.authenticated:
                        continue
                    self.current = record.providers
                    try:
                        if not await self._validate_record(record, browser):
                            self.backoff_until = _latest_deadline(records)
                            self.stage = "backoff"
                            self.message = "Sessione Mornye sospesa."
                            return
                    except Exception as exc:
                        if self.stage in {"bootstrap", "waiting", "exchange"}:
                            record.record_failure(exc)
                        self.backoff_until = _latest_deadline(records)
                        for provider in record.providers:
                            self.results[provider] = "failed"
                        raise
                    for provider in record.providers:
                        self.results[provider] = "valid"
                self.stage = "valid"
                self.message = "Sessioni Mornye valide."
        except asyncio.CancelledError:
            self.stage = "cancelled"
            self.message = "Validazione annullata."
            raise
        except Exception:
            failed_at = self.stage
            self.stage = "partial" if "valid" in self.results.values() else "failed"
            messages = {
                "queued": "Motore Mornye occupato.",
                "bootstrap": "Avvio della verifica Mornye non riuscito.",
                "opening": "Browser virtuale non disponibile.",
                "waiting": "Verifica Mornye interrotta o scaduta.",
                "exchange": "Sessione Mornye non confermata.",
            }
            self.message = messages.get(failed_at, "Validazione Mornye non riuscita.")
        finally:
            self.viewer = False
            self.step = self.waiter = self.record_until = None
            _private_http.reset(token)

    async def _validate_record(self, record, browser):
        self.stage = "checking"
        self.message = "Controllo della sessione Mornye."
        self.record_until = time.time() + RECORD_SECONDS
        async with asyncio.timeout(RECORD_SECONDS), record.auth_lock():
            record.reload()
            if record.deadline():
                return False
            if record.client.authenticated:
                return True
            self.stage = "bootstrap"
            self.message = "Avvio della verifica Mornye."
            direct = await record.client.bootstrap()
            if direct is not True:
                if not isinstance(direct, str):
                    raise ValidationError("Pagina di verifica non disponibile.")
                step = self.step = secrets.token_hex(16)
                self.waiter = asyncio.get_running_loop().create_future()
                try:
                    self.stage = "opening"
                    async with callback_listener(record.client.namespace, lambda value: self.offer(step, value)) as cb:
                        url = record.challenge(direct, cb)
                        async with browser(url, step) as gone:
                            self.viewer = True
                            self.stage = "waiting"
                            self.message = "Completa personalmente la verifica nel browser virtuale."
                            done, _ = await asyncio.wait((self.waiter, gone), return_when=asyncio.FIRST_COMPLETED)
                            if self.waiter not in done:
                                raise ValidationError("Browser chiuso.")
                            grant = self.waiter.result()
                finally:
                    self.viewer = False
                    self.step = self.waiter = None
                self.stage = "checking"
                if record.deadline():
                    return False
                self.stage = "exchange"
                self.message = "Conferma della sessione Mornye in corso."
                await record.client.exchange_grant(grant)
            record.confirm_saved()
        self.record_until = None
        return True


manual_validation = ManualValidation()
