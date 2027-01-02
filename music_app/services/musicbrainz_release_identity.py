"""Local album → MusicBrainz release group and release (Delivery 2).

Each local album of a matched artist is compared with that artist's releases by the same
evidence rules that decide the artist (matcher 5): tracks first (count, titles, lengths),
then the title, never a cleaned-up title alone.

- ``release``: the album certainly is one release (title, track titles and track count
  agree), so its release group, types, genres, media and track credits are known.
- ``release_group``: the title and one or more other signals agree with a release group,
  but no release's tracks prove which one.
- ``unresolved``: kept with a diagnostic saying why.

A local artist with no MusicBrainz identity (a collaboration, a credited performer, "Various
Artists") has each album searched by its title instead; a certain release's artist credit
then names the album's artists (Delivery 2, S2).

Nothing here creates gallery entries or writes media tags: the results enrich local albums
only, and are display data until the library owner approves a correction.
"""
from __future__ import annotations

import logging

import re
from collections import defaultdict
from collections.abc import Iterable
import unicodedata
from datetime import datetime, timedelta, timezone

from music_app.services.album_bonus_discs import find_bonus_disc
from music_app.services.artist_credit_parts import collapsed_credit
from music_app.services.album_copies_wait import CopiesOutOfDate, wait_for_copies
from music_app.services.album_one_copy import COPY_SECONDS, fold_copies, is_whole_album, one_copy
from music_app.services.edition_placement import edition_placement, placement_releases, settled_placement
from music_app.services.edition_title_normalization import compared_title, split_edition
from music_app.services.family import VA_NAMES
from music_app.services.filename_evidence import identify_by_disc_toc, is_placeholder, parse_album_folder
from music_app.services.musicbrainz_album_credit_match import (
    VARIOUS_ARTISTS_MBID, credit_names_artist, is_generic_artist)
from music_app.services.musicbrainz_client import is_video_medium
from music_app.services.musicbrainz_evidence import (
    NUMBERED_TRACKS,
    RELEASE_IN_SEVERAL_FILES,
    another_version,
    edition_held,
    version_kinds,
    GUEST,
    TITLE_RANK,
    part_numbers,
    album_level,
    album_rank,
    fit_rank,
    collaboration_participants,
    fold,
    has_non_latin_letters,
    name_keys,
    same_collaboration,
    title_agreement,
    without_brackets,
    year_of,
)
from music_app.services.musicbrainz_release_candidates import (
    attach as attach_candidates, credit_text, note as note_candidate, noted as candidate_noted)
from music_app.services.musicbrainz_enrichment import (
    _MAX_BROWSE_PAGES,
    _Mirror,
    _ProviderFailure,
    _compare_tracks,
    _Earliness,
    _MEDIAN_ALIKE,
    _better_fitting_group,
    other_recordings,
    _date_order,
    _length_fit,
    _fetch_tracks,
    _gather_album_evidence,
    _match_box_set_discs,
    _match_by_track_titles,
    _match_release_titles,
    _match_tracks_alone,
    retry_delay,
)
from music_app.services.musicbrainz_discogs_fallback import search_certain_release
from music_app.services.musicbrainz_leftovers import (
    MAX_CANDIDATES,
    MAX_SEARCHES,
    album_leftovers,
    on_discogs_release,
    release_holds,
)
from music_app.services.musicbrainz_track_order import (
    exchanged_songs,
    file_runs,
    lengths_agree_in_place,
    on_release_discs,
    pair_copies,
    pair_tracks,
    release_signals,
    same_track_title,
    same_recordings,
    same_tracklist,
    track_length_agrees,
)
from music_app.services.musicbrainz_original_year import new_recording_years
from music_app.services.release_versions import (
    is_other_performance, marked_files, names_another_part, names_other_part, same_series, songs_prove_part)
from music_app.services.track_transliteration import needs_transliteration, transliteration_media
from music_app.services.tracklist_sections import (
    discogs_sections,
    local_disc_number,
    local_discs,
    local_medium,
    matchable_tracks,
    musicbrainz_disc_names,
    section_retry_at,
    tag_places,
    untagged_disc,
    wants_discogs_sections,
)

# 2: release groups and releases are looked up with the series they are part of (S6), so
# decisions stored before that are made again. 3: tracklist sub-sections (S8). 4: the edition
# whose track order matches the local files, and the track pairing. 5: a partial or near title
# the per-artist comparisons skipped is compared before its decision; a later pass never gives up
# matching tracks for a near title, nor drops the groups it replaces; and a partial or near
# title decides an album only on two signals (its tracklist need not be one), with matching
# durations when it is only contained in a compilation or soundtrack. 6: an unrelated credit, one
# song or a title naming another version never decides an album; one release group's editions
# put the tag year first; copies of a song and a whole-album file are folded; a trailing format
# word is no title difference. 7: the edition chosen by its track pairing (in place across discs,
# an exact fit before the original year); medleys, a ballet's numbered movements and a few typos
# pair titles; a matching total length counts only where the names do not differ; whole-disc
# images beside their split tracks and pregap tracks are left out, and an album kept as one image
# decides on its title and year; a searched track title drops its own leading track number; an
# artist whose name holds the local one whole (a mistaken local credit) decides on strong tracks.
# 8: an edition whose tracks pair in order with more files decides when the extras are bonus
# material (after its last track, beside a track at its place, or named as another version), and
# with fewer, from three files in order, as a partial copy; every edition of the group is compared
# for either, the closest count first. Every same-titled group of the artist is compared, the one
# of the album's year first; and an artist whose name the local one holds whole decides as the
# reverse (a name holding the local one) does, on every kind of track evidence. An album titled as
# the group whose every length agrees in place with a release of its count, from three tracks, is
# that release (lengths proven) unless another release of the group fits them under other titles.
# 9: a file tagged with its flagged folder album's title as artist is decided, even for one song,
# when MusicBrainz credits that album's artist with every song and length (G-ROW-20).
# 10: a group found by a release's own title is dated by the group's first release, not the
# reissue's; every edition of each same-titled group compared is searched, the album's own among
# them when another group ranked higher; and a standalone release fitting only by its lengths
# leaves a disc whose titles agree as well.
# 11: an edition whose tracks pair in order with one file per disc and track place decides however
# many more files share those places (their extras); in an edition with extras or a part of one, one
# track titled otherwise whose length fits its place pairs beside at least three title-paired tracks
# (its title is then a correction, "renamed_track"); albums the release searches leave without the
# artist's release are searched in the release-group index by title and artist name, a group
# deciding only through its tracks; and a credit leading with the artist's name or led by it is the
# same act, deciding as the artist's own does, flagged as credited elsewhere; never Various Artists.
# 12: track titles agree by their numbers (roman, digits, words), a short title a letter off with its
# length, a suite's shared head and movement numbers aside, and one title inside the other with its
# length; a long title track is a song unless it lasts the other songs' total; a file of no length is
# no song; a bonus track's length may drift; a symbols-only title agrees by its symbols and one word by
# itself beside edition words; the artist's own release under a typo or partial title counts when no
# release has the title; a release credited to the artist's band or member ("related_artist") or a
# compilation listing it among its track artists ("track_artist") is the artist's; another artist's
# release decides on the same recordings written another way; editions and same-titled groups fitting alike
# are told apart by their lengths, the original year and the earliest release, never by the tag's year;
# an album tagged Various Artists compares
# every release titled like it, whoever is credited; and a certain release without agreeing lengths
# gives way to the next whose lengths agree.
# 13: a release most songs' lengths fit nowhere is refused; the one song of a release may be 15 s longer or
# shorter, in any year.
# 14: an instrumental song, disc or release never matches the vocal one, and an album titled as a numbered part
# only a release that names the part (release_versions.py), and the edition of an album's tag counts where its title
# names none; 0493 and 0760 queue the certain decisions these can change.
# 15: an album titled as a numbered part keeps a release that names no part, where the songs and their lengths agree
# (or the songs alone where MusicBrainz has no length and the artist no other release of them); the year of an edition
# ("2005 remaster") refuses no release of another year; a release's note marks only the disc it speaks of instrumental.
# 16: certain all the same (``certainty_marker``): a release of another artist's credit (not of titles headed by
# their work, "headed_works": composer against performers), a renamed track or lengths
# at another speed where the songs, their count and their lengths agree; an edition with bonus files beside its own
# tracks; an incomplete copy whose track numbers skip where the missing tracks sit ("numbered_gaps"). Lengths in one
# proportion (0.90 to 1.10, four songs in five within 1.5 %) or all off one way by up to 15 s agree, title for title.
# 17: the main album's discs are read from the release group's editions (``edition_main_discs``): a later disc is a
# bonus disc only when the discs before it hold every song of the standard edition and it holds none of them.
# 18: lengths in place prove a release under other titles with a few of them off or a near album title; a small edition
# an album opens with is its closest; the same songs in another order are the same track list; songs titled as the
# release at their own places are those songs, though a length fits another better.
# Also 18: another credit is settled once per decision (``_settle_credits``): a connected artist's is no doubt, an
# unconnected one's needs the whole track list. Only a decision with another credit can change by it.
# 19: songs whose titles name each other's songs at places their lengths fit are an order change, kept whole; under five
# songs, another title with an unsettled credit is no certain match; an album whose numbers start again pairs each file
# with the disc that lists it; a group first released in the album's own year is compared with its siblings; and a song
# without tags is read by its file's and folder's names. 0967 queues exactly the albums these can change.
# 20: an album title with umlauts is also the one that spells them out ("oe" for "ö"). 0993 queues the undecided
# albums titled either way.
# 21: a later disc of the matched edition is a bonus disc by its songs only when the discs before it hold all of the
# standard edition's songs (``edition_main_discs``).
# 22: whole discs of one release are one album also when the album of the earliest disc is titled as the release and a
# later one by its disc's own name (album_bonus_joins); 0997 queues the albums held for discs of one release.
# 23: whole discs of one release join only the album of the release's disc 1, and the volumes of a box, each titled
# as the box with its own number and name, are albums of their own (album_bonus_joins, ``box_volumes``).
# tests/py/test_musicbrainz_matcher_version.py pins the rules to this version.
# A bump adds its version here with what its sweep re-checks: "all" every automatic decision,
# "uncertain" every one except a certain release whose tracks pair in the release's order, "parts" those without a
# release of albums whose title or edition names a number (``PART_IN_TITLE``), and the releases of a group with one
# whose title or note says "instrumental", "discs" the releases of albums
# of several discs, "named" none by itself: the version's migration names and queues its albums.
# A decision of a version before the last "all" one is always re-checked.
RELEASE_MATCHER_SCOPES = {7: "all", 8: "uncertain", 9: "uncertain", 10: "uncertain", 11: "uncertain", 12: "all",
                          13: "all", 14: "uncertain", 15: "parts", 16: "uncertain", 17: "discs", 18: "uncertain",
                          19: "named", 20: "named", 21: "discs", 22: "named", 23: "named"}
RELEASE_MATCHER_VERSION = max(RELEASE_MATCHER_SCOPES)
# The reason of a job that asks MusicBrainz nothing: the releases stored for its albums say whose they are (0967).
CERTAIN_ALBUM_ARTIST = "certain_album_artist"
# Per artist group: the shared browses plus, per album, its tracklists and the lookups of
# the chosen release group and release.
_BASE_REQUESTS = 40
_REQUESTS_PER_ALBUM = 10
_MAX_REQUESTS = 800
_CERTAIN_SIGNALS = frozenset({"track_list", "track_count"})
# An edition whose tracks pair in order with the files, of another count: certain all the same.
EDITION_IN_ORDER_SIGNALS = frozenset({"incomplete", "bonus_extras"})
# The evidence classes short of certain that a decision keeps as its marker (0417), by tier.
_CAUTIOUS_EVIDENCE = frozenset({"incomplete", "partial_copy", "bonus_extras", "lengths_proven", "renamed_track",
                                "speed_shifted", "closest_edition", "one_song_length_unknown"})
_OWNER_CHECK_EVIDENCE = frozenset({"artist_differs"})
# The songs, their count and their lengths all agree: the release, whoever is credited, whatever one title reads
# and at whatever speed (matcher 16). Lengths and count carry it: titles alone never do.
_WHOLE_TRACKLIST = frozenset({"track_list", "track_count", "durations"})
_CERTAIN_WITH_WHOLE_TRACKLIST = frozenset({"artist_differs", "renamed_track", "speed_shifted"})
# Under another title and another credit, fewer songs than this without the year prove no release by themselves: it
# waits for approval ("few_songs", matcher 19).
_SONGS_ALONE = 5
# What keeps another credit in doubt on a whole track list: titles headed by their work, no proof beside it
# (``_settle_credits``), or too few songs under another title (_SONGS_ALONE).
_CREDIT_IN_DOUBT = frozenset({"headed_works", "credit_unproven", "few_songs"})
# What settles another credit whatever the songs' lengths say: the same act or a connected artist, or a tag that names
# no artist (``_settle_credits``).
_CREDIT_SETTLED = frozenset({"related_artist", "linked_artist", "track_artist", "no_artist_named"})


def certainty_marker(state: object, signals) -> tuple[str | None, list[str] | None]:
    """A decided album's tier and the evidence classes that fell short: "owner_check" for a release
    of another artist's credit, "cautious" for an edition of another count; (None, None) when certain
    or undecided. Matcher 16: on a whole agreeing track list another credit (but for ``_CREDIT_IN_DOUBT``), a
    renamed track and another speed do not fall short; an edition's bonus files do only beside a renamed
    track; an incomplete copy does not where its track numbers skip the missing tracks. A connected artist's credit
    (``_CREDIT_SETTLED``) never falls short. A title the tag cut off (``title_cut_off``) is the release's whatever song
    is missing, while songs, count and lengths agree."""
    if state not in {"release", "release_group"}:
        return None, None
    found = set(signals or ())
    short = found & (_CAUTIOUS_EVIDENCE | _OWNER_CHECK_EVIDENCE)
    if state == "release":
        if _WHOLE_TRACKLIST <= found:
            short -= _CERTAIN_WITH_WHOLE_TRACKLIST - ({"artist_differs"} if found & _CREDIT_IN_DOUBT else set())
        if found & _CREDIT_SETTLED:
            short -= {"artist_differs"}
        if "renamed_track" not in found:
            short -= {"bonus_extras"}
        if "numbered_gaps" in found or (_WHOLE_TRACKLIST | {"title_cut_off"}) <= found:
            short -= {"incomplete"}
    evidence = sorted(short)
    if not evidence:
        return None, None
    return ("owner_check" if _OWNER_CHECK_EVIDENCE & set(evidence) else "cautious"), evidence
# Among editions that fit and agree equally, the earliest (the original edition) wins; off, the
# release first chosen does. Its own step so that it can be dropped without touching the others.
EARLIEST_EDITION_STEP = True
# Release searches for an album of an artist without an identity, in the artist matcher's
# order: (with the local name as the credited name, as a phrase); then the closest releases.
# (credit name: by the credited artist's own name, as the credit prints it, or none; title as a phrase
# or as words; the name's words with typos allowed), in order until one finds this artist's release.
_CREDIT_SEARCHES = (("own", True, False), ("own", False, False), ("printed", True, False), ("printed", True, True),
                    ("count", True, False), (None, True, False), (None, False, False))
_MAX_CREDIT_RELEASES = 3
# Of the releases with exactly the album's track count, more are compared.
_MAX_SAME_COUNT_RELEASES = 6
_SERIES_SIZED_PER_JOB = 10

DIAGNOSTICS = {
    "no_title_match": "No release of this artist on MusicBrainz has this album's title.",
    "tracks_differ": "A release with this title exists, but its tracks differ from this album's.",
    "title_only": "Only the title agrees; the year, track count and tracks do not confirm it.",
    "artist_differs": "A release with this title exists, but MusicBrainz credits it to another artist.",
    "budget_exhausted": "MusicBrainz was not asked about this album yet; it is retried on the next sync.",
    "duplicate": "A copy of tracks in another local album, which holds the release.",
    "musicbrainz_tracklist_malformed": "MusicBrainz lists a heading as a track of this release; Discogs is asked.",
    # A release decision's own diagnostic (0439): the album is a bonus disc of another local album's edition.
    "bonus_disc_of_local_album": "A bonus disc of another local album's edition.",
    # 0442: with disc_position, the box position of the album's first local disc.
    "boxset_part_of_local_albums": "Some discs of a box set whose other discs are other local albums.",
}


def resolve_album_releases(context: dict[str, object], *, client) -> dict[str, object]:
    """Decide the release of each album in ``context['albums']`` for one MusicBrainz artist
    (``artist_mbid``, ``canonical_name``), named locally ``local_name``; without an
    ``artist_mbid``, by each album's release credits."""
    albums = [dict(album) for album in context.get("albums") or [] if isinstance(album, dict) and album.get("title")]
    # A stray copy of another local album's tracks (``stray_duplicate_of``) decides no release
    # of its own: Tag warnings shows it as a duplicate. Nothing is asked for it.
    copies = [_unresolved(album, "duplicate") for album in albums if album.get("duplicate_of")]
    # Compared under the title and the edition of its tags, whichever of the two names the edition or the version.
    albums = [{**album, "title": compared_title(album["title"], album.get("edition"))} for album in albums]
    albums = [{**album, "tracks": marked_files(matchable_tracks(album.get("tracks") or []), album.get("title"))}
              for album in albums if not album.get("duplicate_of")]
    # Where no name says anything, the disc's track lengths may name its tracks (file-name evidence).
    albums = [identify_by_disc_toc(album, client) for album in albums]
    from music_app.services.album_bonus_joins import add_bonus_joins, set_joined_aside

    joined = set_joined_aside(albums)
    if not albums:
        return {"classification": "complete", "albums": copies, "release_groups": {}, "releases": {}}
    budget = min(_MAX_REQUESTS, _BASE_REQUESTS + _REQUESTS_PER_ALBUM * len(albums))
    mirror = _Mirror(client, budget)
    try:
        outcome = _resolve(context, albums, mirror)
        _settle_credits(context, albums, outcome, mirror)
        _mark_cut_off_titles(albums, outcome)
        for result in outcome.get("albums") or []:
            _drop_half_decision(albums, result)
        attach_candidates(mirror, albums, outcome.get("albums") or [],
                          (context.get("canonical_name") or context.get("local_name"))
                          if context.get("artist_mbid") else None)
        local_name = str(context.get("local_name") or "")
        if local_name and outcome.get("classification") == "complete":
            rename = artist_rename(local_name, outcome.get("albums") or [], outcome.get("releases") or {}, mirror,
                                   artist_known=bool(context.get("artist_mbid")))
            if rename is not False:  # False: not known this time (the budget is spent); the stored row stays
                outcome["artist_rename"] = rename
            if rename:
                _accept_renamed(outcome, rename)
    except _ProviderFailure as failure:
        return failure.outcome
    mark_release_parts(outcome.get("albums") or [])
    _put_joined_back(albums, outcome, joined)
    _add_leftovers(context, albums, outcome, client, joined)
    tracks = {album.get("id"): album.get("tracks") or [] for album in albums}
    for result in outcome.get("albums") or []:
        tag_places(tracks.get(result.get("local_album_id")) or [], result)
    add_bonus_joins(albums, outcome)
    outcome["albums"] = [*(outcome.get("albums") or []), *copies]
    return outcome


def _drop_half_decision(albums: list[dict[str, object]], result: dict[str, object]) -> None:
    """An album of two releases (a work in two parts, each sold by itself) has no one release: a less than certain one
    that holds no song of two or more of its discs decides nothing, or its approval would name the album after a part."""
    if result.get("state") != "release" or result.get("disc_position") \
            or certainty_marker(result["state"], result.get("signals"))[0] is None:
        return
    album = next((album for album in albums if album.get("id") == result.get("local_album_id")), {})
    paired = {pair.get("local_track_id") for pair in (result.get("edition") or {}).get("track_pairing") or []}
    without = [disc for disc in local_discs(album.get("tracks") or [])
               if len(disc) > 1 and not paired & {track.get("id") for track in disc}]
    if paired and len(without) > 1:
        refused = _unresolved(album, "tracks_differ")
        result.clear()
        result.update(refused)


class _LeftoverMirror:
    """A per-album budget for the leftover search; an outage leaves the album's sets waiting."""

    def __init__(self, client) -> None:
        # One more request: the album's group editions, for a set found on no other release.
        self._mirror = _Mirror(client, MAX_SEARCHES + MAX_CANDIDATES + 1)

    def call(self, method: str, *args, **kwargs):
        try:
            return self._mirror.call(method, *args, **kwargs)
        except _ProviderFailure:
            self._mirror.remaining = 0
            return None


def _put_joined_back(albums: list[dict[str, object]], outcome: dict[str, object], joined) -> None:
    """A main album's joined bonus songs (set_joined_aside) are its songs again once its edition is chosen; one
    the chosen edition lists takes its place there, so the album's pairing is made with it."""
    by_id = {album.get("id"): album for album in albums}
    releases = outcome.get("releases") or {}
    for result in outcome.get("albums") or []:
        album = by_id.get(result.get("local_album_id"))
        songs, _records = joined.get(result.get("local_album_id"), ([], []))
        if not album or not songs:
            continue
        album["tracks"] = [*(album.get("tracks") or []), *songs]
        release = releases.get(result.get("release_mbid") or "")
        if result.get("state") == "release" and release and not result.get("disc_position") and any(
                release_holds(release, song) for song in songs):
            tracks = [track for disc in local_discs(album["tracks"]) for track in disc]
            result["edition"] = _edition_fields(pair_tracks(tracks, release), tracks, release)


def _add_leftovers(context: dict[str, object], albums: list[dict[str, object]], outcome: dict[str, object],
                   client, joined=None) -> None:
    """Each decided album's songs its release lacks (LOCAL EXTRAS), each song once (a copy of a
    song is never a leftover); an album with no release clears its sets."""
    if outcome.get("classification") != "complete":
        return
    by_id = {album.get("id"): album for album in albums}
    releases = outcome.setdefault("releases", {})
    for result in outcome.get("albums") or []:
        aside = result.pop("editions_aside", None)  # raw files: never stored
        album, release = by_id.get(result.get("local_album_id")), releases.get(result.get("release_mbid") or "")
        if result.get("state") != "release" or not album or not release:
            result["leftovers"] = []
            continue
        artists = [context.get("artist_mbid")] if context.get("artist_mbid") else [
            part.get("artist_mbid") for part in release.get("artist_credit") or []]
        entries = album_leftovers(_without_aside(_one_list(album), aside), release, artists, _LeftoverMirror(client),
                                  found_releases=releases)
        songs, records = (joined or {}).get(album.get("id"), ([], []))
        if songs:
            from music_app.services.album_bonus_joins import joined_leftovers

            entries = joined_leftovers(entries, songs, records, release)
        result["leftovers"] = on_discogs_release(entries, album, album.get("discogs_release"))


def _resolve(context: dict[str, object], albums: list[dict[str, object]], mirror: _Mirror) -> dict[str, object]:
    """Albums are matched by their songs, not their folders: each is compared with its
    copies folded (``_one_list``), and its pairing then names every copy's file again. An album no
    release holds whole, its folders two editions of it (``editions_by_folder``), is its larger edition; the
    other (``editions_aside``) is then matched as a set of its own."""
    folded = [_one_list(album) for album in albums]
    outcome = _resolve_folded(context, folded, mirror)
    split = {}
    for index, (album, result) in enumerate(zip(folded, outcome.get("albums") or [])):
        main, aside = editions_by_folder(album)
        paired = len((result.get("edition") or {}).get("track_pairing") or [])
        if aside and (result.get("state") != "release" or paired < len(album["tracks"])):
            split[index] = main, aside
    if split:
        larger = _resolve_folded(context, [main for main, _aside in split.values()], mirror)
        for (index, (main, aside)), result in zip(split.items(), larger.get("albums") or []):
            if result.get("state") == "release":
                folded[index], outcome["albums"][index] = main, {**result, "editions_aside": aside}
        for kept in ("releases", "release_groups", "group_editions", "discogs_links"):
            if larger.get(kept):
                outcome[kept] = {**(outcome.get(kept) or {}), **larger[kept]}
    for whole, album, result in zip(albums, folded, outcome.get("albums") or []):
        _pair_second_run(album, result, (outcome.get("releases") or {}).get(result.get("release_mbid") or ""))
        pair_copies(album, (result.get("edition") or {}).get("track_pairing"))
        _pair_second_copy(whole, result)
    return outcome


# What an album compared as one disc of its release says of the files past that disc.
_ONE_DISC_SIGNALS = frozenset({"superset", "bonus_extras", "incomplete", "partial_copy", "closest_edition"})


def _pair_second_run(album: dict[str, object], result: dict[str, object], release: dict[str, object] | None) -> None:
    """An album without disc tags whose numbers start again, decided with files left over: where the release's
    discs hold every file at its own number (``on_release_discs``), each is that disc's track, not an extra song.
    Its pairing keeps the files' own tag places; nothing is asked."""
    pairing = (result.get("edition") or {}).get("track_pairing")
    tracks = album.get("tracks") or []
    if result.get("state") != "release" or not release or pairing is None or len(pairing) >= len(tracks):
        return
    placed = on_release_discs(tracks, release)
    paired = pair_tracks(placed, release) if placed else None
    by_length = paired["unconfirmed"] if paired else []
    if by_length:
        # A file under another title at its own place, by its length: it pairs, so that it is on its disc as the others
        # are, and the match is less than certain for it ("lengths_proven").
        titles = {(int(medium.get("position") or 1), int(track.get("position") or 0)): track.get("title")
                  for medium in release.get("media") or [] for track in medium.get("tracks") or []}
        paired = pair_tracks([{**track, "title": titles[(track["disc_number"], int(track["track_number"]))]}
                              if index in by_length else track for index, track in enumerate(placed)], release)
    if not paired or paired["quality"] != "order_exact" or paired["unpaired"] or paired["unconfirmed"]:
        return
    result["edition"] = _edition_fields(paired, placed, release)
    result["disc_position"] = None
    whole = len(tracks) == sum(len(medium.get("tracks") or []) for medium in release.get("media") or [])
    result["signals"] = sorted(set(result.get("signals") or ()) - _ONE_DISC_SIGNALS | {"track_list"}
                               | ({"track_count"} if whole else {"incomplete"})
                               | ({"lengths_proven"} if by_length else set()))
    for entry in paired["pairing"] + paired["missing"]:
        if "disc_number" in entry:
            entry["disc_number"] = 1


def _one_list(album: dict[str, object]) -> dict[str, object]:
    """The album's songs from one copy of it: the copies the app has stored for it (each track's ``copy``), when every
    song of the others is one of the kept copy's; otherwise its files are folded where they agree
    (``fold_copies``), as another copy's own songs may make it another edition (``editions_by_folder``)."""
    if any(track.get("copy") is not None for track in album.get("tracks") or []):
        held = one_copy(album, stored=True)
        if held["copies"] and all(is_whole_album(track, album) for track in held["unpaired"]):
            return held
    return fold_copies(album)


def editions_by_folder(album: dict[str, object]) -> tuple[dict[str, object], list[list[dict[str, object]]]]:
    """An album whose folders hold two editions of it: the album of the larger one's files, and each other
    edition's files. Each folder numbers its files from 1, no disc number tells them apart, and at least half
    of the smaller one's songs are in the larger one. Any other album as it is, with none."""
    folders: dict[str, list[dict[str, object]]] = {}
    for track in album.get("tracks") or []:
        folders.setdefault(str(track.get("folder") or ""), []).append(track)
    starting = [name for name, files in folders.items()
                if name and any(int(track.get("track_number") or 0) == 1 for track in files)]
    discs = {frozenset(int(track.get("disc_number") or 0) for track in folders[name]) for name in starting}
    if len(starting) < 2 or len(discs) > 1 or album.get("copies"):
        return album, []
    largest, *others = sorted(starting, key=lambda name: (-len(folders[name]), name))
    aside = [name for name in others if 2 * sum(
        any(same_track_title(track.get("title"), song.get("title")) for song in folders[largest])
        for track in folders[name]) >= len(folders[name])]
    if not aside:
        return album, []
    held = [track for track in album["tracks"] if str(track.get("folder") or "") not in aside]
    return {**album, "tracks": held}, [
        sorted(folders[name], key=lambda track: int(track.get("track_number") or 0)) for name in aside]


def _without_aside(album: dict[str, object], aside: list[list[dict[str, object]]] | None) -> dict[str, object]:
    """The album as its release was compared: a second edition's files set aside, if it was split."""
    apart = {id(track) for songs in aside or () for track in songs}
    return {**album, "tracks": [track for track in album["tracks"] if id(track) not in apart],
            "editions_aside": aside} if aside else album


# From this share of an album's songs held twice being copies, the second set is a copy of the first.
_COPIED_SHARE = 2 / 3


def _pair_second_copy(album: dict[str, object], result: dict[str, object]) -> None:
    """A second copy ``fold_copies`` left as it is for a song or two ripped or spelled differently: once the
    release is decided, each file with the title or the length of the paired file at its place takes that
    song's release track, when enough of the second set's files have both (``_COPIED_SHARE``), or three or more
    have the length, every one of them, whatever their titles add ("01.Glass Harbour (Mira Solane)"). It is no other
    edition of the album then (``editions_aside``)."""
    pairing = (result.get("edition") or {}).get("track_pairing") or []
    tracks = {track["id"]: track for track in album.get("tracks") or [] if track.get("id") is not None}
    named = {entry.get("local_track_id") for entry in pairing}

    def place(track):
        return int(track.get("disc_number") or 1), int(track.get("track_number") or 0)

    songs = {place(tracks[entry["local_track_id"]]): tracks[entry["local_track_id"]]
             for entry in pairing if entry.get("local_track_id") in tracks}
    pairs, both, as_long, held_twice = [], 0, 0, 0
    for track in tracks.values():
        song = songs.get(place(track))
        if track["id"] in named or song is None or not place(track)[1]:
            continue
        titled = same_track_title(track.get("title"), song.get("title")) \
            and part_numbers(str(track.get("title") or "")) == part_numbers(str(song.get("title") or ""))
        timed = abs(float(track.get("duration_seconds") or 0) - float(song.get("duration_seconds") or 0)) <= COPY_SECONDS
        held_twice, both, as_long = held_twice + 1, both + (titled and timed), as_long + timed
        if titled or timed:
            pairs.append((track, song))
    if not pairs or both < _COPIED_SHARE * held_twice and not as_long == held_twice >= 3:
        return
    pair_copies({**album, "copies": pairs}, pairing)
    copied = {track["id"] for track, _song in pairs}
    if result.get("editions_aside"):
        result["editions_aside"] = [left for left in (
            [track for track in files if track.get("id") not in copied] for files in result["editions_aside"]) if left]


def _resolve_folded(context: dict[str, object], albums: list[dict[str, object]], mirror: _Mirror) -> dict[str, object]:
    local_name = str(context.get("local_name") or "").strip()
    if not context.get("artist_mbid"):
        return _resolve_by_credit(albums, local_name, mirror)
    candidate = {"mbid": str(context["artist_mbid"]).lower(), "canonical_name": context.get("canonical_name") or "",
                 "credits": {}, "releases": {}}
    names = tuple(name for name in (local_name, candidate["canonical_name"]) if name)
    _gather_album_evidence(candidate, albums, local_name, mirror, pages=_MAX_BROWSE_PAGES, every_group=True)
    if candidate.get("albums") is None:
        return {"classification": "complete", "albums": [_unresolved(album, "budget_exhausted") for album in albums],
                "release_groups": {}, "releases": {}}
    _match_release_titles(candidate, albums, names, mirror)
    _compare_tracks(candidate, albums, mirror)
    _match_tracks_alone(candidate, albums, mirror)
    _match_box_set_discs(candidate, albums, local_name, mirror)
    _match_by_track_titles(candidate, albums, mirror, names)
    # The artist matcher stops comparing an album once its year and track count agree; a
    # release is certain only on its tracks, so every titled album gets its tracklist.
    for album, evidence in zip(albums, candidate["albums"]):
        if evidence.get("title") and not (evidence.get("remote") or {}).get("tracks") \
                and _fetch_tracks(evidence, album, mirror) is None:
            break

    held: dict[object, list[dict[str, object]]] = {}
    for album, evidence in zip(albums, candidate["albums"]):
        held.setdefault((evidence.get("group") or {}).get("id"), []).append(album)
    for album, evidence, titled in zip(albums, candidate["albums"], candidate["titled"]):
        signals = evidence.get("signals") or set()
        if _CERTAIN_SIGNALS <= signals and "incomplete" not in signals and not evidence.get("disc") \
                and evidence.get("release_id"):
            evidence.update(_better_fitting_group(
                album, evidence, titled, mirror,
                contested=any(other_recordings(album, other) for other in held[evidence["group"]["id"]])) or {})
    for album, evidence, titled in zip(albums, candidate["albums"], candidate["titled"]):
        for group, agreement in [(evidence.get("group"), evidence.get("title")),
                                 *(evidence.get("alternatives") or ()), *titled]:
            note_candidate(mirror, album, group, agreement)
    results = [_decision(album, evidence) for album, evidence in zip(albums, candidate["albums"])]
    releases: dict[str, dict[str, object]] = {}
    # Every album none of the artist's own groups is titled like: the release-group index by title and
    # artist name first (matcher 11), then a few albums a job by the slower credit searches.
    # An album none of the artist's own releases has may be credited to its ensemble ("Ada North
    # Quartet"): searched by its title as an artist without an identity is, a few albums a job.
    # Another artist's release never decides an album of an artist MusicBrainz knows, but for the
    # same act's: a name leading with the local one or led by it, flagged as credited elsewhere.
    releases.update(_search_unmatched_titles(albums, results, local_name, mirror))
    unresolved = [index for index, result in enumerate(results)
                  if result["state"] == "unresolved" and result["diagnostic"] in {"no_title_match", "tracks_differ"}]
    relations: dict[str, set[str]] = {}
    for index in unresolved[:_MAX_CREDIT_SEARCH_ALBUMS]:
        found, release = _credited_release(albums[index], local_name, mirror)
        accepted = credited_elsewhere_accepted(found, release, local_name, candidate["mbid"], mirror, relations)
        if accepted is not None:
            accept_credit(found, *accepted)
            results[index] = found
            releases[release["id"]] = release
    _separate_releases(albums, candidate["albums"], results, local_name, candidate["mbid"], mirror, releases,
                       searches=max(0, _MAX_CREDIT_SEARCH_ALBUMS - len(unresolved)))
    _earlier_partial_copies(albums, candidate["albums"], results)

    def artists_own(release: dict[str, object]) -> bool:
        credit = release.get("artist_credit") or []
        return candidate["mbid"] in {part.get("artist_mbid") for part in credit} \
            or _contained_names_artist(local_name, credit)

    links: dict[int, dict[str, object]] = {}
    _discogs_linked_unresolved(albums, results, releases, links, mirror, credited=artists_own)
    _sample_unresolved(albums, results, releases, mirror, credited=artists_own,
                       unasked=unresolved[_MAX_CREDIT_SEARCH_ALBUMS:])
    for index, (album, result) in enumerate(zip(albums, results)):
        if result.get("disc_position") and result.get("release_group_mbid"):
            standalone = _standalone_release(album, result, names, candidate["mbid"], mirror)
            if standalone:
                results[index], release = standalone
                releases[release["id"]] = release
    return {**_complete(albums, results, mirror, releases, names=names), "discogs_links": links}


# Titles a credit search takes from any artist; a typo or partial title only from the artist's own releases, and
# only when none has one of these.
_SEARCHED_TITLES = ("exact", "fuzzy")
# Unresolved albums of an artist with its own identity searched by title per job (up to six searches each).
_MAX_CREDIT_SEARCH_ALBUMS = 6


def mark_release_parts(results: list[dict[str, object]]) -> None:
    """Albums of one artist each holding part of one release, its discs or runs of one disc at positions no
    other holds, are marked ``release_part_elsewhere`` (matcher 12), so the parts can be shown together.
    Not while an album holds the release whole (its own disc unset, every track paired); overlapping parts
    are copies, no parts."""
    by_release: dict[str, list[tuple[dict[str, object], set[tuple[int, int]]]]] = defaultdict(list)
    for result in results:
        edition = result.get("edition") or {}
        paired = {(int(pair.get("release_disc") or 0), int(pair.get("release_position") or 0))
                  for pair in edition.get("track_pairing") or []}
        if result.get("state") == "release" and result.get("release_mbid") and paired:
            by_release[str(result["release_mbid"])].append((result, paired))
    for parts in by_release.values():
        if len(parts) < 2 or any(result.get("disc_position") is None
                                 and not (result.get("edition") or {}).get("unpaired_release_positions")
                                 for result, _paired in parts):
            continue
        for result, paired in parts:
            if any(other is not result and not paired & held for other, held in parts):
                result["signals"] = sorted(set(result.get("signals") or ()) | {"release_part_elsewhere"})


def accept_credit(found: dict[str, object], accepted: set[str], names: list[dict[str, object]]) -> None:
    """A release accepted as the artist's (``credited_elsewhere_accepted``) is the artist's album, never credited
    elsewhere (matcher 12); ``artist_names`` keeps the names it went by there ({name, kind, mbid}: an alias, the
    band it is a member of, a name containing its own, or the name it was renamed to)."""
    found["signals"] = sorted((set(found["signals"]) - {"artist_differs"}) | accepted)
    found["artist_names"] = names


def _accept_renamed(outcome: dict[str, object], rename: dict[str, object]) -> None:
    """The albums decided to the act an artist is renamed to are the artist's (matcher 12)."""
    names = [{"name": rename["credit_name"], "kind": "renamed", "mbid": rename["artist_mbid"]}]
    releases = outcome.get("releases") or {}
    for result in outcome.get("albums") or []:
        credit = (releases.get(result.get("release_mbid") or "") or {}).get("artist_credit") or []
        if result.get("state") == "release" and [part.get("artist_mbid") for part in credit] == [rename["artist_mbid"]]:
            accept_credit(result, set(), names)


# MusicBrainz's relationships between two artists that make a release of the one the other's: the same act under
# another name (each with the kind ``artist_names`` keeps it as), and other connections.
_SAME_ACT_LINKS = {"member of band": "member_of", "subgroup": "member_of", "is person": "alias", "artist rename": "renamed"}
_CONNECTING_LINKS = frozenset({*_SAME_ACT_LINKS, "collaboration", "founder", "supporting musician",
                               "instrumental supporting musician", "vocal supporting musician"})
# Its relationships of a release, a recording or a work with who made it.
_MAKER_LINKS = frozenset({"composer", "writer", "performer", "vocal", "instrument", "conductor", "performing orchestra"})
# Another artist's release proves itself by its songs from this many.
_SONGS_PROVING_ANOTHER_CREDIT = 4


def _settle_credits(context: dict[str, object], albums: list[dict[str, object]], outcome: dict[str, object],
                    mirror: _Mirror) -> None:
    """Whether another artist's credit leaves a decided release in doubt, settled once and kept in its signals. A tag
    naming no artist has no other (``no_artist_named``). A whole track list agreeing in number, order, titles and
    lengths on four songs or more is proof (``_songs_prove_credit``), as is a folder naming the credited artist. Else an artist MusicBrainz connects with the
    credit counts as the credited one (``_connection``), and an unconnected one's release stays in doubt
    (``credit_unproven``). ``artist_differs`` stays beside each: the release never says who the local artist is."""
    local_name, artist_mbid = (str(context.get(key) or "").strip() for key in ("local_name", "artist_mbid"))
    by_id = {album.get("id"): album for album in albums}
    results = outcome.get("albums") or []
    for index, result in enumerate(results):
        if result.get("state") != "release" or "artist_differs" not in result["signals"]:
            continue
        album = by_id.get(result.get("local_album_id")) or {}
        names: list[dict[str, object]] = []
        if names_no_artist(local_name):
            settled = {"no_artist_named"}
        elif "folder_artist" in result["signals"] or _songs_prove_credit(album, result):
            continue
        else:
            release = (outcome.get("releases") or {}).get(result.get("release_mbid")) or {}
            connection = _connection(local_name, artist_mbid.lower(), release, mirror)
            if connection is None:
                results[index] = _unresolved(album, "budget_exhausted")
                continue
            settled, names = connection
        result["signals"] = sorted({*result["signals"], *settled})
        if names:
            result["artist_names"] = names


def _mark_cut_off_titles(albums: list[dict[str, object]], outcome: dict[str, object]) -> None:
    """Marks each release whose title the album's tag holds only the beginning of (``title_cut_off``)."""
    titles = {album.get("id"): album.get("title") for album in albums}
    for result in outcome.get("albums") or []:
        release = (outcome.get("releases") or {}).get(result.get("release_mbid")) or {}
        if result.get("state") == "release" and cut_off_title(titles.get(result.get("local_album_id")), release.get("title")):
            result["signals"] = sorted({*result["signals"], "title_cut_off"})


# The longest title an ID3v1 tag holds: a title of exactly this length may end where the tag did.
_SHORT_TAG_LENGTH = 30


def cut_off_title(tag: object, released: object) -> bool:
    """Whether a tag is a longer released title broken off: inside a word at the length a short tag ends at, or at an
    ellipsis. A title that is whole by itself ("Harbour" of "Harbour: Live") is another title, never a cut one."""
    text = str(tag or "").strip()
    start = _title_words(text)
    whole = _title_words(released)
    if not start or len(whole) <= len(start) or not whole.startswith(start):
        return False
    return text.endswith(("...", "\u2026")) or (len(text) == _SHORT_TAG_LENGTH and whole[len(start)] != " ")


def _title_words(text: object) -> str:
    return " ".join(re.findall(r"\w+", str(text or "").casefold()))


def _songs_prove_credit(album: dict[str, object], result: dict[str, object]) -> bool:
    """Every song of the album and of the release, four or more, in the same order under the same titles with lengths
    that agree, and no compared release of another artist fitting equally well (``credit_rival``)."""
    edition, signals = result.get("edition") or {}, set(result["signals"])
    paired = len(edition.get("track_pairing") or [])
    return _WHOLE_TRACKLIST <= signals and not signals & {"renamed_track", "headed_works", "credit_rival"} \
        and edition.get("match_quality") == "order_exact" and not edition.get("unpaired_release_positions") \
        and len(album.get("tracks") or ()) == paired >= _SONGS_PROVING_ANOTHER_CREDIT


def _connection(local_name: str, artist_mbid: str, release: dict[str, object], mirror: _Mirror
                ) -> tuple[set[str], list[dict[str, object]]] | None:
    """How MusicBrainz connects the local artist with a release credited to another: the signals, and the names the
    artist went by; ``credit_unproven`` when it does not, None when it was not asked. Read from the release where it
    can be, else asked for: the local artist's links (where MusicBrainz knows it), the credited artist's, then who made
    the release, each only while none before connects them."""
    credit = release.get("artist_credit") or []
    if _contained_names_artist(local_name, credit):
        return {"related_artist"}, _credit_names(credit, "contained")
    local_names = _any_name_keys((local_name, *collaboration_participants(local_name)))

    def is_local(artist: dict[str, object]) -> bool:
        return bool(artist_mbid and str(artist.get("artist_mbid") or artist.get("mbid") or "").lower() == artist_mbid
                    or local_names & _any_name_keys((artist.get("name"), artist.get("artist_name"))))

    if any(is_local(part) for medium in release.get("media") or [] for track in medium.get("tracks") or []
           for part in track.get("artist_credit") or []):
        return {"track_artist"}, []
    credited = [str(part["artist_mbid"]).lower() for part in credit if part.get("artist_mbid")]
    credited_names = _any_name_keys(part.get(key) for part in credit for key in ("name", "artist_name"))
    if artist_mbid:
        links = mirror.call("artist_links", artist_mbid)
        if links is None:
            return None
        if credited_names & _any_name_keys(links.get("aliases") or ()):
            return {"related_artist"}, _credit_names(credit, "alias")
        if found := _linked(links, credit, lambda link: link["mbid"] in credited):
            return found
    if credited and credited[0] != VARIOUS_ARTISTS_MBID:
        links = mirror.call("artist_links", credited[0])
        if links is None:
            return None
        if local_names & _any_name_keys(links.get("aliases") or ()):
            return {"related_artist"}, _credit_names(credit, "alias", {credited[0]})
        if found := _linked(links, credit[:1], is_local):
            return found
    makers = mirror.call("release_people", release.get("id"))
    if makers is None:
        return None
    if any(link["type"] in _MAKER_LINKS and is_local(link) for link in makers.get("related") or []):
        return {"linked_artist"}, []
    return {"credit_unproven"}, []


def _linked(links: dict[str, object], credit: list[dict[str, object]], reaches
            ) -> tuple[set[str], list[dict[str, object]]] | None:
    """The connection an artist's links make with the artist ``reaches`` accepts, the same act's first: the names are
    the linked artists' in the credit, else (the links are the credited artist's own) the credit's."""
    reached = [link for link in links.get("related") or [] if link["type"] in _CONNECTING_LINKS and reaches(link)]
    same = [link for link in reached if link["type"] in _SAME_ACT_LINKS]
    if same:
        kind = _SAME_ACT_LINKS[same[0]["type"]]
        return {"related_artist"}, _credit_names(credit, kind, {link["mbid"] for link in same}) \
            or _credit_names(credit, kind)
    return ({"linked_artist"}, []) if reached else None


def _any_name_keys(names: Iterable[object]) -> set[str]:
    return set().union(*(name_keys(name) for name in names if name))


def _credit_names(credit: list[dict[str, object]], kind: str, mbids: set[str] | None = None) -> list[dict[str, object]]:
    return [{"name": str(part.get("name") or part.get("artist_name") or ""), "kind": kind,
             "mbid": part.get("artist_mbid") or None}
            for part in credit if mbids is None or part.get("artist_mbid") in mbids]


def credited_elsewhere_accepted(found: dict[str, object], release: dict[str, object] | None, local_name: str,
                                artist_mbid: str, mirror: _Mirror, relations: dict[str, dict[str, object]]
                                ) -> tuple[set[str], list[dict[str, object]]] | None:
    """Whether a release a credit search decided for an artist MusicBrainz knows is the artist's: its own credit,
    the same act's name (matcher 11), and (matcher 12) a credit naming the artist's band or member by a
    "member of band" relationship (``related_artist``, the album then credited to it) or an artist connected with it
    otherwise (``linked_artist``), or a compilation listing
    the artist among its track artists (``track_artist``). Returns the signals to add and the names the artist
    went by (``accept_credit``), None when not the artist's. ``relations`` holds each artist's links,
    asked once per job."""
    if not release or found["state"] != "release":
        return None
    credit = release.get("artist_credit") or []
    if "artist_differs" not in found["signals"]:
        return set(), []
    if _contained_names_artist(local_name, credit):
        return set(), _credit_names(credit, "contained")
    if artist_mbid in {part.get("artist_mbid") for medium in release.get("media") or []
                       for track in medium.get("tracks") or [] for part in track.get("artist_credit") or []}:
        return {"track_artist"}, []
    if artist_mbid not in relations:
        relations[artist_mbid] = mirror.call("artist_links", artist_mbid) or {}
    credited = {part.get("artist_mbid") for part in credit}
    return _linked(relations[artist_mbid], credit, lambda link: link["mbid"] in credited)


def _separate_releases(albums: list[dict[str, object]], evidences: list[dict[str, object]],
                       results: list[dict[str, object]], local_name: str, artist_mbid: str, mirror: _Mirror,
                       releases: dict[str, dict[str, object]], *, searches: int) -> None:
    """Matcher 12: an album found only inside a release of twice its songs or more (a box set, an anthology, two
    albums joined in one) is that release's part only while no release of its own fits. The credit searches,
    for ``searches`` such albums a job, look for one by the album's title without brackets; a certain release
    whose credit is the artist's (or the same act's, or its band's) replaces the decision."""
    relations: dict[str, set[str]] = {}
    contained = [index for index, (album, evidence, result) in enumerate(zip(albums, evidences, results))
                 if result["state"] == "release" and "incomplete" in result["signals"]
                 and len((evidence.get("remote") or {}).get("tracks") or []) >= 2 * len(album.get("tracks") or [])]
    for index in contained[:searches]:
        album = albums[index]
        bare = without_brackets(album.get("title")) or album.get("title")
        found, release = _credited_release({**album, "title": bare}, local_name, mirror)
        if found["diagnostic"] == "budget_exhausted":
            break
        if found["state"] != "release" or not _CERTAIN_SIGNALS <= set(found["signals"]) \
                or "incomplete" in found["signals"]:
            continue
        accepted = credited_elsewhere_accepted(found, release, local_name, artist_mbid, mirror, relations)
        if accepted is None:
            continue
        accept_credit(found, *accepted)
        results[index] = {**found, "local_title": album.get("title")}
        releases[release["id"]] = release


def _earlier_partial_copies(albums: list[dict[str, object]], evidences: list[dict[str, object]],
                            results: list[dict[str, object]]) -> None:
    """Matcher 12: an album decided as an incomplete copy of a release another of the artist's albums matches in
    full, whose year is earlier than that release group's first release, is an earlier recording the release
    carries a few songs of (a re-recording's reissue with the original's songs as bonus tracks): left
    unresolved, its tracks differing, rather than called a copy of the later album. So is one sharing enough of
    its songs to name only that album's release group."""
    full = {result[key] for result in results for key in ("release_mbid", "release_group_mbid")
            if result["state"] == "release" and _CERTAIN_SIGNALS <= set(result["signals"])}
    for index, (album, evidence, result) in enumerate(zip(albums, evidences, results)):
        copy = result["state"] == "release" and "incomplete" in result["signals"] and result["release_mbid"] in full
        part = result["state"] == "release_group" and "track_count" not in result["signals"] \
            and result["release_group_mbid"] in full
        if not (copy or part) or (evidence.get("group") or {}).get("id") != result["release_group_mbid"]:
            # Only the group the album's evidence dates: a release a later search decided is another group's.
            continue
        local_year = year_of(album.get("year"))
        first_year = year_of((evidence.get("remote") or {}).get("first_release_date"))
        if local_year and first_year and local_year < first_year:
            results[index] = _unresolved(album, "tracks_differ")


# Standalone release groups a disc decision compares, in MusicBrainz's order.
_MAX_STANDALONE_GROUPS = 3


def _standalone_release(album: dict[str, object], result: dict[str, object], names: tuple[str, ...],
                        artist_mbid: str, mirror: _Mirror) -> tuple[dict[str, object], dict[str, object]] | None:
    """An album decided as one disc of a multi-disc release (a double album of two albums) is that
    disc's own album when MusicBrainz also has it as a release group of its own: one the combined
    group includes, else one a search finds by the album's title. Its release decides the album
    on the usual evidence, but not on its lengths alone against a disc whose titles agree too; its
    credit is the album's, and a credit without the artist is ``artist_differs``. None keeps the
    disc decision."""
    found = mirror.call("release_group_inclusions", result["release_group_mbid"])
    if found is None:
        return None
    groups = [(group["id"], group["title"]) for group in found.get("release_groups") or []]
    if not groups:
        searched = mirror.call("search_releases", album["title"])
        if searched is None:
            return None
        groups = list(dict.fromkeys(
            (release["release_group_id"], release.get("release_group_title") or release["title"])
            for release in searched.get("releases") or []
            if release.get("release_group_id") and release["release_group_id"] != result["release_group_mbid"]))
    count = len(album.get("tracks") or [])
    titled = [(group_id, agreement) for group_id, title in groups
              for agreement in [title_agreement(album["title"], title, names)] if agreement]
    for group_id, agreement in titled[:_MAX_STANDALONE_GROUPS]:
        listed = mirror.call("release_group_tracks", group_id, track_count=count)
        if listed is None:
            return None
        if not listed.get("release_id"):
            continue
        signals = release_signals(album, {"tracks": listed.get("tracks") or []})
        decided = _decision(album, {"title": agreement, "group": {"id": group_id}, "signals": signals,
                                    "level": album_level(agreement, signals), "release_id": listed["release_id"],
                                    "disc": None})
        # Lengths alone never take the album from a disc whose titles agree as well.
        if decided["state"] != "release" or ("lengths_proven" in decided["signals"] and "track_list" in result["signals"]):
            continue
        looked_up = mirror.call("lookup_release_tracklist", listed["release_id"])
        release = (looked_up or {}).get("release")
        if not release:
            return None
        if artist_mbid not in {part.get("artist_mbid") for part in release.get("artist_credit") or []}:
            decided["signals"] = sorted(set(decided["signals"]) | {"artist_differs"})
        return decided, release
    return None


def _complete(albums: list[dict[str, object]], results: list[dict[str, object]], mirror: _Mirror,
              releases: dict[str, dict[str, object]], *, names: tuple[str, ...] = ()) -> dict[str, object]:
    """Each decided album's release group and release data, its main-album end and the
    track artists its tags lost. ``releases`` holds tracklists already fetched; ``names`` are
    the album artist as tagged, then MusicBrainz's own name for it."""
    results[:] = [_unresolved(album, "artist_differs") if _one_song_credited_elsewhere(album, result) else result
                  for album, result in zip(albums, results)]
    release_groups = {}
    for result in results:
        group_id = result.get("release_group_mbid")
        if group_id and group_id not in release_groups:
            found = mirror.call("lookup_release_group", group_id)
            if found and found.get("release_group"):
                release_groups[group_id] = found["release_group"]
        release_id = result.get("release_mbid")
        if release_id and release_id not in releases:
            found = mirror.call("lookup_release_tracklist", release_id)
            if found and found.get("release"):
                releases[release_id] = found["release"]
    for result in results:
        if result.get("release_group_mbid") and result["release_group_mbid"] not in release_groups:
            # Without the group's own data the album is retried rather than half-stored.
            result.update(_unresolved({"id": result["local_album_id"], "title": result["local_title"]},
                                      "budget_exhausted"))
        elif result.get("release_mbid") and result["release_mbid"] not in releases:
            result.update(state="release_group", release_mbid=None)
    # Albums of one release group share its answers: each lookup is asked once per resolve.
    asked: dict[tuple[str, str], object] = {}
    for index, (album, result) in enumerate(zip(albums, results)):
        mirror.asking = index
        release = releases.get(result.get("release_mbid") or "")
        if release and "lengths_proven" in result["signals"] and _rival_by_lengths(album, result, release, mirror, asked):
            result.update(state="release_group", release_mbid=None)
            continue
        group = release_groups.get(result.get("release_group_mbid")) or {}
        closest = None
        if not release and result["state"] == "release_group" \
                and not {"track_list", "lengths_proven"} & set(result["signals"]) \
                and result.get("title_agreement") != "exact" and not result.get("disc_position"):
            # A group only titled near the album, on a count and a total length: its editions must hold the songs.
            listing = _ask_once(asked, mirror, "release_group_editions", result["release_group_mbid"])
            if unlike_every_edition(album, (listing or {}).get("releases") or []):
                result.update(_unresolved(album, "tracks_differ"))
                continue
        if not release and result["state"] == "release_group" and not result.get("disc_position") \
                and ("track_list" in result["signals"]
                     or result.get("title_agreement") == "exact" and "durations" in result["signals"]):
            # No edition of the group is the album's own: the closest one, its differences shown as
            # missing and extra tracks (matcher 12).
            listing = _ask_once(asked, mirror, "release_group_editions", result["release_group_mbid"])
            listed = (listing or {}).get("releases") or []
            closest = closest_edition(album, listed, year_of(group.get("first_release_date")),
                                      reordered="reordered_tracks" in result["signals"],
                                      new_years=new_recording_years(listed, group.get("title")))
            if closest and "track_list" not in result["signals"] and not _opens_with(album, closest):
                closest = None  # On the title, the count and the lengths alone: only an edition held whole.
            if not closest and "track_list" in result["signals"] and "track_count" not in result["signals"] \
                    and unlike_every_edition(album, listed):
                # Other recordings, or remixes of the group's songs: an album MusicBrainz has no release of.
                result.update(_unresolved(album, "tracks_differ"))
                continue
            found = _ask_once(asked, mirror, "lookup_release_tracklist", closest["id"]) if closest else None
            if found and found.get("release"):
                release = releases[closest["id"]] = found["release"]
                result.pop("suggestion", None)
                result.update(state="release", release_mbid=closest["id"],
                              signals=sorted(set(result["signals"]) | {"closest_edition"}))
        if release:
            release = _choose_edition(album, result, release, mirror, releases, asked, names,
                                      original_year=year_of(group.get("first_release_date")), group_title=group.get("title"))
        if result["state"] != "unresolved" and _is_another_version(album, result, release or {}, group):
            # The plain album's group is no more this album than its release is.
            refused = _unresolved(album, "title_only")
            result.clear()
            result.update(refused)
            continue
        if not release:
            continue
        if _is_another_part(album, result, release, group, mirror) or _is_another_version_s_disc(album, result, release, group):
            # The group named like the album stays its group; no release of it is the album.
            grouped = title_agreement(album.get("title"), group.get("title"), names)
            refused = _unresolved(album, "title_only")
            if grouped:
                refused.update(state="release_group", release_group_mbid=result["release_group_mbid"], diagnostic=None,
                               signals=result["signals"], title_agreement=grouped,
                               local_track_count=len(album.get("tracks") or []))
            result.clear()
            result.update(refused)
            continue
        listed = (asked.get(("release_group_editions", result["release_group_mbid"])) or {}).get("releases") or []
        if not result.get("disc_position") and recordings_tied(album, release, listed, group.get("title")):
            # The first version or its new recording, and nothing tells which: no release and no year is shown.
            result.update(state="release_group", release_mbid=None, recordings_tied=True)
            result.pop("edition", None)
            continue
        holds_the_files = result["edition"].pop("holds_the_files", True)
        if closest and result["release_mbid"] == closest["id"] and (
                result["edition"]["no_matching_edition"] or not holds_the_files):
            result["edition"]["no_matching_edition"] = True
        elif closest:
            # The browse held an edition that fits for certain after all, or the closest one holds the
            # files (every one, or all but extras after its own in order) and simply has more tracks:
            # the album's own edition, its other tracks stored as gaps.
            result["signals"] = [signal for signal in result["signals"] if signal != "closest_edition"]
        result["track_artists"] = display_track_artists(album.get("tracks") or [], release,
                                                        pairing=result["edition"]["track_pairing"])
        discs = local_discs(album.get("tracks") or [])
        result["disc_names"] = musicbrainz_disc_names(release)
        original, fewest_discs, editions = None, None, None
        if len(discs) > 1 and not result.get("disc_position"):
            found = _ask_once(asked, mirror, "original_release_id", result["release_group_mbid"])
            fewest_discs = (found or {}).get("fewest_discs")
            original_id = (found or {}).get("release_id")
            if original_id and original_id not in releases:
                looked_up = _ask_once(asked, mirror, "lookup_release_tracklist", original_id)
                if looked_up and looked_up.get("release"):
                    releases[original_id] = looked_up["release"]
            original = releases.get(original_id or "")
            if original:
                result["original_release_mbid"] = original_id
            editions = (_ask_once(asked, mirror, "release_group_editions", result["release_group_mbid"])
                        or {}).get("releases")
        result["main_disc"] = main_disc_count(discs, original=original, matched=release, fewest_discs=fewest_discs,
                                              editions=editions)
    mirror.asking = None
    align_release_parts(albums, results, releases)
    group_editions = {mbid: release_group_edition_rows(found.get("releases") or [],
                                                       (release_groups.get(mbid) or {}).get("title"))
                      for (method, mbid), found in asked.items()
                      if method == "release_group_editions" and found.get("classification") == "complete"}
    # An album left unresolved that is a bonus disc of another local album's edition: that disc, read from the
    # editions just browsed (album grouping decides the move and the label from it).
    for index, hit in bonus_disc_decisions(albums, results, group_editions).items():
        looked_up = _ask_once(asked, mirror, "lookup_release_tracklist", hit["release_mbid"])
        if not (looked_up and looked_up.get("release")):
            continue
        album = albums[index]
        results[index] = {"local_album_id": album.get("id"), "local_title": album.get("title"),
                          "local_year": album.get("year"), "state": "release",
                          "release_group_mbid": hit["release_group_mbid"], "release_mbid": hit["release_mbid"],
                          "disc_position": hit["disc_position"], "signals": ["track_count", "track_list"],
                          "diagnostic": "bonus_disc_of_local_album", "title_agreement": None,
                          "local_track_count": len(album.get("tracks") or [])}
        releases[hit["release_mbid"]] = looked_up["release"]
        release = _choose_edition(album, results[index], looked_up["release"], mirror, releases, asked, names)
        results[index]["track_artists"] = display_track_artists(
            album.get("tracks") or [], release, pairing=results[index]["edition"]["track_pairing"])
        results[index]["disc_names"] = musicbrainz_disc_names(release)
        results[index]["main_disc"] = main_disc_count(local_discs(album.get("tracks") or []), original=None,
                                                      matched=release, fewest_discs=None)
    _place_own_songs(results, asked, group_editions)
    for index, result in enumerate(results):
        # A request the budget refused may have found, or kept, the release: ``settle_waiting`` keeps the stored match.
        if index in mirror.refused or mirror.refused and result["state"] != "release":
            result["unfinished"] = True
    return {"classification": "complete", "albums": results, "release_groups": release_groups, "releases": releases,
            "group_editions": group_editions,
            "group_originals": {mbid: group_original(asked["release_group_editions", mbid].get("releases") or [])
                                for mbid in group_editions}}


def _place_own_songs(results: list[dict[str, object]], asked: dict[tuple[str, str], object],
                     group_editions: dict[str, list[dict[str, object]]]) -> None:
    """Where each album's release has songs of its own (0765), from the group browses just asked for."""
    listed = {mbid: placement_releases(asked["release_group_editions", mbid]["releases"], rows)
              for mbid, rows in group_editions.items() if rows}
    for result in results:
        edition = result.get("edition")
        if result["state"] == "release" and edition and edition["match_quality"] != "ambiguous":
            edition["placement"], edition["own_tracks"] = edition_placement(
                listed.get(result["release_group_mbid"]) or [], release_mbid=result["release_mbid"],
                disc_position=result.get("disc_position"), pairing=edition["track_pairing"])


def _is_another_part(album: dict[str, object], result: dict[str, object], release: dict[str, object],
                     group: dict[str, object], mirror: _Mirror) -> bool:
    """Whether the album's title names a part of a series ("Harbour, Vol. 2") and its chosen release another, or none
    where the songs and their lengths do not both agree (a release without lengths: ``_songs_of_no_other_part``).
    A release naming none is often the part all the same: the number is the tag's own, and stays in the title
    (``album_loses_part``)."""
    disc = result.get("disc_position")
    discs = [medium.get("title") for medium in release.get("media") or []
             if disc in (None, int(medium.get("position") or 0))]
    series = [part for part in release.get("series") or [] if isinstance(part, dict)]
    title, names = album.get("title"), [release.get("title"), release.get("disambiguation"), group.get("title"), *discs]
    if not names_another_part(title, [*names, *(part.get("number") for part in series)],
                              disc=disc, release_title=release.get("title")):
        return False
    # A place in a series of another name ("Tide Archive 41") is no part of the album's.
    return names_other_part(title, [*names, *(f"{part.get('name')} {part.get('number')}" for part in series
                                              if same_series(title, part.get("name")))]) \
        or not songs_prove_part(result["signals"]) \
        and not _songs_of_no_other_part(album, result, release, mirror)


# Release groups of an artist, named by another number or as the release is, whose songs are compared, and how many
# release groups its browse lists at most.
_MAX_OTHER_PARTS = 5
_BROWSED_GROUPS = 500


def _songs_of_no_other_part(album: dict[str, object], result: dict[str, object], release: dict[str, object],
                            mirror: _Mirror) -> bool:
    """Whether a release MusicBrainz has no length of lists every song of the album in place, and no other release of
    its artist does: none of another part, nor of the same name. Unknown (a request refused, too many) is no."""
    disc = result.get("disc_position")

    def lists_the_songs(media: list[dict[str, object]], *, lengths: bool) -> bool:
        listed = [track for medium in media for track in medium.get("tracks") or []]
        return len(listed) == count and _titles_in_place(album, listed) == count \
            and (lengths or not any(track.get("length") for track in listed))

    count, credit = len(album.get("tracks") or []), release.get("artist_credit") or []
    media = [medium for medium in release.get("media") or [] if disc in (None, int(medium.get("position") or 0))]
    if len(credit) != 1 or not credit[0].get("artist_mbid") or not lists_the_songs(media, lengths=False):
        return False
    browse = mirror.call("browse_release_group_titles", credit[0]["artist_mbid"])
    groups = (browse or {}).get("groups")
    if not groups or len(groups) >= _BROWSED_GROUPS:
        return False
    others = [found["id"] for found in groups if found["id"] != result["release_group_mbid"]
              and (names_other_part(album.get("title"), [found["title"]])
                   or fold(found["title"]) == fold(release.get("title")))]
    if len(others) > _MAX_OTHER_PARTS:
        return False
    for group_id in others:
        listing = mirror.call("release_group_editions", group_id)
        if listing is None or any(lists_the_songs(part, lengths=True) for edition in listing.get("releases") or []
                                  for part in ([[medium] for medium in edition.get("media") or []]
                                               + [edition.get("media") or []])):
            return False
    return True


def _is_another_version(album: dict[str, object], result: dict[str, object], release: dict[str, object],
                        group: dict[str, object]) -> bool:
    """Whether an album whole of live, remixed, demo or acoustic versions is decided, without agreeing lengths, to a
    release, or a group with no release known, that is none. Judged by the tracks its songs are paired with: a folder
    of an edition's live bonus songs alone is that edition."""
    if "durations" in result["signals"]:
        return False
    disc = result.get("disc_position")
    media = [medium for medium in release.get("media") or [] if disc in (None, int(medium.get("position") or 0))]
    paired = {(pair.get("release_disc"), pair.get("release_position"))
              for pair in (result.get("edition") or {}).get("track_pairing") or []}
    tracks = [(int(medium.get("position") or 1), track) for medium in media for track in medium.get("tracks") or []]
    return is_other_performance(
        album, [track for position, track in tracks if (position, int(track.get("position") or 0)) in paired]
        or [track for _position, track in tracks],
        release.get("title"), release.get("disambiguation"), group.get("title"), *(group.get("secondary_types") or ()),
        *(medium.get("title") for medium in media))


def _is_another_version_s_disc(album: dict[str, object], result: dict[str, object], release: dict[str, object],
                               group: dict[str, object]) -> bool:
    """Whether a disc decided without agreeing lengths misses the year of the album's title ("Far Shore (2021
    Version)"): the disc of another version lists the same songs."""
    disc = result.get("disc_position")
    return bool(disc) and "durations" not in result["signals"] and _names_another_version(album, {
        **release, "release_group_title": group.get("title"), "disc_title": next((
            medium.get("title") for medium in release.get("media") or [] if medium.get("position") == disc), None)})


def bonus_disc_decisions(albums: list[dict[str, object]], results: list[dict[str, object]],
                         group_editions: dict[str, list[dict[str, object]]]) -> dict[int, dict[str, object]]:
    """Each unresolved album (by index) that is the bonus disc of another album's edition (``find_bonus_disc``):
    the groups are those of the albums decided to a whole release, with their stored editions."""
    groups, seen = [], set()
    for album, result in zip(albums, results):
        group = result.get("release_group_mbid")
        if result["state"] == "release" and not result.get("disc_position") and group in group_editions \
                and group not in seen:
            seen.add(group)
            groups.append({"release_group_mbid": group, "main_album_key": str(album.get("id")),
                           "main_release_mbid": result.get("release_mbid"), "releases": group_editions[group]})
    if not groups:
        return {}
    hits = {}
    for index, (album, result) in enumerate(zip(albums, results)):
        if result["state"] == "unresolved" and result.get("diagnostic") in {"no_title_match", "tracks_differ",
                                                                           "title_only"}:
            hit = find_bonus_disc(album.get("tracks") or [], groups)
            if hit:
                hits[index] = hit
    return hits


def _rival_by_lengths(album: dict[str, object], result: dict[str, object], release: dict[str, object],
                      mirror: _Mirror, asked: dict[tuple[str, str], object]) -> bool:
    """Whether a release decided by its lengths alone is not the only one: another release of its
    group (one browse, shared) fits every length in place under other track titles. An unanswered
    browse proves nothing, so it counts as a rival."""
    listing = _ask_once(asked, mirror, "release_group_editions", result["release_group_mbid"])
    if listing is None:
        return True
    tracks = [track for disc in local_discs(album.get("tracks") or []) for track in disc]

    def listed(candidate: dict[str, object]) -> list[dict[str, object]]:
        return [track for part in candidate.get("media") or [] for track in part.get("tracks") or []]

    own = [track.get("title") for track in listed(release)]
    for edition in listing.get("releases") or []:
        remote = listed(edition)
        other_titles = len(remote) != len(own) or not all(
            same_track_title(title, track.get("title")) for title, track in zip(own, remote))
        if edition["id"] != release["id"] and other_titles \
                and "lengths_proven" in release_signals({"tracks": tracks}, {"tracks": remote}):
            return True
    return False


def _title_fits(album_title: object, edition_title: object) -> bool:
    """Whether an edition's title is in the script of the album's title: a Latin album is
    not shown a Japanese edition's title, nor an album titled in another script a Latin one."""
    return has_non_latin_letters(edition_title) == has_non_latin_letters(album_title)


def _same_text_rank(local: object, remote: object) -> int:
    """3 written alike, 2 alike but for case, 1 alike once folded, else 0."""
    first, second = (unicodedata.normalize("NFKC", str(value or "")).strip() for value in (local, remote))
    if not first or not second:
        return 0
    if first == second:
        return 3
    return 2 if first.casefold() == second.casefold() else 1 if fold(first) == fold(second) else 0


def _credit_text(credit: list[dict[str, object]]) -> str:
    return "".join(f"{part.get('name') or ''}{part.get('join_phrase') or ''}" for part in credit or [])


def _ask_once(asked: dict[tuple[str, str], object], mirror: _Mirror, method: str, mbid: str):
    """One mirror answer per (lookup, MBID) within a resolve; a lookup the budget skipped
    (None) is asked again by the next album."""
    if (method, mbid) not in asked:
        found = mirror.call(method, mbid)
        if found is None:
            return None
        asked[(method, mbid)] = found
    return asked[(method, mbid)]


_COMBINED = re.compile(r"\s(?:/|\+|&)\s")


def _merged_albums(tracks: list[dict[str, object]]) -> list[list[dict[str, object]]]:
    """An album's folders when it is two or more albums merged: each folder numbers its files from 1, no
    disc number tells them apart (that is one album's discs) and no song repeats across them (that is a
    second copy or edition). Else none. Only files with an id and a folder are told apart."""
    folders: dict[str, list[dict[str, object]]] = {}
    for track in tracks:
        if track.get("folder") and track.get("id") is not None:
            folders.setdefault(str(track["folder"]), []).append(track)
    starting = [folder for folder in folders.values()
                if any(int(track.get("track_number") or 0) == 1 for track in folder)]
    discs = {frozenset(int(track.get("disc_number") or 0) for track in folder) for folder in starting}
    if len(starting) < 2 or len(discs) > 1:
        return []
    songs = [{fold(track.get("title")) for track in folder} - {""} for folder in starting]
    return [] if any(songs[one] & songs[other] for one in range(len(songs)) for other in range(one)) else starting


def closest_edition(album: dict[str, object], editions: list[dict[str, object]],
                    original_year: int | None = None, *, reordered: bool = False,
                    new_years: dict[object, int] | None = None) -> dict[str, object] | None:
    """For an album whose group has no edition of its own, the edition closest to its files (matcher 12):
    the most files paired, the most under their own version ("(live)"), then the album's own release over one
    combining it with another ("A / B"), then, of a group holding a new recording of the album
    (``new_years``), the recording its lengths and year name, then the nearest track count, the group's original
    year and the earliest. None when no edition pairs
    at least half of the files, and two, or is held whole at the album's start (``_opens_with``); one not held
    (``edition_held``), twice as long and in another order,
    or listing mostly other versions of the songs (``_mostly_another_version``) is none of the album's."""
    tracks = [track for disc in local_discs(album.get("tracks") or []) for track in disc]
    title = fold(album.get("title"))
    merged = _merged_albums(tracks)
    numbered = any(track.get("track_number") for track in tracks)
    best, best_rank = None, None
    for edition in editions:
        count = sum(len(medium.get("tracks") or []) for medium in edition.get("media") or [])
        if not count:
            continue
        compared = pair_tracks(tracks, edition)
        pairing = compared["pairing"]
        paired = len(pairing)
        versions = _paired_titles(tracks, edition, pairing)
        if paired < max(2, (len(tracks) + 1) // 2) and not _opens_with(album, edition) \
                or _mostly_another_version(versions) \
                or not edition_held(paired, len(tracks), count) \
                or (numbered and (reordered or compared["quality"] == "reordered") and count >= 2 * len(tracks)):
            continue
        # Two albums merged in one (two bands' albums of one title): an edition pairing only one of them
        # is not the album's (matcher 12).
        paired_ids = {row.get("local_track_id") for row in pairing}
        if any(2 * len([track for track in folder if track.get("id") in paired_ids]) < len(folder)
               for folder in merged):
            continue
        combined = bool(_COMBINED.search(str(edition.get("title") or ""))) and fold(edition.get("title")) != title
        same_version = sum(version_kinds(local) == version_kinds(remote) for local, remote in versions)
        near, median = _length_fit(pairing) if new_years else (0, 0)
        rank = (paired, same_version, not combined, near, _recording_named(album, edition["id"], new_years or {}), -median,
                -abs(count - len(tracks)),
                bool(original_year) and year_of(edition.get("date")) == original_year, -_date_order(edition.get("date")))
        if best_rank is None or rank > best_rank:
            best, best_rank = edition, rank
    return best


def _opens_with(album: dict[str, object], edition: dict[str, object]) -> bool:
    """Whether the album opens with every song of an edition of two songs or more, in its order, each by length and
    four in five by title (the others spelled otherwise): that edition with more songs after it (matcher 18).
    Track numbers in one run over the whole album give its order, where only some files name a disc."""
    tracks = [track for disc in local_discs(album.get("tracks") or []) for track in disc]
    numbered = sorted(tracks, key=lambda track: int(track.get("track_number") or 0))
    if [int(track.get("track_number") or 0) for track in numbered] == list(range(1, len(tracks) + 1)):
        tracks = numbered
    songs = [track for medium in edition.get("media") or [] for track in medium.get("tracks") or []]
    return 2 <= len(songs) < len(tracks) and all(map(track_length_agrees, tracks, songs)) \
        and 5 * sum(same_track_title(track.get("title"), song.get("title"))
                    for track, song in zip(tracks, songs)) >= 4 * len(songs)


def _paired_titles(tracks: list[dict[str, object]], edition: dict[str, object],
                   pairing: list[dict[str, object]]) -> list[tuple[object, object]]:
    """Each paired file's title with its release track's."""
    listed = {(int(medium.get("position") or 1), int(track.get("position") or 0)): track.get("title")
              for medium in edition.get("media") or [] for track in medium.get("tracks") or []}
    titles = {track.get("id"): track.get("title") for track in tracks}
    return [(titles.get(row.get("local_track_id")), listed.get((row["release_disc"], row["release_position"])))
            for row in pairing]


def _mostly_another_version(titles: list[tuple[object, object]]) -> bool:
    """Whether most of the paired songs name another version than the edition's ("Song (Kiln Remix)" beside
    "Song"): the files are remixes, or live takes, of its songs."""
    return 2 * sum(another_version(local, remote) for local, remote in titles) > len(titles)


# The files hold at least this share of an edition of their album's group: enough to name the group.
_GROUP_HELD = 0.3


def unlike_every_edition(album: dict[str, object], editions: list[dict[str, object]]) -> bool:
    """Whether a group titled like the album is not it: each of its editions pairs fewer than a third of the
    files, is not held (``edition_held``), or lists other versions of the songs."""
    tracks = [track for disc in local_discs(album.get("tracks") or []) for track in disc]
    for edition in editions:
        pairing = pair_tracks(tracks, edition)["pairing"]
        count = sum(len(medium.get("tracks") or []) for medium in edition.get("media") or [])
        if 3 * len(pairing) >= len(tracks) and edition_held(len(pairing), len(tracks), count, share=_GROUP_HELD) \
                and not _mostly_another_version(_paired_titles(tracks, edition, pairing)):
            return False
    return bool(editions)


def one_disc_edition(album: dict[str, object], medium: dict[str, object], editions: list[dict[str, object]],
                     original_year: int | None) -> dict[str, object] | None:
    """For a few files decided as part of one disc (``medium``) of a set: the group's one-disc edition that holds
    them all and whose lengths fit them as well, the original year's first, then the earliest; else None."""
    tracks = [track for disc in local_discs(album.get("tracks") or []) for track in disc]
    near, median = _length_fit(pair_tracks(tracks, {"media": [medium]})["pairing"])
    fitting = []
    for index, edition in enumerate(editions):
        pairing = pair_tracks(tracks, edition)["pairing"] if len(edition.get("media") or []) == 1 else []
        fit = _length_fit(pairing)
        if len(pairing) == len(tracks) and fit[0] >= near and fit[1] <= median + _MEDIAN_ALIKE:
            fitting.append((year_of(edition.get("date")) != original_year, _date_order(edition.get("date")), index))
    return editions[min(fitting)[2]] if fitting else None


def _adds_words(album: dict[str, object], edition: dict[str, object]) -> bool:
    """Whether an edition's title has words neither the album's title nor its edition tag has."""
    return bool(set(fold(edition.get("title")).split())
                - set(fold(f"{album.get('title') or ''} {album.get('edition') or ''}").split()))


def better_fitting_disc(album: dict[str, object], current: dict[str, object], editions: list[dict[str, object]],
                        original_year: int | None) -> tuple[dict[str, object], int] | None:
    """One disc of a larger edition of the group whose lengths fit the files better than the edition chosen
    (``current``) does: it lists the album's songs and count, holds as many of the files, and has more of them
    within 3 s, or as many and a median more than ``_MEDIAN_ALIKE`` closer. (edition, disc); of several, the best
    fit, then the original year, then the earliest. None for an equal fit: no disc is then missing. Only for
    an album naming its version ("Harbour (Instrumental)") a later reissue under a title of its own ("Harbour Night
    Mixes Instrumental") gives way on an equal fit, to a disc of an edition of the group's original year, the year
    the files are tagged with, that adds no word to the title."""
    tracks = [track for disc in local_discs(album.get("tracks") or []) for track in disc]
    pairing = pair_tracks(tracks, current)["pairing"]
    held, (near, median) = len(pairing), _length_fit(pairing)
    reissue = version_kinds(album.get("title")) and _adds_words(album, current) and original_year \
        and album.get("year") == original_year < (year_of(current.get("date")) or 0)
    if near == len(tracks) and not reissue:
        return None
    better = []
    for edition in editions:
        media = edition.get("media") or []
        for medium in media if len(media) > 1 else []:
            signals = release_signals({"tracks": tracks}, {"tracks": medium.get("tracks") or []})
            if not _CERTAIN_SIGNALS <= signals or "tracks_differ" in signals:
                continue
            disc = {"media": [medium]}
            paired = pair_tracks(tracks, disc)["pairing"]
            its_near, its_median = _length_fit(paired)
            original = reissue and year_of(edition.get("date")) == original_year and not _adds_words(album, edition)
            closer = its_median < median + (_MEDIAN_ALIKE if original else -_MEDIAN_ALIKE)
            if len(paired) >= held and (its_near > near or its_near == near and closer) \
                    and not _mostly_another_version(_paired_titles(tracks, disc, paired)):
                better.append((its_near, its_median, edition, int(medium["position"])))
    if not better:
        return None
    most = max(fit[0] for fit in better)
    closest = min(fit[1] for fit in better if fit[0] == most)
    alike = [(edition, position) for its_near, its_median, edition, position in better
             if its_near == most and its_median <= closest + _MEDIAN_ALIKE]
    return min(alike, key=lambda hit: (year_of(hit[0].get("date")) != original_year, _date_order(hit[0].get("date"))))


def edition_holding_every_disc(album: dict[str, object], release: dict[str, object],
                               editions: list[dict[str, object]]) -> dict[str, object] | None:
    """For an album of several discs, one of them mostly missing from its ``release``: the edition of the group
    that holds every file, the fewest of its own tracks missing locally, then the earliest. None when the
    release has every disc, or no edition has every file; a few files beside a disc's songs are extras."""
    discs = local_discs(album.get("tracks") or [])
    tracks = [track for disc in discs for track in disc]
    if len(discs) < 2:
        return None
    paired = {row.get("local_track_id") for row in pair_tracks(tracks, release)["pairing"]}
    if all(2 * sum(track.get("id") in paired for track in disc) > len(disc) for disc in discs):
        return None
    holding = [(len(compared["missing"]), _date_order(edition.get("date")), index)
               for index, edition in enumerate(editions)
               for compared in [pair_tracks(tracks, edition)] if len(compared["pairing"]) == len(tracks)]
    return editions[min(holding)[2]] if holding else None


def _recording_named(album: dict[str, object], release_mbid: object, new_years: dict[object, int]) -> bool | None:
    """Whether the album's year is of this edition's recording: a new recording's own year (``new_years``), or an
    earlier one for the first version. Read from the tag, else from the one year in its folder's name; None where
    neither tells, as a year after the new recording may be a reissue of either."""
    folders = {str(track.get("folder") or "").replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
               for track in album.get("tracks") or []}
    written = {int(year) for folder in folders for year in re.findall(r"(?<!\d)(?:19|20)\d\d(?!\d)", folder)}
    for year in (year_of(album.get("year")), next(iter(written)) if len(written) == 1 else None):
        if year and new_years and (year in new_years.values() or year < min(new_years.values())):
            return new_years.get(release_mbid) == year if year in new_years.values() else release_mbid not in new_years
    return None


def recordings_tied(album: dict[str, object], release: dict[str, object], editions: list[dict[str, object]],
                    group_title: object) -> bool:
    """Whether the group also has the album's other recording (its first version, or its new recording) holding as many
    of the files at lengths as near as the chosen ``release``'s, and the album's year names neither."""
    new_years = new_recording_years(editions, group_title)
    if not new_years or _recording_named(album, release["id"], new_years) is not None:
        return False
    tracks = [track for disc in local_discs(album.get("tracks") or []) for track in disc]
    pairing = pair_tracks(tracks, release)["pairing"]
    near, median = _length_fit(pairing)
    for edition in editions:
        if (edition["id"] in new_years) != (release["id"] in new_years):
            other = pair_tracks(tracks, edition)["pairing"]
            its_near, its_median = _length_fit(other)
            if len(other) >= len(pairing) and its_near >= near and its_median <= median + _MEDIAN_ALIKE:
                return True
    return False


def preferred_release(album: dict[str, object], release: dict[str, object], editions: list[dict[str, object]],
                      names: tuple[str, ...], original_year: int | None = None, *,
                      new_years: dict[object, int] | None = None) -> dict[str, object] | None:
    """The release of the group, from its browse (``editions``), to choose over ``release``, or
    None. A certain fit (its tracklist and count) is required. Ranked by the better fit (every
    track paired, then the local track order, then the files' own disc and number, then an edition listing exactly
    the files: no track missing, no file extra), then the lengths fitting best (``_length_fit``: the most files
    within 3 s, then a median within ``_MEDIAN_ALIKE`` of the best of these), then (fitting
    equally well) the recording the album's year names in a group holding a new one (``new_years``),
    an edition of the group's ``original_year``, the album's own title, a credit naming the album
    artist as tagged and then as MusicBrainz names it, a title in the album title's script (never the tag's year,
    which cannot be trusted), the earliest release (while ``EARLIEST_EDITION_STEP``;
    ``_Earliness``: a year-only date is as early as a full date of its year), the release first chosen, then
    the dated one. A closer title or credit never outranks a better fit or the local order."""
    tracks = [track for disc in local_discs(album.get("tracks") or []) for track in disc]
    # The release first chosen comes from its tracklist, video media included; the browsed editions list
    # audio media only, as the files do. A DVD beside the CD is no track the files miss.
    audio = [medium for medium in release.get("media") or [] if not is_video_medium(medium)]
    release = {**release, "media": audio} if audio else release
    tag_name, own_name = (fold(name) for name in (*names, "", "")[:2])
    dates = {edition["id"]: edition.get("date") for edition in editions}

    def earliness(candidate: dict[str, object]) -> tuple[_Earliness, bool, int]:
        date = candidate.get("date") or dates.get(candidate["id"]) if EARLIEST_EDITION_STEP else None
        return _Earliness(date), candidate["id"] == release["id"], -_date_order(date)

    def signals_of(candidate: dict[str, object]) -> set[str]:
        remote = [track for part in candidate.get("media") or [] for track in part.get("tracks") or []]
        if abs(len(remote) - len(tracks)) > 1:
            return set()
        return release_signals({"tracks": tracks}, {"tracks": remote})

    def rank(candidate: dict[str, object]) -> tuple[tuple, float, tuple]:
        """The fit before the median gap, the gap, and what decides between editions fitting alike."""
        paired = pair_tracks(tracks, candidate)
        credit = fold(_credit_text(candidate.get("artist_credit")))
        # In place: at the files' own disc and number, or numbered on across the discs from their own.
        offsets, total = {}, 0
        for medium in sorted(candidate.get("media") or [], key=lambda medium: int(medium.get("position") or 1)):
            offsets[int(medium.get("position") or 1)] = total
            total += len(medium.get("tracks") or [])
        in_place = sum(offsets.get(item["release_disc"], 0) - offsets.get(item["disc_number"] or 1, 0)
                       + item["release_position"] == item["track_number"] for item in paired["pairing"])
        near, median = _length_fit(paired["pairing"])
        return (paired["quality"] != "ambiguous", paired["quality"] == "order_exact", paired["aligned"], in_place,
                not paired["missing"] and not paired["unpaired"], near), median, (
                _recording_named(album, candidate["id"], new_years or {}) is True,
                # The original year decides between editions fitting alike; the year shown is the group's anyway.
                bool(original_year) and year_of(candidate.get("date") or dates.get(candidate["id"])) == original_year,
                _same_text_rank(album.get("title"), candidate.get("title")),
                2 if credit and credit == tag_name else 1 if credit and credit == own_name else 0,
                _title_fits(album.get("title"), candidate.get("title")),
                *earliness(candidate))

    ranked = [(None, *rank(release))]
    for edition in editions:
        signals = signals_of(edition) if edition["id"] != release["id"] else set()
        if _CERTAIN_SIGNALS <= signals and "tracks_differ" not in signals:
            ranked.append((edition, *rank(edition)))
    # The tolerance is measured from the best median, so near ties never chain to a worse one.
    best = max(fit for _edition, fit, _median, _preference in ranked)
    closest = min(median for _edition, fit, median, _preference in ranked if fit == best)
    alike = [(preference, edition) for edition, fit, median, preference in ranked
             if fit == best and median <= closest + _MEDIAN_ALIKE]
    choice = alike[0]
    for other in alike[1:]:
        if other[0] > choice[0]:
            choice = other
    return choice[1]


# An edition a local title names in brackets ("[Deluxe Edition]"), and the disc it names ("(Disc 2)", "CD2").
_EDITION_WORDS = re.compile(r"\b(?:deluxe|expanded|anniversary|legacy|remaster(?:ed)?|special|collector'?s|super)\b",
                            re.IGNORECASE)
_BRACKETED = re.compile(r"[(\[]([^)\]]*)[)\]]")
_DISC_NUMBER = re.compile(r"\b(?:disc|disk|cd)\s*(\d{1,2})\b", re.IGNORECASE)


def named_edition_disc(album: dict[str, object],
                       editions: list[dict[str, object]]) -> tuple[dict[str, object], int] | None:
    """The edition and disc a local title names ("X [Deluxe Edition] (Disc 2)"), from the group's browse: an edition whose MusicBrainz name holds the title's, whose named disc holds the files (count, titles and
    lengths). Named exactly first, then the earliest. A specific edition is the album's, not the group's
    original (matcher 12); None when the title names none or no such disc fits."""
    title = str(album.get("title") or "")
    names = {fold(inner) for inner in _BRACKETED.findall(title) if _EDITION_WORDS.search(inner)}
    disc = _DISC_NUMBER.search(title)
    if not names or not disc:
        return None
    position = int(disc.group(1))
    tracks = [track for part in local_discs(album.get("tracks") or []) for track in part]
    fitting = []
    for edition in editions:
        label = fold(edition.get("disambiguation"))
        medium = next((part for part in edition.get("media") or [] if int(part.get("position") or 0) == position), None)
        if not medium or not any(name in label for name in names):
            continue
        signals = release_signals({"tracks": tracks}, {"tracks": medium.get("tracks") or []})
        if _CERTAIN_SIGNALS <= signals and "tracks_differ" not in signals:
            fitting.append(edition)
    chosen = min(fitting, default=None, key=lambda edition: (
        fold(edition.get("disambiguation")) not in names, _date_order(edition.get("date"))))
    return (chosen, position) if chosen else None


def _choose_edition(album: dict[str, object], result: dict[str, object], release: dict[str, object],
                    mirror: _Mirror, releases: dict[str, dict[str, object]],
                    asked: dict[tuple[str, str], object], names: tuple[str, ...], *,
                    original_year: int | None = None, group_title: object = None) -> dict[str, object]:
    """The release of the decided group that fits the local album best (``preferred_release``),
    read from one browse of the group, shared by its albums. Only a newly chosen release's whole
    data is fetched. One disc of a larger release is compared with its own medium and keeps its
    release; one fitting better than every whole edition is the album's (``better_fitting_disc``); a title naming an edition and its disc is that edition's disc (``named_edition_disc``)."""
    tracks = [track for disc in local_discs(album.get("tracks") or []) for track in disc]
    disc = result.get("disc_position")
    medium = next((part for part in release.get("media") or [] if int(part.get("position") or 0) == disc), None)
    best_release, best = release, pair_tracks(tracks, {"media": [medium]} if medium else release)
    listing = _ask_once(asked, mirror, "release_group_editions", result["release_group_mbid"])
    editions = (listing or {}).get("releases") or []
    named = choice = None
    if disc and medium and "incomplete" in result["signals"]:
        choice = one_disc_edition(album, medium, editions, original_year)
    elif editions and not disc:
        named = named_edition_disc(album, editions)
        choice = named[0] if named else preferred_release(
            album, release, editions, names, original_year, new_years=new_recording_years(editions, group_title))
        if not named:
            choice = edition_holding_every_disc(album, choice or release, editions) or choice
            named = better_fitting_disc(album, choice or release, editions, original_year)
            if named and _ask_once(asked, mirror, "lookup_release_tracklist", named[0]["id"]):
                choice = named[0]
            else:
                named = None
    found = _ask_once(asked, mirror, "lookup_release_tracklist", choice["id"]) if choice else None
    if found and found.get("release"):
        best_release = found["release"]
        if disc and not named:
            disc = medium = result["disc_position"] = None
        if named:
            disc = result["disc_position"] = named[1]
            medium = next((part for part in best_release.get("media") or []
                           if int(part.get("position") or 0) == disc), None)
        best = pair_tracks(tracks, {"media": [medium]} if medium else best_release)
    if best_release.get("status") == "Pseudo-Release" and editions and not disc:
        # A pseudo-release only spells another release's tracks; that release is the album's.
        # Its tracks keep the pairing made through the pseudo-release's titles: the same recordings.
        linked = _ask_once(asked, mirror, "lookup_release_transliteration", best_release["id"])
        original = translated_original(tracks, best_release["id"], editions, (linked or {}).get("translates") or (),
                                       original_year)
        found = _ask_once(asked, mirror, "lookup_release_tracklist", original["id"]) if original else None
        if found and found.get("release"):
            best_release = found["release"]
    if not disc:
        best = exchanged_songs(tracks, best_release, editions) or best
    releases[best_release["id"]] = best_release
    result["release_mbid"] = best_release["id"]
    result["edition"] = _edition_fields(best, tracks, {"media": [medium]} if medium else best_release)
    # Said of the edition chosen, whatever the first compared with was.
    result["signals"] = sorted(set(result.get("signals") or ()) - {RELEASE_IN_SEVERAL_FILES}
                               | ({RELEASE_IN_SEVERAL_FILES} if result["edition"]["file_runs"] else set()))
    if _every_song_fits(album, result):
        # The signals are the group's first release's; the edition chosen may fit where that one did not.
        result["signals"] = sorted(set(result.get("signals") or ()) - {"lengths_differ", "lengths_unknown"} | {"durations"})
    return best_release


def _edition_fields(best: dict[str, object], tracks: list[dict[str, object]],
                    compared: dict[str, object]) -> dict[str, object]:
    """A decided album's ``edition``, from its files paired (``best``) with the release or its disc (``compared``)."""
    return {"match_quality": best["quality"], "track_pairing": best["pairing"],
            "track_order_differs": best["quality"] != "order_exact",
            "unpaired_release_positions": best["missing"], "track_order_cause": best["cause"],
            "file_runs": file_runs(best["pairing"], best["missing"], best["unpaired"], {
                int(medium.get("position") or 1): len(medium.get("tracks") or []) for medium in compared.get("media") or []}),
            "no_matching_edition": no_matching_edition(best, tracks, compared),
            # Read by the closest-edition pass only; never stored.
            "holds_the_files": not best["unpaired"] or extras_trail(best, len(tracks), compared)}


def align_release_parts(albums: list[dict[str, object]], results: list[dict[str, object]],
                        releases: dict[str, dict[str, object]]) -> None:
    """Albums of one artist each decided as another disc of one release group, on different editions of it, all
    take the earliest of those editions holding every one of them at its disc (each file paired, in order), so
    their parts are one release's (``mark_release_parts``) (matcher 12). Two albums of one disc are copies, and
    left alone; so are parts no one edition holds."""
    by_group: dict[str, list[tuple[dict[str, object], dict[str, object]]]] = defaultdict(list)
    for album, result in zip(albums, results):
        if result.get("state") == "release" and result.get("disc_position") and result.get("release_mbid") in releases:
            by_group[str(result.get("release_group_mbid"))].append((album, result))
    for parts in by_group.values():
        chosen = {str(result["release_mbid"]) for _album, result in parts}
        if len(chosen) < 2 or len({result["disc_position"] for _album, result in parts}) < len(parts):
            continue
        for mbid in sorted(chosen, key=lambda mbid: (_date_order(releases[mbid].get("date")), mbid)):
            fitted = []
            for album, result in parts:
                tracks = [track for disc in local_discs(album.get("tracks") or []) for track in disc]
                medium = next((part for part in releases[mbid].get("media") or []
                               if int(part.get("position") or 0) == result["disc_position"]), None)
                best = pair_tracks(tracks, {"media": [medium]}) if medium else None
                if not best or best["quality"] != "order_exact" or best["unpaired"]:
                    break
                fitted.append((album, result, tracks, medium, best))
            if len(fitted) < len(parts):
                continue
            for album, result, tracks, medium, best in fitted:
                if result["release_mbid"] == mbid:
                    continue
                result["release_mbid"] = mbid
                result["edition"] = _edition_fields(best, tracks, {"media": [medium]})
                result["edition"].pop("holds_the_files")
                result["track_artists"] = display_track_artists(album.get("tracks") or [], releases[mbid],
                                                                pairing=best["pairing"])
                result["disc_names"] = musicbrainz_disc_names(releases[mbid])
                result["main_disc"] = main_disc_count(local_discs(album.get("tracks") or []), original=None,
                                                      matched=releases[mbid], fewest_discs=None)
            break


def no_matching_edition(paired: dict[str, object], tracks: list[dict[str, object]],
                        release: dict[str, object]) -> bool:
    """The files lack some of the edition's tracks and hold others it lacks: the edition is the best
    fit, not the album's own. Cautious: a release track no file holds (a gap) beside a file no
    track holds, either an extra or a file at a lacking track's own place whose length is more than
    3 s from it. A renamed file at its own place, with nothing lacking, is that track."""
    gaps = [entry for entry in paired["missing"] if "disc_number" not in entry]
    if not gaps:
        return False
    lengths = {(int(medium.get("position") or 1), int(track.get("position") or 0)): track.get("length")
               for medium in release.get("media") or [] for track in medium.get("tracks") or []}
    files = {(int(track.get("disc_number") or 1), int(track.get("track_number") or 0)): track.get("duration_seconds")
             for track in tracks}

    def far(entry: dict[str, object]) -> bool:
        seconds = files.get((int(entry["disc_number"] or 1), int(entry["track_number"])))
        length = lengths.get((entry["release_disc"], entry["release_position"]))
        return not (seconds and length and abs(float(seconds) - float(length) / 1000) <= 3)

    extras = [index for index in paired["unpaired"] if index not in paired["unconfirmed"]]
    return bool(extras) and not extras_trail(paired, len(tracks), release) \
        or any(far(entry) for entry in paired["missing"] if "disc_number" in entry)


def extras_trail(paired: dict[str, object], count: int, release: dict[str, object]) -> bool:
    """The files the edition lacks all follow its own, which pair in order, each within the length a
    title pair allows (3 s or 3 %), from three of them and at least half the files: songs added after
    the edition (LOCAL EXTRAS, or bonus from another edition), so the edition is still the album's own."""
    unpaired = set(paired["unpaired"])
    own = [index for index in range(count) if index not in unpaired]
    lengths = {(int(medium.get("position") or 1), int(track.get("position") or 0)): float(track.get("length") or 0)
               for medium in release.get("media") or [] for track in medium.get("tracks") or []}

    def fits(entry: dict[str, object]) -> bool:
        delta, length = entry.get("length_delta_s"), lengths.get((entry["release_disc"], entry["release_position"]))
        return delta is not None and abs(delta) <= max(3, 0.03 * (length or 0) / 1000)

    return bool(unpaired) and bool(paired.get("aligned")) and len(own) >= max(3, (count + 1) // 2) \
        and min(unpaired) > max(own) and all(fits(entry) for entry in paired["pairing"])


def translated_original(tracks: list[dict[str, object]], pseudo_id: str, editions: list[dict[str, object]],
                        translates, original_year: int | None) -> dict[str, object] | None:
    """Of the releases a pseudo-release translates, the one in its group's browse (``editions``)
    with the pseudo-release's own recordings, in order, whose track count and lengths fit the
    local tracks: those recordings prove each track, so a length holds within 3 s or 3 %, as for
    a title pair. The group's original year first, then the earliest. None when none fits."""
    def recordings(edition: dict[str, object]) -> list[object]:
        return [track.get("recording_id") for part in edition.get("media") or [] for track in part.get("tracks") or []]

    by_id = {edition["id"]: edition for edition in editions}
    pseudo = recordings(by_id.get(pseudo_id) or {})
    fitting = []
    for mbid in translates:
        edition = by_id.get(mbid)
        if not edition or not pseudo or not all(pseudo) or recordings(edition) != pseudo:
            continue
        remote = [track for part in edition.get("media") or [] for track in part.get("tracks") or []]
        if lengths_agree_in_place(tracks, remote):
            fitting.append(edition)
    return min(fitting, default=None, key=lambda edition: (
        not (original_year and year_of(edition.get("date")) == original_year),
        str(edition.get("date") or "9999"), edition["id"]))


# Groups one idle pass of the editions backfill browses: one MusicBrainz request each.
GROUP_EDITIONS_BATCH = 20


def backfill_release_group_editions(repository, client, *, observed_at: datetime,
                                    limit: int = GROUP_EDITIONS_BATCH) -> dict[str, object] | None:
    """One batch of the one-time release-group editions pass (0408): each group decided before
    0408 is browsed once and stored for all its albums. No decision changes; an artist whose
    automatic decision the release choice would now change gets one album-release job. A group
    MusicBrainz does not answer stops the batch, to be asked again by the next. Its progress,
    or None once completed."""
    batch = repository.release_group_editions_batch(limit=limit, observed_at=observed_at)
    if batch is None:
        return None
    editions, requeue, done = {}, set(), []
    for group in batch["groups"]:
        mbid = group["release_group_mbid"]
        found = client.release_group_editions(mbid)
        if found.get("classification") != "complete":
            break
        releases = found.get("releases") or []
        group_title = next((album.get("group_title") for album in group["albums"]), None)
        editions[mbid] = release_group_edition_rows(releases, group_title)
        new_years = new_recording_years(releases, group_title)
        by_id = {edition["id"]: edition for edition in releases}
        for album in group["albums"]:
            decided = by_id.get(album["release_mbid"])
            names = tuple(name for name in (album.get("local_name"), album.get("canonical_name")) if name)
            if decided and preferred_release(album, decided, releases, names,
                                             year_of(album.get("first_release_date")), new_years=new_years):
                requeue.add(int(album["artist_id"]))
        done.append(mbid)
    return repository.finish_release_group_editions_batch(
        library_id=batch["library_id"], editions=editions, requeue_artist_ids=sorted(requeue), checked=len(done),
        after=done[-1] if done else None, observed_at=observed_at,
        completed=len(done) == len(batch["groups"]) < limit)


def backfill_release_group_tags(repository, client, *, observed_at: datetime,
                                limit: int = GROUP_EDITIONS_BATCH) -> dict[str, object] | None:
    """One batch of the one-time release-group tags pass (0411): each decided group stored without
    tags is looked up once and stored as a resolve stores it. A group MusicBrainz no longer has
    stays unfetched; any other unanswered lookup stops the batch, to be asked again by the next.
    Its progress, or None once completed."""
    batch = repository.release_group_tags_batch(limit=limit, observed_at=observed_at)
    if batch is None:
        return None
    groups, done = [], []
    for mbid in batch["groups"]:
        found = client.lookup_release_group(mbid)
        if found.get("classification") == "complete":
            groups.append(found["release_group"])
        elif found.get("classification") != "not_found":
            break
        done.append(mbid)
    return repository.finish_release_group_tags_batch(
        library_id=batch["library_id"], groups=groups, checked=len(done), after=done[-1] if done else None,
        completed=len(done) == len(batch["groups"]) < limit, observed_at=observed_at)


def refresh_release_groups(repository, client, *, observed_at: datetime,
                           limit: int = GROUP_EDITIONS_BATCH) -> dict[str, object] | None:
    """The release groups last looked up more than 30 days ago (0938), the oldest first, up to ``limit``: each that an
    album is matched to is looked up again and stored under its own id, so its genres and tags follow MusicBrainz. One
    no album uses, or MusicBrainz no longer has, only takes the new time. An unanswered lookup stops the batch, to be
    asked again by the next. The groups passed and those stored; None when none was."""
    asked, groups = [], []
    for row in repository.stale_release_groups(limit=limit, now=observed_at):
        if row["decided"]:
            found = client.lookup_release_group(row["mbid"])
            if found.get("classification") == "complete":
                groups.append({**found["release_group"], "id": row["mbid"]})
            elif found.get("classification") != "not_found":
                break
        asked.append(row["mbid"])
    if not asked:
        return None
    repository.store_refreshed_groups(groups=groups, asked=asked, observed_at=observed_at)
    return {"checked": len(asked), "stored": len(groups)}


def read_due_editions(repository, client, *, limit: int = GROUP_EDITIONS_BATCH) -> dict[str, object] | None:
    """Where the own songs of the releases of up to ``limit`` groups stand, for the albums that show an edition and wait
    for it (0765): from the group's stored releases where they settle it (``settled_placement``), else from one browse of
    the group, for its dates. A group MusicBrainz no longer has leaves its albums unplaced; any other unanswered browse
    stops the batch, to be asked again by the next. The groups read and the albums left; None when none was."""
    placements, groups = [], 0
    for group in repository.due_editions(limit=limit):
        asked = [{"release_mbid": album["release_mbid"], "disc_position": album["disc_position"],
                  "pairing": album["track_pairing"]} for album in group["albums"]]
        placed = [settled_placement(group["releases"], **album) for album in asked]
        if None in placed:
            found = client.release_group_editions(group["release_group_mbid"])
            if found.get("classification") not in {"complete", "not_found"}:
                break
            editions = found.get("releases") or []
            listed = placement_releases(editions, release_group_edition_rows(editions))
            placed = [edition_placement(listed, **album) for album in asked]
        placements.extend({"album_key": album["album_key"], "release_mbid": album["release_mbid"],
                           "placement": placement, "own_tracks": own}
                          for album, (placement, own) in zip(group["albums"], placed))
        groups += 1
    return {"groups": groups, "left": repository.store_read_editions(placements)} if groups else None


def release_group_edition_rows(editions: list[dict[str, object]], group_title: object = None) -> list[dict[str, object]]:
    """A group browse as stored once per group (0408): each release's title, credit and track
    titles by place with their recordings; no lengths. A new recording of the album also has its
    ``new_recording_year``."""
    years = new_recording_years(editions, group_title)
    return [{"release_mbid": edition["id"], "title": edition.get("title"),
             **({"new_recording_year": years[edition["id"]]} if edition["id"] in years else {}),
             "artist_credit": edition.get("artist_credit") or [],
             "tracks": {f"{int(part.get('position') or 0)}:{int(track.get('position') or 0)}":
                        [track.get("recording_id"), track.get("title")]
                        for part in edition.get("media") or [] for track in part.get("tracks") or []}}
            for edition in editions]


def group_original(editions: list[dict[str, object]]) -> dict[str, object]:
    """A group browse's original release with its songs, [disc, position, title, milliseconds] (0957): the earliest
    official one. A date of only a year or a month comes after the full dates in it; of several releases of one day the
    one with the most songs. A release without a track list has nothing to compare and comes last."""
    def songs(edition: dict[str, object]) -> list[list[object]]:
        return [[int(part.get("position") or 0), int(track.get("position") or 0), track.get("title"), track.get("length")]
                for part in edition.get("media") or [] for track in part.get("tracks") or []]

    def order(edition: dict[str, object]) -> tuple:
        date = str(edition.get("date") or "")
        listed = len(songs(edition))
        return not listed, edition.get("status") != "Official", not date, f"{date}~", -listed, edition["id"]

    original = min(editions, key=order, default=None)
    return {"release_mbid": original["id"], "tracks": songs(original)} if original else {
        "release_mbid": None, "tracks": []}


def read_due_originals(repository, client, *, observed_at: datetime,
                       limit: int = GROUP_EDITIONS_BATCH) -> dict[str, object] | None:
    """The original release of up to ``limit`` groups a series lists in several local editions, where it is not stored
    yet (0957): one browse of each. A group MusicBrainz no longer has is stored without songs, never asked for again;
    any other unanswered browse stops the batch, to be asked again by the next. The groups read; None when none was."""
    originals = {}
    for mbid in repository.due_group_originals(limit=limit):
        found = client.release_group_editions(mbid)
        if found.get("classification") not in {"complete", "not_found"}:
            break
        originals[mbid] = group_original(found.get("releases") or [])
    if not originals:
        return None
    repository.store_group_originals(originals, observed_at=observed_at)
    return {"groups": len(originals)}


def _resolve_by_credit(albums: list[dict[str, object]], local_name: str, mirror: _Mirror) -> dict[str, object]:
    """Albums of a local artist with no MusicBrainz identity of its own: a collaboration
    ("North/South"), a performer MusicBrainz credits with a composer ("Ada North"
    beside Ben South) or a display name ("Various Artists"). Each album is searched by its
    title, the credited name first, then the title alone, as the artist matcher searches,
    and is compared with the closest releases' tracks. A certain release's artist credit
    then names the album's artists, in MusicBrainz's order; the local name never does."""
    if local_name and is_placeholder("artist", local_name):
        local_name = "Various Artists"  # "Unknown Artist" is printed on no release: any artist's is compared
    results, releases, related = [], {}, {}
    for index, album in enumerate(albums):
        mirror.asking = index
        result, release = _credited_release(album, local_name, mirror, related, artist_known=False)
        if result["state"] == "unresolved" and index in mirror.refused:
            # Whose alias the credit is, for one, was not asked: "no such title" would be a guess.
            result = _unresolved(album, "budget_exhausted")
        results.append(result)
        if release:
            releases[release["id"]] = release
    mirror.asking = None
    # A display name accepts any credit; another local name only one naming it.
    display_name = " ".join(local_name.casefold().split()) in VA_NAMES

    def credited(release: dict[str, object]) -> bool:
        credit = release.get("artist_credit") or []
        return display_name or credit_names_artist(local_name, credit) or credit_initials_name(local_name, credit)

    links: dict[int, dict[str, object]] = {}
    _discogs_linked_unresolved(albums, results, releases, links, mirror, credited=credited)
    _sample_unresolved(albums, results, releases, mirror, credited=credited)
    return {**_complete(albums, results, mirror, releases, names=(local_name,)), "discogs_links": links}


def _search_title(album: dict[str, object], local_name: str) -> str:
    """The album title a search asks for: without the artist's name or the year a folder-style title leads with
    ("Fen Arbour Paper Harbour", "1998 - Paper Harbour"); a title of nothing else is kept."""
    title = " ".join(str(album.get("title") or "").split())
    bare = re.sub(rf"^(?:19|20)\d{{2}}\s*[-–—]\s*|^{re.escape(local_name.strip())}[\s:–—-]+", "", title,
                  flags=re.IGNORECASE) if local_name.strip() else title
    return bare if fold(bare) else title


def _note_release(mirror: _Mirror, album: dict[str, object], release: dict[str, object], agreement: str,
                  tracks: list[dict[str, object]] | None = None) -> None:
    """A release a search found, noted for the album as its release group."""
    note_candidate(mirror, album, {"id": release.get("release_group_id"),
                                   "title": release.get("release_group_title") or release.get("title")}, agreement,
                   artist=credit_text(release.get("credits")), year=year_of(release.get("date")), tracks=tracks,
                   track_count=release.get("track_count"))


def _credited_release(album: dict[str, object], local_name: str, mirror: _Mirror,
                      related: dict[str, bool] | None = None, *, artist_known: bool = True
                      ) -> tuple[dict[str, object], dict[str, object] | None]:
    """A release counts as this artist's only when its credit names the artist, by name, alias,
    family name or as one participant of a local collaboration, or the same act's (a name leading with
    the artist's or led by it, flagged ``artist_differs``). Without such a release, the release-group
    index is searched by title and artist name. MusicBrainz's credit-name search also finds unrelated
    artists, whose release needs every song and length, and more than one song, to decide
    (``artist_differs``). Matcher 12: the artist's own release with a typo or partial title ("Live Lantern Coast")
    counts when none has the title or a near spelling of it, and an album tagged with a display name ("Various
    Artists") compares every release a search titles like it, a near title too, whoever is credited."""
    related = {} if related is None else related
    hits, others, elsewhere, fetched = [], [], set(), {}
    searched_title = _search_title(album, local_name)
    # A display name ("Various Artists") is printed on every compilation: it names no artist.
    display_name = " ".join(local_name.casefold().split()) in VA_NAMES
    if display_name and is_placeholder("album", album.get("title")):
        # Neither tag names anything: a release really titled "Unknown Album" is somebody else's. Its songs may tell.
        return _unresolved(album, "no_title_match"), None
    # A compilation is any artist's: its track count finds it soonest. Another artist's release decides an album
    # only with the same track count, so that search stands for the plain one.
    searches = sorted(_CREDIT_SEARCHES, key=lambda search: search[0] != "count") if display_name \
        else [search for search in _CREDIT_SEARCHES if search != (None, True, False)]
    for credit_name, phrase, fuzzy in searches:
        if credit_name == "printed" and display_name:
            continue
        counted = {"track_count": len(album.get("tracks") or [])} if credit_name == "count" else {}
        if counted == {"track_count": 0}:
            continue
        found = mirror.call("search_releases", searched_title,
                            credit_name=local_name if credit_name in {"own", "printed"} else None,
                            phrase=phrase, as_credited=credit_name == "printed", fuzzy=fuzzy, **counted)
        if found is None:
            return _unresolved(album, "budget_exhausted"), None
        titled_releases = []
        for release in found.get("releases") or []:
            # A credited name may lead the title, as a composer does ("Ben South: Piano Works").
            credited = tuple(name for name in (local_name, *(part.get(key) for part in release.get("credits") or []
                                                             for key in ("name", "artist_name"))) if name)
            agreements = {title_agreement(album["title"], title, credited)
                          for title in (release.get("title"), release.get("release_group_title")) if title}
            agreement = min(agreements - {None}, key=TITLE_RANK.__getitem__, default=None)
            if agreement and release.get("id") and release.get("release_group_id"):
                titled_releases.append((release, agreement))
        # A work many artists recorded is listed once per conductor and orchestra: their aliases are asked
        # only when no release names the artist outright (matcher 12).
        aliases = credit_name in {"own", "printed"} and not display_name and not any(
            _names_artist(local_name, release.get("credits") or [], mirror, related, aliases=False)
            for release, _agreement in titled_releases)
        for release, agreement in titled_releases:
            credits = release.get("credits") or []
            same_count = release.get("track_count") == len(album.get("tracks") or [])
            if display_name:
                if release["id"] not in {hit["id"] for hit, _agreement in hits}:
                    hits.append((release, agreement))
                if same_count:
                    _note_release(mirror, album, release, agreement)
            elif _names_artist(local_name, credits, mirror, related, aliases=aliases):
                hits.append((release, agreement))
                _note_release(mirror, album, release, agreement)
            elif _contained_names_artist(local_name, credits):
                hits.append((release, agreement))
                elsewhere.add(release["id"])
                _note_release(mirror, album, release, agreement)
            elif agreement in _SEARCHED_TITLES:
                others.append((release, agreement))
                if same_count and not artist_known:
                    # Another artist's: a candidate only for an album of no known artist, with as many songs.
                    _note_release(mirror, album, release, agreement)
        titled = any(agreement in _SEARCHED_TITLES for _release, agreement in hits)
        if display_name and titled:
            # A compilation's next search only while the releases found so far settle nothing.
            compared = _best_hit(album, hits, mirror, fetched, compilation=True)
            if compared is None:
                return _unresolved(album, "budget_exhausted"), None
            if compared[2]:
                break
        elif titled:
            break
    if not display_name and any(agreement in _SEARCHED_TITLES for _release, agreement in hits):
        hits = [hit for hit in hits if hit[1] in _SEARCHED_TITLES]
    if not hits:
        by_group = _release_by_title_and_artist(album, local_name, mirror, related)
        if by_group is not None:
            return by_group
        if not others:
            return _unresolved(album, "no_title_match"), None
        result, release = _other_artists_release(album, others, mirror)
        if not artist_known and result["state"] == "unresolved" and fold(local_name) == fold(album.get("title")):
            # An artist tag repeating the album's title names no artist: its releases are compared as a
            # compilation's are, on their tracks.
            compared = _best_hit(album, others, mirror, fetched, compilation=True)
            if compared and compared[0] and "track_list" in compared[0]["signals"]:
                result = _decision(album, {**compared[0], "signals": compared[0]["signals"] | {"artist_differs"}})
                release = compared[1] if result["state"] == "release" else None
        return result, release
    compared = _best_hit(album, hits, mirror, fetched, compilation=display_name)
    if compared is None:
        return _unresolved(album, "budget_exhausted"), None
    best, best_release, settled = compared
    if display_name and not settled and best is not None:
        # Every release compared lists other titles (foreign editions of a soundtrack): the songs lead to others.
        sampled, sampled_release = _recording_sample_release(album, mirror, fetched)
        if sampled and _release_titles_in_place(album, sampled_release) > _release_titles_in_place(album, best_release):
            return sampled, sampled_release
    if best is None:
        # Only another version, or nothing that fits: the release-group index may still hold the album;
        # else MusicBrainz lacks it (flagged as missing), and its title never stands for that version's group.
        return _release_by_title_and_artist(album, local_name, mirror, related) \
            or (_unresolved(album, "no_title_match"), None)
    result = _decision(album, best)
    if result["state"] == "release" and best_release["id"] in elsewhere:
        # Found through a same act's name ("Lantern Collective II"): credited elsewhere.
        result["signals"] = sorted(set(result["signals"]) | {"artist_differs"})
    return result, best_release if result["state"] == "release" else None


# A foreign edition has the same lengths and some of the titles: a compilation's search goes on until a release
# lists this share of them, each at its place.
_TITLES_SHARE = 0.85
# From this many songs, a release listing them all in order is the album under another title.
_EVERY_TITLE_SONGS = 8


def _titles_in_place(album: dict[str, object], remote_tracks: list[dict[str, object]]) -> int:
    tracks = [track for disc in local_discs(album.get("tracks") or []) for track in disc]
    return sum(same_track_title(local.get("title"), remote.get("title")) for local, remote in zip(tracks, remote_tracks))


def _lengths_near_in_place(album: dict[str, object], remote_tracks: list[dict[str, object]]) -> bool:
    """Two in three of the lengths both sides know within 15 s, place by place: the same recordings, however
    ripped, two versions of a song swapped or not; none known is no difference."""
    tracks = [track for disc in local_discs(album.get("tracks") or []) for track in disc]
    gaps = [abs(float(local["duration_seconds"]) - float(remote["length"]) / 1000)
            for local, remote in zip(tracks, remote_tracks) if local.get("duration_seconds") and remote.get("length")]
    return 3 * sum(gap <= 15 for gap in gaps) >= 2 * len(gaps)


def _release_titles_in_place(album: dict[str, object], release: dict[str, object]) -> int:
    return _titles_in_place(album, [track for medium in release.get("media") or []
                                    for track in medium.get("tracks") or []])


def _lengths_closer(album: dict[str, object], tracks: list[dict[str, object]], others: list[dict[str, object]]) -> bool:
    """Whether ``tracks`` fit the files' lengths better than ``others``: more of them within 3 s, or as many and a
    median more than ``_MEDIAN_ALIKE`` closer."""
    files = [track for disc in local_discs(album.get("tracks") or []) for track in disc]
    (near, median), (other_near, other_median) = (
        _length_fit(pair_tracks(files, {"media": [{"position": 1, "tracks": listed}]})["pairing"])
        for listed in (tracks, others))
    return near > other_near or near == other_near and median < other_median - _MEDIAN_ALIKE


def _releases_compared(ranked: list[tuple[dict[str, object], str]], count: int) -> int:
    """How many of the ranked releases are compared: a few, and more of those with the album's track count."""
    same_count = sum(int(release.get("track_count") or 0) == count for release, _agreement in ranked)
    return max(_MAX_CREDIT_RELEASES, min(_MAX_SAME_COUNT_RELEASES, same_count))


def _best_hit(album: dict[str, object], hits: list[tuple[dict[str, object], str]], mirror: _Mirror,
              fetched: dict[str, dict[str, object] | None], *, compilation: bool = False):
    """The best of the first few releases a credit search found, compared by their tracks: (evidence, release,
    settled), or None when the budget is spent; the closest track count first. ``fetched`` keeps each tracklist
    looked up, so a release is asked for once. A multi-disc release's discs are compared one by one too: an album
    that is one disc of it decides as that disc (matcher 12). Settled: a certain release; for a ``compilation``
    (an album tagged Various Artists, matcher 12) only one whose lengths agree or cannot be compared, one certain
    on its titles alone giving way to the next whose lengths agree too."""
    count = len(album.get("tracks") or [])
    groups = {}
    for release, _agreement in hits:
        groups.setdefault(release["release_group_id"], len(groups))
    edition = split_edition(album.get("title"))[1]
    # Among one group's equally fitting editions, one of the year the album's edition names, then the earliest, not
    # the reissue the search listed first.
    ranked = sorted(hits, key=lambda hit: (abs(int(hit[0].get("track_count") or 0) - count), TITLE_RANK[hit[1]],
                                           _years_missed(edition, hit[0]),
                                           groups[hit[0]["release_group_id"]], _date_order(hit[0].get("date"))))
    local_lengths = all(float(track.get("duration_seconds") or 0) for track in album.get("tracks") or [])
    best, best_release, best_titled, best_tracks = None, None, 0, []
    for release, agreement in ranked[:_releases_compared(ranked, count)]:
        if release["id"] not in fetched:
            found = mirror.call("lookup_release_tracklist", release["id"])
            if found is None:
                return None
            fetched[release["id"]] = found.get("release")
        full = fetched[release["id"]]
        if not full:
            continue
        evidence = _release_or_disc(album, release, full, agreement)
        if evidence is None:
            continue
        signals, remote = evidence["signals"], evidence["remote"]
        if candidate_noted(mirror, album, release.get("release_group_id")):
            _note_release(mirror, album, release, agreement, remote["tracks"])
        titled = _titles_in_place(album, remote["tracks"])
        rank, best_rank = (fit_rank(evidence), titled), best and (fit_rank(best), best_titled)
        if best is None or rank > best_rank or (rank == best_rank and evidence["group"]["id"] == best["group"]["id"]
                                                and _lengths_closer(album, remote["tracks"], best_tracks)):
            best, best_release, best_titled, best_tracks = evidence, full, titled, remote["tracks"]
        lengths_compared = local_lengths and all(track.get("length") for track in remote["tracks"])
        if evidence["level"] == "strong" and _CERTAIN_SIGNALS <= signals and (
                not compilation or (("durations" in signals or not lengths_compared)
                                    and titled >= _TITLES_SHARE * count)):
            return best, best_release, True
    return best, best_release, False


# Songs a recording-sample search asks for, and how many of them a release must hold.
_SAMPLED_SONGS = 4
_SHARED_SONGS = 2
# A release holding this many of them is a lead: more songs would only lead to it again.
_LEADING_SONGS = 3
# Titles that name no one song: never sampled.
_GENERIC_SONG = re.compile(r"^(?:intro|outro|interlude|prelude|overture|untitled|reprise|bonus(?: track)?|hidden track"
                           r"|(?:track|part|chapter) \d+|\d+)$")


# "Fen Arbour - Copper Tide": a song named with its performer.
_PERFORMER = re.compile(r"^.+?\s[-–—]\s+(?=\S)")


def sampled_titles(album: dict[str, object], *, after: int = 0) -> list[str]:
    """The album's most distinctive song titles, longest first (in album order among equals), at most
    ``_SAMPLED_SONGS`` (the next ones ``after`` that many): brackets dropped, each once, none generic or shorter
    than six letters; without their performers where every track names one ("Fen Arbour - Copper Tide")."""
    seen, titles = set(), []
    # A file named by the track numbers it holds names no song.
    tracks = [track for track in album.get("tracks") or [] if not NUMBERED_TRACKS.search(str(track.get("title") or ""))]
    performed = len(tracks) > 1 and all(_PERFORMER.match(str(track.get("title") or "")) for track in tracks)
    for track in tracks:
        title = " ".join((without_brackets(track.get("title")) or str(track.get("title") or "")).split())
        title = _PERFORMER.sub("", title) if performed else title
        key = fold(title)
        if len(key.replace(" ", "")) >= 6 and not _GENERIC_SONG.match(key) and key not in seen:
            seen.add(key)
            titles.append(title)
    return sorted(titles, key=lambda title: -len(fold(title)))[after:after + _SAMPLED_SONGS]


def _recording_sample_release(album: dict[str, object], mirror: _Mirror, fetched: dict[str, dict[str, object] | None]
                              ) -> tuple[dict[str, object] | None, dict[str, object] | None]:
    """Matcher 12: an album no title search finds, found by its songs. A few distinctive titles are searched as
    recordings (``sampled_titles``), then a few more when those lead to none (the longest titles are the most
    often misspelt); the releases at least two of them are on, those sharing the most first, are
    compared by their whole tracklists as a credit search's are, a release titled like the album, then the
    closest track count first. Only a certain release decides: (decision, release), else (None, None)."""
    shared: dict[str, tuple[dict[str, object], set[str]]] = {}
    for after in (0, _SAMPLED_SONGS):
        titles = sampled_titles(album, after=after)
        if len(titles) < _SHARED_SONGS and not shared:
            return None, None
        for title in titles:
            found = mirror.call("search_recording_releases", title)
            if found is None:
                return None, None
            for release in found.get("releases") or []:
                if release.get("id") and release.get("release_group_id"):
                    shared.setdefault(release["id"], (release, set()))[1].add(fold(title))
        result, release = _shared_release(album, shared, mirror, fetched) if titles else (None, None)
        if result or any(len(songs) >= _LEADING_SONGS for _release, songs in shared.values()):
            return result, release
    return None, None


def _shared_release(album: dict[str, object], shared: dict[str, tuple[dict[str, object], set[str]]],
                    mirror: _Mirror, fetched: dict[str, dict[str, object] | None]
                    ) -> tuple[dict[str, object] | None, dict[str, object] | None]:
    """The certain one of the releases sharing the most of the sampled songs: (decision, release)."""
    most = max((len(songs) for _release, songs in shared.values()), default=0)
    hits = [(release, min({title_agreement(album.get("title"), title) for title in
                           (release.get("title"), release.get("release_group_title")) if title} - {None},
                          key=TITLE_RANK.__getitem__, default="tracks"))
            for release, songs in sorted(shared.values(), key=lambda held: -len(held[1]))
            if len(songs) >= max(_SHARED_SONGS, most - 1)]
    compared = _best_hit(album, hits, mirror, fetched, compilation=True) if hits else None
    if not compared or compared[0] is None:
        return None, None
    best, release, _settled = compared
    result = _decision(album, {**best, "signals": set(best["signals"]) | {"recording_sample"}})
    return (result, release) if result["state"] == "release" else (None, None)


def artist_rename(local_name: str, results: list[dict[str, object]], releases: dict[str, dict[str, object]],
                  mirror: _Mirror, *, artist_known: bool = True) -> dict[str, object] | None | bool:
    """The local artist's MusicBrainz name, once one of its albums is decided to a release credited to one
    artist whose initials the local name is (matcher 12): every local album of the artist takes it (Edits
    Queue, 0443). None when no album confirms it, or when MusicBrainz has an artist named exactly as the
    local one (that artist may be another act) unless the credited artist goes by the local name (an alias);
    False when MusicBrainz is not answered. A name repeated ("OBK/OBK") is that name. For an artist MusicBrainz
    does not know, two or more albums decided for certain to releases of one other act, and none to anyone
    else's, rename it to that act (its name was wrong)."""
    parts = {part.strip() for part in re.split(r"[/;]", local_name)} - {""}
    name = parts.pop() if len(parts) == 1 else local_name
    for result in results:
        credit = (releases.get(result.get("release_mbid") or "") or {}).get("artist_credit") or []
        if result.get("state") != "release" or len(credit) != 1 or not credit[0].get("artist_mbid") \
                or not credit_initials_name(local_name, credit):
            continue
        found = mirror.call("search_artists", name)
        if found is None:
            return False
        if fold(name) in {fold(candidate.get("canonical_name")) for candidate in found.get("candidates") or []}:
            credited = mirror.call("lookup_artist", credit[0]["artist_mbid"], accept=("matched", "not_found"))
            if credited is None:
                return False
            aliases = (credited.get("artist") or {}).get("aliases") or []
            if fold(name) not in {fold(alias.get("name")) for alias in aliases}:
                return None
        return _rename(local_name, credit, result)
    return None if artist_known else _renamed_by_albums(local_name, results, releases)


def _rename(local_name: str, credit: list[dict[str, object]], result: dict[str, object]) -> dict[str, object]:
    return {"local_name": local_name, "credit_name": str(credit[0].get("name") or credit[0].get("artist_name")),
            "artist_mbid": credit[0]["artist_mbid"], "confirmed_by_album_id": result.get("local_album_id")}


def _renamed_by_albums(local_name: str, results: list[dict[str, object]],
                       releases: dict[str, dict[str, object]]) -> dict[str, object] | None:
    decided = [(result, (releases.get(result.get("release_mbid") or "") or {}).get("artist_credit") or [])
               for result in results if result.get("state") == "release"]
    acts = {tuple(part.get("artist_mbid") for part in credit) for _result, credit in decided}
    certain = [(result, credit) for result, credit in decided if _CERTAIN_SIGNALS <= set(result.get("signals") or ())]
    if len(acts) != 1 or len(certain) < 2 or len(certain[0][1]) != 1 or not certain[0][1][0].get("artist_mbid") \
            or " ".join(local_name.casefold().split()) in VA_NAMES:
        return None
    rename = _rename(local_name, certain[0][1], certain[0][0])
    return None if fold(rename["credit_name"]) == fold(local_name) else rename


def credit_initials_name(local_name: object, credit: list[dict[str, object]]) -> bool:
    """A local name of three or more capitals that are the credit's initials ("OBK" for "Orin Barrow
    Kale", or for three credited names): the credit is the artist's own (matcher 12). A name repeated
    ("OBK/OBK") is that name."""
    parts = {re.sub(r"[.\s]", "", part) for part in re.split(r"[/;]", str(local_name or ""))} - {""}
    local = parts.pop() if len(parts) == 1 else ""
    words = " ".join(str(part.get("name") or "") for part in credit or []).split()
    return len(local) >= 3 and local.isalpha() and local.isupper() \
        and "".join(word[0] for word in words if word[:1].isalpha()).upper() == local


# Albums a job searches by their songs.
_MAX_SAMPLED_ALBUMS = 3
_SAMPLED_DIAGNOSTICS = frozenset({"no_title_match", "tracks_differ", "title_only", "artist_differs"})


def _group_holds_more(album: dict[str, object], result: dict[str, object], release: dict[str, object],
                      mirror: _Mirror) -> bool:
    """Whether the closest edition of the album's group holds more of its files than ``release``, or as many with
    fewer tracks missing locally."""
    listing = mirror.call("release_group_editions", result["release_group_mbid"])
    closest = closest_edition(album, (listing or {}).get("releases") or [])
    if not closest:
        return False
    tracks = [track for disc in local_discs(album.get("tracks") or []) for track in disc]
    held, other = (pair_tracks(tracks, edition) for edition in (closest, release))
    return (len(held["pairing"]), -len(held["missing"])) > (len(other["pairing"]), -len(other["missing"]))


def _sample_unresolved(albums: list[dict[str, object]], results: list[dict[str, object]],
                       releases: dict[str, dict[str, object]], mirror: _Mirror, *, credited,
                       unasked: Iterable[int] = ()) -> None:
    """The recording-sample search for the first few albums still unresolved, then the first few decided only to
    a release group (no edition of it is the album's), which give way only to a release listing the whole album.
    A release whose credit ``credited`` does not accept as the album's is decided all the same, flagged
    ``artist_differs``; not on its titles or as a longer release when it is not titled like the album either.
    An album past those few, or one the credit searches did not reach (``unasked``), waits for the artist's next
    job, which asks it first: "no such title" would be a guess."""
    unresolved = [index for index, result in enumerate(results)
                  if result["state"] == "unresolved" and result.get("diagnostic") in _SAMPLED_DIAGNOSTICS]
    grouped = [index for index, result in enumerate(results)
               if result["state"] == "release_group" and "track_list" in result["signals"]
               and not result.get("disc_position")]
    fetched: dict[str, dict[str, object] | None] = {}
    for index in unresolved[:_MAX_SAMPLED_ALBUMS] + grouped[:_MAX_SAMPLED_ALBUMS]:
        found, release = _recording_sample_release(albums[index], mirror, fetched)
        if found is None:
            continue
        signals = set(found["signals"])
        if index in grouped and (not _CERTAIN_SIGNALS <= signals or "incomplete" in signals
                                 or _group_holds_more(albums[index], results[index], release, mirror)):
            continue
        own = credited(release)
        if not own and found.get("title_agreement") == "tracks" and (
                "incomplete" in signals or not signals & {"durations", "lengths_unknown"}):
            continue
        if not own:
            few = found.get("title_agreement") == "tracks" and "year" not in signals \
                and len(albums[index].get("tracks") or []) < _SONGS_ALONE
            found["signals"] = sorted(signals | {"artist_differs"} | ({"few_songs"} if few else set()))
        results[index] = found
        releases[release["id"]] = release
    for index in {*unresolved[_MAX_SAMPLED_ALBUMS:], *unasked}:
        if results[index]["state"] == "unresolved":
            results[index] = _unresolved(albums[index], "budget_exhausted")


# Releases an artist and title search lists that are compared with a Discogs release, by their track counts.
_LINK_SEARCH_RELEASES = 2


def musicbrainz_release_for_discogs(release: dict[str, object], mirror: _Mirror,
                                    fetched: dict[str, dict[str, object] | None]) -> dict[str, object] | None:
    """The MusicBrainz release a Discogs ``release`` is (0446): the one its URL relation names (of several, the
    first whose tracks agree), else one an artist and title search lists whose tracks agree with it, one by one in
    count and length (``_tracks_agree``). ``{state, release_mbid, how}``; None when the budget is spent."""
    linked = mirror.call("lookup_discogs_release_link", release["id"])
    if linked is None:
        return None
    tracks = release.get("tracks") or []
    mbids = linked.get("release_mbids") or []
    for mbid in mbids if len(mbids) > 1 else []:
        full = _tracklist(mbid, mirror, fetched)
        if full is False:
            return None
        if full and _tracks_agree(tracks, full):
            return {"state": "found", "release_mbid": mbid, "how": "url_relation"}
    if mbids:
        return {"state": "found", "release_mbid": mbids[0], "how": "url_relation"}
    artist, title = next(iter(release.get("artists") or []), None), release.get("title")
    if artist and title and tracks:
        found = mirror.call("search_releases", title, credit_name=artist)
        if found is None:
            return None
        listed = [hit for hit in found.get("releases") or []
                  if hit.get("id") and int(hit.get("track_count") or 0) == len(tracks)]
        for hit in listed[:_LINK_SEARCH_RELEASES]:
            full = _tracklist(hit["id"], mirror, fetched)
            if full is False:
                return None
            if full and _tracks_agree(tracks, full):
                return {"state": "found", "release_mbid": hit["id"], "how": "tracks"}
    return {"state": "not_found", "release_mbid": None, "how": None}


def _tracklist(mbid: str, mirror: _Mirror, fetched: dict[str, dict[str, object] | None]):
    """A release's tracklist, asked for once; False when the budget is spent."""
    if mbid not in fetched:
        found = mirror.call("lookup_release_tracklist", mbid)
        if found is None:
            return False
        fetched[mbid] = found.get("release")
    return fetched[mbid]


def _tracks_agree(tracks: list[dict[str, object]], full: dict[str, object]) -> bool:
    """A Discogs tracklist and a MusicBrainz release, track by track: as many tracks, and each pair whose lengths
    are both known within max(3 s, 3%), at least half of them known."""
    remote = [track for medium in full.get("media") or [] for track in medium.get("tracks") or []]
    if not tracks or len(remote) != len(tracks):
        return False
    known = [(int(local["length"]), int(other["length"])) for local, other in zip(tracks, remote)
             if local.get("length") and other.get("length")]
    return 2 * len(known) >= len(tracks) and all(
        abs(local - other) <= max(3000, 0.03 * other) for local, other in known)


def _discogs_linked_unresolved(albums: list[dict[str, object]], results: list[dict[str, object]],
                               releases: dict[str, dict[str, object]], links: dict[int, dict[str, object]],
                               mirror: _Mirror, *, credited) -> None:
    """Each album left unresolved, or decided only to a release group, that Discogs found a release for
    (``discogs_release``): the MusicBrainz release that Discogs release is, kept per Discogs release (``link``,
    else asked and added to ``links``), is compared with the files as a search's release is, and decides only by
    the matcher's own rules. A release whose credit ``credited`` does not accept is flagged ``artist_differs``."""
    fetched: dict[str, dict[str, object] | None] = {}
    for index, (album, result) in enumerate(zip(albums, results)):
        discogs = album.get("discogs_release")
        if not discogs or not (result["state"] == "release_group" or (
                result["state"] == "unresolved" and result.get("diagnostic") not in {"duplicate", "budget_exhausted"})):
            continue
        # Kept from an earlier job, or asked for another album of this job (two copies share a release).
        answer = discogs.get("link") or links.get(int(discogs["id"]))
        if answer is None:
            answer = musicbrainz_release_for_discogs(discogs, mirror, fetched)
            if answer is None:
                return
            links[int(discogs["id"])] = answer
        if answer["state"] != "found":
            continue
        full = _tracklist(answer["release_mbid"], mirror, fetched)
        if full is False:
            return
        if not full or not full.get("release_group_id"):
            continue
        hit = {"id": full["id"], "title": full.get("title"), "date": full.get("date"),
               "release_group_id": full["release_group_id"],
               "track_count": sum(len(medium.get("tracks") or []) for medium in full.get("media") or [])}
        agreement = title_agreement(album.get("title"), full.get("title")) or "tracks"
        compared = _best_hit(album, [(hit, agreement)], mirror, fetched)
        if compared is None:
            return
        best, release, _settled = compared
        if best is None:
            continue
        found = _decision(album, {**best, "signals": set(best["signals"]) | {"discogs_link"}})
        if found["state"] != "release":
            continue
        if not credited(release):
            found["signals"] = sorted(set(found["signals"]) | {"artist_differs"})
        results[index] = found
        releases[release["id"]] = release


def _release_or_disc(album: dict[str, object], release: dict[str, object], full: dict[str, object],
                     agreement: str) -> dict[str, object] | None:
    """The album against the whole release, and against each disc of a multi-disc one: the evidence that agrees
    best, with the ``remote`` it compared; None for another version of the album."""
    media = [medium for medium in full.get("media") or [] if medium.get("tracks")]
    if box_set_discs_agree(album.get("tracks") or [], media):
        # Discs of a box set, by the box's own disc numbers: the box, its other discs missing (matcher 12).
        signals = {"box_set_discs", "incomplete", "track_list", "durations"}
        return {"title": agreement, "group": {"id": release["release_group_id"]}, "signals": signals,
                "level": album_level(agreement, signals), "release_id": release["id"], "disc": None,
                "remote": {"first_release_date": release.get("date"),
                           "tracks": [track for medium in media for track in medium["tracks"]]}}
    trials = [(None, [track for medium in media for track in medium["tracks"]])]
    if len(media) > 1:
        trials += [(int(medium.get("position") or index), medium["tracks"]) for index, medium in enumerate(media, 1)]
    best = None
    for disc, tracks in trials:
        remote = {"first_release_date": release.get("date"), "tracks": tracks}
        signals = release_signals(album, remote)
        if disc is None and "tracks_differ" not in signals and _names_another_version(album, release):
            return None
        if disc is not None and not _CERTAIN_SIGNALS <= signals:
            continue
        level = album_level(agreement, signals)
        if agreement == "tracks" and level is None and _CERTAIN_SIGNALS <= signals and "tracks_differ" not in signals \
                and len(tracks) >= _EVERY_TITLE_SONGS and _lengths_near_in_place(album, tracks) \
                and _titles_in_place(album, tracks) >= _TITLES_SHARE * len(tracks):
            # Titled otherwise, its lengths another rip's, but listing the album's songs in order.
            level = "strong"
        evidence = {"title": agreement, "group": {"id": release["release_group_id"]}, "signals": signals,
                    "level": level, "release_id": release["id"], "disc": disc, "remote": remote}
        if best is None or album_rank(evidence) > album_rank(best):
            best = evidence
    return best


def _names_artist(local_name: str, credits: list[dict[str, object]], mirror: _Mirror, related: dict[str, bool], *,
                  aliases: bool) -> bool:
    """A credit naming the local artist itself: by name, family name, its initials, as its ensemble, or
    (``aliases``) by an alias MusicBrainz records."""
    return credit_names_artist(local_name, credits) or _family_name_names_artist(local_name, credits) \
        or credit_initials_name(local_name, credits) \
        or _ensemble_names_artist(local_name, credits) \
        or (aliases and _alias_names_artist(local_name, credits, mirror, related))


def _contained_names_artist(local_name: str, credits: list[dict[str, object]]) -> bool:
    """Another credit of the same act (matcher 11): a name leading with the local one whole, or led by it
    ("Lantern Collective" and "Lantern Collective II", "Ada North" and "Ada North Project"). A name only
    ending another ("Orinov" in "Ilya Orinov") is a family name, which a solo name never is; Various Artists
    names no act on either side."""
    if " ".join(local_name.casefold().split()) in VA_NAMES:
        return False
    local = fold(local_name).split()
    return any(_leads(words, local) or _leads(local, words)
               for part in credits for name in (part.get("name"), part.get("artist_name"))
               if name and " ".join(str(name).casefold().split()) not in VA_NAMES
               for words in [fold(name).split()])


def _leads(longer: list[str], shorter: list[str]) -> bool:
    return bool(shorter) and len(longer) > len(shorter) and longer[:len(shorter)] == shorter


# Release groups a title and artist search compares, in MusicBrainz's order.
_MAX_TITLE_AND_ARTIST_GROUPS = 3


def _release_by_title_and_artist(album: dict[str, object], local_name: str, mirror: _Mirror,
                                 related: dict[str, bool]) -> tuple[dict[str, object], dict[str, object] | None] | None:
    """When the release searches find none of the artist's releases, its release groups titled like the album
    and credited like the artist, from the release-group index (matcher 11). A group counts only when its
    credit is the artist's or the same act's, and decides only through the usual track checks; the same
    act's is flagged "artist_differs". None when no group decides."""
    searched = _title_and_artist_search(album, local_name)
    if searched is None:
        return None
    title, local_name = searched
    found = mirror.call("search_release_groups", title, local_name)
    if found is None:
        return _unresolved(album, "budget_exhausted"), None
    candidates = []
    for group in found.get("release_groups") or []:
        credits = group.get("credits") or []
        agreement = title_agreement(album["title"], group.get("title"),
                                    (local_name, *(part["name"] for part in credits if part.get("name"))))
        if not agreement:
            continue
        own = _names_artist(local_name, credits, mirror, related, aliases=True)
        if own or _contained_names_artist(local_name, credits):
            candidates.append((group, agreement, own))
    for group, agreement, _own in candidates:
        note_candidate(mirror, album, group, agreement, artist=credit_text(group.get("credits")))
    for group, agreement, own in candidates[:_MAX_TITLE_AND_ARTIST_GROUPS]:
        if _names_another_version(album, {"title": group.get("title"), "date": group.get("first_release_date")}):
            continue
        evidence = {"title": agreement, "group": {"id": group["id"]},
                    "remote": {"first_release_date": group.get("first_release_date")}, "signals": set(),
                    "level": album_level(agreement, set()), "release_id": None, "disc": None}
        if _fetch_tracks(evidence, album, mirror) is None:
            return _unresolved(album, "budget_exhausted"), None
        result = _decision(album, evidence)
        if result["state"] != "release":
            continue
        looked_up = mirror.call("lookup_release_tracklist", evidence["release_id"])
        if looked_up is None:
            return _unresolved(album, "budget_exhausted"), None
        if not looked_up.get("release"):
            continue
        if not evidence.get("disc"):
            # One disc of the release in full: that disc, from the tracklist just looked up (matcher 12).
            disc = _release_or_disc(album, {"id": evidence["release_id"], "release_group_id": group["id"],
                                            "date": evidence["remote"].get("first_release_date")},
                                    looked_up["release"], agreement)
            if disc and disc["disc"] and album_rank(disc) > album_rank(evidence):
                disc.pop("remote")
                result = _decision(album, {**evidence, **disc, "group": evidence["group"]})
        if not own:
            result["signals"] = sorted(set(result["signals"]) | {"artist_differs"})
        return result, looked_up["release"]
    return None


def _title_and_artist_search(album: dict[str, object], local_name: str) -> tuple[str, str] | None:
    """The album title and artist name a release-group search asks for: the tags', else, when the tags name
    no usable artist (none, a placeholder or a display name such as "Various Artists"), the album folder's
    ("Artist - Year - Album", "Year - Album" under the artist's folder). A folder artist is only a search hint:
    a group decides only when its credit names it. None when nothing names an artist."""
    def names_an_artist(name: str) -> bool:
        return bool(name) and not is_placeholder("artist", name) and " ".join(name.casefold().split()) not in VA_NAMES

    title = str(album.get("title") or "").strip()
    if names_an_artist(local_name.strip()):
        return title, local_name.strip()
    folder = next((track.get("folder") for track in album.get("tracks") or [] if track.get("folder")), None)
    hint = parse_album_folder(folder) if folder else {}
    if not names_an_artist(str(hint.get("artist_hint") or "")):
        return None
    return (hint.get("album") if not title or is_placeholder("album", title) else title) or title, hint["artist_hint"]


_SEARCHED_AGAIN = frozenset({"no_title_match", "title_only", "tracks_differ"})


def _search_unmatched_titles(albums: list[dict[str, object]], results: list[dict[str, object]], local_name: str,
                             mirror: _Mirror) -> dict[str, dict[str, object]]:
    """Each album of a known artist its own groups leave without a release (none titled like it, matcher 11;
    a group with no edition of its own, or titled like it with other tracks, matcher 12), searched by title
    and artist name: the index finds a group an artist's long list of groups may not reach. A release it
    decides replaces the album's result. Stops when the budget is spent. Returns the releases decided."""
    releases, related = {}, {}
    for index, result in enumerate(results):
        if not (result["state"] == "release_group"
                or (result["state"] == "unresolved" and result["diagnostic"] in _SEARCHED_AGAIN)):
            continue
        found = _release_by_title_and_artist(albums[index], local_name, mirror, related)
        if found is None:
            continue
        decided, release = found
        if decided["diagnostic"] == "budget_exhausted":
            results[index] = decided  # asked again on the next sync
            break
        if release and decided["state"] == "release":
            results[index] = decided
            releases[release["id"]] = release
    return releases


def _alias_names_artist(local_name: str, credits: list[dict[str, object]], mirror: _Mirror,
                        related: dict[str, bool]) -> bool:
    """Whether a credited artist's alias names the local artist or one of its participants;
    each credited artist is looked up once per job."""
    local = set().union(*(name_keys(name) for name in (local_name, *collaboration_participants(local_name))))
    for part in credits:
        mbid = part.get("artist_mbid")
        if mbid and mbid not in related:
            found = mirror.call("lookup_artist", mbid, accept=("matched", "not_found"))
            if found is None:
                return False
            aliases = [alias.get("name") for alias in (found.get("artist") or {}).get("aliases") or []]
            related[mbid] = any(name_keys(alias) & local for alias in aliases if alias)
        if mbid and related.get(mbid):
            return True
    return False


# A performer's own group: "Ada North Quartet", "Ada North Big Band".
_ENSEMBLE_WORDS = re.compile(r"\s+(?:duo|trio|quartet|quintet|sextet|septet|octet|band|big band|orchestra|ensemble|"
                             r"group|project)$", re.IGNORECASE)


def _ensemble_names_artist(local_name: str, credits: list[dict[str, object]]) -> bool:
    """A credit naming the local artist's ensemble: the artist's name and an ensemble word."""
    local = name_keys(local_name)
    return any(_ENSEMBLE_WORDS.search(str(part.get(key) or "")) and name_keys(
        _ENSEMBLE_WORDS.sub("", str(part.get(key) or ""))) & local
               for part in credits for key in ("name", "artist_name"))


def _family_name_names_artist(local_name: str, credits: list[dict[str, object]]) -> bool:
    """A one-word participant of a local collaboration ("Orinov feat. Vale") names the credited
    artist whose family name it is ("Ilya Orinov")."""
    single = {fold(part) for part in collaboration_participants(local_name) if len(fold(part).split()) == 1}
    return any(len(words) > 1 and words[-1] in single
               for part in credits for name in (part.get("name"), part.get("artist_name")) if name
               for words in [fold(name).split()])


_YEAR_IN_TITLE = re.compile(r"\b(?:19|20)\d{2}\b")


def box_set_discs_agree(tracks: list[dict[str, object]], media: list[dict[str, object]]) -> bool:
    """The album's files on two or more discs of a release of more, by the release's disc numbers, each disc
    the release's own track by track: the same titles and lengths (``track_length_agrees``)."""
    by_disc: dict[int, list[dict[str, object]]] = defaultdict(list)
    for track in tracks:
        by_disc[int(track.get("disc_number") or 0)].append(track)
    numbered = {int(medium.get("position") or 0): medium.get("tracks") or [] for medium in media}
    if len(by_disc) < 2 or len(numbered) <= len(by_disc) or not set(by_disc) <= set(numbered) - {0}:
        return False
    for disc, files in by_disc.items():
        listed = numbered[disc]
        files = sorted(files, key=lambda track: int(track.get("track_number") or 0))
        if len(files) != len(listed) or not all(
                same_track_title(local.get("title"), remote.get("title")) and track_length_agrees(local, remote)
                for local, remote in zip(files, listed)):
            return False
    return True


def _names_another_version(album: dict[str, object], release: dict[str, object]) -> bool:
    """A year in the local title that neither the release's titles nor its date have ("Lantern Gate 2021") names
    another version of the album, never this edition. A tag year alone does not: tags often carry the
    recording year; nor does the year of an edition ("2005 remaster"): a remaster is often released a year later."""
    return _years_missed(split_edition(album.get("title"))[0], release)


def _years_missed(text: object, release: dict[str, object]) -> bool:
    titles = " ".join(str(title) for title in (release.get("title"), release.get("release_group_title"),
                                               release.get("disc_title"), release.get("date")) if title)
    return bool(set(_YEAR_IN_TITLE.findall(str(text or ""))) - set(_YEAR_IN_TITLE.findall(titles)))


def _other_artists_release(album: dict[str, object], others: list[tuple[dict[str, object], str]],
                           mirror: _Mirror) -> tuple[dict[str, object], dict[str, object] | None]:
    """Another artist's release found by title alone is this album's only with every song and
    every length the same; the local artist tag is then wrong for this album, so the decision is
    flagged "artist_differs" and is never evidence of the local artist's own identity. Where releases of two artists
    fit equally well ("credit_rival"), the songs alone do not tell whose it is.
    G-ROW-20: a file tagged with its flagged folder album's title as artist ("folder_artist" names
    that album's artist) is decided even for one song when MusicBrainz credits that artist."""
    tracks = [track for disc in local_discs(album.get("tracks") or []) for track in disc]
    folder_artist = album.get("folder_artist")
    by_folder = [hit for hit in others if folder_artist and credit_names_artist(folder_artist, hit[0].get("credits") or [])]
    folder_ids = {release.get("id") for release, _agreement in by_folder}
    one_song = len(tracks) < 2
    if one_song:
        # One song with one length is no proof of another artist's release, unless the folder names
        # it; then only one release group of that artist may fit (more than one decides nothing).
        if not by_folder:
            return _unresolved(album, "artist_differs"), None
        others = by_folder
    fitting = []
    others = sorted(others, key=lambda hit: (abs(int(hit[0].get("track_count") or 0) - len(tracks)), TITLE_RANK[hit[1]]))
    others = list({release["id"]: (release, agreement) for release, agreement in others}.values())
    for release, agreement in others[:_releases_compared(others, len(tracks))]:
        if _names_another_version(album, release):
            continue
        found = mirror.call("lookup_release_tracklist", release["id"])
        if found is None:
            return _unresolved(album, "budget_exhausted"), None
        full = found.get("release")
        remote = [track for medium in (full or {}).get("media") or [] for track in medium.get("tracks") or []]
        year = year_of(album.get("year"))
        same_year = agreement == "exact" and year is not None and year_of(release.get("date")) == year
        if not full or not (same_tracklist(tracks, remote) or same_recordings(tracks, remote) or (
                same_year and _titles_in_place(album, remote) == len(tracks) and lengths_agree_in_place(tracks, remote))):
            continue
        signals = release_signals(album, {"first_release_date": release.get("date"), "tracks": remote})
        result = _decision(album, {"title": agreement, "group": {"id": release["release_group_id"]},
                                   "signals": signals | {"artist_differs"}
                                              | ({"folder_artist"} if release.get("id") in folder_ids else set()),
                                   "level": album_level(agreement, signals),
                                   "release_id": release["id"], "disc": None})
        if result["state"] == "release":
            fitting.append((result, full, (TITLE_RANK[agreement], "year" not in result["signals"])))
    if not fitting or one_song and len({result["release_group_mbid"] for result, _full, _fit in fitting}) > 1:
        return _unresolved(album, "artist_differs"), None
    result, full, fit = min(fitting, key=lambda entry: entry[2])
    if any(other_fit == fit and _credited_mbids(other) != _credited_mbids(full) for _result, other, other_fit in fitting):
        result["signals"] = sorted({*result["signals"], "credit_rival"})
    return result, full


def _credited_mbids(release: dict[str, object]) -> set[object]:
    return {part.get("artist_mbid") for part in release.get("artist_credit") or []}


def artistless_decisions(context: dict[str, object], outcome: dict[str, object]) -> dict[str, object]:
    """An album with no local artist (a compilation, an "A / B" split), searched by its album
    artist's name: a decision stands only on its track list, or every length in place, and on more than one
    song. A split's release must credit every side, on the album or on its songs, or the duo as one artist;
    a side credited nowhere needs the titles, count and lengths all to agree, and the year or every song in
    title and length (``_every_song_fits``). Anything less stays
    unresolved, never a guess."""
    local_name = str(context.get("local_name") or "")
    sides = [] if names_no_artist(local_name) else collaboration_participants(local_name)
    albums = {album.get("id"): album for album in context.get("albums") or []}
    releases = outcome.get("releases") or {}
    decided = []
    for result in outcome.get("albums") or []:
        album = albums.get(result.get("local_album_id")) or {"id": result.get("local_album_id"),
                                                               "title": result.get("local_title")}
        if result.get("state") != "unresolved":
            release = releases.get(result.get("release_mbid") or "") or {}
            credit = release.get("artist_credit") or []
            signals = set(result.get("signals") or ())
            if not signals & {"track_list", "lengths_proven"} or len(album.get("tracks") or ()) < 2:
                result = _unresolved(album, "title_only")
            elif len(sides) > 1 and not (result.get("state") == "release" and (
                    _sides_credited(local_name, sides, release, signals, every_song=_every_song_fits(album, result))
                    or any(same_collaboration(local_name, part.get("artist_name")) for part in credit))):
                result = _unresolved(album, "artist_differs")
        decided.append(result)
    return {**outcome, "albums": decided}


def _every_song_fits(album: dict[str, object], result: dict[str, object]) -> bool:
    """Three songs or more, each paired in the release's order with its own track, within 3 s of its length."""
    edition = result.get("edition") or {}
    pairing = edition.get("track_pairing") or []
    return edition.get("match_quality") == "order_exact" and len(album.get("tracks") or ()) == len(pairing) >= 3 \
        and not edition.get("unpaired_release_positions") and all(
            entry.get("length_delta_s") is not None and abs(entry["length_delta_s"]) <= 3 for entry in pairing)


def _sides_credited(local_name: str, sides: list[str], release: dict[str, object], signals: set[str],
                    *, every_song: bool = False) -> bool:
    """Whether the release credits the sides of a split, on the album or on its songs. A credited artist whose
    whole name is in the album artist's ("Mira y Tomas") covers the sides that name was split into."""
    credits = [release.get("artist_credit") or [], *(
        track.get("artist_credit") or [] for medium in release.get("media") or [] for track in medium.get("tracks") or [])]
    entries = {(part.get("name"), part.get("artist_name")): part for credit in credits for part in credit}
    whole = f" {fold(local_name)} "
    held = [name for part in entries for name in map(fold, part) if name and f" {name} " in whole]
    named = [credit_names_artist(side, list(entries.values())) or any(f" {fold(side)} " in f" {name} " for name in held)
             for side in sides]
    return all(named) or any(named) and _CERTAIN_SIGNALS | {"durations"} <= signals and ("year" in signals or every_song)


def names_no_artist(local_name: object) -> bool:
    """A display name or placeholder ("Various Artists", "VA", "Unknown Artist"): its albums are matched as
    albums with no artist are."""
    return " ".join(str(local_name or "").casefold().split()) in VA_NAMES or is_placeholder("artist", local_name) \
        or is_generic_artist(local_name)


def _unresolved(album: dict[str, object], diagnostic: str) -> dict[str, object]:
    return {"local_album_id": album.get("id"), "local_title": album.get("title"), "local_year": album.get("year"),
            "state": "unresolved",
            "release_group_mbid": None, "release_mbid": None, "disc_position": None, "signals": [],
            "diagnostic": diagnostic}


_TRACK_EVIDENCE = frozenset({"track_list", "durations"})
_NEAR_TITLES = frozenset({"fuzzy", "typo", "partial"})
# So many lengths in place decide beside an album title spelled nearly the same, whatever the year (matcher 18).
_MANY_LENGTHS = 10
_DECIDING_SIGNALS = frozenset({"durations", "track_count", "track_list", "year"})
_ONE_SONG_SIGNALS = frozenset({"durations", "track_list", "year"})


def _opens_next_years_release(album: dict[str, object], evidence: dict[str, object]) -> bool:
    """One song titled exactly as the album and as the release's first track, within 1 s of it, on a
    release dated the year after the album's own year (a song out before its release, matcher 12). The
    credit is checked as for every one-song album (_one_song_credited_elsewhere)."""
    remote = evidence.get("remote") or {}
    tracks, [song] = remote.get("tracks") or [], album.get("tracks") or [None]
    if evidence.get("title") != "exact" or not tracks or not song or not album.get("year"):
        return False
    first = tracks[0]
    released = year_of(remote.get("first_release_date"))
    return fold(song.get("title")) == fold(first.get("title")) == fold(album.get("title")) \
        and bool(song.get("duration_seconds")) and bool(first.get("length")) \
        and abs(float(song["duration_seconds"]) - float(first["length"]) / 1000) <= 1 \
        and released == int(album["year"]) + 1


# The one song of a release may differ this much from the album's one song: another rip or fade.
_ONE_SONG_SECONDS = 15


def _one_song_apart(album: dict[str, object], evidence: dict[str, object]) -> float | None:
    """The seconds between the album's one song and a release's only one; None without both lengths."""
    [song], listed = album["tracks"], (evidence.get("remote") or {}).get("tracks") or []
    if len(listed) != 1 or not listed[0].get("length") or not song.get("duration_seconds"):
        return None
    return abs(float(song["duration_seconds"]) - float(listed[0]["length"]) / 1000)


def _same_one_song(album: dict[str, object], evidence: dict[str, object]) -> bool:
    """One song, the only one of a release titled as the album, its title the same and its length within
    ``_ONE_SONG_SECONDS`` (matcher 13), in whatever year."""
    apart = _one_song_apart(album, evidence)
    return evidence.get("title") == "exact" and {"track_list", "track_count"} <= set(evidence["signals"]) \
        and apart is not None and apart <= _ONE_SONG_SECONDS


def _one_song_credited_elsewhere(album: dict[str, object], result: dict[str, object]) -> bool:
    """A one-song album decided to a release credited to another artist: never the album's (matcher 12). The
    artist its folder names, credited with the song (``folder_artist``, G-ROW-20), is the album's own."""
    signals = result.get("signals") or ()
    return len(album.get("tracks") or []) == 1 and result.get("state") in {"release", "release_group"} \
        and "artist_differs" in signals and "folder_artist" not in signals


def _decision(album: dict[str, object], evidence: dict[str, object]) -> dict[str, object]:
    signals = set(evidence.get("signals") or ())
    level = evidence.get("level")
    if not evidence.get("title") or not evidence.get("group"):
        return _unresolved(album, "no_title_match")
    if "tracks_differ" in signals and level is None:
        malformed = _heading_listed_as_track(album, evidence)
        # Refused by its songs' lengths alone: kept with the decision, with how many fit none of its tracks.
        return {**_unresolved(album, "musicbrainz_tracklist_malformed" if malformed else "tracks_differ"),
                "signals": sorted(signal for signal in signals if signal.startswith("lengths_refused"))}
    whole = bool(signals & {"whole_release_in_one_file", RELEASE_IN_SEVERAL_FILES, "long_works_in_place"}) and evidence.get("title") == "exact"
    if 0 < len(album.get("tracks") or []) <= 2 and "track_list" not in signals and not whole:
        # One or two songs prove nothing by a length, a year or a count: only their titles decide (matcher 12).
        return _unresolved(album, "tracks_differ")
    if len(album.get("tracks") or []) == 1 and not whole and (_one_song_apart(album, evidence) or 0) > _ONE_SONG_SECONDS:
        return _unresolved(album, "tracks_differ")
    if whole:
        # One file as long as the whole release, or long works of its lengths, under its title: that release
        # (matcher 12).
        level = "strong"
    elif len(album.get("tracks") or []) == 1 and not _ONE_SONG_SIGNALS <= signals:
        # One song matches only on everything: its title, its length and the year (its credit: see
        # _one_song_credited_elsewhere). Or the album's title song is the single's own album version.
        # (album_signals' "album_version", for a release titled exactly as the album).
        # A length MusicBrainz lacks is no difference: that song is matched, marked uncertain. A tag's year
        # never outweighs the song's title and length.
        if {"track_list", "track_count", "year", "lengths_unknown"} <= signals:
            signals = signals | {"one_song_length_unknown"}
        elif not _same_one_song(album, evidence):
            if ("album_version" not in signals or evidence.get("title") != "exact") \
                    and not _opens_next_years_release(album, evidence):
                return _unresolved(album, "tracks_differ")
            signals = signals | {"incomplete", "durations"}
            level = "strong"
    near = evidence.get("title") in _NEAR_TITLES
    if near:
        # A wrong match is worse than none: a title that only contains the album's or is
        # spelled near it decides on two signals, never on one; here its tracklist need not be one.
        found = signals & _DECIDING_SIGNALS
        contained_in_collection = evidence.get("title") == "partial" and any(
            str(kind).casefold() in {"compilation", "soundtrack"}
            for kind in evidence["group"].get("secondary_types") or ())
        if "tracks_differ" in signals or len(found) < 2 or (contained_in_collection and "durations" not in found):
            return _unresolved(album, "title_only")
        level = "strong"  # two signals: what "strong" means, the tracklist aside
    if level not in {"strong", "agree"}:
        return _unresolved(album, "title_only")
    if evidence.get("disc") and not signals & _TRACK_EVIDENCE:
        # One disc of a larger release is decided on its own tracks, as a whole album is.
        return _unresolved(album, "title_only")
    # An incomplete album (a few files of a longer release, each in its place) or an edition with
    # bonus files after or beside its own is certain without the release's track count.
    # Every length in place beside the album's own title is the release, its titles corrected; beside one
    # spelled nearly the same, with the year or from ten tracks (matcher 18).
    lengths_proven = {"lengths_proven", "track_count"} <= signals and (
        evidence.get("title") == "exact" or evidence.get("title") in {"fuzzy", "typo"}
        and ("year" in signals or len(album.get("tracks") or []) >= _MANY_LENGTHS))
    certain = level == "strong" and (_CERTAIN_SIGNALS <= signals or signals & EDITION_IN_ORDER_SIGNALS
                                     or lengths_proven or whole) and evidence.get("release_id")
    if album.get("derived") or any(track.get("derived") for track in album.get("tracks") or []):
        # Read through placeholder tags filled from file names: this album's own release, never
        # evidence of who its local artist is.
        signals = signals | {"file_names"}
    return {"local_album_id": album.get("id"), "local_title": album.get("title"), "local_year": album.get("year"),
            "state": "release" if certain else "release_group",
            "release_group_mbid": evidence["group"].get("id"),
            "release_mbid": evidence.get("release_id") if certain else None,
            "disc_position": evidence.get("disc"), "signals": sorted(signals), "diagnostic": None,
            # What a suggestion shows of it (0427), for an album unlinked by the user.
            "title_agreement": evidence.get("title"), "local_track_count": len(album.get("tracks") or []),
            # Part of an edition in another order keeps its release group; the edition is the user's choice.
            **({"suggestion": {"release_group_mbid": evidence["group"].get("id"),
                               "title_agreement": evidence.get("title")}}
               if not certain and "reordered_tracks" in signals else {})}


def _heading_listed_as_track(album: dict[str, object], evidence: dict[str, object]) -> bool:
    """MusicBrainz lists the album's heading as its first track: titled like the album or its
    release group, followed by one track per local file, none of which has a length."""
    tracks = (evidence.get("remote") or {}).get("tracks") or []
    first, rest = (tracks[0], tracks[1:]) if tracks else ({}, [])
    titles = {fold(title) for title in (album.get("title"), evidence["group"].get("title")) if title}
    return bool(rest) and len(rest) == len(album.get("tracks") or []) and fold(first.get("title")) in titles \
        and not any(track.get("length") for track in rest)


# A medium that is not part of the original album: "Bonus Disc", "Bonus CD", "Extras",
# "Live at …" on a deluxe edition. Plain "CD 2" says nothing.
_BONUS_MEDIUM = re.compile(r"\b(?:bonus|extras?|bonus\s+tracks?|b-sides|rarities|demos?)\b", re.IGNORECASE)


def _disc_agrees(local_tracks: list[dict[str, object]], medium: dict[str, object]) -> bool:
    remote = {"tracks": list(medium.get("tracks") or [])}
    if not remote["tracks"]:
        remote["track_count"] = medium.get("track_count")
        return bool(local_tracks) and abs(len(local_tracks) - int(medium.get("track_count") or 0)) <= 1
    signals = release_signals({"tracks": local_tracks}, remote)
    return "track_count" in signals and bool(signals & {"track_list", "durations"})


def _standard_song(track: dict[str, object], song: dict[str, object]) -> bool:
    """A track of an edition that is a song of the standard edition: the same recording, or the edition's own
    recording under the same title naming the same version (a remaster; a "(live)" or "(demo)" take is another,
    also where only its recording's note says so)."""
    recording = track.get("recording_id")
    if recording and recording == song.get("recording_id"):
        return True
    return same_track_title(track.get("title"), song.get("title")) \
        and _take_kinds(track) == _take_kinds(song)


def _take_kinds(track: dict[str, object]) -> set[str]:
    """The versions the title names, and the other performance the recording's note does. A note of another mix
    ("2011 mix", "5.1 mix") is a new edition's sound of the same song."""
    return version_kinds(track.get("title")) | version_kinds(f"({track.get('recording_note') or ''})") - {"remix"}


def edition_main_discs(editions: list[dict[str, object]] | None, matched: dict[str, object] | None,
                       local_count: int) -> dict[str, object] | None:
    """How many discs of the matched edition are the main album, from the release group's editions (their media
    with each track's title and recording). The standard edition is the earliest official one of those with the
    fewest discs. A later disc goes on with the album while the discs before it lack a song of the standard
    edition. A disc after all of those songs is a bonus disc ("standard_edition_songs": songs the album lacks, or
    its songs again as other takes), as is one MusicBrainz titles so ("medium_titles"). The main album ends at the
    last disc going on with it, every disc of an edition that never holds the standard edition whole
    ("extended_edition": the album spread over its discs, or cut into other tracks). None: the edition
    is not listed with as many discs as the local album, or is itself one of the fewest discs (the other evidence
    counts it)."""
    listed = [edition for edition in editions or [] if edition.get("media")]
    own = next((edition for edition in listed if edition.get("id") == (matched or {}).get("id")), None)
    if own is None or local_count < 2 or len(own["media"]) != local_count:
        return None
    fewest = min(len(edition["media"]) for edition in listed)
    if len(own["media"]) <= fewest:
        return None
    standard = min((edition for edition in listed if len(edition["media"]) == fewest), key=lambda edition: (
        edition.get("status") != "Official", not edition.get("date"), str(edition.get("date") or ""),
        str(edition.get("id") or "")))
    songs = [song for medium in standard["media"] for song in medium.get("tracks") or []]
    if not songs:
        return None
    titled = {medium.get("position"): bool(_BONUS_MEDIUM.search(str(medium.get("title") or "")))
              for medium in (matched or {}).get("media") or []}
    holds = [{number for number, song in enumerate(songs)
              if any(_standard_song(track, song) for track in medium.get("tracks") or [])} for medium in own["media"]]
    held: set[int] = set()
    main, reasons = 1, {}
    for index, (medium, here) in enumerate(zip(own["media"], holds), start=1):
        reason = None if index == 1 else "medium_titles" if titled.get(medium.get("position")) \
            else None if len(held) < len(songs) else "standard_edition_songs"
        if reason is None:
            main = index
        reasons[index] = reason
        held |= here
    return {"main_disc_count": main, "source": reasons.get(main + 1) or "extended_edition"}


def main_disc_count(local_discs: list[list[dict[str, object]]], *, original: dict[str, object] | None,
                    matched: dict[str, object] | None, fewest_discs: int | None = None,
                    editions: list[dict[str, object]] | None = None) -> dict[str, object] | None:
    """How many of the local album's discs, in order, are the main album.

    ``local_discs`` holds each local disc's tracks in disc order. Evidence order:
    first, the release group's editions where they list the matched edition (``edition_main_discs``), then
    0. the fewest audio discs any release of the group has: a one-disc version makes every
       later disc a bonus disc; when every version has two discs, both are the main album;
    1. the release group's original release: its media, matched to the local discs by
       track count and titles or lengths, are the main album and any later local disc is a
       bonus;
    2. medium titles on the matched release: media after the last one without bonus wording.
    None keeps today's local guess (no match, or no clear answer)."""
    if not local_discs:
        return None
    if len(local_discs) == 1:
        return {"main_disc_count": 1, "source": "single_disc"}
    if from_editions := edition_main_discs(editions, matched, len(local_discs)):
        return from_editions
    if fewest_discs:
        return {"main_disc_count": min(fewest_discs, len(local_discs)), "source": "fewest_discs"}
    media = (original or {}).get("media") or []
    if media and len(media) <= len(local_discs) and all(
            _disc_agrees(local_discs[index], medium) for index, medium in enumerate(media)):
        return {"main_disc_count": len(media), "source": "original_release"}
    matched_media = (matched or {}).get("media") or []
    if len(matched_media) == len(local_discs) and all(
            _disc_agrees(local, medium) for local, medium in zip(local_discs, matched_media)):
        bonus = [bool(_BONUS_MEDIUM.search(str(medium.get("title") or ""))) for medium in matched_media]
        if any(bonus) and not bonus[0] and bonus == sorted(bonus):
            # Main discs first, then only bonus discs.
            return {"main_disc_count": bonus.index(True), "source": "medium_titles"}
    return None


# A track artist the tag lost: only question marks or replacement characters ("??" in
# Latin-1 for 夜明), or empty.
_LOST_TEXT = re.compile(r"^[\s?�]*$")


def credit_text(credit: list[dict[str, object]]) -> str:
    """An artist credit as MusicBrainz writes it: each name followed by its join phrase. A name
    the next one starts with, joined as there ("A и " before "A и Orchestra"), is said once; an artist
    the credit repeats, once (collapsed_credit)."""
    credit = collapsed_credit(credit)
    spoken = [f"{part.get('name') or part.get('artist_name') or ''}{part.get('join_phrase') or ''}"
              for part in credit]
    return "".join(text for text, part, following in zip(spoken, credit, [*spoken[1:], ""])
                   if not (str(part.get("join_phrase") or "").strip()
                           and following.casefold().startswith(text.casefold()))).strip()


def release_type_label(primary_type: object, secondary_types: object) -> str | None:
    """The release type album details show: an Album with secondary types
    is only those ("Live", "Compilation"), a plain Album is "Album", and any other primary type
    stays first ("EP • Live", "Single"). None without types, so the local tag keeps showing."""
    primary = str(primary_type or "").strip()
    secondary = [str(kind).strip() for kind in secondary_types if str(kind or "").strip()] \
        if isinstance(secondary_types, (list, tuple)) else []
    parts = secondary if secondary and primary.casefold() == "album" else [primary, *secondary]
    return " • ".join(part for part in parts if part) or None


def paired_release_tracks(local_tracks: list[dict[str, object]], release: dict[str, object], *,
                          pairing: list[dict[str, object]] | None = None):
    """Each local track with the certainly matched release's track it is: a reordered album's local track takes
    the release track its stored ``pairing`` names; without a pairing, the release track at its own disc and
    position, only when the titles agree. Yields ``(track, (disc_number, track_number), release_track)``."""
    by_position = {(int(medium.get("position") or 1), int(track.get("position") or 0)): track
                   for medium in release.get("media") or [] for track in medium.get("tracks") or []}
    paired = {(int(item["disc_number"]), int(item["track_number"])): (item["release_disc"], item["release_position"])
              for item in pairing or []}
    disc_numbers = [track.get("disc_number") for track in local_tracks]
    untagged = untagged_disc(disc_numbers)
    for track in local_tracks:
        local = (local_disc_number(track.get("disc_number"), untagged), int(track.get("track_number") or 0))
        if paired:
            remote = by_position.get(paired.get(local))
        else:
            remote = by_position.get((local_medium(local[0], disc_numbers) + 1, local[1]))
            if remote and not same_track_title(track.get("title"), remote.get("title")):
                continue
        if remote:
            yield track, local, remote


def display_track_artists(local_tracks: list[dict[str, object]], release: dict[str, object], *,
                          pairing: list[dict[str, object]] | None = None) -> list[dict[str, object]]:
    """Track artists to show instead of unreadable tags, from the certainly matched release
    (paired_release_tracks). Readable local artists are never replaced. Display only:
    tags change through an approved correction."""
    shown = []
    for track, local, remote in paired_release_tracks(local_tracks, release, pairing=pairing):
        if not _LOST_TEXT.match(str(track.get("artist") or "")):
            continue
        text = credit_text(remote.get("artist_credit") or [])
        if text:
            shown.append({"disc_number": local[0],
                          "track_number": int(track.get("track_number") or 0), "artist": text,
                          "artist_mbids": [part["artist_mbid"] for part in remote.get("artist_credit") or []]})
    return shown


def display_track_recordings(local_tracks: list[dict[str, object]], release: dict[str, object], *,
                             pairing: list[dict[str, object]] | None = None) -> list[dict[str, object]]:
    """The recording of each local track the certainly matched release pairs (paired_release_tracks), by disc
    and track number: the key Album Details reads a track's cover credit by."""
    return [{"disc_number": local[0], "track_number": int(track.get("track_number") or 0),
             "recording_mbid": remote["recording_id"]}
            for track, local, remote in paired_release_tracks(local_tracks, release, pairing=pairing)
            if remote.get("recording_id")]


# How long after a job left albums waiting the artist's next job starts.
ASK_WAITING_AGAIN_IN = timedelta(minutes=5)


def decided_joins(outcomes: list[dict[str, object]]) -> bool:
    """Whether the job put an album's songs on another album (album_bonus_joins): the worker then applies it at once."""
    return any(join.get("state") == "joined" for outcome in outcomes for join in outcome.get("bonus_joins") or [])


class MusicBrainzAlbumReleaseProcessor:
    """Runs one album-release job: the leased artist's albums, per MusicBrainz artist."""

    def __init__(self, *, repository, client, discogs=None, now=None, lease_duration=None, max_attempts: int = 6,
                 sweep_interval=None) -> None:
        self._repository = repository
        self._client = client
        # Only with the operator's Discogs key: sub-section headings MusicBrainz lacks (S8).
        self._discogs = discogs
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._lease_duration = lease_duration or timedelta(minutes=10)
        self._max_attempts = max_attempts
        self._sweep_interval = sweep_interval or timedelta(minutes=15)
        self._last_sweep = None

    def queue_artist(self, local_artist_id: int) -> None:
        """The artist's own match was just decided: compare its albums again."""
        self._repository.enqueue(reason="artist_identity_changed", observed_at=self._now(),
                                 local_artist_id=local_artist_id, force=True)

    def queue_discogs_found(self, local_artist_id: int) -> None:
        """Discogs found releases for the artist's albums: those it left without a release are compared again,
        the MusicBrainz release each Discogs release is among their candidates (0446)."""
        self._repository.enqueue(reason="discogs_release_found", observed_at=self._now(),
                                 local_artist_id=local_artist_id)

    def process_next(self, *, worker_id: str, min_priority: int | None = None) -> dict[str, object]:
        """The next due job; with ``min_priority`` only the library owner's manual lookups, and no sweep."""
        observed_at = self._now()
        job = self._repository.claim_due_job(worker_id=worker_id, now=observed_at,
                                             lease_duration=self._lease_duration, min_priority=min_priority)
        if min_priority is not None and not job:
            return {"processed": False, "state": "idle"}
        if not job and (self._last_sweep is None or observed_at - self._last_sweep >= self._sweep_interval):
            # New identities, new albums, an older matcher or stale decisions. The weekly ones wait for a later sweep:
            # the first runs at the app's start.
            weekly, self._last_sweep = self._last_sweep is not None, observed_at
            if self._repository.enqueue(reason="album_release_sweep", observed_at=observed_at, weekly=weekly):
                job = self._repository.claim_due_job(worker_id=worker_id, now=observed_at,
                                                     lease_duration=self._lease_duration)
        if not job:
            retried = self._retry_discogs_sections(observed_at)
            if retried["processed"]:
                return retried
            stored = self._store_transliteration(observed_at)
            if stored["processed"]:
                return stored
            # Cover credits (0762): track recordings, then covered works' original bands.
            from music_app.services.musicbrainz_cover_credits import store_cover_credits

            covers = store_cover_credits(self._repository, self._client, observed_at=observed_at)
            if covers["processed"]:
                return covers
            # Network-free: the Latin titles search finds tracks by (0255).
            refreshed = self._repository.refresh_latin_titles()
            return {"processed": True, "state": "succeeded"} if refreshed else stored
        # Here, not above: these modules read this one's version.
        from music_app.services.musicbrainz_refused_data import CLASSIFICATION, record_what_is_accepted
        from music_app.services.musicbrainz_waiting_albums import CONTINUES, settle_waiting, waiting_first

        job_id = int(job["id"])
        if job.get("reason") == CERTAIN_ALBUM_ARTIST:
            self._repository.store_certain_album_artists(job_id=job_id, worker_id=worker_id, observed_at=observed_at)
            self._repository.finish(job_id=job_id, worker_id=worker_id, state="succeeded", classification="complete",
                                    observed_at=observed_at)
            return {"processed": True, "state": "succeeded", "job_id": job_id}
        outcomes, unasked = [], False
        try:
            contexts = self._repository.load_context(job_id=job_id, worker_id=worker_id)
        except CopiesOutOfDate:
            return wait_for_copies(self._repository, job_id=job_id, worker_id=worker_id, observed_at=observed_at)
        for context in map(waiting_first, contexts):
            outcome = resolve_album_releases(context, client=self._client)
            classification = str(outcome.get("classification") or "invalid_response")
            if classification != "complete":
                delay = retry_delay(classification, attempt_count=int(job.get("attempt_count") or 0),
                                    retry_after_seconds=outcome.get("retry_after_seconds"))
                exhausted = delay is None or int(job.get("attempt_count") or 0) >= self._max_attempts
                self._repository.finish(job_id=job_id, worker_id=worker_id,
                                        state="exhausted" if exhausted else "retry_wait",
                                        classification=classification, observed_at=observed_at,
                                        retry_at=None if exhausted else observed_at + delay,
                                        safe_error=str(outcome.get("safe_error") or "")[:1024] or None)
                result = {"processed": True, "state": "exhausted" if exhausted else "retry_wait",
                          "classification": classification, "job_id": job_id}
                if classification == "rate_limited" and delay is not None:
                    result["cooldown_seconds"] = delay.total_seconds()
                return result
            if job.get("target_kind") == "album" or (
                    not context.get("artist_mbid") and names_no_artist(context.get("local_name"))):
                outcome = artistless_decisions(context, outcome)
            self._add_discogs_sections(context, outcome)
            unasked |= settle_waiting(context, outcome, continues=job.get("reason") == CONTINUES)
            outcomes.append({**outcome, "artist_mbid": context.get("artist_mbid")})
        refused = record_what_is_accepted(
            self._repository, job_id=job_id, worker_id=worker_id, outcomes=outcomes, observed_at=observed_at,
            holding_release=[album["id"] for context in contexts for album in context.get("albums") or []
                             if album.get("stored_release") or album.get("stored_group")])
        self._repository.finish(job_id=job_id, worker_id=worker_id, state="succeeded", observed_at=observed_at,
                                **({"classification": CLASSIFICATION, "safe_error": refused[:1024]} if refused
                                   else {"classification": "complete"}))
        if job.get("local_artist_id") and unasked:
            # Albums the job's requests did not reach are asked first by the artist's next job, after a rest.
            # The sweep stays the backstop.
            self._repository.enqueue(reason=CONTINUES, observed_at=observed_at + ASK_WAITING_AGAIN_IN,
                                     local_artist_id=int(job["local_artist_id"]))
        self._size_new_series(observed_at)
        if job.get("target_kind") == "album":
            compared, waiting = self._repository.artistless_progress()
            logging.getLogger(__name__).info("Albums without an artist: %d compared, %d waiting.", compared, waiting)
        return {"processed": True, "state": "succeeded", "job_id": job_id,
                "local_artist_id": job.get("local_artist_id"), "local_album_id": job.get("local_album_id"),
                **({"joins": True} if decided_joins(outcomes) else {})}

    def _add_discogs_sections(self, context: dict[str, object], outcome: dict[str, object]) -> None:
        """A certainly matched album titled "A / B" whose MusicBrainz release names no media
        takes its sub-sections from Discogs. When Discogs (or the link lookup) is unavailable,
        the album is marked for the hourly retry and keeps what it had."""
        if self._discogs is None:
            return
        albums = {album.get("id"): album for album in context.get("albums") or [] if isinstance(album, dict)}
        for result in outcome.get("albums") or []:
            album = albums.get(result.get("local_album_id")) or {}
            release = (outcome.get("releases") or {}).get(result.get("release_mbid") or "")
            if not release or not wants_discogs_sections(album.get("title"), release):
                continue
            sections = self._discogs_sections(album, result["release_mbid"], release.get("barcode"),
                                              str(context.get("local_name") or ""))
            if sections is None:
                result["discogs_sections_unavailable"] = True
            else:
                result["track_sections"] = sections

    def _discogs_sections(self, album: dict[str, object], release_mbid: str, barcode: object,
                          artist_name: str) -> list[dict[str, object]] | None:
        """Sub-sections from the Discogs release MusicBrainz links to, else from the release a
        Discogs search certainly finds (barcode, then artist and title). ``[]`` is a
        definitive answer; None means a provider did not answer (timeout, 5xx, rate limit)."""
        link = self._client.lookup_release_discogs_id(release_mbid)
        if link.get("classification") not in {"complete", "not_found"}:
            return [] if link.get("classification") == "invalid_request" else None
        discs = local_discs(album.get("tracks") or [])
        if link.get("discogs_release_id"):
            found = self._discogs.release(link["discogs_release_id"])
            if found.get("classification") == "provider_unavailable":
                return None
            return discogs_sections(discs, found["release"]["tracks"]) if found.get("classification") == "complete" else []
        searched = search_certain_release(album, artist_name=artist_name, barcode=str(barcode or "") or None,
                                          discogs=self._discogs)
        if searched["classification"] == "provider_unavailable":
            return None
        # Only the matched disc's headings, when the album is one disc of the release.
        return searched["album"]["track_sections"] if searched["classification"] == "found" else []

    def _retry_discogs_sections(self, observed_at) -> dict[str, object]:
        """One " / " album whose Discogs check is due again."""
        due = self._repository.claim_section_retry(now=observed_at) if self._discogs is not None else None
        if not due:
            return {"processed": False, "state": "idle"}
        sections = self._discogs_sections(due, due["release_mbid"], due.get("barcode"), str(due.get("local_name") or ""))
        self._repository.store_section_retry(
            row=due, track_sections=sections, observed_at=observed_at,
            retry_at=None if sections is not None else section_retry_at(due["first_failed_at"], observed_at))
        return {"processed": True, "state": "succeeded"}

    def _store_transliteration(self, observed_at) -> dict[str, object]:
        """One certain release whose Latin tracklist is due (S7): its
        "transl-tracklisting" link, then the linked pseudo-release's tracklist, each asked
        once per release and reused for 30 days. A release none of whose local track or album
        titles needs a Latin form is stored as having none without asking; an album title alone
        asks too, for the release's language (0256). A failed ask stores nothing:
        the release rests a day and this pass ends."""
        due = self._repository.claim_transliteration(now=observed_at)
        if not due:
            return {"processed": False, "state": "idle"}
        transliteration_mbid, media, language = None, [], ""
        titles = [*(due.get("titles") or []), *(due.get("album_titles") or [])]
        if any(needs_transliteration(title) for title in titles):
            linked = self._client.lookup_release_transliteration(due["release_mbid"])
            if linked.get("classification") != "complete":
                return {"processed": False, "state": "idle"}
            transliteration_mbid, language = linked.get("transliteration_mbid"), linked.get("language") or ""
            if transliteration_mbid:
                found = self._client.lookup_release_tracklist(transliteration_mbid)
                if found.get("classification") != "complete":
                    return {"processed": False, "state": "idle"}
                media = transliteration_media(found["release"])
        self._repository.store_transliteration(release_mbid=due["release_mbid"], transliteration_mbid=transliteration_mbid,
                                               media=media, language=language, observed_at=observed_at)
        return {"processed": True, "state": "succeeded"}

    def _size_new_series(self, observed_at) -> None:
        """A list or an award names far more albums than a real album series
        (50 or more is "Featured In"). A series its type and name leave undecided
        is counted at most once per 30 days, up to the cutoff, however many albums share it;
        a failed count waits a day. An album's own series never needs this lookup."""
        for mbid in self._repository.unsized_series(limit=_SERIES_SIZED_PER_JOB, now=observed_at):
            found = self._client.lookup_series(mbid)
            complete = found.get("classification") == "complete"
            self._repository.store_series_size(
                mbid=mbid, member_count=found["series"]["member_count"] if complete else None,
                observed_at=observed_at)
            if not complete:
                return
