"""Persistent Retry-After deadlines shared by the scheduler and Mornye 2.3.6."""

import json
import logging
import math
import os
import re
import sqlite3
import threading
import time
from contextlib import closing
from datetime import timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from types import SimpleNamespace

_PREFIX = ".proxi-until-"
_REPORT_TOLERANCE = 120
_LOCK = threading.RLock()
_live = {}
logger = logging.getLogger("proxi-library.limits")


def _root():
    return Path(os.getenv("MORNYE_DATA_DIR", "/data/mornye"))


def hires_ceilings(keys):
    """Return unexpired FLAC ceilings, keyed by provider, ISRC and release reference."""
    path = _root() / "flac-hires-ceilings.sqlite3"
    try:
        if not path.is_file():
            return set()
        now = time.time()
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.1)) as db:
            return {
                key for key in keys if db.execute(
                    "SELECT 1 FROM ceilings WHERE provider=? AND isrc=? AND release=? AND expires>?",
                    (*key, now),
                ).fetchone()
            }
    except (OSError, sqlite3.Error):
        return set()


def save_hires_ceilings(keys):
    if not keys:
        return
    try:
        root = _root()
        root.mkdir(parents=True, exist_ok=True)
        now = time.time()
        with closing(sqlite3.connect(root / "flac-hires-ceilings.sqlite3", timeout=0.1)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS ceilings (provider TEXT, isrc TEXT, release TEXT, "
                       "expires REAL NOT NULL, PRIMARY KEY (provider, isrc, release)) WITHOUT ROWID")
            db.execute("DELETE FROM ceilings WHERE expires<=?", (now,))
            db.executemany("INSERT OR REPLACE INTO ceilings VALUES (?, ?, ?, ?)",
                           [(*key, now + 14 * 86400) for key in keys])
    except (OSError, sqlite3.Error):
        pass


def _scope(provider):
    key = provider.removeprefix("ext:").lower()
    key = {"apple": "apple-music", "apple-web": "apple-music", "tidal": "tidal-web",
           "qobuz": "qobuz-web"}.get(key, key)
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", key):
        raise ValueError("Provider non valido")
    return key


def retry_seconds(value, now):
    try:
        delay = float(value)
        return delay if math.isfinite(delay) and delay >= 0 else None
    except (TypeError, ValueError):
        try:
            date = parsedate_to_datetime(str(value))
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            return max(0, date.timestamp() - now)
        except (ValueError, TypeError, OverflowError):
            return None


def _directory(key):
    return _root() / ".proxi-limits" / key


def _read(directory, now):
    latest = 0
    try:
        names = os.listdir(directory)
    except FileNotFoundError:
        return 0
    for name in names:
        if not name.startswith(_PREFIX):
            continue
        stamp = name[len(_PREFIX):]
        if not stamp.isdecimal() or len(stamp) > 20:
            continue
        deadline = int(stamp) / 1000
        if deadline > now:
            latest = max(latest, deadline)
        elif deadline <= now - _REPORT_TOLERANCE:
            (directory / name).unlink(missing_ok=True)
    return latest


def _save(directory, deadline, details=None):
    directory.mkdir(parents=True, exist_ok=True)
    # Independent exclusive names prevent shorter concurrent waits replacing longer ones.
    try:
        with (directory / f"{_PREFIX}{math.ceil(deadline * 1000)}").open("x") as marker:
            if details:
                json.dump(details, marker)
    except FileExistsError:
        pass


def _until(key, now):
    directory = _directory(key)
    expiry = _read(directory, now)
    if key != "global":
        bridge = _read(_root() / "extensions" / key, now)
        if bridge > expiry:
            _save(directory, bridge)
            expiry = bridge
    monotonic = time.monotonic()
    remaining = max(0, _live.get(directory, 0) - monotonic)
    if expiry > now + remaining:
        _live[directory] = monotonic + expiry - now
    return max(expiry, now + remaining if remaining else 0)


def until(provider):
    with _LOCK:
        now = time.time()
        key = _scope(provider)
        return max(_until(key, now), _until("global", now) if key != "global" else 0)


def _markers(directory):
    for path in directory.glob(f"{_PREFIX}*"):
        stamp = path.name.removeprefix(_PREFIX)
        if not stamp.isdecimal() or len(stamp) > 20:
            continue
        try:
            details = json.loads(path.read_text())
        except (OSError, ValueError):
            try:
                details = {"inferred_delay": int(stamp) / 1000 - path.stat().st_mtime}
            except OSError:
                continue
        if isinstance(details, dict):
            yield int(stamp) / 1000, details


def _marker_dirs(key):
    yield _directory(key)
    if key != "global":
        yield _root() / "extensions" / key


def retry_details(provider, deadline):
    key = _scope(provider)
    for scope in (key, "global"):
        for directory in _marker_dirs(scope):
            for stamp, details in _markers(directory):
                if abs(stamp - deadline) < .02 and details.get("retry_after") is not None:
                    return {"retry_after": details["retry_after"]}
    return {}


def observe(provider, error, *, status=None, retry_after=None, reported=True, origin="python"):
    """Record only timing and provider scope, never raw errors, URLs or headers."""
    response = getattr(error, "response", None)
    if response is None:
        response = error
    headers = getattr(response, "headers", {}) or {}
    text = str(getattr(error, "reason", error))[:4096]
    status = status or getattr(response, "status_code", None)
    if not status:
        code = re.search(r"\bHTTP\s+(429|502|503|404)\b", text, re.I)
        status = int(code[1]) if code else None
    if retry_after is None:
        retry_after = headers.get("Retry-After", headers.get("retry-after", getattr(error, "retry_after", None)))
    from_text = False
    if retry_after is None:
        match = re.search(r"\bretry[- _]after(?:_seconds)?\s*[:=]?\s*(\d+(?:\.\d+)?|[A-Za-z]{3}, [^\n]*? GMT)", text, re.I)
        if match:
            retry_after = match[1]
            from_text = True
    now = time.time()
    original_deadline = getattr(error, "_proxi_retry_deadline", None)
    if original_deadline is None and hasattr(response, "extensions"):
        original_deadline = response.extensions.get("proxi_retry_deadline")
    delay = retry_seconds(retry_after, now)
    if from_text and delay is not None:
        delay = min(delay, 86400)
    declared = delay
    if delay is None:
        delay = {429: 60, 502: 5, 503: 15}.get(status, 0)
    deadline = original_deadline if original_deadline is not None else now + delay
    if deadline <= now:
        return 0
    with _LOCK:
        key = _scope(provider)
        directory = _directory(key)
        if reported or original_deadline is not None:
            # A report can arrive via the bridge, the provider adapter and the
            # native global limiter. Reuse its deadline without moving scopes.
            # Only the anonymous native report can refer to a scoped event.
            # Named providers own independent timers, including bridge markers.
            scopes = {key}
            if key == "global":
                scopes.update(p.name for p in (_root() / ".proxi-limits").glob("*") if p.is_dir())
                scopes.update(p.name for p in (_root() / "extensions").glob("*") if p.is_dir())
            matching = [
                stamp for scope in scopes for marker_dir in _marker_dirs(scope)
                for stamp, record in _markers(marker_dir) if stamp > now - _REPORT_TOLERANCE and (
                    (scope in {key, "global"} and stamp > now and (stamp >= deadline or declared is None))
                    or ((scope in {key, "global"} or declared is not None or original_deadline is not None
                         or (status is not None and status == record.get("status")))
                        and abs(stamp - deadline) <= _REPORT_TOLERANCE)
                    or (declared is not None and abs(
                        (record.get("retry_after") or record.get("inferred_delay") or -1000) - declared
                    ) < 1)
                )
            ]
            if matching:
                return max(0, max(matching) - now)
            if original_deadline is not None and key == "global":
                return max(0, original_deadline - now)
        if hasattr(response, "extensions"):
            response.extensions["proxi_retry_deadline"] = deadline
        _save(directory, deadline, {"retry_after": declared, "status": status})
        _live[directory] = max(_live.get(directory, 0), time.monotonic() + deadline - now)
    if os.environ.get("PROXI_" + ("AMAZON" if key == "amazon" else "APPLE") + "_ATMOS_TRACE") == "1":
        logger.info("Provider limit provider=%s origin=%s status=%s header=%s deadline=%.3f",
                    key, origin, status, "relative" if retry_after is not None and
                    re.fullmatch(r"[0-9.]+", str(retry_after)) else
                    "date" if retry_after is not None else "absent", deadline)
    return deadline - now


def _install_http_guard(client_class):
    """Check inside every Tenacity attempt and stream, before acquiring the client."""
    if getattr(client_class, "_proxi_guard", False):
        return
    acquire = client_class._client
    check = client_class._raise_for_status
    wait = client_class._wait_strategy

    def scope(client):
        value = client._provider.lower()
        return value if re.fullmatch(r"(?:ext:)?[a-z0-9][a-z0-9_-]*", value) else "global"

    async def guarded_client(client):
        if until(scope(client)):
            raise RuntimeError("Provider suspended by Retry-After")
        return await acquire(client)

    def guarded_status(client, response):
        if response.status_code in (429, 502, 503) or response.headers.get("Retry-After"):
            observe(scope(client), response, reported=False, origin="http")
        try:
            return check(client, response)
        except Exception as error:
            if "proxi_retry_deadline" in response.extensions:
                error._proxi_retry_deadline = response.extensions["proxi_retry_deadline"]
            raise

    def guarded_wait(client, state):
        if until(scope(client)) and state.outcome and state.outcome.failed:
            # Hand control back to the provider loop instead of sleeping in a
            # retry that cannot run. The persisted deadline guards new calls.
            raise state.outcome.exception()
        return wait(client, state)

    client_class._client = guarded_client
    client_class._raise_for_status = guarded_status
    client_class._wait_strategy = guarded_wait
    client_class._proxi_guard = True


def install():
    """Keep the original Mornye global limit and extend its default 900 s cap."""
    from mornye.core.http import AsyncHttpClient
    from mornye.core.rate_limiting import download_rate_limiter as limiter

    with _LOCK:
        _install_http_guard(AsyncHttpClient)
        if getattr(limiter, "_proxi_installed", False):
            return
        original = limiter.cooldown_after_429

        def cooldown(error, *, fallback_s=60.0, maximum_s=900.0):
            observe("global", error, status=429, reported=True, origin="native_cooldown")
            delay = until("global") - time.time()
            if delay <= 0:
                return 0
            return original(SimpleNamespace(retry_after=delay), fallback_s=fallback_s,
                            maximum_s=max(maximum_s, delay))

        limiter.cooldown_after_429 = cooldown
        deadline = until("global")
        if deadline:
            delay = max(1, deadline - time.time())
            original(SimpleNamespace(retry_after=delay), maximum_s=delay)
        limiter._proxi_installed = True
        preload = f'--require="{Path(__file__).with_name("provider_limits.cjs")}"'
        options = os.environ.get("NODE_OPTIONS", "")
        if preload not in options:
            os.environ["NODE_OPTIONS"] = f"{options} {preload}".strip()


def catalog_hooks(scope):
    """Cover every direct catalog request, including parallel artwork lookups."""
    import httpx

    async def before(request):
        if until(scope):
            raise httpx.RequestError("Catalog temporarily suspended", request=request)

    async def after(response):
        if response.status_code in (429, 502, 503) or response.headers.get("Retry-After"):
            observe(scope, response, reported=False, origin="http")

    return {"request": [before], "response": [after]}
