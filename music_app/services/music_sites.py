"""The music sites shown with a badge of their own: the one registry of host, name and icon.

They are the sites MusicBrainz links artists and releases to, where a page about a release can be found and
musicbrainz-server has an icon (static/images/icons/SERVICE-FAVICONS-NOTICE.txt). Any other site goes by its host.
"""
from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit

_ICONS = "/static/images/icons/"
# A host stands for its subdomains too.
MUSIC_SITES = {
    "45cat.com": ("45cat", "fortyfivecat-favicon-32.png"),
    "allmusic.com": ("AllMusic", "allmusic-favicon-16.png"),
    "archive.org": ("Internet Archive", "archive-favicon-32.png"),
    "audiomack.com": ("Audiomack", "audiomack-favicon-32.png"),
    "bandcamp.com": ("Bandcamp", "bandcamp-button-circle-aqua-64.png"),
    "catalogue.bnf.fr": ("BnF", "bnfcatalogue-favicon-32.png"),
    "d-nb.info": ("DNB", "dnb-favicon-16.png"),
    "deezer.com": ("Deezer", "deezer-icon-color-144.png"),
    "discogs.com": ("Discogs", "service-discogs.png"),
    "genius.com": ("Genius", "genius-favicon-32.png"),
    "itunes.apple.com": ("iTunes", "itunes-favicon-16.png"),
    "jazzmusicarchives.com": ("Jazz Music Archives", "jazzmusicarchives-favicon-16.png"),
    "last.fm": ("Last.fm", "lastfm-favicon-16.png"),
    "loc.gov": ("Library of Congress", "loc-favicon-16.png"),
    "melon.com": ("Melon", "melon-favicon-16.png"),
    "metal-archives.com": ("Metal Archives", "metalarchives-favicon-16.png"),
    "metalmusicarchives.com": ("Metal Music Archives", "metalmusicarchives-favicon-32.png"),
    "music.apple.com": ("Apple Music", "applemusic-icon-color.png"),
    "music.bugs.co.kr": ("Bugs!", "bugs-favicon-32.png"),
    "music.migu.cn": ("Migu Music", "migumusic-favicon-32.png"),
    "music.yandex.com": ("Yandex Music", "yandex-favicon-32.png"),
    "music.yandex.ru": ("Yandex Music", "yandex-favicon-32.png"),
    "musicbrainz.org": ("MusicBrainz", "service-musicbrainz.png"),
    "musik-sammler.de": ("Musik-Sammler", "musiksammler-favicon-32.png"),
    "musixmatch.com": ("Musixmatch", "musixmatch-favicon-32.png"),
    "muziekweb.nl": ("Muziekweb", "muziekweb-favicon-32.png"),
    "nla.gov.au": ("Trove", "trove-favicon-16.png"),
    "ocremix.org": ("OverClocked ReMix", "ocremix-favicon-16.png"),
    "open.spotify.com": ("Spotify", "spotify-icon-green.svg"),
    "progarchives.com": ("Prog Archives", "progarchives-favicon-16.png"),
    "qobuz.com": ("Qobuz", "qobuz-favicon-32.png"),
    "rateyourmusic.com": ("Rate Your Music", "rateyourmusic-favicon-32.png"),
    "secondhandsongs.com": ("SecondHandSongs", "secondhandsongs-favicon-32.png"),
    "soundcloud.com": ("SoundCloud", "soundcloud-favicon-32.png"),
    "spirit-of-metal.com": ("Spirit of Metal", "spiritofmetal-favicon-16.png"),
    "spirit-of-rock.com": ("Spirit of Rock", "spiritofrock-favicon-16.png"),
    "tidal.com": ("TIDAL", "tidal-favicon-32.png"),
    "vgmdb.net": ("VGMdb", "vgmdb-favicon-16.png"),
    "vk.gy": ("vk.gy", "vkgy-favicon-32.png"),
    "wikipedia.org": ("Wikipedia", "wikipedia-favicon-32.png"),
    "worldcat.org": ("WorldCat", "worldcat-favicon-32.png"),
}


# How the sites that let no program read their pages write the address of one album: the artist and the album as the
# address names them. A page of another form there, such as an artist's, is no album's.
_ALBUM_ADDRESSES = {
    "metal-archives.com": re.compile(r"^/albums/(?P<artist>[^/]+)/(?P<album>[^/]+)/\d+/?$"),
    "rateyourmusic.com": re.compile(r"^/release/(?:album|ep|single|comp|mixtape|live|unauth)/(?P<artist>[^/]+)/(?P<album>[^/]+)/?$"),
}


def known_site(host: str) -> str | None:
    """The host in ``MUSIC_SITES`` that ``host`` is or belongs to."""
    parts = host.casefold().split(".")
    return next((name for place in range(len(parts) - 1) if (name := ".".join(parts[place:])) in MUSIC_SITES), None)


def site_badge(host: str) -> dict[str, str]:
    """``{"name", "icon"}`` of the known site ``host`` is or belongs to; else only ``{"name"}``, the host itself."""
    known = MUSIC_SITES.get(known_site(host) or "")
    return {"name": known[0], "icon": _ICONS + known[1]} if known else {"name": host}


def album_address(url: str) -> tuple[str, str] | None:
    """The artist and the album an address names, in words, where it is the address of one album on a site that refuses
    programs; None for any other address."""
    parts = urlsplit(url)
    form = _ALBUM_ADDRESSES.get(known_site(parts.hostname or "") or "")
    found = form.match(parts.path) if form else None
    return tuple(" ".join(re.split(r"[_\-\s]+", unquote(found[name]))).strip() for name in ("artist", "album")) if found else None


def page_badge(host: str | None) -> dict[str, str]:
    """The site of a page as a list shows it: ``{"site", "icon"}``, or its name alone."""
    badge = site_badge(host or "")
    return {"site": badge.pop("name"), **badge}
