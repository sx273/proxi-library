"""Measure time to the tracklist with an artificial slow supplementary probe."""
import asyncio
import inspect
import json
import statistics
import sys
import time
from unittest.mock import patch

sys.path.insert(0, ".")
from app.services import mornye_service as ms
from fixture import FixtureProvider, SOURCE


async def run():
    provider = FixtureProvider()
    deferred = "defer_probe" in inspect.signature(ms.preview_mornye).parameters

    class Client:
        get_playlist = provider.get_playlist

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

    async def probe(*args):
        await asyncio.sleep(.1)
        return False

    samples = []
    with patch.object(ms, "_open_mornye", return_value=Client()), patch.object(ms, "_probe_atmos_availability", probe):
        for _ in range(31):
            started = time.perf_counter()
            result = await ms.preview_mornye({"title": "Fixture Album", "artist": "Fixture Artist",
                                              "album_url": SOURCE}, "album",
                                             **({"defer_probe": True} if deferred else {}))
            samples.append((time.perf_counter() - started) * 1000)
            assert len(result["tracks"]) == 10
            if deferred:
                assert result["pending_probe"]
                await probe()
    print(json.dumps({"deferred": deferred, "median": round(statistics.median(samples[1:]), 3),
                      "p95": round(sorted(samples[1:])[28], 3), "calls": provider.calls}))


asyncio.run(run())
