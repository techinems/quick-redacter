"""Defence in depth: make any attempt to use the network from Python fail loudly.

Quick Redacter has no networking code and depends on nothing that needs the
network (PyMuPDF and the Qt GUI modules only). This guard makes sure that a
future change or a third-party module cannot quietly open a connection while
protected health information is loaded.
"""

from __future__ import annotations

import socket


class NetworkBlockedError(RuntimeError):
    pass


def _blocked(*_args, **_kwargs):
    raise NetworkBlockedError("Quick Redacter is offline-only; network access is blocked.")


_INSTALLED = False


def enforce_offline() -> None:
    """Disable outbound connections and DNS lookups for this Python process."""
    global _INSTALLED
    if _INSTALLED:
        return
    socket.socket.connect = _blocked  # type: ignore[method-assign]
    socket.socket.connect_ex = _blocked  # type: ignore[method-assign]
    socket.socket.sendto = _blocked  # type: ignore[method-assign]
    socket.create_connection = _blocked  # type: ignore[assignment]
    socket.getaddrinfo = _blocked  # type: ignore[assignment]
    socket.gethostbyname = _blocked  # type: ignore[assignment]
    socket.gethostbyname_ex = _blocked  # type: ignore[assignment]
    _INSTALLED = True
