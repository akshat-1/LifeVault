"""LifeVault command line.

python -m app start     run in the background (prints the URL, returns immediately)
python -m app stop      save, sync and stop the background instance
python -m app restart   stop, then start
python -m app status    is it running, and where
python -m app open      open the running instance in the browser
python -m app run       run in the foreground (also the default with no command)
"""

from __future__ import annotations

import argparse
import dataclasses
import logging
import sys
import webbrowser
from pathlib import Path

import portalocker
import uvicorn

from app import daemon
from app.config import LOOPBACK_HOSTS, Settings, load_settings
from app.netutil import PORT_FALLBACK_ATTEMPTS, PortUnavailable, bind_listen_socket

COMMANDS = ("run", "start", "stop", "restart", "status", "open")
START_TIMEOUT_S = 30.0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="lifevault", description="Private local-first vault")
    parser.add_argument("command", choices=COMMANDS, help="default: run (foreground)")
    parser.add_argument("--host", default=None, help="bind address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=None, help="default 8765")
    parser.add_argument(
        "--strict-port",
        action="store_true",
        help=f"fail if the port is taken instead of trying the next {PORT_FALLBACK_ATTEMPTS - 1}",
    )
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument(
        "--allow-remote",
        action="store_true",
        help="required to bind a non-loopback address (e.g. a Tailscale IP)",
    )
    parser.add_argument("--log-level", default="info")
    parser.add_argument("--open", action="store_true", help="start: open the browser when up")
    parser.add_argument(
        "--force", action="store_true", help="stop: quit even if pending changes could not sync"
    )
    return parser


def _settings(args: argparse.Namespace) -> Settings:
    overrides: dict[str, object] = {}
    if args.host:
        overrides["host"] = args.host
    if args.port:
        overrides["port"] = args.port
    if args.data_dir:
        overrides["data_dir"] = args.data_dir
    return load_settings(**overrides, allow_remote=args.allow_remote)


def _passthrough(args: argparse.Namespace) -> list[str]:
    """Options forwarded from `start` to the detached `run` process."""
    out: list[str] = []
    for flag, value in (("--host", args.host), ("--port", args.port),
                        ("--log-level", args.log_level)):  # fmt: skip
        if value:
            out += [flag, str(value)]
    if args.data_dir:
        out += ["--data-dir", str(args.data_dir.resolve())]
    if args.strict_port:
        out.append("--strict-port")
    if args.allow_remote:
        out.append("--allow-remote")
    return out


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] not in COMMANDS and argv[0] not in ("-h", "--help"):
        argv.insert(0, "run")  # `python -m app --port 9000` keeps working
    args = _parser().parse_args(argv)
    settings = _settings(args)

    if args.command == "run":
        return run(args, settings)
    if args.command == "start":
        return start(args, settings)
    if args.command == "stop":
        return stop(args, settings)
    if args.command == "restart":
        code = stop(args, settings)
        return code if code not in (0, 3) else start(args, settings)
    if args.command == "status":
        return status(settings)
    return open_browser(settings)


def status(settings: Settings) -> int:
    rt = daemon.find_running(settings.data_dir)
    if rt is None:
        print(f"LifeVault is not running (data: {settings.data_dir}).")
        return 3
    state = "running" if daemon.healthy(rt.url) else "starting or not responding"
    print(f"LifeVault is {state} at {rt.url} (pid {rt.pid}).")
    print(f"Logs: {daemon.log_path(settings.data_dir)}")
    return 0


def open_browser(settings: Settings) -> int:
    rt = daemon.find_running(settings.data_dir)
    if rt is None:
        print("LifeVault is not running. Start it with `start --open`.", file=sys.stderr)
        return 3
    webbrowser.open(rt.url)
    print(rt.url)
    return 0


def start(args: argparse.Namespace, settings: Settings) -> int:
    rt = daemon.find_running(settings.data_dir)
    if rt is not None:
        print(f"LifeVault is already running at {rt.url} (pid {rt.pid}).")
    else:
        if settings.host not in LOOPBACK_HOSTS and not settings.allow_remote:
            return run(args, settings)  # prints the refusal and exits 2, in the foreground
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        proc = daemon.spawn_detached(_passthrough(args), settings.data_dir)
        rt = daemon.wait_until_up(proc, settings.data_dir, START_TIMEOUT_S)
        if rt is None:
            log = daemon.log_path(settings.data_dir)
            tail = log.read_text(errors="replace").splitlines()[-15:] if log.exists() else []
            print("LifeVault failed to start. Last log lines:", file=sys.stderr)
            print("\n".join(f"  {line}" for line in tail), file=sys.stderr)
            if proc.poll() is None:
                proc.terminate()
            return 1
        print(f"LifeVault is running at {rt.url} (pid {rt.pid}).")
        print("Stop it from the app (Quit) or with `stop`.")
        print(f"Logs: {daemon.log_path(settings.data_dir)}")
    if args.open:
        webbrowser.open(rt.url)
    return 0


def stop(args: argparse.Namespace, settings: Settings) -> int:
    rt = daemon.find_running(settings.data_dir)
    if rt is None:
        print("LifeVault is not running.")
        return 3
    result = daemon.request_quit(rt, force=args.force, data_dir=settings.data_dir)
    print(result.message, file=sys.stdout if result.stopped else sys.stderr)
    return 0 if result.stopped else 1


def run(args: argparse.Namespace, settings: Settings) -> int:
    if settings.host not in LOOPBACK_HOSTS:
        if not settings.allow_remote:
            print(
                f"Refusing to bind {settings.host}: LifeVault listens on loopback only.\n"
                "If this is a private VPN address (e.g. Tailscale), re-run with --allow-remote.",
                file=sys.stderr,
            )
            return 2
        print(
            f"WARNING: binding {settings.host}. Anyone who can reach this address can try to "
            "unlock your vault. Use only on a private VPN.",
            file=sys.stderr,
        )

    logging.basicConfig(level=args.log_level.upper(), format="%(levelname)s %(name)s: %(message)s")
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    lock_path = settings.data_dir / ".instance.lock"
    try:
        lock = portalocker.Lock(str(lock_path), mode="a", timeout=0, fail_when_locked=True)
        lock.acquire()
    except portalocker.exceptions.LockException:
        print(f"Another LifeVault is already running on {settings.data_dir}", file=sys.stderr)
        return 1

    try:
        sock = bind_listen_socket(settings.host, settings.port, fallback=not args.strict_port)
    except PortUnavailable as exc:
        lock.release()
        hint = "" if args.strict_port else " Pick another with --port."
        print(f"Cannot start: {exc.strerror}.{hint}", file=sys.stderr)
        return 1
    bound_port = sock.getsockname()[1]
    if bound_port != settings.port:
        print(f"Port {settings.port} is in use; using {bound_port} instead.", file=sys.stderr)
        # Origin checks and the OAuth redirect URI are derived from the real port.
        settings = dataclasses.replace(settings, port=bound_port)
    shown = f"[{settings.host}]" if ":" in settings.host else settings.host
    url = f"http://{shown}:{bound_port}"
    print(f"LifeVault is running at {url}", file=sys.stderr, flush=True)

    from app.main import create_app

    app = create_app(settings)
    config = uvicorn.Config(
        app,
        log_level=args.log_level,
        access_log=False,  # query strings carry search text: keep them out of logs
        server_header=False,
    )
    server = uvicorn.Server(config)

    def request_shutdown() -> None:  # used by POST /api/system/quit
        server.should_exit = True

    app.state.request_shutdown = request_shutdown
    daemon.write_runtime(settings.data_dir, url)
    try:
        server.run(sockets=[sock])
    finally:
        daemon.clear_runtime(settings.data_dir)
        sock.close()
        lock.release()
    return 0


if __name__ == "__main__":
    sys.exit(main())
