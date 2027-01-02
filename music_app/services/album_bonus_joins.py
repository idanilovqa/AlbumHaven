"""The bonus-only join (MusicBrainz Delivery 2, album grouping): an album holding only bonus songs of another
local album is that album's, without moving a file.

``bonus_join_decisions`` decides it in the MusicBrainz matcher's job for one artist, from the albums, their
results and the releases the job read. For an album B and another album M of the artist in B's release group,
whatever their sizes:

- B and M are both matched to a certain edition (state ``release``); otherwise B stays apart
  (``uncertain_match``): an ambiguous edition or a match by titles only never joins.
- No song of B is one of M's recordings: the same title within SAME_RECORDING_SECONDS, or the same recording
  of the edition (``songs_overlap``). Another version of a song under the same title is a bonus only when the
  edition lists both.
- B's own track numbers say what it is (``_numbering``): all after M's last number, loose bonus tracks of M; from
  1 to its last song on one disc, a bonus disc of M. Anything else is not guessed (``bonus_numbers_unclear``).
- An edition, B's or M's, that pairs every song of B and every song of M but at most one, each with a track of
  its own, confirms the join and gives the songs' places (``bonus_places``); M holds its earlier places. An
  edition that holds B's songs and some of M's but lacks two or more denies it (``not_on_one_edition``).
- Without an edition of both, numbers after M's last join by themselves. Numbers from 1 say nothing alone, as
  every album has them: B's title or edition tag must call it a bonus (``_BONUS_NAME``), and M's must not; or B
  has a name of its own (``own_disc_name``) and is plainly M's disc (``_plain_disc``): every song of B lies in a
  folder inside M's album folder, B's title gives it a later disc number of M's title ("Glasswork - CD2 - Live"),
  or an edition of B or M, named as M is, has a later disc of B's name and number of songs.
- Two albums the matcher holds for two discs of one release are its main discs (``main_disc``) unless the
  edition or B's name calls the later one a bonus or B is plainly M's disc with a name of its own.
- Full discs of one release are one album (``_full_disc_sets``): every album the matcher holds for a disc of the
  release is that whole disc in its order, no two of them are one disc, and their titles name one album: the same
  name before a disc's number; or the album of the earliest disc begins with the release's title, and each later
  one does too or has a name of its own that numbers no disc of another album ("Live In Marrow", not "Marrow CD2").
  Each later disc joins the album of the earliest, as the release's disc it is. Albums under different names are
  one by the release's title only when the earliest is the release's disc 1. A set that is less than that stays as
  above; so do the albums of a box, which is titled as none of them. While the user holds a disc of the set
  apart, no other disc of it is joined anew; a disc already joined stays (decided where the decisions are stored,
  which knows the user's records).
- The volumes of a box are albums of their own (``box_volumes``): albums held for discs of one release, at least
  two of them titled as the release, then a volume's number, then a name of their own ("Cellar Tapes Volume 2:
  Night Rooms", "Cellar Tapes II: Night Rooms"). None joins another. Each keeps the release and its disc on its
  decision, so the box's albums can be found together.
- The disc number in a title or folder ("CD2") puts the discs in order: a disc is never the bonus of a later one.
- A copy of a song of M in another folder counts as that song: it neither hides M's folder nor lacks in an edition.
- Exactly one M fits (``several_mains`` otherwise), an M that is itself another album's bonus not counted.

Each B that joins, or that has a larger album in its group, gets one decision: ``joined`` (with M and the edition
if one confirms it) or ``apart`` (with the reason). The decision is stored (library.album_bonus_joins, 0476); the
separation pass applies it. ``bonus_disc`` is the disc a bonus disc is shown as: the number in its own title or
folder, else the edition's own for it, when that comes after M's discs; else the next after them. Without it the songs are loose bonus tracks.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from decimal import Decimal

from music_app.services.album_local_membership import DISC_FOLDER
from music_app.services.disc_album_title import is_disc_label
from music_app.services.musicbrainz_evidence import fold
from music_app.services.musicbrainz_track_order import pair_tracks, same_track_title

# A song of the bonus album this close to a main song of the same title is that recording again.
SAME_RECORDING_SECONDS = 2.0


def joined_disc_titles_sql(decisions: str = "library.local_album_musicbrainz_releases") -> str:
    """What MusicBrainz calls a joined disc (``joins``), read once for the join as ``medium``: ``title``, the disc's on
    the join's edition, else on the release its own album is matched to (one joined by its name has no edition); and
    ``before``, the titles of the edition's discs before it, in order. ``decisions`` holds the bonus albums' matches."""
    return f"""left join lateral (
          select coalesce(
                   max(edition_disc.title) filter (where edition_disc.place = joins.bonus_disc),
                   (select nullif(btrim(own_name.item ->> 'name'), '')
                    from {decisions} own
                    cross join lateral jsonb_array_elements(own.disc_names) as own_name(item)
                    where own.library_id = joins.library_id and own.album_key = joins.bonus_album_key
                      and own.state = 'release' and own_name.item ->> 'position' = own.disc_position::text
                    limit 1)) as title,
                 jsonb_agg(edition_disc.title order by edition_disc.place)
                   filter (where edition_disc.place < joins.bonus_disc) as before
          from (
            select nullif(btrim(media.item ->> 'title'), '') as title, (media.item ->> 'position')::integer as place
            from integration.musicbrainz_releases edition
            cross join lateral jsonb_array_elements(edition.media) as media(item)
            where edition.mbid = joins.release_mbid
              and joins.bonus_places @> jsonb_build_array(jsonb_build_object('disc', joins.bonus_disc))
          ) edition_disc
        ) medium on true"""


def disc_of_release_sql() -> str:
    """Whether the joined songs of a join (``joins``) are a whole disc of a release of several discs, by keyed reads:
    of the release and disc their stored places name, which outlast their own album's row; else (a join decided apart
    keeps no places, one by its name has none) of the disc their own album is matched to."""
    return """coalesce((
          select jsonb_array_length(edition.media) > 1 and cardinality(joins.bonus_track_ids) = (
                   select jsonb_array_length(media.item -> 'tracks')
                   from jsonb_array_elements(edition.media) as media(item)
                   where media.item ->> 'position' = joined_disc.position limit 1)
          from (
            select joins.release_mbid as mbid, min(place.item ->> 'disc') as position
            from jsonb_array_elements(joins.bonus_places) as place(item)
            where joins.bonus_disc is not null
            having count(distinct place.item ->> 'disc') = 1
            union all
            select own.release_mbid, own.disc_position::text
            from library.local_album_musicbrainz_releases own
            where joins.bonus_places is null and own.library_id = joins.library_id
              and own.album_key = joins.bonus_album_key and own.state = 'release'
          ) joined_disc
          join integration.musicbrainz_releases edition on edition.mbid = joined_disc.mbid), false)"""


def is_full_disc(disc_of_release: object, title: object, edition: object) -> bool:
    """Whether a join is of a full disc of the album's release (``disc_of_release_sql``), which Log History calls a
    disc. One whose title or edition tag calls it a bonus is the album's bonus songs, whatever disc it is."""
    return bool(disc_of_release) and not _named_bonus({"title": title, "edition": edition})


# An album title, edition tag or disc title that calls its songs a bonus.
_BONUS_NAME = re.compile(r"\b(?:bonus|extras?)\b", re.IGNORECASE)
# The bonus words a disc's own name carries in brackets: "Lantern Sessions (Bonus Disc)".
_BONUS_NOTE = re.compile(r"\s*[\[(][^\])]*\b(?:bonus|extras?)\b[^\])]*[\])]", re.IGNORECASE)
# A disc's number in an album's title or folder, and what a name is written between.
_DISC_NUMBER = re.compile(r"(?<![A-Za-z0-9])(?:cd|disc|disk)\s*[-_.]?\s*(\d{1,2})(?![A-Za-z0-9])", re.IGNORECASE)
_BRACKETED = re.compile(r"[\[(][^\])]*[\])]")
_AROUND = " -–—:.,;()[]"
# How many songs of the main album its edition may lack.
_MAIN_SONGS_UNLISTED = 1


def bonus_join_decisions(albums: list[Mapping[str, object]], results: list[Mapping[str, object]],
                         releases: Mapping[str, Mapping[str, object]]) -> list[dict[str, object]]:
    """One decision per album that has a larger album of the artist in its release group (see the module)."""
    grouped = [(album, result) for album, result in zip(albums, results)
               if result.get("release_group_mbid") and album.get("tracks")]
    fits: dict[int, dict[int, dict[str, object]]] = {}
    reasons: dict[int, list[str]] = {}
    discs, volumes = _full_disc_sets(grouped, releases)
    for index, (bonus, bonus_result) in enumerate(grouped):
        fits[index], reasons[index] = {}, []
        if index in volumes:
            continue
        if index in discs:
            fits[index][discs[index][0]] = discs[index][1]
            continue
        for other, (main, main_result) in enumerate(grouped):
            if other == index or main_result["release_group_mbid"] != bonus_result["release_group_mbid"]:
                continue
            if bonus_result.get("state") != "release" or main_result.get("state") != "release":
                reason, fit = "uncertain_match", None
            else:
                reason, fit = _fit((main, main_result), (bonus, bonus_result), releases)
            if fit is not None:
                fits[index][other] = fit
            elif len(main["tracks"]) > len(bonus["tracks"]):
                reasons[index].append(reason)
    joined = {}
    for index, found in fits.items():
        # A bonus album numbered on from another bonus album is the main album's too.
        mains = [other for other in found if not fits[other]]
        if len(mains) == 1:
            joined[index] = mains[0]
        elif found:
            reasons[index] = ["several_mains"]
    decisions = []
    for index, (bonus, _result) in enumerate(grouped):
        if index in volumes:
            decisions.append({**_apart(bonus, "box_volumes"), **volumes[index]})
        elif index in joined:
            decisions.append({"bonus_album_id": bonus.get("id"), "main_album_id": grouped[joined[index]][0].get("id"),
                              "state": "joined", "reason": None, **fits[index][joined[index]]})
        elif reasons[index] and index not in joined.values():
            decisions.append(_apart(bonus, next(
                (reason for reason in _REASONS if reason in reasons[index]), "not_on_one_edition")))
    return decisions


def _full_disc_sets(grouped: list[tuple[Mapping[str, object], Mapping[str, object]]],
                    releases: Mapping[str, Mapping[str, object]],
                    ) -> tuple[dict[int, tuple[int, dict[str, object]]], dict[int, dict[str, object]]]:
    """The later discs of each release whose local albums are full discs of it: each album's index with the index
    of the album of the release's earliest disc among them and the join (the release, the songs' places, the disc).
    A release is left out when an album holds several of its discs already (folders named after their discs are one
    album from the scan on), when one of the albums the matcher holds for a disc of it is not that whole disc in its
    order, when two of them are the same disc, when there is only one, or when their titles name different albums
    (a box of albums; titled by the release, they name one only from its disc 1 on).
    Beside them, the volumes of a box (``_box_volumes``): each album's index with the release and the disc it is."""
    held: dict[str, list[tuple[int, int, list[tuple[int, int]] | None]]] = {}
    several: set[str] = set()
    for index, (album, result) in enumerate(grouped):
        release = releases.get(str(result.get("release_mbid") or ""))
        if result.get("state") != "release" or not release:
            continue
        if not result.get("disc_position"):
            several.add(str(release.get("id")))
        elif result.get("diagnostic") != "bonus_disc_of_local_album":
            position = int(result["disc_position"])
            held.setdefault(str(release.get("id")), []).append(
                (position, index, _whole_disc(list(album["tracks"]), release, position)))
    sets, volumes = {}, {}
    for mbid, albums in held.items():
        positions = [position for position, _index, _places in albums]
        by_disc = [index for _position, index, _places in sorted(albums, key=lambda held: held[0])]
        if mbid in several or len(albums) < 2 or len(set(positions)) < len(positions):
            continue
        titles = [grouped[index][0].get("title") for index in by_disc]
        if _box_volumes(titles, releases[mbid].get("title")):
            volumes.update({index: {"release_mbid": mbid, "bonus_disc": position}
                            for position, index, _places in albums})
            continue
        if any(places is None for *_album, places in albums) \
                or not _titles_name_one_album(titles, releases[mbid].get("title"), from_first=min(positions) == 1):
            continue
        main = by_disc[0]
        sets.update({index: (main, {"release_mbid": mbid, "bonus_places": places, "bonus_disc": position,
                                    "whole_disc": True})
                     for position, index, places in albums if index != main})
    return sets, volumes


# What follows a box's title in the title of one of its volumes: the volume's number, then its own name. A number
# without "Volume" before it is one only before a dash, colon or full stop: "Cellar Tapes I Kept" numbers nothing.
_NUMBER = r"(?P<number>\d{1,3}|(?=[ivx])x{0,3}(?:ix|iv|v?i{0,3}))\b"
_VOLUME = re.compile(rf"[\s\-–—:.,]*(?:(?:vol(?:ume)?|part|pt|book|chapter|no|number)\b\.?\s*{_NUMBER}[\s\-–—:.,]+"
                     rf"|{_NUMBER.replace('number', 'bare')}\s*[\-–—:.][\s\-–—:.,]*)(?P<name>\S.*)", re.IGNORECASE)


def _box_volumes(titles: list[object], release_title: object) -> bool:
    """Whether the albums held for discs of a release are volumes of a box: at least two of them are titled as the
    release, then a volume's number, then a name of their own, under different numbers. "Cellar Tapes Vol. 2" names
    no album of its own and is a disc of "Cellar Tapes"."""
    release = str(release_title or "").strip()
    if not release:
        return False
    numbers = set()
    for title in titles:
        text = str(title or "").strip()
        if text[:len(release)].casefold() != release.casefold():
            continue
        volume = _VOLUME.fullmatch(text[len(release):])
        if volume and not is_disc_label(volume["name"]) and _BRACKETED.sub("", volume["name"]).strip(_AROUND):
            numbers.add((volume["number"] or volume["bare"]).casefold())
    return len(numbers) > 1


def _titles_name_one_album(titles: list[object], release_title: object, *, from_first: bool) -> bool:
    """Whether the titles of a release's discs, in the discs' order, name one album (see the module). Titled by the
    release, they do only from its disc 1 on (``from_first``): the album of a later disc is not the release."""
    names = {_album_name(title) for title in titles}
    if len(names) == 1 and "" not in names:
        return True
    release, first = fold(release_title), _album_name(titles[0])
    if not release or not from_first:
        return False
    if all(fold(title).startswith(release) for title in titles):
        return True
    # The earliest disc's album is titled as the release, whole words: "Live" is not the album "Livewire".
    if not f"{fold(titles[0])} ".startswith(f"{release} "):
        return False

    def own_name(title: object) -> bool:
        album, number, _name = _titled_disc(title)
        return not number or not album or _album_name(title) == first

    return all(fold(title).startswith(release) or own_name(title) for title in titles[1:])


def _whole_disc(songs: list[Mapping[str, object]], edition: Mapping[str, object],
                position: int) -> list[tuple[int, int]] | None:
    """The songs' places when they are the edition's whole disc ``position`` in its order, by their own track
    numbers; else None."""
    listed = next((len(medium.get("tracks") or []) for medium in edition.get("media") or []
                   if int(medium.get("position") or 1) == position), 0)
    places = _places(songs, edition) if listed and listed == len(songs) else None
    if places is None or any(disc != position for disc, _place in places):
        return None
    numbered = sorted(zip((_whole(song.get("track_number")) or 0 for song in songs),
                          (place for _disc, place in places)))
    return places if [place for _number, place in numbered] == list(range(1, listed + 1)) \
        and len({number for number, _place in numbered}) == listed else None


# The reason stored when an album stays apart from several for different ones: the first of these.
_REASONS = ("several_mains", "songs_overlap", "main_disc", "bonus_numbers_unclear", "not_on_one_edition",
            "uncertain_match")


def _apart(bonus: Mapping[str, object], reason: str) -> dict[str, object]:
    return {"bonus_album_id": bonus.get("id"), "main_album_id": None, "state": "apart", "reason": reason,
            "release_mbid": None, "bonus_places": None, "bonus_disc": None}


def _numbering(main: list[Mapping[str, object]], bonus: list[Mapping[str, object]]) -> str | None:
    """What the bonus files' own track numbers say beside the main album's: "after" (every one past its last
    number, gaps allowed), "from_one" (1 to the last song on one disc), or None: missing, repeated or mixed."""
    numbers = [_whole(song.get("track_number")) for song in bonus]
    main_numbers = [_whole(song.get("track_number")) for song in main]
    if not all(numbers) or len(set(numbers)) < len(numbers):
        return None
    if all(main_numbers) and min(numbers) > max(main_numbers):
        return "after"
    one_disc = len({_whole(song.get("disc_number")) or 1 for song in bonus}) == 1
    return "from_one" if one_disc and max(numbers) == len(numbers) else None


def _named_bonus(album: Mapping[str, object]) -> bool:
    return bool(_BONUS_NAME.search(f"{album.get('title') or ''} {album.get('edition') or ''}"))


def _titled_disc(title: object) -> tuple[str, int | None, str]:
    """What a title says of its disc: the album before the disc's number, the number, and the disc's name after it:
    "Glasswork - CD2 - Live In Marrow". Without a number the whole title is the album's."""
    text = str(title or "")
    number = _DISC_NUMBER.search(text)
    if not number:
        return text.strip(), None, ""
    name = _BRACKETED.sub("", text[number.end():]).strip(_AROUND)
    return (text[:number.start()].strip(_AROUND), int(number.group(1)),
            "" if fold(name) in {"bonus", "extra", "extras"} else name)


def _album_name(title: object) -> str:
    """The album's name in a title, folded: without a disc's number and name and without bracketed words."""
    album, _number, _name = _titled_disc(title)
    return fold(_BRACKETED.sub("", album)) or fold(album)


def discs_of_one_album(title: object, other: object) -> bool:
    """Whether two albums in one folder are discs or editions of one album by their titles: both give the same album,
    or one is titled as a disc ("CD 2 - Live In Marrow"), which is a disc of the album it lies with."""
    name = _album_name(title)
    return bool(name and name == _album_name(other)) or any(_titled_disc(text)[1] for text in (title, other))


def own_disc_name(title: object, main_title: object, edition: object = None) -> str:
    """The name of its own an extra disc's album has: what follows the disc's number in its title, else its title
    without a bracketed "(Bonus Disc)", empty when that is the main album's with or without more ("Glasswork (Deluxe
    Edition)"). An ``edition`` tag is a name only where it is one part of the title: "Ash" of "Ember/Ash"."""
    main = _album_name(main_title)
    album, number, name = _titled_disc(title)
    if not (number and name and (not album or f"{fold(album)} ".startswith(f"{main} "))):
        name = _BONUS_NOTE.sub("", album if number else str(title or "")).strip()
    if name and not (main and f"{fold(name)} ".startswith(f"{main} ")):
        return name
    parts = [fold(part) for part in _BRACKETED.sub("", str(title or "")).split("/")]
    return str(edition).strip() if len(parts) > 1 and fold(edition) and fold(edition) in parts else ""


def joined_disc_name(disc: Mapping[str, object]) -> str:
    """The name of its own a joined disc is headed by (``own_disc_name``), told from its main album's title now and
    from the one it was joined under (``joined_under``): "Ember (Bonus Disc)" gets no name of its own when the album
    is called "Embers" later."""
    now, then = (own_disc_name(disc.get("bonus_title"), title, disc.get("edition"))
                 for title in (disc.get("main_title"), disc.get("joined_under") or disc.get("main_title")))
    return now if then else ""


def proposed_disc_name(disc: Mapping[str, object]) -> str:
    """The name a joined disc's tag is proposed: MusicBrainz' title for it (``disc_title``), unless that only labels
    the disc or the disc is headed by another name of its own."""
    title = str(disc.get("disc_title") or "").strip()
    own = joined_disc_name(disc)
    return "" if not title or is_disc_label(title) or (own and fold(own) != fold(title)) else title


def _disc_number(album: Mapping[str, object]) -> int | None:
    """The disc number in the album's title, else the one its songs' folders all name."""
    number = _titled_disc(album.get("title"))[1]
    if number:
        return number
    found = {_DISC_NUMBER.search(str(song.get("folder") or "").rpartition("/")[2]) for song in album["tracks"]}
    numbers = {int(match.group(1)) if match else None for match in found}
    return numbers.pop() if len(numbers) == 1 else None


def _album_folder(song: Mapping[str, object]) -> str:
    """The song's folder, or the one above it when that is a disc's folder."""
    folder = str(song.get("folder") or "")
    parent, _, name = folder.rpartition("/")
    return parent if DISC_FOLDER.search(name) else folder


def _without_copies(songs: list[Mapping[str, object]]) -> list[tuple[Mapping[str, object], set[str]]]:
    """Each song once, with the album folders that hold it or a copy of it."""
    kept: list[tuple[Mapping[str, object], set[str]]] = []
    several = len({_album_folder(song) for song in songs}) > 1
    for song in songs:
        folder = _album_folder(song)
        folders = next((folders for other, folders in kept if folder not in folders and _same_recording(song, other)),
                       None) if several else None
        if folders is None:
            kept.append((song, {folder}))
        else:
            folders.add(folder)
    return kept


def _inside(main_album: Mapping[str, object], main: list[tuple[Mapping[str, object], set[str]]],
            bonus: list[Mapping[str, object]]) -> bool:
    """Whether every bonus song lies in a folder inside the main album's folder: one that holds every song of it,
    itself or in its disc folders, and is named by the album's title. A folder at the library root is none: it may be
    the artist's, whose name may be the title too."""
    title = _album_name(main_album.get("title"))
    for folder in set.intersection(*(folders for _song, folders in main)):
        parent, _, name = folder.rpartition("/")
        if parent and title and f" {title} " in f" {fold(name)} " and all(
                str(song.get("folder") or "").startswith(f"{folder}/") for song in bonus):
            return True
    return False


def _disc_named(name: str, songs: int, edition: Mapping[str, object]) -> int | None:
    """The edition's one later disc of this name and number of songs."""
    found = [int(medium.get("position") or 1) for medium in edition.get("media") or []
             if fold(name) and fold(medium.get("title")) == fold(name) and len(medium.get("tracks") or []) == songs]
    return found[0] if len(found) == 1 and found[0] > 1 else None


def _plain_disc(main_album: Mapping[str, object], bonus_album: Mapping[str, object], name: str,
                main: list[tuple[Mapping[str, object], set[str]]], editions: list[Mapping[str, object]], *,
                two_discs: bool) -> tuple[bool, int | None]:
    """(whether the album of this ``name`` is plainly the main album's extra disc, its place on an edition). A box is
    named by none of its albums, so its discs' names say nothing; of ``two_discs`` of one release, an edition without
    a title says nothing either."""
    if not name:
        return False, None
    title = _album_name(main_album.get("title"))
    for edition in editions:
        named = fold(edition.get("title"))
        if (f"{named} ".startswith(f"{title} ") if named and title else not two_discs) and (
                disc := _disc_named(name, len(bonus_album["tracks"]), edition)):
            return True, disc
    album, number, after = _titled_disc(bonus_album.get("title"))
    _main_album, main_number, main_after = _titled_disc(main_album.get("title"))
    by_title = bool(album and after and not main_after and (number or 0) > (main_number or 1)
                    and _album_name(bonus_album.get("title")) == title)
    return by_title or _inside(main_album, main, list(bonus_album["tracks"])), None


def _fit(main_side: tuple[Mapping[str, object], Mapping[str, object]],
         bonus_side: tuple[Mapping[str, object], Mapping[str, object]],
         releases: Mapping[str, Mapping[str, object]]) -> tuple[str | None, dict[str, object] | None]:
    """(None, the join's edition, places and disc) when the one album is the other's bonus; else (the reason, None)."""
    (main_album, main_result), (bonus_album, bonus_result) = main_side, bonus_side
    once = _without_copies(list(main_album["tracks"]))
    main, bonus = [song for song, _folders in once], list(bonus_album["tracks"])
    if any(_same_recording(song, other) for song in bonus for other in main):
        return "songs_overlap", None
    numbers = _numbering(main, bonus)
    if numbers is None:
        return "bonus_numbers_unclear", None
    if _numbering(bonus, main) == "after":
        return "not_on_one_edition", None  # The other way round: this album's songs come first.
    number, main_number = _disc_number(bonus_album), _disc_number(main_album)
    if numbers == "from_one" and number and main_number and number < main_number:
        return "main_disc", None
    named = _named_bonus(bonus_album) and not _named_bonus(main_album)
    editions = [edition for result in (bonus_result, main_result)
                if (edition := releases.get(str(result.get("release_mbid") or "")))]
    plain, named_disc = (False, None) if numbers == "after" else _plain_disc(
        main_album, bonus_album, own_disc_name(bonus_album.get("title"), main_album.get("title"),
                                               bonus_album.get("edition")),
        once, editions, two_discs=_two_main_discs(main_result, bonus_result))
    named = named or plain
    denied = None
    for edition in editions:
        bonus_places, main_places = _places(bonus, edition), _places(main, edition, unlisted=len(main) - 1)
        if bonus_places is None or not main_places:
            continue
        recordings = _recordings(edition)
        if set(main_places) & set(bonus_places) or {recordings.get(place) for place in main_places} & {
                recordings.get(place) for place in bonus_places} - {None}:
            denied = "songs_overlap"
        elif len(main) - len(main_places) > _MAIN_SONGS_UNLISTED or (
                numbers == "from_one" and min(bonus_places) < min(main_places)):
            denied = denied or "not_on_one_edition"
        elif numbers == "from_one" and not named and _main_disc(edition, bonus_places, main_result, bonus_result):
            denied = denied or "main_disc"
        else:
            return None, {"release_mbid": str(edition.get("id")), "bonus_places": bonus_places,
                          "bonus_disc": _bonus_disc(main, main_places, bonus_places, number) if numbers == "from_one" else None}
    if denied or not (numbers == "after" or named):
        return denied or ("main_disc" if _two_main_discs(main_result, bonus_result) else "not_on_one_edition"), None
    return None, {"release_mbid": None, "bonus_places": None, "bonus_disc": None if numbers == "after" else
                  _bonus_disc(main, [], [(named_disc, 1)] if named_disc else [], number)}


def _two_main_discs(main_result: Mapping[str, object], bonus_result: Mapping[str, object]) -> bool:
    """Whether the matcher holds both albums for discs of one release, the later one for no bonus disc."""
    return bool(main_result.get("disc_position") and bonus_result.get("disc_position")) \
        and bonus_result.get("diagnostic") != "bonus_disc_of_local_album"


def _main_disc(edition: Mapping[str, object], bonus_places: list[tuple[int, int]],
               main_result: Mapping[str, object], bonus_result: Mapping[str, object]) -> bool:
    """Whether the matcher holds both albums for discs of one release and nothing calls the later one a bonus."""
    if not _two_main_discs(main_result, bonus_result):
        return False
    discs = {disc for disc, _position in bonus_places}
    return not any(_BONUS_NAME.search(str(medium.get("title") or "")) for medium in edition.get("media") or []
                   if int(medium.get("position") or 1) in discs)


def _bonus_disc(main: list[Mapping[str, object]], main_places: list[tuple[int, int]],
                bonus_places: list[tuple[int, int]], number: int | None) -> int:
    """The disc a bonus disc is shown as (see the module); ``number`` is the one its title or folder names."""
    last = max([_whole(song.get("disc_number")) or 1 for song in main] + [disc for disc, _position in main_places])
    if number and number > last:
        return number
    discs = {disc for disc, _position in bonus_places}
    return max(discs) if len(discs) == 1 and max(discs) > last else last + 1


def _same_recording(song: Mapping[str, object], other: Mapping[str, object]) -> bool:
    seconds, others = float(song.get("duration_seconds") or 0), float(other.get("duration_seconds") or 0)
    # Another version is told apart by its length; without lengths, the same title is the same song. The lengths
    # first: they settle nearly every pair without comparing titles.
    return not (seconds and others and abs(seconds - others) > SAME_RECORDING_SECONDS) \
        and same_track_title(song.get("title"), other.get("title"))


def _places(songs: list[Mapping[str, object]], edition: Mapping[str, object], *,
            unlisted: int = 0) -> list[tuple[int, int]] | None:
    """Each song's place on the edition, one track for one song; None unless every song but ``unlisted`` of them
    pairs for certain."""
    paired = pair_tracks([dict(song) for song in songs], dict(edition))
    pairs = paired["pairing"]
    if len(songs) - len(pairs) > unlisted or any(pair["joined"] for pair in pairs) or (
            not unlisted and (paired["unpaired"] or paired["unconfirmed"])):
        return None
    return [(int(pair["release_disc"]), int(pair["release_position"])) for pair in pairs]


def _recordings(edition: Mapping[str, object]) -> dict[tuple[int, int], object]:
    return {(int(medium.get("position") or 1), int(track.get("position") or 0)): track.get("recording_id")
            for medium in edition.get("media") or [] for track in medium.get("tracks") or []}


def add_bonus_joins(albums: list[Mapping[str, object]], outcome: dict[str, object]) -> None:
    """The matcher's outcome for one artist gets ``bonus_joins``: each decision with the bonus songs' track ids
    and the signature (songs_signature) of each side's songs as decided, which the separation pass compares."""
    if outcome.get("classification") != "complete":
        return
    by_id = {album.get("id"): album for album in albums}
    rows = []
    for decision in bonus_join_decisions(albums, list(outcome.get("albums") or []), outcome.get("releases") or {}):
        bonus, main = by_id[decision["bonus_album_id"]], by_id.get(decision["main_album_id"])
        places = decision.pop("bonus_places")
        # The main album's own songs: without those an earlier join put on it.
        aside = {int(track_id) for record in (main or {}).get("bonus_joins") or [] if isinstance(record, Mapping)
                 for track_id in record.get("track_ids") or []}
        rows.append({**decision, "bonus_track_ids": sorted(int(track["id"]) for track in bonus["tracks"]),
                     "bonus_places": places and [{"track_id": int(track["id"]), "disc": disc, "position": position}
                                                 for track, (disc, position) in zip(bonus["tracks"], places)],
                     "bonus_signature": songs_signature(bonus["tracks"]),
                     "main_signature": None if main is None else songs_signature(main["tracks"]),
                     "main_track_ids": None if main is None else sorted(
                         int(track["id"]) for track in main["tracks"] if int(track["id"]) not in aside)})
    outcome["bonus_joins"] = rows


def songs_signature(tracks) -> str:
    """One side's songs as decided: each song's track id, title, disc, number and length (whole milliseconds), in
    one canonical form whatever order or read they come in. No path or folder: a rename or move by the app keeps
    the same songs, and so the decision."""
    def canonical(track) -> str:
        length = track.get("duration_seconds")
        milliseconds = None if length is None else int((Decimal(str(length)) * 1000).to_integral_value())
        return json.dumps([_whole(track.get("id", track.get("track_id"))), str(track.get("title") or ""),
                           _whole(track.get("disc_number")), _whole(track.get("track_number")), milliseconds])

    return hashlib.sha1("\n".join(sorted(map(canonical, tracks))).encode("utf-8")).hexdigest()


def _whole(value: object) -> int | None:
    return None if value is None else int(value)


def set_joined_aside(albums: list[dict[str, object]]) -> dict[object, tuple[list[dict[str, object]], list]]:
    """Each main album's joined bonus songs (its ``bonus_joins`` records), taken out of its tracks so that they
    take no part in choosing its edition; by album id, the songs and the records. ``_put_joined_back``
    (musicbrainz_release_identity) returns them once the edition is chosen. An album left with none of its own
    songs keeps them: no album is matched without tracks, and the pass ends such a join
    (album_bonus_join_apply)."""
    aside = {}
    for album in albums:
        records = [record for record in album.get("bonus_joins") or [] if isinstance(record, Mapping)]
        ids = {int(track_id) for record in records for track_id in record.get("track_ids") or []}
        songs = [track for track in album.get("tracks") or [] if int(track.get("id") or 0) in ids]
        if songs and len(songs) < len(album["tracks"]):
            album["tracks"] = [track for track in album["tracks"] if int(track.get("id") or 0) not in ids]
            aside[album.get("id")] = (songs, records)
    return aside


def joined_leftovers(entries: list[dict[str, object]], songs: list[dict[str, object]], records,
                     release: Mapping[str, object]) -> list[dict[str, object]]:
    """The album's leftover sets with its joined bonus songs as their records name them: the songs its edition
    lacks, each record's, are BONUS FROM ANOTHER EDITION on the record's edition; a song the edition lists, or
    one joined without an edition, is no leftover. A record whose edition does not hold its songs keeps the sets as found.
    A folder can be in several sets; a song is in one, with its place on that set's edition."""
    from music_app.services.musicbrainz_leftovers import edition_set

    left = {int(track_id) for entry in entries for track_id in entry.get("track_ids") or []}
    labelled, taken = [], set()
    for record in records:
        ids = {int(track_id) for track_id in record.get("track_ids") or []}
        if not record.get("release_mbid"):
            taken |= ids  # Joined by its files' numbers or name: the album's bonus songs, on no known edition.
            continue
        lacking = [song for song in songs if int(song["id"]) in (ids & left) - taken]
        found = edition_set(lacking, dict(release), dict(record["edition"])) if lacking and record.get("edition") else None
        if found is not None:
            labelled.append(found)
            taken |= set(found["track_ids"])
    kept = [{**entry, "track_ids": [track_id for track_id in entry["track_ids"] if int(track_id) not in taken],
             **({"edition_tracks": [place for place in entry["edition_tracks"] if int(place["track_id"]) not in taken]}
                if entry.get("edition_tracks") else {})}
            for entry in entries]
    return [entry for entry in kept if entry["track_ids"]] + labelled
