"""Our own reader for one public web page, to check what a provider says it found there.

The address comes from an AI answer, so it is not trusted: HTTPS on its usual port only, every address its name
resolves to must be public, the connection goes to the address that was checked, each redirect is checked again, and
size, time and kind of content are bounded. The text read is data for a comparison and is never run or shown.
"""
from __future__ import annotations

import http.client
import ipaddress
import re
import socket
import ssl
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from html.parser import HTMLParser
from urllib.parse import quote, urljoin, urlsplit

_MAX_BYTES = 3_000_000
_MAX_REDIRECTS = 3
_TIMEOUT_SECONDS = 15.0
_TOTAL_SECONDS = 40.0
# Names the program only: no contact, version or library.
USER_AGENT = "AlbumHaven"
_HEADERS = {"User-Agent": USER_AGENT, "Accept": "text/html,text/plain;q=0.8", "Accept-Encoding": "identity"}
# A short page in place of the one asked for that lets nobody in but a browser: a refusal, whatever its status says.
_CHECK_BYTES, _CHECK_TEXT = 20_000, 1_000
_BROWSER_CHECK = re.compile("проверка браузера|checking your browser|<title>\\s*just a moment|verify(?:ing)? (?:that )?you are (?:a )?human|enable javascript and cookies|"
                            "your browser is out of date|a required part of this site couldn.t load",
                            re.IGNORECASE)
# Its name leads nowhere. An answer of our own making: a program without a connection sees the same.
NO_SUCH_HOST = 530
_NO_NAME = frozenset({socket.EAI_NONAME, getattr(socket, "EAI_NODATA", socket.EAI_NONAME)})
_SKIPPED = frozenset({"script", "style", "noscript", "template", "svg", "head"})
_BREAKS = frozenset({"p", "div", "br", "li", "tr", "td", "th", "h1", "h2", "h3", "h4", "table", "section", "dt", "dd"})


_SKIP_DEPTH = 32


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skipping: list[str] = []  # Never deeper than _SKIP_DEPTH: an end tag looks through it.

    def handle_starttag(self, tag: str, attrs: object) -> None:
        if tag == "body":
            self._skipping.clear()  # A head may end without its own end tag.
        elif tag in _SKIPPED:
            if len(self._skipping) < _SKIP_DEPTH:
                self._skipping.append(tag)
        elif tag in _BREAKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._skipping:
            # An unclosed inner tag ends with its outer one.
            del self._skipping[self._skipping.index(tag):]
        elif tag in _BREAKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skipping:
            self.parts.append(data)


def page_text(html: str) -> str:
    parser = _Text()
    parser.feed(html)
    parser.close()
    return "\n".join(line for part in "".join(parser.parts).splitlines() if (line := " ".join(part.split())))


def _no_such_host(host: str, resolve: Callable[..., list]) -> bool:
    try:
        resolve(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as error:
        return error.errno in _NO_NAME
    except (OSError, UnicodeError, ValueError):
        pass
    return False


_NAT64, _6TO4 = ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("2002::/16")


def _carried(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    """The IPv4 address an IPv6 one of a translating network stands for; the address itself otherwise."""
    if address.version == 6 and address in _NAT64:
        return ipaddress.ip_address(int(address) & 0xFFFFFFFF)
    if address.version == 6 and address in _6TO4:
        return ipaddress.ip_address(int(address) >> 80 & 0xFFFFFFFF)
    return address


def public_address(host: str, resolve: Callable[..., list] = socket.getaddrinfo) -> str | None:
    """An address of ``host`` to connect to, only when every address it has is a public one."""
    try:
        found = {entry[4][0] for entry in resolve(host, 443, type=socket.SOCK_STREAM)}
        addresses = [ipaddress.ip_address(address) for address in found]
    except (OSError, UnicodeError, ValueError):
        return None
    if not addresses or any(not address.is_global or address.is_multicast for address in [*addresses, *map(_carried, addresses)]):
        return None
    return str(min(addresses, key=lambda address: (address.version, int(address))))


class _PinnedConnection(http.client.HTTPSConnection):
    """HTTPS to ``host`` through the one address that was checked; the certificate is still ``host``'s."""

    def __init__(self, host: str, address: str) -> None:
        super().__init__(host, 443, timeout=_TIMEOUT_SECONDS, context=ssl.create_default_context())
        self._address = address

    def connect(self) -> None:
        # Known before the handshake, which may be cut as well.
        self.sock = socket.create_connection((self._address, 443), self.timeout)
        self.sock = self._context.wrap_socket(self.sock, server_hostname=self.host)


@dataclass(frozen=True)
class Page:
    """What an address answered with. ``body`` is empty unless ``status`` is 200 and the kind one that was asked for."""

    url: str
    status: int
    kind: str = ""
    charset: str = "utf-8"
    body: bytes = b""


def html_text(page: Page) -> str:
    """The body as it was written."""
    try:
        return page.body.decode(page.charset, "replace")
    except LookupError:
        return page.body.decode("utf-8", "replace")


def _asks_for_a_browser(page: Page) -> bool:
    if not page.kind.startswith(("text/html", "application/xhtml")) or not _BROWSER_CHECK.search(text := html_text(page)):
        return False
    return len(page.body) <= _CHECK_BYTES or len(page_text(text)) <= _CHECK_TEXT  # Its script may be long.


def read_page(url: str, **options: object) -> str | None:
    """The page's text, or None when it may not or cannot be read."""
    page = fetch(url, ("text/html", "text/plain", "application/xhtml"), **options)
    if page is None or page.status != 200:
        return None
    return html_text(page) if page.kind.startswith("text/plain") else page_text(html_text(page))


def read_bytes(url: str, kinds: tuple[str, ...], **options: object) -> tuple[str, str, bytes] | None:
    """The address's content type, character set and body when it is one of ``kinds``."""
    page = fetch(url, kinds, **options)
    return (page.kind, page.charset, page.body) if page is not None and page.status == 200 else None


def _sent(part: str) -> str:
    """A path or query as it goes out: letters beyond ASCII as their UTF-8 bytes, what is written so already left alone."""
    return quote(part, safe="/?%:@!$&'()*+,;=~-._[]|")


def _as_written(location: str) -> str:
    """An address in a header that was sent as plain UTF-8; the header's reader took each byte for a letter."""
    try:
        return location.encode("latin-1").decode("utf-8")
    except UnicodeError:
        return location


def _cut(connection: object) -> None:
    try:
        connection.sock.shutdown(socket.SHUT_RDWR)  # A read that waits ends at once; ``close`` alone leaves it waiting.
    except (AttributeError, OSError):
        pass  # Not connected yet, or over already.


def fetch(url: str, kinds: tuple[str, ...], *, may_open: Callable[[str], bool] = lambda _url: True,
          resolve: Callable[..., list] = socket.getaddrinfo,
          connect: Callable[[str, str], http.client.HTTPConnection] = _PinnedConnection,
          clock: Callable[[], float] = time.monotonic) -> Page | None:
    """What the address answers; None when ``may_open`` says no, its host is not found or not public, or it does not answer
    in whole (``NO_SUCH_HOST`` where the name itself is unknown). An address that is never opened counts as 400, a page that is none of ``kinds`` as 415, one too long as 413 and
    one that lets only a browser in as 403. ``may_open`` is asked about it and about each address it leads to."""
    for _hop in range(_MAX_REDIRECTS + 1):
        try:
            parts = urlsplit(url)
            host, port = parts.hostname, parts.port
            host = host and (host if host.isascii() else host.encode("idna").decode())
        except ValueError:
            return Page(url, 400)
        if parts.scheme != "https" or not host or port not in (None, 443) or parts.username or parts.password:
            return Page(url, 400)
        if not may_open(url):
            return None
        deadline = clock() + _TOTAL_SECONDS  # Whoever may open it may have waited first.
        address = public_address(host, resolve)
        if address is None:
            return Page(url, NO_SUCH_HOST) if _no_such_host(host, resolve) else None
        connection = connect(host, address)
        # The handshake, the headers and a refusal's body are waited for too, each read for as long as a read may take: the
        # connection is cut when the page's whole time is over, wherever the reader waits.
        cut = threading.Timer(_TOTAL_SECONDS, _cut, (connection,))
        cut.daemon = True
        cut.start()
        try:
            connection.request("GET", _sent(parts.path or "/") + (f"?{_sent(parts.query)}" if parts.query else ""), headers=_HEADERS)
            response = connection.getresponse()
            if response.status in (301, 302, 303, 307, 308):
                url = urljoin(url, _as_written(response.getheader("Location") or ""))
                url = "https://" + url[7:] if url.casefold().startswith("http://") else url
                continue
            kind = (response.getheader("Content-Type") or "").casefold()
            if response.status != 200:
                # A busy site's page can be the one that lets only a browser in: that does not pass with time.
                body = response.read(_CHECK_BYTES + 1) if response.status in (429, 503) else b""
                return Page(url, 403 if body and _asks_for_a_browser(Page(url, response.status, kind, body=body)) else response.status)
            if not kind.startswith(kinds):
                return Page(url, 415)
            body = bytearray()
            # What has arrived, so that the time is looked at between any two waits for a slow server.
            while chunk := response.read1(65_536):
                body += chunk
                if len(body) > _MAX_BYTES:
                    return Page(url, 413)
                if clock() > deadline:
                    return None
            if (length := response.getheader("Content-Length") or "").isdigit() and len(body) < int(length):
                return None  # It broke off.
            page = Page(url, 200, kind, response.headers.get_content_charset() or "utf-8", bytes(body))
            return replace(page, status=403, body=b"") if _asks_for_a_browser(page) else page
        except (OSError, http.client.HTTPException):
            return None
        except ValueError:
            return Page(url, 400)
        finally:
            cut.cancel()
            connection.close()
    return Page(url, 508)  # It only leads on.
