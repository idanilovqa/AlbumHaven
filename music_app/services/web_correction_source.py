"""A web page Claude decided on, as the Edits Queue comparer reads a release.

An album neither MusicBrainz nor Discogs has a certain release for is compared with the page its answer names, on the path of a
Discogs release (``discogs_correction_source``): the same kinds, approval modes and guards, with ``source`` "web", and the same
rules for a title's version words, part number, capitals and accents. The page's stored list gives the titles, and the stored
pairs say which file is which track.
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence

from music_app.services.album_page_match import versions_named
from music_app.services.album_research_decision import BY_APP, places_of
from music_app.services.edition_title_normalization import dropped_edition, names_edition, split_edition
from music_app.services.musicbrainz_correction_kinds import comparable
from music_app.services.musicbrainz_track_order import same_track_title, same_tracklist
from music_app.services.placeholder_names import placeholder_number
from music_app.services.title_capitals import settled_capitals, title_language
from music_app.services.tracklist_sections import local_disc_number, untagged_disc
from music_app.services.web_page_claims import album_title, as_far_as_it_goes, gives_order, song_title

SOURCE = "web"
# Raised with every change of the rules here: the albums a web page corrects are then compared again, and no others.
# 2: another album artist and a name in capitals wait for approval.
# 3: another album title is applied where the page is certain. 4: a wholly different one too.
# 5: not one that would lose a version word. 6: nor a part number, nor capitals alone in a Cyrillic title.
# 7: an edition's words leave the album title and never enter it, no accent is lost, a song takes its version.
# 8: version words, part numbers, capitals and accents by the rules every source shares (``release_versions``, ``title_capitals``).
# 9: an edition leaves the title though the tag names one too; its correction names it for the edition tag.
# 10: a certain page goes before a MusicBrainz or Discogs release that is not certain.
# 12: a small difference changes nothing by itself unless the tag is evidently the worse, shop words enter no album title,
#     another artist needs better proof, and only an album's own list that has every file gives numbers (``web_page_claims``).
# 13: a page that lists more than the files gives the album no title by itself, and a name is no other for its own form in another script.
# 14: an edition moves to the edition tag with the title it leaves, or waits or stays with it.
WEB_RULES_VERSION = 14
_TITLES = ("album", "title")
_PLACE = ("track_number", "disc_number", "disc_total")
_NOT_THE_PAGES = ("artist_rename", "original_year")
_HOW_PARTS_ARE_WRITTEN = ("part_number", "suite_part")  # The app's own way, whatever a source writes.
_ANOTHER_ARTIST = ("album_artist_renamed", "album_artist_joined")
_LONG_WORD = re.compile(r"[^\W\d_]{4,}")


def _shouts(current: str, proposed: str) -> bool:
    """Whether the page sets the name, or a word of it the tag writes otherwise, in capitals: how it is printed there, not
    how it is spelt."""
    capitals = {word for word in _LONG_WORD.findall(proposed) if word.isupper()} - set(_LONG_WORD.findall(current))
    return not current.isupper() and (proposed.isupper() or bool(capitals))


def _new_russian_capitals(current: str, proposed: str) -> bool:
    """Whether a Russian title has a capital inside it that the tag does not write: a name, or the page's style."""
    if title_language(proposed) != "cyrillic":
        return False
    plain = settled_capitals(current, proposed.lower(), None, trusted=False)
    return settled_capitals(plain, proposed, "cyrillic", trusted=False) != proposed


def _is_doubtful(row: Mapping[str, object]) -> bool:
    current, proposed = row["current_value"], row["proposed_value"]
    if row["kind"] == "placeholder":
        return False
    return _shouts(current, proposed) or row["field"] in _TITLES and (
        _new_russian_capitals(current, proposed) or bool(versions_named(current) - versions_named(proposed))) \
        or row["field"] == "album" and (names_edition(proposed) or bool(
            dropped_edition(current, proposed) and not split_edition(current, known=proposed)[1]))


def _credit(artist: object) -> list[dict[str, object]]:
    return [{"name": artist, "artist_name": artist, "join_phrase": ""}] if artist else []


def web_remote(page: Mapping[str, object], tracks: Sequence[Mapping[str, object]] = ()) -> dict[str, object]:
    """The comparer's release fields for one page: {title, artist, tracks, file_pairs}. What the page does not name
    stays empty and so proposes nothing, and the edition and a shop's words beside its title are left out. ``tracks``: the
    album's as it reads them."""
    files = {int(track["track_id"]): track for track in tracks}
    local = {(pair["disc"], pair["number"]): files.get(int(pair["local_track_id"])) for pair in page["file_pairs"]}
    artists = {(pair["disc"], pair["number"]): pair["artist"] for pair in page["file_pairs"]}
    media: dict[int, list[dict[str, object]]] = {}
    for (disc, number), track in places_of(page["tracks"]).items():
        media.setdefault(disc, []).append({"position": number, "title": song_title(track["title"], local.get((disc, number))), "length": track["length"],
                                           "artist_credit": _credit(artists.get((disc, number)))})
    return {"source": SOURCE, "release_title": album_title(split_edition(page["title"])[0]), "release_credit_parts": _credit(page["artist"]),
            "media": [{"position": disc, "tracks": tracks} for disc, tracks in sorted(media.items())]}


def web_pairing(tracks: Sequence[Mapping[str, object]], pairs: Sequence[Mapping[str, object]],
                longer: Sequence[Mapping[str, object]] = (), *, ordered: bool = True) -> dict[str, object]:
    """``pairing``, its ``pairing_entries`` and the track numbers that differ as ``proposals``, for ``compare_album``.
    ``tracks``: the album's as it reads them, every copy's. ``longer``: the pairs with a longer edition, whose numbers are
    then the ones proposed, unless it or the page has a file on another disc than the tags: numbers of two lists do not mix.
    No number comes from a list that is no album's order (``ordered``), nor on a disc with a file the list lacks: its edition
    is a shorter one."""
    untagged = untagged_disc(track.get("disc_number") for track in tracks)
    by_file, numbered = ({int(pair["local_track_id"]): pair for pair in listed} for listed in (pairs, longer))

    def place(track: Mapping[str, object]) -> tuple[int, int]:
        return local_disc_number(track.get("disc_number"), untagged), int(track.get("track_number") or 0)

    if any({by_file[file]["disc"], numbered[file]["disc"] if file in numbered else None} != {place(track)[0] or 1}
           for track in tracks if (file := int(track["track_id"])) in by_file):
        numbered = {}
    listed = numbered or by_file
    own_places = {place(track) for track in tracks if int(track["track_id"]) in listed}
    lacking = {place(track)[0] or 1 for track in tracks if int(track["track_id"]) not in listed and (not place(track)[1] or place(track) not in own_places)}
    held = Counter(map(place, tracks))
    titles = {}
    for track in tracks:
        titles.setdefault(place(track), set()).add(track.get("title"))
    entries, proposals = [], []
    for track in tracks:
        own = by_file.get(int(track["track_id"]))
        pair = own or numbered.get(int(track["track_id"]))
        if pair is None:
            continue
        disc, number = place(track)
        named = number or int(pair["number"])
        if not number and held[disc, named]:
            continue  # A row at that place would be the other file's.
        if own:
            entries.append({"disc_number": disc, "track_number": named, "release_disc": pair["disc"], "release_position": pair["number"],
                            "local_track_id": track["track_id"]})
        # Another disc's track takes its number with its disc (``compare_album``).
        pair = numbered.get(int(track["track_id"]), pair)
        numbers_it = (ordered or bool(numbered)) and (disc or 1) not in lacking
        # A ripper's "Track 7" with the number 7 is the disc's seventh, whatever a page lists.
        if numbers_it and (disc or 1) == pair["disc"] and number != pair["number"] and (not number or placeholder_number(track.get("title")) != number):
            proposals.append({"field": "track_number", "disc_number": disc, "track_number": named, "current_value": str(number or ""),
                              "proposed_value": str(pair["number"]), "kind": "track_order",
                              # Copies of one song at one place are one change; two songs there are told apart by their files.
                              **({"local_track_id": track["track_id"]} if not number or len(titles[disc, number]) > 1 else {})})
    return {"pairing": {"match_quality": "reordered", "pairing": {}}, "pairing_entries": entries, "proposals": proposals}


def _titles_in_order(tracks: Sequence[Mapping[str, object]], page: Mapping[str, object]) -> dict[tuple[int, int], str] | None:
    """The page's title of each file, by the file's place, and the album's at (0, 0), where the page lists all the files, and
    nothing else, in the order their own numbers give; else None."""
    untagged = untagged_disc(track.get("disc_number") for track in tracks)
    files: dict[tuple[int, int], list[Mapping[str, object]]] = {}
    for track in tracks:
        if not track.get("track_number"):
            return None
        files.setdefault((local_disc_number(track.get("disc_number"), untagged), int(track["track_number"])), []).append(track)
    placed, listed = sorted(files.items()), [track for _place, track in sorted(places_of(page["tracks"]).items())]
    if not gives_order(page["url"]) or not same_tracklist([copies[0] for _place, copies in placed], listed) \
            or not all(same_track_title(copy.get("title"), track["title"]) for (_place, copies), track in zip(placed, listed) for copy in copies):
        return None
    return {(0, 0): album_title(split_edition(page.get("title"))[0]),
            **{place: song_title(track["title"], copies[0]) for (place, copies), track in zip(placed, listed)}}


def beside_a_page_in_order(compared: Mapping[str, object], tracks: Sequence[Mapping[str, object]], pages: Sequence[Mapping[str, object]],
                           approved: frozenset[tuple] | set[tuple] = frozenset()) -> dict[str, object]:
    """The comparison with a release that has the files in another order, where one of ``pages`` ({url, title, tracks}), each proven to be
    the album, has them in their own: no file is given another number or disc before the library owner approves, and the album
    or a song keeps the title that the page writes as its tag does. Where the page writes it in a third way, the change waits."""
    titles = next(filter(None, (_titles_in_order(tracks, page) for page in pages)), None)
    if titles is None:
        return dict(compared)
    rows = []
    for row in compared["rows"]:
        change = (row["field"], row["disc_number"], row["track_number"], row["current_value"], row["proposed_value"])
        if not row.get("kept") and change not in approved:
            if row["field"] in ("track_number", "disc_number"):
                row = {**row, "mode": "review"}
            elif row["field"] in _TITLES and row["kind"] not in _HOW_PARTS_ARE_WRITTEN and (own := titles.get((row["disc_number"], row["track_number"]))):
                if comparable(own) == comparable(row["current_value"]):
                    continue
                if comparable(own) != comparable(row["proposed_value"]):
                    row = {**row, "mode": "review"}
        rows.append(row)
    return {**compared, "rows": rows}


def lists_more(page: Mapping[str, object]) -> bool:
    """Whether a page lists more tracks than the album has files for."""
    return len({(pair["disc"], pair["number"]) for pair in page["file_pairs"]}) < len(page["tracks"])


def _with_its_title(rows: list[Mapping[str, object]], compared: Sequence[Mapping[str, object]]) -> list[Mapping[str, object]]:
    """``rows`` where the edition that leaves the album's title waits or stays as that title does."""
    title = next((row for row in compared if row["field"] == "album"), None)
    if title is None or not split_edition(title["current_value"], known=title["proposed_value"])[1]:
        return rows
    mode = next((row["mode"] for row in rows if row["field"] == "album"), None)
    return [{**row, "mode": mode} if row["field"] == "edition" else row for row in rows if mode or row["field"] != "edition"]


def held_back(compared: Mapping[str, object], *, whole: bool, decided_by: object = None, page: Mapping[str, object] | None = None,
              approved: frozenset[tuple] | set[tuple] = frozenset()) -> dict[str, object]:
    """The same comparison with nothing automatic in a doubtful answer (``whole``), and no file ever given another number or
    disc without the library owner, nor an album to another artist. A longer edition (``BY_APP``) gives numbers and nothing
    else: the album has its own page. What does not come from the page stays as it is: a confirmed rename of the artist, a
    release group's year. ``page``: what ``as_far_as_it_goes`` weighs a change by; one the owner ``approved`` or kept is not weighed.

    Another album title, a wholly different one included, is applied where the match is certain (``compare_album``). It waits,
    and so does a song's, where the page prints a name in capitals, where a Russian title has a capital the tag does not,
    where a version could not be kept, and where an edition's words would enter an album's title. So does an album's title from a
    page with more tracks than the files (``lists_more``): a song of an album may be all there is. The edition a
    title leaves for the edition tag (``edition_rows``) is one change with it; one that cannot be cut out of its phrase waits."""
    rows = []
    for row in compared["rows"]:
        if row["kind"] in _NOT_THE_PAGES:
            rows.append(row)
        elif decided_by != BY_APP or row["field"] == "track_number":
            change = (row["field"], row["disc_number"], row["track_number"], row["current_value"], row["proposed_value"])
            if not row.get("kept") and change not in approved and (row := as_far_as_it_goes(row, page or {})) is None:
                continue
            waits = whole or row["field"] in _PLACE or row["kind"] in _ANOTHER_ARTIST or _is_doubtful(row) \
                or row["field"] == "album" and bool((page or {}).get("lists_more"))
            rows.append({**row, "mode": "review"} if waits else row)
    rows = _with_its_title(rows, compared["rows"])
    return {**compared, "rows": rows,
            "review_whole": (whole or compared["review_whole"]) and any(row["mode"] == "review" for row in rows)}
