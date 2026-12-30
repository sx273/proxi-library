import os
from pathlib import Path

import pytest


@pytest.fixture
def device_numbers(tmp_path, monkeypatch):
    """Simulate Linux renumbering a filesystem while retaining its real inodes."""
    devices = {}
    original_stat, original_lstat, original_fstat = os.stat, os.lstat, os.fstat

    class DeviceStat:
        def __init__(self, state, dev):
            self.state = state
            self.st_dev = dev

        def __getattr__(self, name):
            return getattr(self.state, name)

    def simulate(path, state):
        if not isinstance(path, (str, Path)) or not Path(path).is_relative_to(tmp_path):
            return state
        for root, dev in sorted(devices.items(), key=lambda entry: -len(entry[0].parts)):
            if Path(path).is_relative_to(root):
                return DeviceStat(state, dev)
        return state

    def stat(path, *args, **kwargs):
        return simulate(path, original_stat(path, *args, **kwargs))

    def lstat(path, *args, **kwargs):
        return simulate(path, original_lstat(path, *args, **kwargs))

    def fstat(fd):
        state = original_fstat(fd)
        try:
            path = os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            return state
        return simulate(path, state)

    monkeypatch.setattr(os, "stat", stat)
    monkeypatch.setattr(os, "lstat", lstat)
    monkeypatch.setattr(os, "fstat", fstat)
    return devices
