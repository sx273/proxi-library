"""Offline baseline for local HTTP delivery through the three UI stacks."""

import argparse
import importlib.metadata
import json
import math
import os
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

PORT = 16067
URL = f"http://127.0.0.1:{PORT}/"


def read_page():
    started = time.perf_counter()
    with urllib.request.urlopen(URL, timeout=1) as response:
        payload = response.read()
        if response.status != 200 or "<html" not in payload.decode().lower():
            raise ValueError("Expected the local HTML shell")
    return (time.perf_counter() - started) * 1000, len(payload)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("variant", choices=("newEngine", "newEngine-ui", "mornye-web"))
    parser.add_argument("mode", choices=("benchmark", "smoke"))
    args = parser.parse_args()
    version = importlib.metadata.version("mornye")
    if version != "2.3.6":
        raise SystemExit(f"Expected Mornye 2.3.6, found {version}")
    if args.variant == "mornye-web":
        command = ["mornye", "--web", "--host", "127.0.0.1", "--port", str(PORT)]
    else:
        command = [sys.executable, "-m", "uvicorn", "app.main:app", "--host",
                   "127.0.0.1", "--port", str(PORT), "--lifespan", "off"]
    started = time.perf_counter()
    log = Path("/data/smoke.log")
    with log.open("w") as output:
        server = subprocess.Popen(command, stdout=output, stderr=subprocess.STDOUT,
                                  env={**os.environ, "PYTHONUNBUFFERED": "1"})
        try:
            until = started + 30
            while True:
                try:
                    first, size = read_page()
                    break
                except (OSError, urllib.error.URLError):
                    if server.poll() is not None or time.perf_counter() > until:
                        raise RuntimeError(log.read_text()[-3000:]) from None
                    time.sleep(0.1)
            ready_ms = (time.perf_counter() - started) * 1000
            samples = sorted(read_page()[0] for _ in range(30 if args.mode == "benchmark" else 1))
            print(json.dumps({"variant": args.variant, "mornye": version,
                              "operation": "local_html_get", "runs": len(samples),
                              "startup_to_first_response_ms": round(ready_ms, 2),
                              "first_response_ms": round(first, 2), "bytes": size,
                              "median_ms": round(statistics.median(samples), 3),
                              "p95_ms": round(samples[math.ceil(0.95 * len(samples)) - 1], 3)}))
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()


if __name__ == "__main__":
    main()
