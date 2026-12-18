import os
import stat
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app.services import notifications


@pytest.fixture
def configured_push(tmp_path, monkeypatch):
    pytest.importorskip("py_vapid")
    path = tmp_path / "appdata" / "vapid" / "private.pem"
    monkeypatch.setenv("DASHBOARD_DATA", str(tmp_path / "appdata" / "dashboard"))
    monkeypatch.setenv("PROXI_PUSH_ORIGIN", "https://proxi.example.ts.net")
    monkeypatch.setenv("PROXI_VAPID_SUBJECT", "mailto:fixture@example.test")
    monkeypatch.setenv("PROXI_VAPID_KEY_FILE", str(path))
    return path


def test_vapid_first_start_and_process_restart(configured_push):
    path = configured_push
    assert not path.parent.parent.exists()
    startup = """
import asyncio
from app import main

async def run():
    await main._start_push()
    try:
        config = await main.push_settings()
        assert config["origin"] == "https://proxi.example.ts.net"
        assert config["public_key"]
        print(config["public_key"])
    finally:
        await main._stop_push()

asyncio.run(run())
"""
    first = subprocess.check_output([sys.executable, "-c", startup], text=True)
    identity = path.stat()
    original = path.read_bytes()
    second = subprocess.check_output([sys.executable, "-c", startup], text=True)

    assert first == second
    assert original == path.read_bytes()
    assert identity.st_ino == path.stat().st_ino
    assert identity.st_mtime_ns == path.stat().st_mtime_ns
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert len(list(path.parent.iterdir())) == 1


def test_vapid_concurrent_first_starts_share_one_key(configured_push):
    with ThreadPoolExecutor(max_workers=8) as pool:
        public_keys = list(pool.map(lambda _: notifications.configuration()[1].public_key, range(16)))
    assert len(set(public_keys)) == 1
    assert list(configured_push.parent.iterdir()) == [configured_push]


@pytest.mark.parametrize("valid_pem", [False, True])
def test_vapid_invalid_key_disables_push_and_is_preserved(configured_push, capsys, valid_pem):
    import asyncio

    from app import main

    path = configured_push
    path.parent.mkdir(parents=True)
    source = b"invalid-key-fixture"
    if valid_pem:
        source = ec.generate_private_key(ec.SECP384R1()).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
        )
    path.write_bytes(source)

    async def startup():
        await main._start_push()
        assert await main.push_settings() == {"origin": None, "public_key": None}

    asyncio.run(startup())
    assert path.read_bytes() == source
    captured = capsys.readouterr()
    assert "invalid-key-fixture" not in captured.out + captured.err
    assert "BEGIN PRIVATE KEY" not in captured.out + captured.err


def test_vapid_valid_existing_key_keeps_contents_and_restricts_mode(configured_push):
    path = configured_push
    path.parent.mkdir(parents=True)
    source = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    )
    path.write_bytes(source)
    path.chmod(0o644)
    assert notifications.configuration()[1].public_key
    assert path.read_bytes() == source
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_vapid_disabled_does_not_create_appdata(tmp_path, monkeypatch):
    path = tmp_path / "absent" / "private.pem"
    monkeypatch.setenv("PROXI_PUSH_ORIGIN", "")
    monkeypatch.setenv("PROXI_VAPID_KEY_FILE", os.fspath(path))
    assert notifications.configuration() == (None, None)
    assert not path.parent.exists()


def test_vapid_incomplete_configuration_does_not_create_key(configured_push, monkeypatch):
    monkeypatch.delenv("PROXI_VAPID_SUBJECT", raising=False)
    with pytest.raises(ValueError, match="PROXI_VAPID_SUBJECT"):
        notifications.configuration()
    assert not configured_push.parent.exists()
