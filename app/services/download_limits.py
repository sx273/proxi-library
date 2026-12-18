"""Process-wide limits for the dashboard's single queue runtime."""

import asyncio
import os
import weakref
from contextlib import asynccontextmanager


_pools = weakref.WeakKeyDictionary()


def setting(name, default, maximum):
    value = int(os.environ.get(name, default))
    if not 1 <= value <= maximum:
        raise ValueError(f"{name} deve essere compreso tra 1 e {maximum}")
    return value


def albums():
    return setting("PROXI_DOWNLOAD_ALBUMS", 1, 4)


def tracks(provider, default=2):
    key = provider.removeprefix("ext:").upper().replace("-", "_")
    total = setting("PROXI_DOWNLOAD_TRACKS", default, 8)
    return min(total, setting(f"PROXI_DOWNLOAD_TRACKS_{key}", total, 8))


def pool(name, size):
    pools = _pools.setdefault(asyncio.get_running_loop(), {})
    return pools.setdefault(name, asyncio.Semaphore(size))


@asynccontextmanager
async def provider_slot(provider):
    # A native attempt can fan out internally. Cap its tracks and keep the
    # whole batch exclusive for the provider, including Amazon on Lucida.
    key = provider.removeprefix("ext:")
    async with pool("provider:" + key, 1):
        yield


async def validate(function, *args):
    async with pool("validation", setting("PROXI_DOWNLOAD_VALIDATION", 2, 8)):
        return await asyncio.to_thread(function, *args)
