"""Reading shops' catalogues into editions with a link: Shopify, WooCommerce and Just For Kicks."""
from __future__ import annotations

import html
import re
from collections.abc import Iterable, Mapping
from datetime import date

from music_app.services.release_identity import date_precision, normalize_text, release_identity_key

# Shopify shops serve their catalogue as JSON at /products.json. genre is the shop's default for an album the
# catalogue does not know; world_tags limits a general shop to its world music.
# Its prices carry no currency, so each shop names its own.
SHOPIFY_SHOPS = (
    {"shop": "Band Wagon USA", "currency": "USD", "base": "https://www.thebandwagonusa.com"},
    {"shop": "InsideOut", "currency": "EUR", "base": "https://www.insideoutshop.de"},
    {"shop": "GEP", "currency": "GBP", "base": "https://gep.co.uk"},
    {"shop": "Karisma Records", "currency": "NOK", "base": "https://shop.karismarecords.no"},
    {"shop": "Nuclear Blast", "currency": "EUR", "base": "https://www.nuclearblast.com"},
    {"shop": "Mascot", "currency": "EUR", "base": "https://www.mascotlabelgroup.com"},
    {"shop": "Frontiers", "currency": "EUR", "base": "https://www.frontiers.shop"},
    {"shop": "Century Media", "currency": "USD", "base": "https://www.centurymedia.store"},
    {"shop": "Mr Bongo", "currency": "GBP", "base": "https://mrbongo.com", "artist_is_vendor": True,
     "tags": {"Latin", "African", "Brazilian", "Afrobeat", "World", "Brazil", "Africa", "Cumbia", "Highlife", "Samba"}},
)
# WooCommerce shops serve theirs at /wp-json/wc/store/v1/products.
WOOCOMMERCE_SHOPS = (
    {"shop": "Radiant Records", "base": "https://nealmorse.com"},
    {"shop": "Glitterbeat", "base": "https://glitterbeat.com"},
)
SHOP_LISTED_WITHIN_DAYS = 90
JUST_FOR_KICKS = {"shop": "Just For Kicks", "base": "https://www.justforkicks.de",
                  "pages": ("/neuerscheinungen/", "/coming-soon/")}
_MUSIC_FORMAT = (
    r"\b(?:\d*\s?x?\s?LPs?|\d*CDs?|vinyl|blu-?ray|dvd|digipa[ck]|mediabook|artbook|cassette|box ?set|digisleeve)\b"
)
_MUSIC = re.compile(_MUSIC_FORMAT, re.I)
_NOT_MUSIC = re.compile(r"\bused (?:cds?|dvds?|lps?|vinyl)\b|shirt|hood|patch|mug|test ?pressing|funko|bundle|\b7\"|\b7 ?inch|\(7|reissue collection|digital", re.I)
_MONTHS = {name: index + 1 for index, name in enumerate(
    "january february march april may june july august september october november december".split()
)}
_MONTH_NAMES = "|".join(_MONTHS)
_DATE_MONTH_FIRST = re.compile(
    r"(?i)(?:out|release[ds]?(?: date)?|available|ships?|shipping|erscheint|on)[^.]{0,30}?\b(" + _MONTH_NAMES
    + r")\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(20\d\d)"
)
_DATE_DAY_FIRST = re.compile(
    r"(?i)(?:out|release[ds]?|available|on)[^.]{0,30}?\b(\d{1,2})(?:st|nd|rd|th)?\s+(" + _MONTH_NAMES + r"),?\s+(20\d\d)"
)


def _stated_release_date(body: str) -> date | None:
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(body or "")))
    try:
        match = _DATE_MONTH_FIRST.search(text)
        if match:
            return date(int(match[3]), _MONTHS[match[1].lower()], int(match[2]))
        match = _DATE_DAY_FIRST.search(text)
        if match:
            return date(int(match[3]), _MONTHS[match[2].lower()], int(match[1]))
    except ValueError:
        return None
    return None


# "Title Ltd. Magenta": what follows the word is the pressing's colour, not the album's name.
_LIMITED = re.compile(r"\s+((?:Ltd|Trans)\.(?:\s.*)?|(?:Indie Exclusive|Transparent|Translucent|Pearle?s?cent)\b.*)$", re.I)


def _split_edition(rest: str, product_type: str) -> tuple[str, str]:
    """('title', 'edition wording') from a product title's part after the artist."""
    limited = _LIMITED.search(rest)
    if limited:
        return rest[:limited.start()], " ".join(filter(None, [limited[1], product_type]))
    match = re.search(r"\s*\(((?:[^()]|\([^()]*\))*" + _MUSIC_FORMAT + r"(?:[^()]|\([^()]*\))*)\)?\s*$", rest, re.I)
    match = match or re.search(r"\s+[-–]\s+([^–]*?" + _MUSIC_FORMAT + r".*)$", rest, re.I)
    if match:
        return rest[:match.start()], match[1]
    return rest, product_type


def _format_of(edition: str) -> str:
    text = edition.lower()
    count = re.search(r"\b(\d)\s?x?\s?(lp|cd)", text)
    if re.search(r"\bblu-?ray", text) and not count:
        return "Blu-ray"
    for word, label in (("box", "Box set"), ("dvd", "DVD"), ("cassette", "Cassette"),
                        ("lp", "LP"), ("vinyl", "LP"), ("cd", "CD"), ("digi", "CD"), ("mediabook", "CD")):
        if word in text:
            return f"{count[1]}{label}" if count and label in {"LP", "CD"} and count[2] == label.lower() else label
    return ""


EXCHANGE_RATES_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"


def exchange_rates(document: str) -> dict[str, object]:
    """The European Central Bank's daily file: its day, and how much of each currency one euro buys."""
    day = re.search(r"time=['\"](\d{4}-\d{2}-\d{2})['\"]", document)
    rates = dict(re.findall(r"currency=['\"]([A-Z]{3})['\"] rate=['\"](\d+(?:\.\d+)?)['\"]", document))
    if day is None or "USD" not in rates:
        raise ValueError("The exchange-rate file no longer reads as rates.")
    return {"day": day[1], "rates": {"EUR": "1", **rates}}


def _lowest_price(prices: Iterable[object]) -> str | None:
    """The lowest price above nothing, as '22.99'."""
    amounts = [float(price) for price in prices if re.fullmatch(r"\d{1,6}(?:\.\d+)?", str(price or "")) and float(price) > 0]
    return f"{min(amounts):.2f}" if amounts else None


def _shopify_price(product: Mapping[str, object]) -> str | None:
    variants = product.get("variants") or []
    in_stock = [variant for variant in variants if variant.get("available")]
    return _lowest_price(variant.get("price") for variant in in_stock or variants)


def shopify_links(shop: Mapping[str, object], payload: Mapping[str, object], today: date) -> list[dict[str, object]]:
    links = []
    for product in payload.get("products") or []:
        title, product_type = str(product.get("title") or ""), str(product.get("product_type") or "")
        listed = date_precision(str(product.get("published_at") or "")[:10])
        tags = product.get("tags") or []
        released = _stated_release_date(str(product.get("body_html") or ""))
        preorder = "pre-order" in title.lower() or any("preorder" in str(tag).lower().replace("-", "") for tag in tags)
        if (
            listed is None
            # A pre-order can be listed half a year ahead: it stays until its stated release.
            or ((today - listed[0]).days > SHOP_LISTED_WITHIN_DAYS and not (preorder and released and released >= today))
            or not _MUSIC.search(f"{title} {product_type}") or _NOT_MUSIC.search(f"{title} {product_type}")
            or (shop.get("tags") and not set(tags) & set(shop["tags"]))
        ):
            continue
        title = re.sub(r"^SHOP\s+", "", html.unescape(title))
        quoted = re.match(r"([^\"“”]+?)\s+[\"“]([^\"“”]+)[\"”]\s*(.*)$", title)  # Artist "Title" 2LP (PRE-ORDER)
        split = re.match(r"(.+?)\s*[-–]\s+(.+)", title)  # "Dream Theater- Title" too
        if quoted and not shop.get("artist_is_vendor"):
            artist, rest = quoted[1], quoted[2]
        elif shop.get("artist_is_vendor") or not split:
            artist, rest = str(product.get("vendor") or ""), title
        else:
            artist, rest = split[1], split[2]
        album, edition = _split_edition(rest, product_type)
        if quoted and not shop.get("artist_is_vendor"):
            album, edition = rest, re.sub(r"\([^()]*\b(?:NEW|STOCK)\b[^()]*\)", "", quoted[3]) or product_type
        album = re.sub(r"\s+", " ", album).strip(" -,\"“”")
        album = album + ")" if album.count("(") > album.count(")") else album
        edition = re.sub(r"\(?pre-?order\)?", "", re.sub(r"\s+", " ", edition), flags=re.I).strip(" -,()")
        if not artist.strip() or not album:
            continue
        identity = release_identity_key(artist, album)
        images = product.get("images") or []
        links.append({
            "edition_key": f"{identity}|{normalize_text(edition)}", "shop": shop["shop"],
            "url": f"{shop['base']}/products/{product.get('handle')}", "identity_key": identity,
            "artist": artist.strip(), "title": album, "format": _format_of(f"{edition} {product_type}"),
            "edition_name": edition, "release_date": released,
            "listed_date": listed[0], "image_url": str(images[0].get("src") or "") if images else "",
            "preorder": preorder, "price": _shopify_price(product) if shop.get("currency") else None,
            "currency": shop.get("currency") or "",
        })
    return links


_PERSON = re.compile(r"^([^,]+), ([^,]+)$")


def _shop_artist(name: str) -> str:
    """'URE, MIDGE' as 'Midge Ure'; short all-capital names (RPWL, UFO) stay as they are."""
    person = _PERSON.match(name)
    ordered = f"{person[2]} {person[1]}" if person else name
    return " ".join(
        word if len(name) <= 4 or not word.isupper() else word.capitalize() for word in ordered.split()
    )


def just_for_kicks_links(document: str, today: date) -> list[dict[str, object]]:
    links = []
    # The link stands before its product's box, so a link found inside the box is the next product's.
    boxes = re.split(r'<a\b[^>]*?href="(https://www\.justforkicks\.de/shop/[^"?]+)[^>]*>\s*<div class="card product-box', document)
    for address, box in zip(boxes[1::2], boxes[2::2]):
        def field(name: str) -> str:
            found = re.search(rf'class="{name}[^"]*"[^>]*>(.*?)</', box, re.S)
            return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", found[1])).split()) if found else ""

        name = re.search(r'class="product-name"[^>]*>(.*?)</', box, re.S)
        # The shop sets the edition off with several spaces: "Title   3CD Expanded Edition".
        parts = re.split(r"\s{2,}", html.unescape(name[1]).strip(), maxsplit=1) if name else []
        stated = re.search(r"(\d\d)\.(\d\d)\.(20\d\d)", field("jfk-coming-soon-release-date"))
        artist = _shop_artist(field("jfk-card-album-interpret"))
        if not parts or not stated or not artist:
            continue
        album, edition = (parts[0], parts[1]) if len(parts) == 2 else _split_edition(parts[0], "")
        edition = " ".join(edition.split())
        if not album or _NOT_MUSIC.search(f"{album} {edition}") or not _MUSIC.search(edition):
            continue
        try:
            released = date(int(stated[3]), int(stated[2]), int(stated[1]))
        except ValueError:
            continue
        price = re.search(r"(?:&quot;|\")price(?:&quot;|\"):(\d+(?:\.\d+)?)", box)
        identity, image = release_identity_key(artist, album), re.search(r'<img src="([^"]+)"', box)
        links.append({
            "edition_key": f"{identity}|{normalize_text(edition)}", "shop": JUST_FOR_KICKS["shop"], "url": address,
            "identity_key": identity, "artist": artist, "title": album, "format": _format_of(edition),
            "edition_name": edition, "release_date": released, "listed_date": None,
            "image_url": html.unescape(image[1]) if image else "", "preorder": released > today,
            "price": _lowest_price([price[1]]) if price else None, "currency": "EUR",
        })
    return links


_DATE_IN_NUMBERS = re.compile(r"release date\W{1,3}(\d{1,2})/(\d{1,2})/(20\d\d)", re.I)


def _woocommerce_price(prices: Mapping[str, object]) -> str | None:
    try:
        return _lowest_price([int(prices["price"]) / 10 ** int(prices["currency_minor_unit"])])
    except (KeyError, TypeError, ValueError):
        return None


def woocommerce_links(shop: Mapping[str, object], products: Iterable[Mapping[str, object]], today: date) -> list[dict[str, object]]:
    """Editions of the albums whose page states a release date; the shop's older stock states none.

    An edition is its own product ("Artist – Title (LP)", dated by the album's main product) or one choice of a
    product's Format.
    """
    found, dates = [], {}
    for product in products:
        name = html.unescape(str(product.get("name") or ""))
        preorder = bool(re.match(r"pre-?order\W", name, re.I))
        split = re.match(r"(.+?)\s+[-–]\s+(.+)", re.sub(r"^pre-?order\W+", "", name, flags=re.I))
        if not split or _NOT_MUSIC.search(name):
            continue
        album, edition = _split_edition(split[2], "")
        identity = release_identity_key(split[1], album)
        body = f"{product.get('short_description') or ''} {product.get('description') or ''}"
        numbers = _DATE_IN_NUMBERS.search(body)
        try:
            released = date(int(numbers[3]), int(numbers[2]), int(numbers[1])) if numbers else _stated_release_date(body)
        except ValueError:
            released = None
        if released:
            dates[identity] = released
        formats = [edition] if edition else [
            str(term.get("name") or "") for attribute in product.get("attributes") or [] if attribute.get("name") == "Format"
            for term in attribute.get("terms") or []
        ]
        found.append((identity, split[1].strip(), album.strip(), formats or [""], preorder, product))
    with_format = {identity for identity, _artist, _album, formats, *_rest in found if any(formats)}
    links = {}
    for identity, artist, album, formats, preorder, product in found:
        released, images = dates.get(identity), product.get("images") or []
        prices = product.get("prices") or {}
        if released is None or (today - released).days > SHOP_LISTED_WITHIN_DAYS:
            continue
        for edition in formats:
            edition = html.unescape(edition).strip()
            if not edition and identity in with_format:
                continue  # the album's main page: its editions are listed
            if edition and (not _MUSIC.search(edition) or _NOT_MUSIC.search(edition)):
                continue
            key = f"{identity}|{normalize_text(edition)}"
            links.setdefault(key, {
                "edition_key": key, "shop": shop["shop"], "url": str(product.get("permalink") or shop["base"]),
                "identity_key": identity, "artist": artist, "title": album, "format": _format_of(edition),
                "edition_name": edition, "release_date": released, "listed_date": None,
                "image_url": str(images[0].get("src") or "") if images else "", "preorder": preorder or released > today,
                "price": _woocommerce_price(prices), "currency": str(prices.get("currency_code") or ""),
            })
    return list(links.values())
