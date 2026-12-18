"""Persistent Retry-After deadlines shared by the scheduler and Mornye 2.3.6."""

import math
import os
import re
import threading
import time
from datetime import timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from types import SimpleNamespace

_PREFIX = ".proxi-until-"
_LOCK = threading.RLock()
_live = {}


def _root():
    return Path(os.getenv("MORNYE_DATA_DIR", "/data/mornye"))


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
        else:
            (directory / name).unlink(missing_ok=True)
    return latest


def _save(directory, deadline):
    directory.mkdir(parents=True, exist_ok=True)
    # Independent exclusive names prevent shorter concurrent waits replacing longer ones.
    try:
        (directory / f"{_PREFIX}{math.ceil(deadline * 1000)}").touch(exist_ok=False)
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


def observe(provider, error, *, status=None, retry_after=None):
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
    if retry_after is None:
        match = re.search(r"\bretry[- _]after(?:_seconds)?\s*[:=]?\s*(\d+(?:\.\d+)?|[A-Za-z]{3}, [^\n]*? GMT)", text, re.I)
        if match:
            retry_after = match[1]
    now = time.time()
    delay = retry_seconds(retry_after, now)
    if delay is None:
        delay = {429: 60, 502: 5, 503: 15}.get(status, 0)
    if not delay:
        return 0
    with _LOCK:
        key = _scope(provider)
        directory = _directory(key)
        _save(directory, now + delay)
        _live[directory] = max(_live.get(directory, 0), time.monotonic() + delay)
    return delay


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
            observe(scope(client), response)
        return check(client, response)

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
            delay = observe("global", error, status=429) or fallback_s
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
            observe(scope, response)

    return {"request": [before], "response": [after]}
