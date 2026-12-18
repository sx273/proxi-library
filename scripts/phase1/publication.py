"""Measure publishing ten validated FLAC fixtures to an empty album."""

import importlib.metadata
import json
import math
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, ".")
from app.services import mornye_service as ms


def main():
    version = importlib.metadata.version("mornye")
    if version != "2.3.6":
        raise SystemExit(f"Expected Mornye 2.3.6, found {version}")
    with tempfile.TemporaryDirectory(dir="/music") as directory:
        root = Path(directory)
        fixture = root / "source.flac"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440",
                        "-t", "1", str(fixture)], check=True)
        files = []
        for number in range(1, 11):
            path = root / f"{number}.flac"
            path.hardlink_to(fixture)
            path.with_suffix(".lrc").write_text("[00:00.01]Fixture")
            files.append(path)

        samples = []
        for run in range(31):
            destination = root / str(run)
            album = destination / "Album"
            album.mkdir(parents=True)
            params = {}
            if hasattr(ms, "Publication"):
                params = {"publication": ms.Publication(destination),
                          "identities": {path: ms.recording_identity(
                              {"title": path.stem, "artist": "Fixture", "number": index},
                              "Album") for index, path in enumerate(files, 1)}}
            started = time.perf_counter()
            saved = ms._publish_audio_files(files, album, suffix=".flac", **params)
            samples.append((time.perf_counter() - started) * 1000)
            assert len(saved) == 10 and all(Path(path).with_suffix(".lrc").exists() for path in saved)
        first, *warm = samples
        print(json.dumps({"mornye": version, "receipt_journal": bool(params), "tracks": len(files),
                          "runs": len(warm), "first_ms": round(first, 3),
                          "median_ms": round(statistics.median(warm), 3),
                          "p95_ms": round(sorted(warm)[math.ceil(len(warm) * 0.95) - 1], 3)}))


if __name__ == "__main__":
    main()
