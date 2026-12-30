"""Retirement of local album rows that no longer own any track.

A scan or watcher publication moves a track to another album row when its
identity changes (for example an edition or album-key change). The row it
leaves stays behind with zero tracks: it is in no gallery or Problematic Files
projection, but it still counts as an album. Retiring that row belongs to the
same transaction as the move.

A row with no track of any state is retired whatever it holds: the rows that hang on it go with it, by foreign key
or, for rows keyed by its album key, by library.delete_retired_album_key_rows
(migration 0431). Before that, a move carries what a person decided about the album (emptied_album_choices) and what
``CARRIED_TABLES`` lists (ratings, the artist identity and paid results) to the one successor row every moved track went
to; what the successor holds itself stays. A row that still holds a track, such as an album whose files are all missing ("Album not
found"), is never touched here.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from music_app.services.discogs_album_matches_postgres import discogs_release_id_sql
from music_app.services.edit_tag_timings import persistence_stage
from music_app.services.emptied_album_choices import HOLDS_SQL, UNUSED_MARKS_SQL, carry_choices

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
        # The library owner's wish for an album's identity tags as proposals (Delivery 5, 0561), carried by a move.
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


# Vacated rows (alias `album`) with no track left, with their single successor row (alias `successor`),
# when there is one.
_VACATED_ALBUMS_SQL = f"""
    from unnest(%(album_ids)s::bigint[], %(successor_ids)s::bigint[])
      as move(album_id, successor_id)
    join library.local_albums as album on album.id = move.album_id
    left join library.local_albums as successor on successor.id = move.successor_id
    where {RETIRABLE_EMPTY_ALBUM_PREDICATE_SQL}
"""


# The emptied rows that have a successor, as `vacated`. ``joined``: the successor holds other files too, as it was there
# before this transaction or takes several emptied rows; else it is the same album under another key.
_MOVED_ALBUMS_SQL = f"""
    select album.id as album_id, album.library_id, album.album_key,
           successor.id as successor_id, successor.album_key as successor_key,
           successor.first_seen_at <> now() or count(*) over (partition by successor.id) > 1 as joined
    {_VACATED_ALBUMS_SQL} and successor.library_id = album.library_id
"""


@dataclass(frozen=True)
class CarriedTable:
    """A table whose rows a move carries from an emptied album to its successor.

    In SQL, ``held`` is the emptied album's row and ``vacated`` the move (``_MOVED_ALBUMS_SQL``: album_id, library_id,
    album_key, successor_id, successor_key, joined).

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
        values = {column: f"held.{column}" for column in (*(key for key in self.keys if "{}" not in key), *self.copied)}
        kept = ""
        if self.only_one:
            one, otherwise = self.only_one
            kept = (f""", coalesce((select false from {self.table} own where {at_successor} and {of(one, "own.")} limit 1), true)
                     and row_number() over (partition by vacated.successor_id, {of(one, "held.")} order by vacated.album_id) = 1 as is_one""")
            values |= {column: f"case when held.is_one then held.{column} else {value} end" for column, value in otherwise.items()}
        same_keys = "".join(f", {of(key, 'held.')}" for key in self.keys)
        # One of several emptied albums' rows with the same keys: the oldest album's.
        rows = f"""(select distinct on (vacated.successor_id{same_keys}) held.*, {new} as new_album{kept}
                    from vacated join {self.table} held on {at_emptied}
                    where {self.worth} and {self.when} order by vacated.successor_id{same_keys}, vacated.album_id) held"""
        if self.moves:
            taken = "".join(f" and {of(key, 'own.')} = {of(key, 'held.')}" for key in self.keys)
            changed = "".join(f", {column} = {values[column]}" for column in (self.only_one[1] if self.only_one else ()))
            own = f"own.{self.album} = held.new_album" + ("" if by_id else " and own.library_id = held.library_id")
            return f"""update {self.table} carried set {self.album} = held.new_album{changed}
                from {rows} where carried.id = held.id
                  and coalesce((select false from {self.table} own where {own}{taken} limit 1), true)"""
        columns = ", ".join(values)
        settled = "nothing" if self.gives_way == "false" else (
            "update set " + ", ".join(f"{column} = excluded.{column}" for column in self.copied) + f" where {self.gives_way}")
        return f"""insert into {self.table} as own ({library}{self.album}, {columns})
                select {"" if by_id else "held.library_id, "}held.new_album, {", ".join(values.values())} from {rows}
                on conflict ({library}{self.album}{"".join(f", {of(key, '')}" for key in self.keys)}) do {settled}"""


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
# Everything a move carries, one entry a table. A new table keyed by the album is added here when losing it would lose a
# choice of the user or a paid result; every such table is in ALBUM_CHILD_TABLES too.
CARRIED_TABLES = (
    CarriedTable("app.album_ratings", keys=("account_id",), copied=_RATING_COPY),
    CarriedTable("app.album_disc_ratings", keys=("account_id", "disc_key"), copied=_RATING_COPY),
    CarriedTable("library.local_album_artist_identities", copied=(
        "artist_mbid", "decision_source", "evidence", "tag_differs", "matcher_version", "created_at", "updated_at",
        "decided_by_account_id", "decided_at")),
    # Album research. An album that was asked about stays so under its new key: nothing asks again by itself. Joined to
    # files nobody asked about, the album is as asked as most of its files are.
    CarriedTable("library.album_tag_sources", copied=("source", "reference", "chosen_by_account_id", "chosen_at"),
                 when=_HAS_ITS_TAG_SOURCE),
    CarriedTable("library.album_page_requests", copied=(
        "url", "state", "message", "page", "requested_by_account_id", "requested_at", "run_id", "attempt_count",
        "next_attempt_at", "pasted")),
    CarriedTable("library.web_release_pages", keys=("md5({}url)",), copied=(
        "url", "site", "title", "artist", "release_year", "label", "lineup", "tracks", "proves_album", "observed_at",
        "names_tracks", "match_kind", "difference", "match_note", "cuts", "file_count", "rejected_at", "origin",
        "lacks_lengths", "from_search", "titles_cleaned", "file_pairs", "decided_by", "pairs_wait", "artists_own", "added_by",
        "added_at", "added_by_account_id", "catalogue_number"),
        only_one=("({}chosen_at is not null)", {"chosen_at": "null", "chosen_by_account_id": "null"})),
    # A fact of one song names it by its number, which is another song's in an album with other files.
    CarriedTable("library.web_facts", moves=True, keys=(
        "coalesce({}disc_number, 0)", "coalesce({}track_number, 0)", "field", "md5({}value)", "md5(coalesce({}role, ''))",
        "md5({}url)"), when="(held.track_number is null or not vacated.joined)"),
    # What the album's pages say about its artist.
    CarriedTable("library.web_facts", moves=True, album="told_by_album_key", keys=(
        "local_artist_id", "field", "md5({}value)", "md5(coalesce({}role, ''))", "md5({}url)")),
    # Moved, as an inserted answer says that the album was asked about just now. Its signature stays that of the question
    # it answers: where the new title makes another question, the album's next look marks it as changed.
    CarriedTable("library.research_answers", moves=True, keys=("evidence_signature",),
                 only_one=("{}is_current", {"is_current": "false"})),
    CarriedTable("library.research_steps", moves=True, keys=("id",)),
    CarriedTable("library.album_page_copies", keys=("md5({}url)",), copied=("url", "page_hash", "answer", "model", "asked_at")),
    # Not its research group: the successor's own match sorts it into one.
    CarriedTable("library.album_research_states", copied=("state", "free_signature", "free_steps"), gives_way="own.state = 'waiting'",
                 worth="(held.state <> 'waiting' or held.free_signature is not null)",
                 when=f"(not vacated.joined or {_most_files_asked('album_asked_at')})"),
    CarriedTable("library.genre_gaps", copied=("lacks", "found_at", "asked_at"), gives_way="own.asked_at is null",
                 worth="held.asked_at is not null", when=f"(not vacated.joined or {_most_files_asked('genre_asked_at')})"),
    # An answer names the pictures and the album it is about, so it says nothing wrong of an album with other files or names.
    CarriedTable("library.album_cover_verdicts", keys=("md5({}signature)",), copied=(
        "signature", "names_signature", "same_album", "verdict", "reason", "marked", "nothing_against", "second_opinion_due",
        "provider", "model", "judged_at", "weighed_hint", "clearly_wrong", "paper_strip", "second_look", "seen", "reread_at")),
    CarriedTable("library.album_cover_pair_verdicts", keys=("md5({}first_signature)", "md5({}second_signature)"), copied=(
        "first_signature", "second_signature", "names_signature", "same_album", "verdict", "original", "cleaner", "reason",
        "second_opinion_due", "question_version", "provider", "model", "judged_at", "paper_strip")),
    # Without it the album's identity tags would leave the Edits Queue unsaid. The album alone is this table's key.
    CarriedTable("library.track_identity_tag_requests", album="album_id",
                 copied=("library_id", "requested_by_account_id", "requested_at")),
    # The type the user chose for an album no source gives one. It never replaces what a source says of the successor.
    CarriedTable("library.local_album_type_choices", album="album_id", copied=("album_type", "chosen_by", "chosen_at"),
                 when="""not exists (select 1 from library.local_album_types types
                      where types.album_id = vacated.successor_id and types.source in ('musicbrainz', 'discogs'))"""),
)


# An album without a release has its place in an artist's subsection by its own row's id (0601). The place names the
# successor from now on, unless that one has a release or a place of its own.
_CARRIED_SUBSECTION_PLACES_SQL = """update library.artist_subsection_albums carried set release_key = held.new_release_key
    from (select distinct on (places.local_artist_id, vacated.successor_id)
                 places.*, 'album:' || vacated.successor_id as new_release_key
          from vacated join library.artist_subsection_albums places
            on places.library_id = vacated.library_id and places.release_key = 'album:' || vacated.album_id
          where coalesce((select types.release_key = 'album:' || types.album_id from library.local_album_types types
                          where types.album_id = vacated.successor_id), true)
          order by places.local_artist_id, vacated.successor_id, vacated.album_id) held
    where carried.library_id = held.library_id and carried.local_artist_id = held.local_artist_id
      and carried.release_key = held.release_key
      and coalesce((select false from library.artist_subsection_albums own
                    where own.library_id = held.library_id and own.local_artist_id = held.local_artist_id
                      and own.release_key = held.new_release_key), true)"""


def carry_statement(tables: Iterable[CarriedTable] = CARRIED_TABLES) -> str:
    """All of it as one statement, so the moved albums are looked up once. The successors' tags are compared again, with
    the pages and answers they have now."""
    carried = "".join(f",\n carried_{place} as ({table.statement()})" for place, table in enumerate(tables))
    return f"""with vacated as materialized ({_MOVED_ALBUMS_SQL}){carried},
        carried_places as ({_CARRIED_SUBSECTION_PLACES_SQL})
        insert into library.musicbrainz_correction_refresh_marks (album_id) select distinct successor_id from vacated"""


_CARRY_SQL = carry_statement()


# The albums a move emptied: one short read, all that a move which left tracks behind costs.
_EMPTIED_ALBUMS_SQL = "select album.id" + _VACATED_ALBUMS_SQL
_HOLDS_RATING_SQL = " or ".join(table.is_held() for table in CARRIED_TABLES if "ratings" in table.table)
_HOLDS_CARRIED_SQL = " or ".join([*(table.is_held() for table in CARRIED_TABLES), """coalesce((
    select true from library.artist_subsection_albums places
    where places.library_id = album.library_id and places.release_key = 'album:' || album.id limit 1), false)"""])
# Then, only when there is one: the album its tracks went to, and what each holds of ratings, of anything the carry
# takes along, and of the choices of ``KINDS``.
_EMPTIED_CHOICES_SQL = f"""select album.id, successor.album_key as successor_key, {_HOLDS_RATING_SQL} as holds_rating,
    {_HOLDS_CARRIED_SQL} as holds_carried, {HOLDS_SQL}""" + _VACATED_ALBUMS_SQL


# The ratings a retirement drops, as nobody can be asked: those of an album whose tracks went to several albums
# (no successor is guessed), and those the successor holds differently for the same account (and disc): another
# rating, or a row left with none (not rated, by hand), which the carry keeps.
_DROPPED_RATINGS_SQL = f"""
    select vacated.library_id, vacated.title, artists.name as artist, dropped.disc_key, dropped.rating,
           kept.rating as kept_rating, kept.held is not null as kept_held, vacated.successor_key is null as several
    from (select album.library_id, album.album_key, album.title, album.artist_id,
                 successor.album_key as successor_key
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
    where vacated.successor_key is null or kept.held and kept.rating is distinct from dropped.rating
    order by vacated.library_id, vacated.title, dropped.disc_key nulls first
"""


def _log_dropped_ratings(connection: Any, parameters: Mapping[str, object]) -> None:
    """One Log History entry for each rating the retirement drops: the album, the rating dropped and the one
    that stayed. Written in the retirement's transaction."""
    from music_app.services.log_history_postgres import append_many

    entries: dict[int, list[dict[str, object]]] = {}
    for row in connection.execute(_DROPPED_RATINGS_SQL, parameters).fetchall():
        subject = f"Disc {row['disc_key']} rating" if row["disc_key"] else "Rating"
        stayed = ("no single album took its files" if row["several"]
                  else f"{row['kept_rating']} stayed on the album its files joined" if row["kept_rating"] is not None
                  else "the album its files joined is marked not rated")
        entries.setdefault(int(row["library_id"]), []).append({
            "action": "Rating dropped", "event_type": "album_rating_dropped", "source": "library",
            "album": str(row["title"] or ""), "artist": str(row["artist"] or ""), "level": "info",
            "message": f"{subject} {row['rating']} dropped: {stayed}."})
    for library_id, logged in entries.items():
        append_many(connection, library_id, logged)


def _single_successors(moves: Iterable[tuple[int, int | None]]) -> dict[str, list]:
    """Each vacated album with the one album its tracks went to; None where they went to several, or to none."""
    successors: dict[int, set[int | None]] = {}
    for album_id, successor_id in moves:
        successors.setdefault(int(album_id), set()).add(successor_id)
    return {"album_ids": sorted(successors),
            "successor_ids": [next(iter(successors[album_id])) if len(successors[album_id]) == 1 else None
                              for album_id in sorted(successors)]}


def carry_vacated_local_albums(connection: Any, moves: Iterable[tuple[int, int | None]]) -> None:
    """Carry ``CARRIED_TABLES`` from each album row that ``moves`` left without a track to its single successor. For a
    caller that deletes the emptied row itself, in the same transaction."""
    _carry(connection, _single_successors(moves))


def _carry(connection: Any, parameters: Mapping[str, list]) -> None:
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
    (``KINDS``) and what else they hold (``CARRIED_TABLES``) to a single successor.

    `moves` pairs each vacated album id with the album id a track moved to
    (None when it left the album without a new one). Call inside the
    publication transaction that made those moves. ``known_empty``: the caller knows that they left an album empty, so
    that is not asked first.

    One statement when no album was emptied; for an emptied one three, one more for each kind of choice it holds with
    one that finds the choices dropped (carry_choices), one that carries everything else it holds when its tracks went
    to one album, and one for its ratings to be logged.
    """
    parameters = _single_successors(moves)
    if not parameters["album_ids"]:
        return
    if not known_empty and not connection.execute(_EMPTIED_ALBUMS_SQL, parameters).fetchall():
        return
    choices = connection.execute(_EMPTIED_CHOICES_SQL, parameters).fetchall()
    if not choices:
        return
    carry_choices(connection, choices, [
        (row["id"], row["successor_key"]) for row in choices if row["successor_key"]])
    if any(row["holds_rating"] for row in choices):
        _log_dropped_ratings(connection, parameters)
    if any(row["successor_key"] and row["holds_carried"] for row in choices):
        connection.execute(_CARRY_SQL, parameters)
    marks = ""
    if any(row["holds_separate_release"] for row in choices):
        marks = (f"with vacated as (select album.id, album.library_id, album.album_key {_VACATED_ALBUMS_SQL}),"
                 f" {UNUSED_MARKS_SQL}")
        parameters["emptied_ids"] = [row["id"] for row in choices]
    connection.execute(
        f"""
        {marks}
        delete from library.local_albums as retired
        using (select album.id {_VACATED_ALBUMS_SQL}) as vacated
        where retired.id = vacated.id
        """,
        parameters,
    )
