"""``urlopen`` for calls that follow each other to one server, such as a MusicBrainz mirror on this computer.

``urllib`` opens a connection for every call, and a closed one holds its local port for minutes: thousands of quick
calls use up the computer's ports. Here each thread keeps one connection per server and closes it once it was idle
for ``_IDLE_SECONDS``. Everything else (redirects, errors, proxies, certificates) is ``urlopen``'s own: a call that
is no GET, or goes through a proxy, opens its own connection as before.
"""
from __future__ import annotations

import http.client
import socket
import threading
import time
import urllib.error
import urllib.request
from functools import cache
from urllib.parse import urlsplit

from music_app.services.process_state_registry import start_timer

_IDLE_SECONDS = 5.0
# What a call meets on a connection the server closed meanwhile. A timeout is none of them.
_CLOSED_BY_SERVER = (http.client.RemoteDisconnected, ConnectionResetError, ConnectionAbortedError, BrokenPipeError)

_LOCK = threading.Lock()
# The idle connections by (thread, scheme, server), each with when it became idle. One in use is not in here.
_IDLE: dict[tuple[int, str, str], tuple[http.client.HTTPConnection, float]] = {}
_CLOSER: threading.Timer | None = None


def _connect(address, timeout, source_address=None) -> socket.socket:
    """Where every connection of this module is opened."""
    return socket.create_connection(address, timeout, source_address)


class _Response(http.client.HTTPResponse):
    """An answer whose connection is kept once it is read to its end, and closed with it when it is not."""

    connection: http.client.HTTPConnection | None = None
    server: tuple[str, str] = ("", "")

    def read(self, amt=None):
        data = super().read(amt)
        if self.isclosed() and self.connection and not self.length:  # Cut short, it is closed instead.
            connection, self.connection = self.connection, None
            _keep(self.server, connection)
        return data

    def close(self):
        super().close()
        if self.connection:
            connection, self.connection = self.connection, None
            connection.close()


def _keep(server: tuple[str, str], connection: http.client.HTTPConnection) -> None:
    if connection.sock is None:  # The server asked for it to be closed.
        return
    with _LOCK:
        _IDLE[(threading.get_ident(), *server)] = (connection, time.monotonic())
        _start_closer()


def _kept(server: tuple[str, str]) -> http.client.HTTPConnection | None:
    with _LOCK:
        connection, since = _IDLE.pop((threading.get_ident(), *server), (None, 0.0))
    if connection and time.monotonic() - since >= _IDLE_SECONDS:
        connection.close()
        return None
    return connection


def _start_closer() -> None:
    """One timer for all idle connections; the caller holds the lock."""
    global _CLOSER
    if _CLOSER is None or not _CLOSER.is_alive():
        _CLOSER = start_timer(_IDLE_SECONDS, _close_idle)


def _close_idle() -> None:
    global _CLOSER
    with _LOCK:
        _CLOSER = None
        now = time.monotonic()
        expired = [key for key, (_connection, since) in _IDLE.items() if now - since >= _IDLE_SECONDS]
        closing = [_IDLE.pop(key)[0] for key in expired]
        if _IDLE:
            _start_closer()
    for connection in closing:
        connection.close()


class _KeepsConnections:
    def do_open(self, http_class, request, **connection_arguments):
        target = urlsplit(request.full_url)
        if request.get_method() != "GET" or request.host != target.netloc:  # Another host: a proxy's.
            return super().do_open(http_class, request, **connection_arguments)
        server = (request.type, request.host)
        started, timeout = time.monotonic(), request.timeout
        if connection := _kept(server):
            try:
                return _answer(connection, server, request, timeout)
            except (urllib.error.URLError, *_CLOSED_BY_SERVER) as error:
                timeout -= time.monotonic() - started
                if not isinstance(getattr(error, "reason", error), _CLOSED_BY_SERVER) or timeout <= 0:
                    raise
        connection = http_class(request.host, timeout=timeout, **connection_arguments)
        connection.response_class = _Response
        connection._create_connection = _connect  # The one place http.client opens a socket.
        return _answer(connection, server, request, timeout)


def _answer(connection: http.client.HTTPConnection, server: tuple[str, str], request: urllib.request.Request,
            timeout: float) -> _Response:
    """The answer to one call, sent and failing as ``urllib``'s own ``do_open`` does."""
    headers = {name.title(): value for name, value in {**request.headers, **request.unredirected_hdrs}.items()}
    if connection.sock is not None:
        connection.sock.settimeout(timeout)
    try:
        try:
            connection.request("GET", request.selector, request.data, headers)
        except OSError as error:
            raise urllib.error.URLError(error) from error
        response = connection.getresponse()
    except BaseException:
        connection.close()
        raise
    response.connection, response.server = connection, server
    response.url, response.msg = request.full_url, response.reason
    return response


class _HTTPHandler(_KeepsConnections, urllib.request.HTTPHandler):
    pass


class _HTTPSHandler(_KeepsConnections, urllib.request.HTTPSHandler):
    pass


@cache
def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_HTTPHandler, _HTTPSHandler)


def open_url(request: urllib.request.Request, *, timeout: float) -> http.client.HTTPResponse:
    """As ``urllib.request.urlopen(request, timeout=timeout)``."""
    return _opener().open(request, timeout=timeout)
