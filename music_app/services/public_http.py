"""Outbound HTTP for addresses a user, a provider or a redirect may name: public hosts only.

Every connection, redirects included, resolves its host once, refuses it unless all of its addresses
are public, and connects to the very address it checked, so a name cannot change in between.
``ALBUM_HAVEN_OUTBOUND_PRIVATE_HOSTS`` names the exceptions.
"""

from __future__ import annotations

import http.client
import ipaddress
import os
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request

PRIVATE_HOSTS_ENV = "ALBUM_HAVEN_OUTBOUND_PRIVATE_HOSTS"


class NonPublicAddressError(urllib.error.URLError):
    """The host is, or resolves to, an address outside the public internet."""


def _is_public_address(raw: str) -> bool:
    address = ipaddress.ip_address(raw)
    embedded = getattr(address, "ipv4_mapped", None) or getattr(address, "sixtofour", None)
    address = embedded or address
    return address.is_global and not address.is_multicast


def _approved_private_hosts() -> frozenset[str]:
    """``host:port`` pairs the operator serves on a private network, such as a proxy or a provider mirror."""
    return frozenset(
        item.strip().casefold() for item in os.environ.get(PRIVATE_HOSTS_ENV, "").split(",") if item.strip()
    )


def _connect(address: tuple[str, int], timeout: object, source_address: object = None) -> socket.socket:
    """``socket.create_connection`` that refuses a host unless every address it resolves to is public."""
    host, port = address
    resolved = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if f"{host}:{port}".casefold() not in _approved_private_hosts() and not (
        resolved and all(_is_public_address(entry[4][0]) for entry in resolved)
    ):
        raise NonPublicAddressError("The host is not a public address.")
    failure: OSError | None = None
    for entry in resolved:
        try:
            # The checked address, not the name, so nothing is resolved a second time.
            return socket.create_connection(entry[4][:2], timeout, source_address)
        except OSError as exc:
            failure = exc
    raise failure


def _guarded(connection_class: type[http.client.HTTPConnection]):
    def build(*args, **kwargs) -> http.client.HTTPConnection:
        connection = connection_class(*args, **kwargs)
        # The one place http.client opens a socket, for direct and tunnelled connections alike.
        connection._create_connection = _connect
        return connection

    return build


def _refuse_private_target(request: urllib.request.Request) -> None:
    """Through a proxy only the proxy is connected to here, so a target named by address is checked by name."""
    target = urllib.parse.urlsplit(request.full_url)
    host = (target.hostname or "").rstrip(".")
    try:
        public = _is_public_address(host)
    except ValueError:
        public = host != "localhost" and not host.endswith(".localhost")
    port = target.port or (443 if target.scheme == "https" else 80)
    if not public and f"{host}:{port}" not in _approved_private_hosts():
        raise NonPublicAddressError("The host is not a public address.")


class _PublicHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, request):
        _refuse_private_target(request)
        return self.do_open(_guarded(http.client.HTTPConnection), request)


class _PublicHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, request):
        _refuse_private_target(request)
        return self.do_open(_guarded(http.client.HTTPSConnection), request, context=self._context)


def public_ssl_context(cafile: str | None = None) -> ssl.SSLContext:
    """The default verifying context, which also names the protocol spoken, as ``urlopen`` does without a context.
    Some hosts (theprogmind.com) answer 403 to a connection that names none."""
    context = ssl.create_default_context(cafile=cafile)
    context.set_alpn_protocols(["http/1.1"])
    return context


def open_public_url(request: urllib.request.Request, *, timeout: float, context: ssl.SSLContext):
    """``urlopen`` for http and https on public hosts; anything else raises ``URLError``.

    No other scheme has a handler. Only a proxy the operator set in the environment is used.
    """
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.ProxyHandler(urllib.request.getproxies_environment()),
        _PublicHTTPHandler(),
        _PublicHTTPSHandler(context=context),
        urllib.request.UnknownHandler(),
        urllib.request.HTTPDefaultErrorHandler(),
        urllib.request.HTTPRedirectHandler(),
        urllib.request.HTTPErrorProcessor(),
    ):
        opener.add_handler(handler)
    return opener.open(request, timeout=timeout)
