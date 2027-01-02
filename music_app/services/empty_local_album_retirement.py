"""Retirement of local album rows that no longer own any track.

A scan or watcher publication moves a track to another album row when its
identity changes (for example an edition or album-key change). The row it
leaves stays behind with zero tracks: it is in no gallery or Problematic Files
projection, but it still counts as an album. Retiring that row belongs to the
same transaction as the move.

A row with no track of any state is retired whatever it holds: the rows that hang on it go with it, by foreign key
or, for rows keyed by its album key, by library.delete_retired_album_key_rows
(migration 0431). Before that, a move carries what a person decided about the album (emptied_album_choices) and what
``CARRIED_TABLES`` lists (ratings, the artist identity and paid results) to each successor row its tracks went to; what a
successor holds itself stays. Where they went to several, each table says what is true of a part (``CarriedTable.split``).
A row that still holds a track, such as an album whose files are all missing ("Album not
found"), is never touched here.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from music_app.services.album_part_carry_over import _DISC_RAW_SQL, DISC_KEY_SQL
from music_app.services.discogs_album_matches_postgres import discogs_release_id_sql
from music_app.services.edit_tag_timings import persistence_stage
from music_app.services.emptied_album_choices import HOLDS_SQL, KINDS, UNUSED_MARKS_SQL, carry_choices

# Every table whose foreign key to library.local_albums cascades with the row. Retiring an empty album deletes
# them all, the choices a person made on it included; a move carries those (emptied_album_choices) and CARRIED_TABLES to
# the successor first (below). The live contract test checks that no foreign key is missing here.
ALBUM_CHILD_TABLES = frozenset(
    {
        "library.local_tracks",
        "library.local_album_featured_artists",
        "library.local_album_cover_candidate_snapshots",
        "library.cover_lookup_pasted_images",
        "library.album_cover_save_orders",
        # What the app found out about the album's cover and its other editions (0700, 0703), looked at anew for a successor.
        "library.album_cover_states",
        "library.album_cover_pictures",
        # The covers the app changed by itself on this album (0722): a record of this row's cover, which goes with it.
        "library.album_cover_changes",
        "library.album_cover_verdicts",
        "library.album_cover_pair_verdicts",
        "library.album_edition_checks",
        "library.album_edition_pictures",
        # What the album could contribute to MusicBrainz (Delivery 8), remade from its answers.
        "library.musicbrainz_contribution_items",
        # Derived from the album's own saved cover selection (0381); it goes with the album.
        "library.ordered_cover_sources",
        # Discogs fallback releases (Delivery 2).
        "library.local_album_discogs_releases",
        # Data correction summaries (S4), recomputed from tags and the release decision.
        "library.local_album_musicbrainz_corrections",
        "library.local_album_musicbrainz_correction_rows",
        # The Edits Queue's counts of those rows, one per album and section (0260); keyed to the album itself
        # since 0769, so a count never outlives the album whose rows it counts.
        "library.local_album_musicbrainz_correction_groups",
        # Why a change's last write left its file as it was (0961), with the change's album.
        "library.local_album_musicbrainz_correction_failures",
        # A started write still to be tried for the album (0972): its changes go with the album, and so does the try.
        "library.musicbrainz_write_tries",
        # Album Latin titles (S7, 0256), remade from the title by the background refresh.
        "library.local_album_latin_titles",
        # What Problematic Files proposes for an undecided album (0259), remade by a re-check.
        "library.local_album_artist_suggestions",
        # The matcher's proposals for Edits Queue (0281), remade by the next match.
        "library.local_album_musicbrainz_proposals",
        # Release groups MusicBrainz Info proposes for an undecided album (0427), remade by a re-check.
        "library.local_album_musicbrainz_release_suggestions",
        # Derived display rows, remade by their refreshes: disc-split sets (0279), separation parts (0422),
        # MusicBrainz leftovers (0288), file-name evidence (0285) and the Series tree (0398, 0957).
        "library.album_disc_split_displays",
        "library.album_separation_parts",
        "library.local_album_musicbrainz_leftovers",
        "library.local_album_filename_evidence",
        "library.series_tree_albums",
        "library.series_hidden_editions",
        # Discogs's answer for the album (0272) and the automatic artist lookup it queued (0403).
        "library.local_album_discogs_lookups",
        "ops.metadata_enrichment_jobs",
        # The Discogs edition that fits the album best (Delivery 4, 0530), compared again as the album is.
        "library.local_album_discogs_editions",
        # The album's one type, made from its answers and the user's choice, and that choice, which is carried.
        "library.local_album_types",
        "library.local_album_type_choices",
        # The owner's choices on the album and the matcher's MusicBrainz release decisions.
        "app.album_ratings",
        "library.local_album_additional_artworks",
        "app.album_disc_ratings",
        "library.local_album_artist_identities",
        "library.local_mbid_assertions",
        "library.local_album_musicbrainz_releases",
        "library.musicbrainz_contribution_flags",
        # The library owner's MusicBrainz lookups (S5) and approved data corrections (S4).
        "ops.musicbrainz_lookup_requests",
        "ops.musicbrainz_correction_queue",
        # The library owner's undo, skip and approval of data corrections (S4).
        "library.local_album_musicbrainz_correction_decisions",
        # A difference from the matched release, or an unlink, the user confirmed (0271).
        "library.local_album_tag_exceptions",
        "library.local_album_release_unlinks",
        # The user's choice to keep an Edit Tags merge as one album (0429).
        "library.album_keep_together",
        # The join album separation remembers for the family (0464), remade by the pass.
        "library.album_separation_joins",
        # Who of the band is on the album (0625), worked out by the lineup worker from stored facts: a new album row is
        # queued by its insert, and a row that takes another album's files by the evidence carried to it.
        "library.album_member_presence",
        # What each source says of that lineup (0626), written with it by the same worker.
        "library.album_lineup_sources",
        # Album research (Delivery 3), carried by a move: the source the user corrects the tags from (0521), the page
        # they gave (0519), the web pages found or given (0500), the facts read there (0502), the paid answers (0500),
        # what each question did on the web (0508) and the track lists copied from a page (0520).
        "library.album_tag_sources",
        "library.album_page_requests",
        "library.web_release_pages",
        "library.web_facts",
        "library.research_answers",
        "library.research_steps",
        "library.album_page_copies",
        # Whether the album was asked about (0526) and about its genre (0506): carried once it was, else made anew.
        "library.album_research_states",
        "library.genre_gaps",
        # Work, not a result: the album's next free look, queued anew for the row its files are in.
        "library.research_queue",
        # The album's look-up by sound (0955): what its songs are together, remade for the album the songs went
        # to while that one has no certain match. Each song's own sound (library.track_sounds) hangs on its track
        # and moves with it, so no song is asked again.
        "library.sound_lookups",
        # When an album's recordings are next worked out (Delivery 5, 0560): moved tracks make their new album due.
        "library.track_identity_albums",
        # Former wishes for an album's identity tags (Delivery 5, 0561); nothing reads them since 0575, so none is carried.
        "library.track_identity_tag_requests",
    }
)

# Tables whose rows stay when their album is retired: the foreign key clears their album key instead of deleting
# them. A move carries nothing of theirs to the successor row.
ALBUM_OUTLIVING_TABLES = frozenset(
    {
        # A finished split or conversion (0769). Without its album it is listed nowhere, but its old files are
        # still settled in the Recycle Bin and its Log History entry is still completed from this row.
        "library.replaced_file_changes",
    }
)

# True when the row (alias `album`) has no track of any state.
_NO_TRACK_SQL = """not exists (
      select 1 from library.local_tracks as track
      where track.album_id = album.id)"""
# True when the row (alias `album`) has no track of any state and is not a bonus album whose songs a bonus-only
# join put on its main album (album_bonus_joins, applied): that row stays, with its id, key and all it holds,
# for the songs to go back to.
RETIRABLE_EMPTY_ALBUM_PREDICATE_SQL = f"""{_NO_TRACK_SQL}
    and not exists (
      select 1 from library.album_bonus_joins as joined
      where joined.library_id = album.library_id and joined.bonus_album_key = album.album_key
        and joined.applied_at is not null)"""
# True when the row (alias `album`) holds a track: only such a row keeps an album's identity.
HOLDS_ALBUM_IDENTITY_SQL = f"not ({_NO_TRACK_SQL})"


# Vacated rows (alias `album`) with no track left, once with each successor row (alias `successor`), or once without
# any.
_VACATED_ALBUMS_SQL = f"""
    from unnest(%(album_ids)s::bigint[], %(successor_ids)s::bigint[])
      as move(album_id, successor_id)
    join library.local_albums as album on album.id = move.album_id
    left join library.local_albums as successor on successor.id = move.successor_id
    where {RETIRABLE_EMPTY_ALBUM_PREDICATE_SQL}
"""


# The emptied rows, once with each successor they have, as `vacated`. ``joined``: the successor holds other files too, as it
# was there before this transaction or takes several emptied rows; else it is the album, or a part of it, under another key.
# ``split``: the tracks went to several albums. ``takes_over``: true of one of them, which goes on with the album's history: a
# new row before one that was there, then the one with the most songs.
_MOVED_ALBUMS_SQL = f"""
    select moved.*, row_number() over (
             partition by moved.album_id order by moved.joined, case when moved.split then (
               select count(*) from library.local_tracks songs where songs.album_id = moved.successor_id) end desc,
             moved.successor_id) = 1 as takes_over
    from (
      select album.id as album_id, album.library_id, album.album_key,
             successor.id as successor_id, successor.album_key as successor_key,
             successor.first_seen_at <> now() or count(*) over (partition by successor.id) > 1 as joined,
             count(*) over (partition by album.id) > 1 as split
      {_VACATED_ALBUMS_SQL} and successor.library_id = album.library_id) moved
"""


def _holds_disc_sql(album_id: str, disc_key: str) -> str:
    """Whether a song on the album ``album_id`` is of the disc ``disc_key``."""
    return f"""exists (select 1 from library.local_tracks as tracks
                      left join library.local_track_files as files on files.track_id = tracks.id
                      {_DISC_RAW_SQL}
                      where tracks.album_id = {album_id} and {DISC_KEY_SQL} = {disc_key})"""


@dataclass(frozen=True)
class CarriedTable:
    """A table whose rows a move carries from an emptied album to its successor.

    In SQL, ``held`` is the emptied album's row and ``vacated`` the move (``_MOVED_ALBUMS_SQL``: album_id, library_id,
    album_key, successor_id, successor_key, joined, split, takes_over).

    ``keys``: what identifies a row beside its album, as the table's unique index has it: a column, or an expression with
    ``{}`` before its column. Where the successor has a row with the same keys, its own stays.
    ``copied``: the other columns, for a table without rows that others point at. The old row goes with its album, so the
    table's insert and delete triggers see both albums.
    ``moves``: the row itself goes over and keeps its ``id``; ``copied`` is then empty. Only update triggers fire.
    ``album``: the column that names the album: its key (beside library_id), or ``album_id``. A table with both an
    ``album_id`` and a ``library_id`` lists ``library_id`` in ``keys``.
    ``worth``: whether a row says anything to carry, asked of ``held`` alone; an album without such a row asks for no carry.
    ``when``: a further condition a row must meet to be carried, which may ask of the move as well.
    ``gives_way``: when the successor's own row (``own``) is no result and takes the carried columns instead.
    ``only_one``: a condition only one row of an album may meet (with ``{}`` as in ``keys``), and what the columns that
    make it true become where the successor has its own such row.
    ``split``: which of several albums that took the tracks a row goes to: each of them, unless this says otherwise. A row
    that ``moves`` can go to one alone.
    ``split_values``: what columns become there, where the row says something of the whole album that is true of no part.
    ``index_where``: the condition of the table's unique index, where that has one.
    """

    table: str
    keys: tuple[str, ...] = ()
    copied: tuple[str, ...] = ()
    moves: bool = False
    album: str = "album_key"
    worth: str = "true"
    when: str = "true"
    gives_way: str = "false"
    only_one: tuple[str, Mapping[str, str]] | None = None
    split: str = "true"
    split_values: Mapping[str, str] = field(default_factory=dict)
    index_where: str = ""

    def is_held(self) -> str:
        """Whether an emptied album (alias `album`) holds a row ``worth`` carrying, by the index that starts with the
        album. As a value, as in ``statement``."""
        of_album = ("held.album_id = album.id" if self.album == "album_id"
                    else f"held.library_id = album.library_id and held.{self.album} = album.album_key")
        return f"coalesce((select true from {self.table} held where {of_album} and {self.worth} limit 1), false)"

    def statement(self) -> str:
        def of(expression: str, row: str) -> str:
            return (expression if "{}" in expression else "{}" + expression).replace("{}", row)

        by_id = self.album == "album_id"
        old, new = ("vacated.album_id", "vacated.successor_id") if by_id else ("vacated.album_key", "vacated.successor_key")
        library = "" if by_id else "library_id, "
        # The successor's rows and the emptied album's, each by the index that starts with the album. The successor's as a
        # value: for an EXISTS test the planner may read the whole table once instead.
        at_successor = ("" if by_id else "own.library_id = vacated.library_id and ") + f"own.{self.album} = {new}"
        at_emptied = ("" if by_id else "held.library_id = vacated.library_id and ") + f"held.{self.album} = {old}"
        if self.split != "true":
            at_emptied += f" and (not vacated.split or {self.split})"
        values = {column: f"held.{column}" for column in (*(key for key in self.keys if "{}" not in key), *self.copied)}
        kept = ", vacated.split as was_split" if self.split_values else ""
        if self.only_one:
            one, otherwise = self.only_one
            kept += (f""", coalesce((select false from {self.table} own where {at_successor} and {of(one, "own.")} limit 1), true)
                     and row_number() over (partition by vacated.successor_id, {of(one, "held.")} order by vacated.album_id) = 1 as is_one""")
            values |= {column: f"case when held.is_one then held.{column} else {value} end" for column, value in otherwise.items()}
        values |= {column: f"case when held.was_split then {value} else {values.get(column, f'held.{column}')} end"
                   for column, value in self.split_values.items()}
        same_keys = "".join(f", {of(key, 'held.')}" for key in self.keys)
        # One of several emptied albums' rows with the same keys: the oldest album's.
        rows = f"""(select distinct on (vacated.successor_id{same_keys}) held.*, {new} as new_album{kept}
                    from vacated join {self.table} held on {at_emptied}
                    where {self.worth} and {self.when} order by vacated.successor_id{same_keys}, vacated.album_id) held"""
        if self.moves:
            taken = "".join(f" and {of(key, 'own.')} = {of(key, 'held.')}" for key in self.keys)
            changed = "".join(f", {column} = {values[column]}"
                              for column in dict.fromkeys((*(self.only_one[1] if self.only_one else ()), *self.split_values)))
            own = f"own.{self.album} = held.new_album" + ("" if by_id else " and own.library_id = held.library_id")
            return f"""update {self.table} carried set {self.album} = held.new_album{changed}
                from {rows} where carried.id = held.id
                  and coalesce((select false from {self.table} own where {own}{taken} limit 1), true)"""
        columns = ", ".join(values)
        settled = "nothing" if self.gives_way == "false" else (
            "update set " + ", ".join(f"{column} = excluded.{column}" for column in self.copied) + f" where {self.gives_way}")
        return f"""insert into {self.table} as own ({library}{self.album}, {columns})
                select {"" if by_id else "held.library_id, "}held.new_album, {", ".join(values.values())} from {rows}
                on conflict ({library}{self.album}{"".join(f", {of(key, '')}" for key in self.keys)}){f" where {self.index_where}" if self.index_where else ""} do {settled}"""


_RATING_COPY = ("rating", "provenance", "created_at", "updated_at", "metadata")


def _most_files_asked(asked_at: str) -> str:
    """Whether most of the successor's files were asked about (0526)."""
    return f"""(select 2 * count(asked.{asked_at}) > count(*) from library.local_tracks tracks
                left join library.research_asked_tracks asked on asked.track_id = tracks.id
                where tracks.album_id = vacated.successor_id)"""


# A source counts only while the album has that release or page.
_HAS_ITS_TAG_SOURCE = f"""exists (
    select 1 from library.local_albums albums where albums.id = vacated.album_id and case held.source
      when 'web' then exists (
        select 1 from library.web_release_pages pages
        where pages.library_id = albums.library_id and pages.album_key = albums.album_key and pages.url = held.reference
          and pages.rejected_at is null)
      when 'discogs' then {discogs_release_id_sql("albums")}::text = held.reference
      else exists (
        select 1 from library.local_album_musicbrainz_releases decision
        where decision.library_id = albums.library_id and decision.album_key = albums.album_key
          and decision.release_mbid::text = held.reference) end)"""
# The numbers of a split album's songs are still theirs where no two of the parts have a song of the same number; a fact about
# a song then goes to the part that has it.
_HAS_THE_SONG = """exists (
      select 1 from library.local_tracks songs where songs.album_id = vacated.successor_id
        and coalesce(songs.disc_number, 1) = held.disc_number and songs.track_number = held.track_number)
    and not exists (
      select 1 from vacated part join library.local_tracks songs on songs.album_id = part.successor_id
      where part.album_id = vacated.album_id
      group by coalesce(songs.disc_number, 1), songs.track_number having count(distinct part.successor_id) > 1)"""
_FACT_COPY = ("subject_kind", "value", "role", "url", "site", "page_title", "read_at", "confidence", "provider", "model",
             "musicbrainz_has_at", "basis", "written")
_FACT_KEYS = ("coalesce({}disc_number, 0)", "coalesce({}track_number, 0)", "field", "md5({}value)", "md5(coalesce({}role, ''))",
              "md5({}url)")
# Everything a move carries, one entry a table. A new table keyed by the album is added here when losing it would lose a
# choice of the user or a paid result; every such table is in ALBUM_CHILD_TABLES too.
CARRIED_TABLES = (
    CarriedTable("app.album_ratings", keys=("account_id",), copied=_RATING_COPY),
    CarriedTable("app.album_disc_ratings", keys=("account_id", "disc_key"), copied=_RATING_COPY,
                 split=_holds_disc_sql("vacated.successor_id", "held.disc_key")),
    # Whose album a part is by itself is asked again. One picked by hand went to each part before (emptied_album_choices).
    CarriedTable("library.local_album_artist_identities", copied=(
        "artist_mbid", "decision_source", "evidence", "tag_differs", "matcher_version", "created_at", "updated_at",
        "decided_by_account_id", "decided_at"), split="false"),
    # Album research. An album that was asked about stays so under its new key: nothing asks again by itself. Joined to
    # files nobody asked about, the album is as asked as most of its files are. Of a split album, what was found about the
    # whole of it stays, as its history, with the part that takes over; the source its tags were corrected from and the page
    # its owner gave are a release that no part is for certain.
    CarriedTable("library.album_tag_sources", copied=("source", "reference", "chosen_by_account_id", "chosen_at"),
                 when=_HAS_ITS_TAG_SOURCE, split="false"),
    CarriedTable("library.album_page_requests", copied=(
        "url", "state", "message", "page", "requested_by_account_id", "requested_at", "run_id", "attempt_count",
        "next_attempt_at", "pasted"), split="false"),
    # A page that was refused for the album is refused for each part. Another one proves and pairs none of a part's files.
    CarriedTable("library.web_release_pages", keys=("md5({}url)",), copied=(
        "url", "site", "title", "artist", "release_year", "label", "lineup", "tracks", "proves_album", "observed_at",
        "names_tracks", "match_kind", "difference", "match_note", "cuts", "file_count", "rejected_at", "origin",
        "lacks_lengths", "from_search", "titles_cleaned", "file_pairs", "decided_by", "pairs_wait", "artists_own", "added_by",
        "added_at", "added_by_account_id", "catalogue_number"),
        only_one=("({}chosen_at is not null)", {"chosen_at": "null", "chosen_by_account_id": "null"}),
        split="(held.rejected_at is not null or vacated.takes_over)", split_values={
            "proves_album": "false", "names_tracks": "false", "match_kind": "null", "difference": "0", "match_note": "null",
            "cuts": "'[]'::jsonb", "file_count": "null", "lacks_lengths": "false", "file_pairs": "null", "decided_by": "null",
            "pairs_wait": "false", "chosen_at": "null", "chosen_by_account_id": "null"}),
    # A fact of one song names it by its number, which is another song's in an album with other files.
    CarriedTable("library.web_facts", moves=True, keys=_FACT_KEYS, when="(held.track_number is null or not vacated.joined)",
                 split=f"case when held.track_number is null then vacated.takes_over else {_HAS_THE_SONG} end"),
    # A genre is true of the other parts too.
    CarriedTable("library.web_facts", keys=_FACT_KEYS, copied=_FACT_COPY, worth="held.field = 'genre'", when="vacated.split",
                 split="not vacated.takes_over", index_where="album_key is not null"),
    # What the album's pages say about its artist.
    CarriedTable("library.web_facts", moves=True, album="told_by_album_key", keys=(
        "local_artist_id", "field", "md5({}value)", "md5(coalesce({}role, ''))", "md5({}url)"),
                 split="vacated.takes_over"),
    # Moved, as an inserted answer says that the album was asked about just now. Its signature stays that of the question
    # it answers: where the new title makes another question, the album's next look marks it as changed. Never copied, and of no
    # part the current answer.
    CarriedTable("library.research_answers", moves=True, keys=("evidence_signature",),
                 only_one=("{}is_current", {"is_current": "false"}),
                 split="vacated.takes_over", split_values={"is_current": "false"}),
    CarriedTable("library.research_steps", moves=True, keys=("id",), split="vacated.takes_over"),
    # What a page lists is the page's own, whichever album it is asked for.
    CarriedTable("library.album_page_copies", keys=("md5({}url)",), copied=("url", "page_hash", "answer", "model", "asked_at")),
    # Not its research group: the successor's own match sorts it into one.
    CarriedTable("library.album_research_states", copied=("state", "free_signature", "free_steps"), gives_way="own.state = 'waiting'",
                 worth="(held.state <> 'waiting' or held.free_signature is not null)",
                 when=f"(not vacated.joined or {_most_files_asked('album_asked_at')})",
                 # About a part there is another question now: it waits for its owner to search again.
                 split=f"held.state in ('unfinished', 'searched', 'changed') and {_most_files_asked('album_asked_at')}",
                 split_values={"state": "'changed'", "free_signature": "null", "free_steps": "'{}'::text[]"}),
    # Each part of a split album is checked for what it lacks as any new album is, and its files say that they were asked about.
    CarriedTable("library.genre_gaps", copied=("lacks", "found_at", "asked_at"), gives_way="own.asked_at is null",
                 worth="held.asked_at is not null", when=f"(not vacated.joined or {_most_files_asked('genre_asked_at')})",
                 split="false"),
    # An answer names the pictures and the album it is about, so it says nothing wrong of an album with other files or names,
    # nor of a part of a split one: each part has it, and nothing is paid for twice.
    CarriedTable("library.album_cover_verdicts", keys=("md5({}signature)",), copied=(
        "signature", "names_signature", "same_album", "verdict", "reason", "marked", "nothing_against", "second_opinion_due",
        "provider", "model", "judged_at", "weighed_hint", "clearly_wrong", "paper_strip", "second_look", "seen", "reread_at")),
    CarriedTable("library.album_cover_pair_verdicts", keys=("md5({}first_signature)", "md5({}second_signature)"), copied=(
        "first_signature", "second_signature", "names_signature", "same_album", "verdict", "original", "cleaner", "reason",
        "second_opinion_due", "question_version", "provider", "model", "judged_at", "paper_strip")),
    # The type the user chose for an album no source gives one, for each part of a split album too. It never replaces
    # what a source says of the successor.
    CarriedTable("library.local_album_type_choices", album="album_id", copied=("album_type", "chosen_by", "chosen_at"),
                 when="""not exists (select 1 from library.local_album_types types
                      where types.album_id = vacated.successor_id and types.source in ('musicbrainz', 'discogs'))"""),
)


# An album without a release has its place in an artist's subsection by its own row's id (0601). Each successor takes that
# place, unless it has a release or a place of its own there; the emptied row's own goes, as nothing gets its id again.
_CARRIED_PLACES_SQL = """insert into library.artist_subsection_albums
      (library_id, local_artist_id, release_key, subsection_id, assigned_by, assigned_at)
    select places.library_id, places.local_artist_id, 'album:' || vacated.successor_id, places.subsection_id,
           places.assigned_by, places.assigned_at
    from vacated join library.artist_subsection_albums places
      on places.library_id = vacated.library_id and places.release_key = 'album:' || vacated.album_id
    where coalesce((select types.release_key = 'album:' || types.album_id from library.local_album_types types
                    where types.album_id = vacated.successor_id), true)
    order by vacated.album_id
    on conflict do nothing"""
_LEFT_PLACES_SQL = """delete from library.artist_subsection_albums places using vacated
    where places.library_id = vacated.library_id and places.release_key = 'album:' || vacated.album_id"""


def carry_statement(tables: Iterable[CarriedTable] = CARRIED_TABLES) -> str:
    """All of it as one statement, so the moved albums are looked up once. The successors' tags are compared again, with
    the pages and answers they have now."""
    carried = "".join(f",\n carried_{place} as ({table.statement()})" for place, table in enumerate(tables))
    return f"""with vacated as materialized ({_MOVED_ALBUMS_SQL}){carried},
        carried_places as ({_CARRIED_PLACES_SQL}),
        left_places as ({_LEFT_PLACES_SQL})
        insert into library.musicbrainz_correction_refresh_marks (album_id) select distinct successor_id from vacated"""


_CARRY_SQL = carry_statement()


# The albums a move emptied: one short read, all that a move which left tracks behind costs.
_EMPTIED_ALBUMS_SQL = "select album.id" + _VACATED_ALBUMS_SQL
_HOLDS_RATING_SQL = " or ".join(table.is_held() for table in CARRIED_TABLES if "ratings" in table.table)
_HOLDS_CARRIED_SQL = " or ".join([*(table.is_held() for table in CARRIED_TABLES), """coalesce((
    select true from library.artist_subsection_albums places
    where places.library_id = album.library_id and places.release_key = 'album:' || album.id limit 1), false)"""])
# What an emptied album may hold: ratings, anything the carry takes along, and each of the choices of ``KINDS``.
_HELD = ("holds_rating", "holds_carried", *(kind.holds for kind in KINDS))
# Then, only when there is one: the albums its tracks went to, and what each holds. An album that holds nothing goes in
# the same statement.
_EMPTIED_CHOICES_SQL = f"""with emptied as materialized (
      select album.id, successor.album_key as successor_key, successor.artist_id as successor_artist_id,
             {_HOLDS_RATING_SQL} as holds_rating, {_HOLDS_CARRIED_SQL} as holds_carried, {HOLDS_SQL}
      {_VACATED_ALBUMS_SQL}
    ), gone as (
      delete from library.local_albums as retired using emptied
      where retired.id = emptied.id and not ({" or ".join(f"emptied.{holds}" for holds in _HELD)})
    )
    select * from emptied"""


# The tracks of the row (alias `vacated`) went to several albums. A disc rating goes to the one with the disc's songs.
_SPLIT_SQL = "vacated.id = any(%(split_ids)s::bigint[])"
# The ratings a retirement drops, as nobody can be asked: those of an album whose tracks went to no album, of a disc
# none of several took, and those a successor holds differently for the same account (and disc): another
# rating, or a row left with none (not rated, by hand), which the carry keeps.
_DROPPED_RATINGS_SQL = f"""
    select vacated.library_id, vacated.id, vacated.title, artists.name as artist, dropped.account_id, dropped.disc_key,
           dropped.rating, kept.rating as kept_rating, kept.held is not null as kept_held, taken.nobody
    from (select album.library_id, album.id, album.album_key, album.title, album.artist_id,
                 successor.id as successor_id, successor.album_key as successor_key
          {_VACATED_ALBUMS_SQL}) as vacated
    left join library.local_artists artists on artists.id = vacated.artist_id
    cross join lateral (
      select account_id, null::text as disc_key, rating from app.album_ratings
      where library_id = vacated.library_id and album_key = vacated.album_key and rating is not null
      union all
      select account_id, disc_key, rating from app.album_disc_ratings
      where library_id = vacated.library_id and album_key = vacated.album_key and rating is not null
    ) as dropped
    left join lateral (
      select rating, true as held from app.album_ratings
      where dropped.disc_key is null and library_id = vacated.library_id and album_key = vacated.successor_key
        and account_id = dropped.account_id
      union all
      select rating, true from app.album_disc_ratings
      where dropped.disc_key is not null and library_id = vacated.library_id and album_key = vacated.successor_key
        and account_id = dropped.account_id and disc_key = dropped.disc_key
    ) as kept on true
    cross join lateral (
      select case when vacated.successor_key is null then true
                  when dropped.disc_key is null or not {_SPLIT_SQL} then false
                  else not exists (
                    select 1 from unnest(%(album_ids)s::bigint[], %(successor_ids)s::bigint[]) as other(album_id, id)
                    where other.album_id = vacated.id and {_holds_disc_sql("other.id", "dropped.disc_key")})
             end as nobody,
             case when dropped.disc_key is null or not {_SPLIT_SQL} then true
                  else {_holds_disc_sql("vacated.successor_id", "dropped.disc_key")} end as here
    ) as taken
    where taken.nobody or taken.here and kept.held and kept.rating is distinct from dropped.rating
    order by vacated.library_id, vacated.title, dropped.disc_key nulls first
"""


def _log_dropped_ratings(connection: Any, parameters: Mapping[str, object]) -> None:
    """One Log History entry for each rating the retirement drops: the album, the rating dropped and the one
    that stayed (once for a disc none of several albums took). Written in the retirement's transaction."""
    from music_app.services.log_history_postgres import append_many

    entries: dict[int, list[dict[str, object]]] = {}
    nobodys: set[tuple[object, ...]] = set()
    for row in connection.execute(_DROPPED_RATINGS_SQL, parameters).fetchall():
        if row["nobody"]:
            rating = (row["id"], row["account_id"], row["disc_key"])
            if rating in nobodys:
                continue
            nobodys.add(rating)
        subject = f"Disc {row['disc_key']} rating" if row["disc_key"] else "Rating"
        stayed = ("no single album took its files" if row["nobody"]
                  else f"{row['kept_rating']} stayed on the album its files joined" if row["kept_rating"] is not None
                  else "the album its files joined is marked not rated")
        entries.setdefault(int(row["library_id"]), []).append({
            "action": "Rating dropped", "event_type": "album_rating_dropped", "source": "library",
            "album": str(row["title"] or ""), "artist": str(row["artist"] or ""), "level": "info",
            "message": f"{subject} {row['rating']} dropped: {stayed}."})
    for library_id, logged in entries.items():
        append_many(connection, library_id, logged)


def _successors(moves: Iterable[tuple[int, int | None]]) -> dict[str, list]:
    """Each vacated album once with every album its tracks went to; with None where all left without a new one.
    ``split_ids``: those whose tracks went to several."""
    successors: dict[int, set[int]] = {}
    for album_id, successor_id in moves:
        successors.setdefault(int(album_id), set()).update(() if successor_id is None else (successor_id,))
    rows = [(album_id, successor_id) for album_id in sorted(successors) for successor_id in sorted(successors[album_id]) or [None]]
    return {"album_ids": [album_id for album_id, _successor_id in rows],
            "successor_ids": [successor_id for _album_id, successor_id in rows],
            "split_ids": [album_id for album_id in sorted(successors) if len(successors[album_id]) > 1]}


def carry_vacated_local_albums(connection: Any, moves: Iterable[tuple[int, int | None]]) -> None:
    """Carry ``CARRIED_TABLES`` from each album row that ``moves`` left without a track to its successors. For a
    caller that deletes the emptied row itself, in the same transaction."""
    parameters = _successors(moves)
    if any(successor_id is not None for successor_id in parameters["successor_ids"]):
        connection.execute(_CARRY_SQL, parameters)


@persistence_stage("vacated_albums")
def retire_vacated_local_albums(
    connection: Any,
    moves: Iterable[tuple[int, int | None]],
    *,
    known_empty: bool = False,
) -> None:
    """Retire album rows that tracks moved out of and left empty, after carrying what a person decided about them
    (``KINDS``) and what else they hold (``CARRIED_TABLES``) to each successor.

    `moves` pairs each vacated album id with the album id a track moved to
    (None when it left the album without a new one). Call inside the
    publication transaction that made those moves. ``known_empty``: the caller knows that they left an album empty, so
    that is not asked first.

    One statement when no album was emptied; two for emptied ones that hold nothing. Else one more for the delete, one
    for each kind of choice held with one that finds the choices dropped (carry_choices) and one that queues the albums a
    split left to be matched again, one that carries everything else, and one for its ratings to be logged.
    """
    parameters = _successors(moves)
    if not parameters["album_ids"]:
        return
    if not known_empty and not connection.execute(_EMPTIED_ALBUMS_SQL, parameters).fetchall():
        return
    choices = [row for row in connection.execute(_EMPTIED_CHOICES_SQL, parameters).fetchall()
               if any(row[holds] for holds in _HELD)]
    if not choices:
        return
    carry_choices(connection, choices)
    if any(row["holds_rating"] for row in choices):
        _log_dropped_ratings(connection, parameters)
    if any(row["successor_key"] and row["holds_carried"] for row in choices):
        connection.execute(_CARRY_SQL, parameters)
    marks = ""
    if any(row["holds_separate_release"] for row in choices):
        marks = (f"with vacated as (select album.id, album.library_id, album.album_key {_VACATED_ALBUMS_SQL}),"
                 f" {UNUSED_MARKS_SQL}")
        parameters["emptied_ids"] = sorted({row["id"] for row in choices})
    connection.execute(
        f"""
        {marks}
        delete from library.local_albums as retired
        using (select album.id {_VACATED_ALBUMS_SQL}) as vacated
        where retired.id = vacated.id
        """,
        parameters,
    )
