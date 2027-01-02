"""A site a member adds by its address: what kind of site it is, and its daily read.

The address is the member's, so every request goes through ``public_http``: public hosts only, redirects included.
A news or review site is read through its RSS or Atom feed, a shop through its Shopify or WooCommerce catalogue.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from datetime import date

from music_app.services.public_http import NonPublicAddressError, open_public_url, public_ssl_context
from music_app.services.release_feeds import feed_entries, read_posts
from music_app.services.release_mentions import plain_text
from music_app.services.release_reviews import Review
from music_app.services.release_shops import shopify_links, woocommerce_links

SITE_LIMIT = 50
BLOCKED = "The site blocks apps."
NO_ANSWER = "The site did not answer."
NOT_PUBLIC = "This address is not on the public internet."
NOTHING_FOUND = "No feed or shop catalogue found at this address."
FAILED = "The site could not be read last time."
_RESPONSE_BYTES = 4_000_000
_FETCH_SECONDS = 8.0
_DISCOVER_SECONDS = 25.0
_FEED_PATHS = ("/feed/", "/feeds/posts/default", "/rss.xml", "/atom.xml")
_SHOPIFY_PATH = "/products.json?limit=250"
_WOOCOMMERCE_PATH = "/wp-json/wc/store/v1/products?per_page=100&orderby=date"
_LINK_TAG = re.compile(r"<link\b[^>]*>", re.I)
_FEED_TYPE = re.compile(r"""type\s*=\s*["']application/(?:rss|atom)\+xml""", re.I)
_HREF = re.compile(r"""href\s*=\s*["']([^"']+)""", re.I)


class SiteUnreadable(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def site_address(raw: object) -> str:
    """The address as it is stored: http or https, a host with a dot, no sign-in part, no fragment."""
    text = str(raw or "").strip()
    if not text or len(text) > 2048 or any(character.isspace() for character in text):
        raise ValueError("Not an address.")
    parts = urllib.parse.urlsplit(text if "://" in text else f"https://{text}")
    host = (parts.hostname or "").rstrip(".").lower()
    if parts.scheme not in {"http", "https"} or "." not in host or parts.username or parts.password:
        raise ValueError("Not an address.")
    port = f":{parts.port}" if parts.port else ""
    return urllib.parse.urlunsplit((parts.scheme, f"{host}{port}", parts.path or "/", parts.query, ""))


def site_host(address: str) -> str:
    return re.sub(r"^www\.", "", urllib.parse.urlsplit(address).hostname or "")


def fetch_public_text(url: str, *, user_agent: str, timeout: float = _FETCH_SECONDS) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": user_agent, "Accept": "*/*"})
    try:
        with open_public_url(request, timeout=timeout, context=public_ssl_context()) as response:
            return response.read(_RESPONSE_BYTES).decode("utf-8", "replace")
    except NonPublicAddressError:
        raise SiteUnreadable(NOT_PUBLIC) from None
    except urllib.error.HTTPError as error:
        if error.code in {401, 403, 429}:
            raise SiteUnreadable(BLOCKED) from None
        raise


def _feed_name(document: str) -> str | None:
    """The feed's title when the document is a feed with posts; None otherwise."""
    try:
        title, entries = feed_entries(document)
    except (ValueError, SyntaxError):  # ElementTree's ParseError is a SyntaxError
        return None
    return " ".join(plain_text(title).split())[:80] if entries else None


def _json(document: str) -> object:
    try:
        return json.loads(document)
    except ValueError:
        return None


def discover(
    address: str, fetch: Callable[[str], str], *, clock: Callable[[], float] = time.monotonic,
) -> dict[str, str]:
    """How the site at ``address`` is read: name, kind, reader and read_url. Raises SiteUnreadable with the reason."""
    until = clock() + _DISCOVER_SECONDS
    host = site_host(address)
    base = address.split("/", 3)
    base = f"{base[0]}//{base[2]}"

    def found(reader: str, read_url: str, name: str = "") -> dict[str, str]:
        return {"name": name or host, "kind": "news" if reader == "feed" else "shop", "reader": reader, "read_url": read_url}

    try:
        page = fetch(address)
    except SiteUnreadable:
        raise
    except Exception:
        raise SiteUnreadable(NO_ANSWER) from None
    name = _feed_name(page)
    if name is not None:
        return found("feed", address, name)
    linked = [
        urllib.parse.urljoin(address, href[1]) for tag in _LINK_TAG.findall(page[:200_000])
        if _FEED_TYPE.search(tag) and (href := _HREF.search(tag))
    ]
    for url in [*linked[:2], *(base + path for path in _FEED_PATHS)]:
        if clock() > until:
            raise SiteUnreadable(NO_ANSWER)
        try:
            name = _feed_name(fetch(url))
        except Exception:  # one address failing says nothing about the next
            continue
        if name is not None:
            return found("feed", url, name)
    for reader, path in (("shopify", _SHOPIFY_PATH), ("woocommerce", _WOOCOMMERCE_PATH)):
        if clock() > until:
            raise SiteUnreadable(NO_ANSWER)
        try:
            catalogue = _json(fetch(base + path))
        except Exception:
            continue
        products = catalogue.get("products") if isinstance(catalogue, dict) else catalogue
        if isinstance(products, list) and products and isinstance(products[0], dict):
            return found(reader, base + path)
    raise SiteUnreadable(NOTHING_FOUND)


def read_site(
    site: Mapping[str, object], fetch: Callable[[str], str], today: date,
) -> tuple[list[Review], list[dict[str, object]]]:
    """A read site's reviews and shop editions."""
    name, read_url, site_id = str(site["name"]), str(site["read_url"]), int(site["id"])
    document = fetch(read_url)
    if site["reader"] == "feed":
        feed = {"name": name, "genre": "", "url": read_url, "reviews": "most", "source": f"site:{site_id}"}
        return read_posts(feed, document, today)[2], []
    shop = {"shop": name, "base": read_url.split("/", 3)[0] + "//" + read_url.split("/", 3)[2]}
    catalogue = _json(document)
    if site["reader"] == "shopify":
        links = shopify_links(shop, catalogue if isinstance(catalogue, dict) else {}, today)
    else:
        links = woocommerce_links(shop, catalogue if isinstance(catalogue, list) else [], today)
    return [], [{**link, "site_id": site_id} for link in links]


def check_member_site(catalog, site: Mapping[str, object], fetch: Callable[[str], str], today: date) -> dict[str, object]:
    """Reads one member's site and stores what it gave. Returns the site as it stands after the read."""
    known = {key: site.get(key) or "" for key in ("name", "kind", "reader", "read_url")}
    try:
        if not known["reader"]:
            known = discover(str(site["address"]), fetch)
        reviews, links = read_site({**site, **known}, fetch, today)
    except SiteUnreadable as error:
        outcome = {**known, "status": "unreadable", "reason": error.reason}
    except Exception:
        outcome = {**known, "status": "unreadable", "reason": FAILED}
    else:
        catalog.upsert_reviews(reviews, site_id=int(site["id"]))
        catalog.upsert_shop_links(links)
        outcome = {**known, "status": "ok", "reason": ""}
    outcome["name"] = outcome["name"] or site_host(str(site["address"]))
    outcome["kind"] = outcome["kind"] or "news"
    catalog.save_member_site_read(int(site["id"]), outcome)
    return {**site, **outcome}
