"""Run the LifeVault daemon: ``python -m app [--host H] [--port P]``."""

from __future__ import annotations

import argparse
import dataclasses
import logging
import sys
from pathlib import Path

import portalocker
import uvicorn

from app.config import LOOPBACK_HOSTS, load_settings
from app.netutil import PORT_FALLBACK_ATTEMPTS, PortUnavailable, bind_listen_socket


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="lifevault", description="Private local-first vault")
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
    args = parser.parse_args(argv)

    overrides: dict[str, object] = {}
    if args.host:
        overrides["host"] = args.host
    if args.port:
        overrides["port"] = args.port
    if args.data_dir:
        overrides["data_dir"] = args.data_dir
    settings = load_settings(**overrides, allow_remote=args.allow_remote)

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
    print(f"LifeVault is running at http://{shown}:{bound_port}", file=sys.stderr)

    from app.main import create_app

    config = uvicorn.Config(
        create_app(settings),
        log_level=args.log_level,
        access_log=False,  # query strings carry search text: keep them out of logs
        server_header=False,
    )
    try:
        uvicorn.Server(config).run(sockets=[sock])
    finally:
        sock.close()
        lock.release()
    return 0


if __name__ == "__main__":
    sys.exit(main())
