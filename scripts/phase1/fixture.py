"""Measure metadata preparation with one synthetic ten-track response."""

import asyncio
import json
import math
import statistics
import sys
import time
from unittest.mock import patch

from mornye import DownloadOptions, DownloadRequest, MornyeConfig, TrackMetadata
from mornye.application.metadata_service import MetadataService

SOURCE = "https://fixture.invalid/album/1"
TRACKS = [TrackMetadata(id=str(n), title=f"Synthetic track {n}",
                        artists="Fixture Artist", album="Fixture Album",
                        album_artist="Fixture Artist", track_number=n,
                        total_tracks=10, duration_ms=180_000)
          for n in range(1, 11)]


class FixtureProvider:
    calls = 0

    async def get_playlist(self, source):
        assert source == SOURCE
        self.calls += 1
        await asyncio.sleep(0.010)
        return {"name": "Fixture Album"}, TRACKS


async def measure(variant):
    provider = FixtureProvider()
    if variant == "mornye-web":
        service = MetadataService(resolver=provider.get_playlist)
        options = DownloadOptions(output_dir="/music")
        request = DownloadRequest(sources=[SOURCE],
                                  config=MornyeConfig.from_legacy_options(options))

        async def one_run():
            return await service.resolve(request)

        stage = "native_metadata_service"
    else:
        from app.services import mornye_service

        class FixtureClient:
            get_playlist = provider.get_playlist

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                pass

        async def one_run():
            with patch.object(mornye_service, "_open_mornye", return_value=FixtureClient()), \
                    patch.object(mornye_service, "_probe_atmos_availability", return_value=False):
                result = await mornye_service.preview_mornye(
                    {"title": "Fixture Album", "artist": "Fixture Artist", "album_url": SOURCE}, "album")
            return result["tracks"]

        stage = "proxi_preview_mornye"
    samples = []
    for _ in range(31):
        started = time.perf_counter()
        tracks = await one_run()
        samples.append((time.perf_counter() - started) * 1000)
        assert len(tracks) == len(TRACKS)
    assert provider.calls == len(samples)
    first, *warm = samples
    print(json.dumps({"variant": variant, "stage": stage, "tracks": len(TRACKS),
                      "fixture_requests": provider.calls, "fixture_delay_ms": 10,
                      "first_ms": round(first, 3), "warm_runs": len(warm),
                      "median_ms": round(statistics.median(warm), 3),
                      "p95_ms": round(sorted(warm)[math.ceil(len(warm) * 0.95) - 1], 3)}))


if __name__ == "__main__":
    sys.path.insert(0, ".")
    asyncio.run(measure(sys.argv[1]))
