"""The other look before any AI call, at no cost: what Discogs lists under the album's artist.

A Discogs search for an album title misses one spelt otherwise, so the artist is found first, by the link MusicBrainz has
or by name, and our own rules compare the titles of that artist's releases. Then Discogs is searched by the artist and title
as free text and by the title alone. Those titled like the album are read through Discogs' API and compared like every
other page.
"""
from __future__ import annotations

import re
from collections import Counter, OrderedDict
from collections.abc import Callable, Iterator, Mapping, Sequence
from itertools import chain

from music_app.services.album_asked_names import asked_names
from music_app.services.album_page_match import EXACT, preference, same_name
from music_app.services.album_research_check import _same_address, check_discogs_release
from music_app.services.musicbrainz_discogs_fallback import _agreement
from music_app.services.musicbrainz_evidence import TITLE_RANK, name_keys

_ARTIST = re.compile(r"^https?://(?:www\.)?discogs\.com(?:/[a-z]{2})?/artist/(\d+)(?!\w)", re.I)
_VARIOUS = name_keys("Various Artists") | name_keys("Various") | name_keys("VA")
# Namesakes, pages of a hundred of each one's releases, and the releases read for one album.
_ARTISTS, _LISTING_PAGES, _RELEASES = 3, 3, 8
_FOUND = 10  # Results read of one search.
_KEPT_ARTISTS = 50
# How often one release or master that Discogs does not show, while it answers others, keeps its album waiting.
_TRIES = 3


class DiscogsPause(Exception):
    """Discogs did not answer: the album is looked for again before anyone is paid."""


def _answered(found: dict[str, object]) -> dict[str, object]:
    if found["classification"] not in ("complete", "not_found"):
        raise DiscogsPause()
    return found


class DiscogsLook:
    def __init__(self, discogs, *, should_stop: Callable[[], bool] = lambda: False) -> None:
        self._discogs, self._should_stop = discogs, should_stop
        # By artist: an artist's albums are asked about one after another.
        self._listings: OrderedDict[tuple[str, ...], list[dict[str, object]]] = OrderedDict()
        self._failed: Counter[tuple[str, int]] = Counter()

    def look(self, album: Mapping[str, object], links: Sequence[str]) -> tuple[dict[str, object], ...]:
        """The one release that proves the album; else those that name it and its tracks and cannot prove it.
        ``links``: the artist's own on MusicBrainz."""
        asked = [(name, title) for name, title in asked_names(album) if name_keys(name)]
        if not asked or any(name_keys(name) & _VARIOUS for name, _title in asked):
            return ()
        titled: dict[tuple[str, int], tuple[int, dict[str, object]]] = {}
        for name, title in asked:
            for item in self._listing(name, links):
                if agreement := _agreement(title, item["title"], (name,)) or ("exact" if same_name(title, item["title"]) else None):
                    known, _item = titled.get(key := (item["kind"], item["id"]), (len(TITLE_RANK), None))
                    titled[key] = min(known, TITLE_RANK[agreement]), item
        refused = {_same_address(url) for url in album.get("rejected") or []}
        pages: dict[int, dict[str, object]] = {}
        by_artist = self._editions([item for _rank, item in sorted(titled.values(), key=lambda pair: pair[0])[:_RELEASES]])
        for release_id in chain(by_artist, self._searched(asked, pages)):
            if len(pages) == _RELEASES or self._should_stop():
                break
            if release_id in pages or _same_address(f"https://www.discogs.com/release/{release_id}") in refused:
                continue
            found = self._shown(self._discogs.release, release_id)
            pages[release_id] = check_discogs_release(album, {**found["release"], "release_id": release_id}) \
                if found["classification"] == "complete" else {}
            if pages[release_id].get("match_kind") == EXACT and not pages[release_id]["match_note"]:
                return (pages[release_id],)
        read = [page for page in pages.values() if page]
        proving = sorted((page for page in read if page["proves_album"]),
                         key=preference)
        return tuple(proving[:1] or [page for page in read if page["names_tracks"]])

    def _searched(self, asked: Sequence[tuple[str, str]], pages: Mapping[int, Mapping[str, object]]) -> Iterator[int]:
        """What Discogs' own search finds, where no release of the artist's proves the album."""
        searches = {tuple(search.items()): (name, title, search) for name, title in asked if title
                    for search in ({"query": f"{name} {title}"}, {"title": title})}
        for name, title, search in searches.values():
            if any(page.get("proves_album") for page in pages.values()):
                return
            for item in _answered(self._discogs.search_releases(limit=_FOUND, **search)).get("releases") or []:
                # A result is titled "Artist - Title".
                given = item["title"].partition(" - ")[2] or item["title"]
                if _agreement(title, given, (name,)) or same_name(title, given):
                    yield item["id"]

    def _shown(self, ask: Callable[[int], dict[str, object]], number: int) -> dict[str, object]:
        found = ask(number)
        if found["classification"] in ("complete", "not_found"):
            return found
        # An outage or too many requests say nothing about this one.
        _answered(self._discogs.search_artists("Various"))
        self._failed[ask.__name__, number] += 1
        if self._failed[ask.__name__, number] < _TRIES:
            raise DiscogsPause()
        return {"classification": "not_found"}

    def _editions(self, items: Sequence[Mapping[str, object]]):
        """Release ids, each title's main one first; then the other versions of the masters among them."""
        for item in items:
            if release_id := item["main_release"] if item["kind"] == "master" else item["id"]:
                yield release_id
        for item in items:
            if item["kind"] == "master":
                for version in self._shown(self._discogs.master_versions, item["id"]).get("versions") or []:
                    yield version["id"]

    def _listing(self, name: str, links: Sequence[str]) -> list[dict[str, object]]:
        linked = tuple(dict.fromkeys(match.group(1) for link in links if (match := _ARTIST.match(link))))[:_ARTISTS]
        key = linked or (name,)
        if key not in self._listings:
            artists = [int(number) for number in linked] or [
                artist["id"] for artist in _answered(self._discogs.search_artists(name)).get("artists") or []
                if name_keys(artist["name"]) & name_keys(name) or same_name(name, artist["name"])][:_ARTISTS]
            self._listings[key] = [item for artist in artists for item in
                                   _answered(self._discogs.artist_releases(artist, max_pages=_LISTING_PAGES)).get("releases") or []]
        self._listings.move_to_end(key)
        while len(self._listings) > _KEPT_ARTISTS:
            self._listings.popitem(last=False)
        return self._listings[key]
