"""Check Mornye guard behavior with disposable paths and private loopback."""

import importlib.util
import os
import socket
import subprocess
from pathlib import Path

guards = Path(importlib.util.find_spec("mornye").origin).parent / "extensions"
allowed = Path("/data/extension")
allowed.mkdir()
outside = Path("/music/phase1-guard-check")
inside = allowed / "allowed"
env = {**os.environ, "MORNYE_EXT_ALLOW_ANY_WRITE": "0",
       "MORNYE_EXT_ALLOW_PRIVATE_NETWORK": "0", "MORNYE_EXT_GRANTED_HOSTS": "",
       "MORNYE_EXT_WRITABLE_DIRS": str(allowed)}


def run(script, guard=None):
    preload = ["--require", str(guards / f"_{guard}.js")] if guard else []
    return subprocess.run(["node", *preload, "-e", script], cwd=allowed,
                          env=env, text=True, capture_output=True, timeout=5)


def write(path):
    return f'require("fs").writeFileSync("{path}", "phase1")'


run(write(inside), "fsguard").check_returncode()
assert inside.read_text() == "phase1"
run(write(outside)).check_returncode()
outside.unlink()
refused = run(write(outside), "fsguard")
assert refused.returncode and "[fsguard] blocked" in refused.stderr and not outside.exists()
print("fsguard: permitted write succeeds and write outside extension is blocked")

with socket.socket() as listener:
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    command = (f'require("net").connect({port}, "127.0.0.1").on("connect", '
               'function () { this.destroy() })')
    run(command).check_returncode()
    refused = run(command, "netguard")
    assert refused.returncode and "[netguard] blocked" in refused.stderr, refused.stderr
print("netguard: reachable loopback connection is blocked with the guard loaded")
