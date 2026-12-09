"""Safe quit: nothing in memory is lost, unsynced changes need an explicit force."""

from __future__ import annotations

import socket
import subprocess
import sys
import time

import httpx
import pytest

from app import daemon
from app.providers.base import ProviderUnavailable, RemoteMeta, StorageProvider
from tests.test_m5_api import create, make_client


class Hook:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> None:
        self.calls += 1


class DownProvider(StorageProvider):
    provider_id = "local_folder"

    async def stat(self, remote_path: str) -> RemoteMeta:
        raise ProviderUnavailable("storage unreachable")

    async def download(self, remote_path: str) -> tuple[bytes, str]:
        raise ProviderUnavailable("storage unreachable")

    async def upload_conditional(self, remote_path, data, expected_etag):  # type: ignore[no-untyped-def]
        raise ProviderUnavailable("storage unreachable")

    async def list(self, prefix: str) -> list[str]:  # noqa: A003
        raise ProviderUnavailable("storage unreachable")

    async def delete(self, remote_path: str) -> None:
        raise ProviderUnavailable("storage unreachable")


def quiet_client(tmp_path):
    # A long debounce keeps writes in memory, so the quit path is what has to save them.
    return make_client(tmp_path, persist_debounce_s=600, persist_max_delay_s=600)


def wait_for(cond, timeout: float = 2.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def test_quit_needs_the_cli_shutdown_hook(tmp_path) -> None:
    with quiet_client(tmp_path) as c:
        assert c.post("/api/system/quit", json={}).status_code == 503


def test_quit_flushes_unsaved_changes_then_locks_and_stops(tmp_path) -> None:
    with quiet_client(tmp_path / "a") as c:
        hook = Hook()
        c.app.state.request_shutdown = hook
        mk = create(c)
        c.post("/api/items", json={"bucket": "work", "title": "Only in memory"})
        state = c.get("/api/system/save-state").json()
        assert state["unsaved_local_changes"] is True and state["sync"]["configured"] is False

        r = c.post("/api/system/quit", json={})
        assert r.status_code == 200, r.text
        assert r.json() == {"stopping": True, "saved_locally": True, "synced": None}
        assert c.get("/api/vault/status").json()["locked"] is True
        assert wait_for(lambda: hook.calls == 1)
        exported = (tmp_path / "a" / "vault.pvault").read_bytes()

    with make_client(tmp_path / "b") as b:  # the file alone, on another device
        r = b.post("/api/vault/import", content=exported, headers={"X-LifeVault-Master-Key": mk})
        assert r.status_code == 201
        assert [i["title"] for i in b.get("/api/items").json()] == ["Only in memory"]


def test_quit_refuses_when_the_disk_write_fails_even_with_force(tmp_path, monkeypatch) -> None:
    with quiet_client(tmp_path) as c:
        hook = Hook()
        c.app.state.request_shutdown = hook
        create(c)
        c.post("/api/items", json={"bucket": "work", "title": "x"})
        manager = c.app.state.lifevault.manager

        def broken() -> None:
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(manager._persister, "_flush_fn", broken)
        for force in (False, True):
            r = c.post("/api/system/quit", json={"force": force})
            assert r.status_code == 500 and r.json()["error"] == "SaveFailed"
        assert c.get("/api/vault/status").json()["locked"] is False  # data still in memory
        time.sleep(0.4)
        assert hook.calls == 0


def test_unsynced_changes_block_quit_until_forced(tmp_path) -> None:
    with quiet_client(tmp_path) as c:
        hook = Hook()
        c.app.state.request_shutdown = hook
        create(c)
        state = c.app.state.lifevault
        state.engine.provider = DownProvider()
        c.post("/api/items", json={"bucket": "bill", "title": "Rent", "amount": 100})
        assert c.get("/api/system/save-state").json()["sync"]["pending_changes"] is True

        r = c.post("/api/system/quit", json={})
        assert r.status_code == 409, r.text
        body = r.json()
        assert body["error"] == "SyncPending" and body["saved_locally"] is True
        assert "unreachable" in body["reason"]
        assert c.get("/api/system/save-state").json()["unsaved_local_changes"] is False
        assert c.get("/api/vault/status").json()["locked"] is False and hook.calls == 0

        r = c.post("/api/system/quit", json={"force": True})
        assert r.status_code == 200 and r.json()["synced"] is False
        assert wait_for(lambda: hook.calls == 1)


def test_system_routes_answer_while_locked(tmp_path) -> None:
    with quiet_client(tmp_path) as c:
        hook = Hook()
        c.app.state.request_shutdown = hook
        create(c)
        c.post("/api/vault/lock")
        state = c.get("/api/system/save-state")
        assert state.status_code == 200 and state.json()["locked"] is True
        assert c.post("/api/system/quit", json={}).status_code == 200
        assert wait_for(lambda: hook.calls == 1)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_daemon_start_status_stop(tmp_path) -> None:
    """Real detached process: start returns at once, stop saves and ends it."""
    data, port = tmp_path / "d", _free_port()
    cli = [sys.executable, "-m", "app"]
    common = ["--data-dir", str(data), "--port", str(port), "--strict-port"]

    started = subprocess.run([*cli, "start", *common], capture_output=True, text=True, timeout=60)
    assert started.returncode == 0, started.stderr + started.stdout
    rt = daemon.find_running(data)
    assert rt is not None and rt.url == f"http://127.0.0.1:{port}"
    try:
        again = subprocess.run([*cli, "start", *common], capture_output=True, text=True, timeout=30)
        assert "already running" in again.stdout

        httpx.post(f"{rt.url}/api/vault/create", json={}, headers=daemon.CLIENT_HEADERS)
        httpx.post(f"{rt.url}/api/items", json={"bucket": "win", "title": "Kept"},
                   headers=daemon.CLIENT_HEADERS)  # fmt: skip
        status = subprocess.run([*cli, "status", *common], capture_output=True, text=True)
        assert status.returncode == 0 and rt.url in status.stdout

        stopped = subprocess.run([*cli, "stop", *common], capture_output=True, text=True,
                                 timeout=60)  # fmt: skip
        assert stopped.returncode == 0, stopped.stderr
        assert "stopped" in stopped.stdout
        assert daemon.find_running(data) is None and not (data / "runtime.json").exists()
        assert (data / "vault.pvault").stat().st_size > 0
        gone = subprocess.run([*cli, "status", *common], capture_output=True, text=True)
        assert gone.returncode == 3
    finally:
        if daemon.pid_alive(rt.pid):
            import os
            import signal

            os.kill(rt.pid, signal.SIGKILL)
            pytest.fail("daemon still running after stop")
