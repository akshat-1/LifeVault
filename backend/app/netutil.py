"""Listening sockets: bind first, then hand the socket to uvicorn (no check-then-bind race)."""

from __future__ import annotations

import errno
import socket
import sys

PORT_FALLBACK_ATTEMPTS = 20


class PortUnavailable(OSError):
    pass


def _in_use(exc: OSError) -> bool:
    return exc.errno in (errno.EADDRINUSE, getattr(errno, "WSAEADDRINUSE", -1), errno.EACCES)


def bind_listen_socket(
    host: str, port: int, *, fallback: bool = True, attempts: int = PORT_FALLBACK_ATTEMPTS
) -> socket.socket:
    """Bind ``host:port``; if taken and ``fallback`` is on, try the next ports in turn.

    Returns a bound, listening socket. ``sock.getsockname()[1]`` is the port actually used.
    """
    tries = range(port, port + (attempts if fallback and port else 1))
    last: OSError | None = None
    for candidate in tries:
        family, kind, proto, _, addr = socket.getaddrinfo(
            host, candidate, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE
        )[0]
        sock = socket.socket(family, kind, proto)
        try:
            if sys.platform == "win32":
                # Windows SO_REUSEADDR would let another process steal a live port.
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)  # type: ignore[attr-defined]
            else:
                # Only lets us rebind past TIME_WAIT after a restart; never shares a live port.
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(addr)
            sock.listen(2048)
            sock.set_inheritable(True)
            return sock
        except OSError as exc:
            sock.close()
            if not _in_use(exc):
                raise
            last = exc
    end = tries[-1]
    span = f"{port}" if end == port else f"{port}-{end}"
    raise PortUnavailable(errno.EADDRINUSE, f"no free port on {host} in {span}") from last
