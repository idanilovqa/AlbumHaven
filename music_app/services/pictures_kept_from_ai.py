"""Which pictures are never given to an AI: those of Discogs. The one rule for whoever puts a picture into a question."""
from __future__ import annotations

from urllib.parse import urlsplit

_NAME, _SITE = "discogs", "discogs.com"


def kept_from_ai(*places: object) -> bool:
    """Whether a picture is kept from AI by any place it is known from: the name of its source, its own address, the
    address of the page that shows it, or the address it was read from in the end, after redirects.

    An address counts by its host alone, the site or a part of it, for another site's path may hold the name. Anything
    else, an address that cannot be read as one included, is a source's name or label, which counts wherever it holds the
    name ("discogs_master", "Cover from Discogs"): wrongly keeping a picture costs one picture, wrongly giving one breaks
    the rule."""
    for place in places:
        text = str(place or "").strip().casefold()
        try:
            host = (urlsplit(text).hostname or "").rstrip(".") if "://" in text else ""
        except ValueError:
            host = ""
        if host == _SITE or host.endswith(f".{_SITE}") if host else _NAME in text:
            return True
    return False
