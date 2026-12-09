"""Port fallback: bind the next free port when the preferred one is taken."""

from __future__ import annotations

import socket

import pytest

from app.netutil import PortUnavailable, bind_listen_socket


def _occupy() -> socket.socket:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    return s


def test_free_port_is_used_as_is() -> None:
    probe = _occupy()
    port = probe.getsockname()[1]
    probe.close()
    sock = bind_listen_socket("127.0.0.1", port)
    try:
        assert sock.getsockname()[1] == port
    finally:
        sock.close()


def test_taken_port_falls_back_to_a_later_one() -> None:
    blocker = _occupy()
    port = blocker.getsockname()[1]
    try:
        sock = bind_listen_socket("127.0.0.1", port, attempts=50)
        try:
            assert port < sock.getsockname()[1] < port + 50
        finally:
            sock.close()
    finally:
        blocker.close()


def test_strict_mode_refuses_a_taken_port() -> None:
    blocker = _occupy()
    port = blocker.getsockname()[1]
    try:
        with pytest.raises(PortUnavailable):
            bind_listen_socket("127.0.0.1", port, fallback=False)
    finally:
        blocker.close()
