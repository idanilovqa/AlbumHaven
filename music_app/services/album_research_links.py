"""Where research looks first: the outside links MusicBrainz keeps for an artist or a release, and the pool of music
sites those links have named and stored pages have proved albums on (``integration.music_sites``)."""
from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any, NamedTuple
from urllib.parse import urlencode, urlsplit

LINK_LIMIT = 20
_OFFICIAL_LIMIT = 3
# A person's or band's record there names no release: authority files, concerts, lyrics and pictures. Discogs is read
# through its API, by release.
_NOT_FOR_ARTISTS = ("discogs.com", "id.loc.gov", "d-nb.info", "catalogue.bnf.fr", "worldcat.org", "id.oclc.org", "genius.com", "musixmatch.com",
                    "muzikum.eu", "songkick.com", "setlist.fm", "bandsintown.com", "imvdb.com", "myspace.com", "flickr.com",
                    "commons.wikimedia.org")
# There the artists themselves sell their albums: every track with its length, and the app and the providers can open them.
_ARTISTS_OWN = ("bandcamp.com",)
_OFFICIAL_SITE = "official homepage"  # MusicBrainz's name of that link.
# No page about a release: shops, players and social pages list no lengths, or belong to their owners.
_NOT_MUSIC_SITES = frozenset({
    "facebook.com", "instagram.com", "twitter.com", "x.com", "tiktok.com", "youtube.com", "music.youtube.com",
    "wikidata.org", "musicbrainz.org", "imdb.com", "viaf.org", "isni.org", "patreon.com", "threads.net"})

# Where a first search for an album looks: catalogues and shops that list its tracks, most with their lengths.
_SEARCHED = ("discogs.com", "bandcamp.com", "deezer.com", "music.apple.com", "qobuz.com", "rateyourmusic.com", "allmusic.com")
_SEARCHED_LIMIT = 20  # Of an artist with many links the likeliest stay.
# Those of a style, by the artist's genres on MusicBrainz; where it has none, the first of each.
_SEARCHED_BY_GENRE = (
    (re.compile(r"metal|grindcore|djent"), ("metal-archives.com", "metalmusicarchives.com", "spirit-of-metal.com")),
    (re.compile(r"\bprog|art rock|krautrock|zeuhl|canterbury|symphonic rock"), ("progarchives.com",)),
    (re.compile(r"jazz|\bbop|bebop|fusion|\bswing\b"), ("jazzmusicarchives.com",)))
# And those of a country, by the artist's or by the script of the album's own words.
_SEARCHED_BY_COUNTRY = (
    ({"RU", "BY", "UA", "KZ", "SU"}, re.compile("[\u0400-\u04ff]"), ("musify.club", "music.yandex.ru", "zvuk.com", "ru.wikipedia.org")),
    ({"JP"}, re.compile("[\u3040-\u30ff\u3400-\u9fff]"), ("tower.jp", "recochoku.jp", "oricon.co.jp", "cdjapan.co.jp", "vk.gy", "ja.wikipedia.org")))
# Of the sites that proved albums of the same style, country or script (``integration.music_site_traits``); never a shop or a place to share files, whatever it lists.
_LEARNED_LIMIT = 3
_NEVER_LEARNED = re.compile(r"(?:^|\.)(?:amazon|ebay|aliexpress|walmart|ozon)\.|torrent|rutracker|pirate|warez|mp3|flac|lossless|download")
# Its page goes when the item is sold, so another page with the same list is kept instead.
_SHOP = re.compile(r"(?:^|[.-])(?:shop|store)(?:[.-]|$)|(?:^|\.)(?:amazon|ebay|aliexpress|walmart|ozon|hmv|tower|cdjapan|yesasia)\.")
_PLAIN_HOST = re.compile(r"[a-z0-9.-]+")


class OutsideLinks(NamedTuple):
    """``own_sites``: the hosts of the artist's official website."""

    addresses: list[str] = []
    own_sites: tuple[str, ...] = ()


def site_of(url: object) -> str | None:
    """The site's name: its host in lower case without "www."."""
    try:
        parts = urlsplit(str(url or "").strip())
        host = (parts.hostname or "").casefold().removeprefix("www.")
    except ValueError:
        return None
    return host if parts.scheme in ("http", "https") and "." in host and len(host) <= 253 else None


def is_shop(site: str) -> bool:
    return bool(_SHOP.search(site))


def is_of(site: str, hosts: Sequence[str]) -> bool:
    return any(site == host or site.endswith("." + host) for host in hosts)


def artists_own(site: str | None, own_sites: Sequence[str] = ()) -> bool:
    """Whether a site is the artist's own, Bandcamp or the official website: it comes before every other."""
    return bool(site) and is_of(str(site), (*_ARTISTS_OWN, *own_sites))


def search_sites(words: str, links: Sequence[str], genres: Sequence[str] = (), countries: Sequence[str] = (),
                 own_sites: Sequence[str] = (), learned: Sequence[str] = (), in_vain: Sequence[str] = ()) -> tuple[str, ...]:
    """The hosts a first search for an album is kept to; ``words``: its artist and titles; ``links``: its own on
    MusicBrainz; ``genres`` in lower case and ``countries`` by code: its artist's there. The artist's own sites,
    ``own_sites`` among them, come first, then those every search begins with; ``learned``: sites that proved albums like
    it, the best first; ``in_vain``: sites searched often for nothing, which go last. An order alone, no proof."""
    of_genre = [site for style, sites in _SEARCHED_BY_GENRE
                for site in (sites if any(style.search(genre) for genre in genres) else () if genres else sites[:1])]
    own = (site for link in links if (site := site_of(link)) and _PLAIN_HOST.fullmatch(site) and not is_of(site, _SEARCHED))
    of_country = (site for codes, script, sites in _SEARCHED_BY_COUNTRY if script.search(words) or codes.intersection(countries) for site in sites)
    official = (site for site in own_sites if _PLAIN_HOST.fullmatch(site))
    first = tuple(dict.fromkeys((*_ARTISTS_OWN, *official)))
    fixed = (*_SEARCHED, *of_genre, *of_country)
    new = [site for site in learned if _PLAIN_HOST.fullmatch(site) and not _NEVER_LEARNED.search(site) and site not in (*first, *fixed)]
    others = [site for site in dict.fromkeys((*fixed, *new[:_LEARNED_LIMIT], *own)) if site not in first]
    return (*first, *sorted(others, key=lambda site: site in in_vain))[:_SEARCHED_LIMIT]


def outside_links(client: Any, entity: str, mbid: object) -> OutsideLinks | None:
    """The current outside links of a MusicBrainz ``entity`` ("artist", "release" or "release-group"), at most
    ``LINK_LIMIT``, the artist's own sites first; None when MusicBrainz could not be asked."""
    query = urlencode({"inc": "url-rels", "fmt": "json"})
    payload, transport = client.get_json(f"{client.base_url}/{entity}/{mbid}?{query}", client.user_agent)
    if not isinstance(payload, dict):
        return OutsideLinks() if transport.get("http_status") == 404 else None
    links, official = [], []
    for relation in payload.get("relations") or []:
        url = relation.get("url") if isinstance(relation, dict) and not relation.get("ended") else None
        address = str(url.get("resource") or "") if isinstance(url, dict) else ""
        site = site_of(address)
        if site and site not in _NOT_MUSIC_SITES and not (entity == "artist" and is_of(site, _NOT_FOR_ARTISTS)) \
                and len(address) <= 250 and address not in links:
            links.append(address)
            if relation.get("type") == _OFFICIAL_SITE and site not in official:
                official.append(site)
    links.sort(key=lambda address: (not is_of(site_of(address) or "", _ARTISTS_OWN), site_of(address) not in official))
    return OutsideLinks(links[:LINK_LIMIT], tuple(official[:_OFFICIAL_LIMIT]))
