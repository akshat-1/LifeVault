"""Background-process management: start detached, find the running instance, stop it safely.

The running server records itself in ``<data_dir>/runtime.json`` (pid, url) once it is
listening and removes the file on exit. ``stop`` goes through the same safe-quit endpoint as
the UI's Quit button, so the vault is flushed (and synced) before the process ends.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from app.util.atomic import atomic_write_bytes

RUNTIME_FILE = "runtime.json"
LOG_DIR = "logs"
LOG_FILE = "lifevault.log"
LOG_MAX_BYTES = 5 * 1024 * 1024
CLIENT_HEADERS = {"X-LifeVault-Client": "1"}


@dataclass(frozen=True)
class Runtime:
    pid: int
    url: str
    started_at: float


def runtime_path(data_dir: Path) -> Path:
    return data_dir / RUNTIME_FILE


def log_path(data_dir: Path) -> Path:
    return data_dir / LOG_DIR / LOG_FILE


def write_runtime(data_dir: Path, url: str) -> None:
    info = {"pid": os.getpid(), "url": url, "started_at": time.time()}
    atomic_write_bytes(runtime_path(data_dir), json.dumps(info).encode())


def clear_runtime(data_dir: Path) -> None:
    path = runtime_path(data_dir)
    with contextlib.suppress(OSError, ValueError):
        if json.loads(path.read_text())["pid"] == os.getpid():
            path.unlink()


def read_runtime(data_dir: Path) -> Runtime | None:
    try:
        raw = json.loads(runtime_path(data_dir).read_text())
        return Runtime(
            pid=int(raw["pid"]), url=str(raw["url"]), started_at=float(raw["started_at"])
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def healthy(url: str, timeout: float = 1.5) -> bool:
    try:
        return httpx.get(f"{url}/api/health", timeout=timeout).status_code == 200
    except httpx.HTTPError:
        return False


def find_running(data_dir: Path) -> Runtime | None:
    """The live instance for this data dir, or None (stale runtime files are ignored)."""
    rt = read_runtime(data_dir)
    if rt is None or not pid_alive(rt.pid):
        return None
    return rt


def _rotate_log(path: Path) -> None:
    with contextlib.suppress(OSError):
        if path.stat().st_size > LOG_MAX_BYTES:
            os.replace(path, path.with_suffix(".log.1"))


def spawn_detached(run_args: list[str], data_dir: Path) -> subprocess.Popen[bytes]:
    """Start ``python -m app run ...`` in its own session, detached from this terminal."""
    log = log_path(data_dir)
    log.parent.mkdir(parents=True, exist_ok=True)
    _rotate_log(log)
    package_root = Path(__file__).resolve().parents[1]  # so `-m app` imports without install
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(package_root), env.get("PYTHONPATH")]))
    kwargs: dict[str, Any] = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = (
            subprocess.DETACHED_PROCESS  # type: ignore[attr-defined]
            | subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
            | subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]
        )
    else:
        kwargs["start_new_session"] = True  # survives the terminal closing (no SIGHUP)
    with open(log, "ab") as out:  # noqa: PTH123 - the child keeps its own copy of the fd
        return subprocess.Popen(
            [sys.executable, "-m", "app", "run", *run_args],
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            cwd=package_root,
            env=env,
            close_fds=True,
            **kwargs,
        )


def wait_until_up(proc: subprocess.Popen[bytes], data_dir: Path, timeout: float) -> Runtime | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return None
        rt = read_runtime(data_dir)
        if rt is not None and rt.pid == proc.pid and healthy(rt.url):
            return rt
        time.sleep(0.15)
    return None


@dataclass
class StopResult:
    stopped: bool
    message: str


def request_quit(rt: Runtime, force: bool, data_dir: Path | None = None) -> StopResult:
    """Ask the server to save, sync and exit; fall back to a signal if it cannot answer."""
    try:
        res = httpx.post(
            f"{rt.url}/api/system/quit",
            json={"force": force},
            headers=CLIENT_HEADERS,
            timeout=60.0,
        )
    except httpx.HTTPError:
        return _signal_stop(rt, data_dir)
    if res.status_code == 200:
        body = res.json()
        note = "saved and synced" if body.get("synced") else "saved"
        return _await_exit(rt, f"LifeVault stopped ({note}).", data_dir)
    try:
        detail = res.json().get("detail", res.text)
    except ValueError:
        detail = res.text
    if res.status_code == 409:
        return StopResult(False, f"{detail}\nRun `stop --force` to quit anyway; changes "
                                 "stay saved on this device and upload next time.")  # fmt: skip
    return StopResult(False, f"LifeVault refused to stop: {detail}")


def _exited(rt: Runtime, data_dir: Path | None) -> bool:
    if not pid_alive(rt.pid):
        return True
    # A reaped-later child (zombie) still "exists"; the server removing its runtime file and
    # no longer answering is just as conclusive.
    if data_dir is not None:
        current = read_runtime(data_dir)
        return (current is None or current.pid != rt.pid) and not healthy(rt.url, timeout=0.5)
    return False


def _signal_stop(rt: Runtime, data_dir: Path | None = None) -> StopResult:
    # Not answering HTTP: SIGTERM still runs the shutdown hook, which flushes and locks.
    sig = signal.SIGTERM
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.kill(rt.pid, sig)
    return _await_exit(rt, "LifeVault stopped (signalled).", data_dir)


def _await_exit(
    rt: Runtime, ok_message: str, data_dir: Path | None = None, timeout: float = 30.0
) -> StopResult:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _exited(rt, data_dir):
            return StopResult(True, ok_message)
        time.sleep(0.15)
    return StopResult(False, f"LifeVault (pid {rt.pid}) did not exit within {int(timeout)} s.")
