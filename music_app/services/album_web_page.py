"""The web pages the library owner connects an album to (``album_given_page``), by their address or by text pasted from them;
and a page an album shows, taken off it (migrations 0505, 0506, 0519, 0521).

An album keeps every page its owner added. One of them speaks first (``chosen_at``): the first that was added, until one
with a track list comes beside one without. Which source the tags are corrected from is ``album_connected_resources``'."""
from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from music_app.services.album_one_copy_postgres import read_one_copy_now
from music_app.services.album_page_requests_postgres import STILL_ASKED_SQL, drop_request
from music_app.services.album_given_page import BY_CHOICE, BY_PASTE, FACTS_ONLY
from music_app.services.album_research_links import artists_own
from music_app.services.album_research_postgres import keep_pasted_facts
from music_app.services.musicbrainz_corrections_postgres import schedule_correction_refresh
from music_app.services.musicbrainz_discogs_fallback_postgres import upsert_discogs_release
from music_app.services.postgres_connections import pooled_connection

DISCOGS_SITE = "discogs.com"
# A page that is a link alone gives way to one the files are paired with.
_YIELD_SQL = """
    update library.web_release_pages set chosen_at = null, chosen_by_account_id = null
    where library_id = %(library_id)s and album_key = %(album_key)s and chosen_at is not null and url <> %(url)s
      and file_pairs is null and %(file_pairs)s::jsonb is not null
"""
# Null while another page speaks first.
_FIRST = """case when not exists (select 1 from library.web_release_pages first
                                  where first.library_id = %(library_id)s and first.album_key = %(album_key)s
                                    and first.chosen_at is not null and first.url <> %(url)s) then {value} end"""
_ADDED = "added_by = coalesce(pages.added_by, %(added_by)s), added_at = coalesce(pages.added_at, %(now)s), " \
         "added_by_account_id = coalesce(pages.added_by_account_id, %(account_id)s)"
# The page the answer decided on, for the files as they are, keeps its list and pairs: they belong together.
_CHOOSE_DECIDED_SQL = """
    update library.web_release_pages pages
    set chosen_at = {chosen_at}, chosen_by_account_id = {chosen_by}, rejected_at = null, {added}
    where library_id = %(library_id)s and album_key = %(album_key)s and url = %(url)s and decided_by not in ('app', 'owner')
      and file_count = %(file_count)s
""".format(chosen_at=_FIRST.format(value="%(now)s"), chosen_by=_FIRST.format(value="%(account_id)s"), added=_ADDED)
_CHOOSE_SQL = """
    insert into library.web_release_pages as pages (
      library_id, album_key, url, site, title, artist, tracks, proves_album, names_tracks, match_kind, difference, match_note,
      cuts, file_count, observed_at, chosen_at, chosen_by_account_id, artists_own, lacks_lengths, from_search, file_pairs, decided_by,
      pairs_wait, added_by, added_at, added_by_account_id, label, release_year, lineup, catalogue_number)
    values (%(library_id)s, %(album_key)s, %(url)s, %(site)s, %(title)s, %(artist)s, %(tracks)s::jsonb, %(proves_album)s,
            %(names_tracks)s, %(match_kind)s, %(difference)s, %(match_note)s, %(cuts)s::jsonb, nullif(%(file_count)s, 0), %(now)s,
            {chosen_at}, {chosen_by}, %(artists_own)s, %(lacks_lengths)s, %(from_search)s, %(file_pairs)s::jsonb, %(decided_by)s,
            %(pairs_wait)s, %(added_by)s, %(now)s, %(account_id)s, %(label)s, %(year)s, %(lineup)s::jsonb, %(catalogue_number)s)
    on conflict (library_id, album_key, md5(url)) do update
    set title = coalesce(excluded.title, pages.title), artist = coalesce(excluded.artist, pages.artist),
        tracks = excluded.tracks, proves_album = excluded.proves_album, names_tracks = excluded.names_tracks,
        match_kind = excluded.match_kind, difference = excluded.difference, match_note = excluded.match_note,
        cuts = excluded.cuts, file_count = excluded.file_count, observed_at = excluded.observed_at,
        chosen_at = excluded.chosen_at, chosen_by_account_id = excluded.chosen_by_account_id, rejected_at = null,
        lacks_lengths = excluded.lacks_lengths, from_search = excluded.from_search, titles_cleaned = false,
        file_pairs = excluded.file_pairs, decided_by = excluded.decided_by, pairs_wait = excluded.pairs_wait,
        added_by = excluded.added_by, added_at = excluded.added_at, added_by_account_id = excluded.added_by_account_id,
        label = coalesce(excluded.label, pages.label), release_year = coalesce(excluded.release_year, pages.release_year),
        lineup = coalesce(nullif(excluded.lineup, '[]'::jsonb), pages.lineup),
        catalogue_number = coalesce(excluded.catalogue_number, pages.catalogue_number)
""".format(chosen_at=_FIRST.format(value="%(now)s"), chosen_by=_FIRST.format(value="%(account_id)s"))
# Pasted text without a track list: what it says is kept with the page's row, and nothing the row has of a list is touched.
_KEEP_FACTS_SQL = """
    insert into library.web_release_pages as pages (
      library_id, album_key, url, site, title, artist, tracks, proves_album, names_tracks, difference, match_note, cuts, observed_at,
      artists_own, added_by, added_at, added_by_account_id, label, release_year, lineup, catalogue_number)
    values (%(library_id)s, %(album_key)s, %(url)s, %(site)s, %(title)s, %(artist)s, '[]'::jsonb, false, false, 0, %(match_note)s,
            '[]'::jsonb, %(now)s, %(artists_own)s, %(added_by)s, %(now)s, %(account_id)s, %(label)s, %(year)s, %(lineup)s::jsonb,
            %(catalogue_number)s)
    on conflict (library_id, album_key, md5(url)) do update
    set rejected_at = null, added_by = excluded.added_by, added_at = excluded.added_at, added_by_account_id = excluded.added_by_account_id,
        label = coalesce(excluded.label, pages.label), release_year = coalesce(excluded.release_year, pages.release_year),
        lineup = coalesce(nullif(excluded.lineup, '[]'::jsonb), pages.lineup),
        catalogue_number = coalesce(excluded.catalogue_number, pages.catalogue_number)
"""
_REFUSE_SQL = """
    update library.web_release_pages set rejected_at = %(now)s, chosen_at = null, chosen_by_account_id = null
    where library_id = %(library_id)s and album_key = %(album_key)s and url = %(url)s
    returning origin = 'unread_link' and added_by is null as unread_link
"""
# Without it the tags are corrected from what the app's own order gives.
_DROP_TAG_SOURCE_SQL = """
    delete from library.album_tag_sources
    where library_id = %(library_id)s and album_key = %(album_key)s and source = 'web' and reference = %(url)s
"""
# The page that was added last of those the files are paired with speaks first now, when none does.
_NEXT_FIRST_SQL = """
    update library.web_release_pages pages set chosen_at = %(now)s, chosen_by_account_id = pages.added_by_account_id
    where pages.id = (select next.id from library.web_release_pages next
                      where next.library_id = %(library_id)s and next.album_key = %(album_key)s and next.added_by is not null
                        and next.rejected_at is null and next.file_pairs is not null
                      order by next.added_at desc, next.id desc limit 1)
      and not exists (select 1 from library.web_release_pages first
                      where first.library_id = %(library_id)s and first.album_key = %(album_key)s and first.chosen_at is not null)
"""
_RETIRE_ANSWER_SQL = """
    update library.research_answers set is_current = false
    where library_id = %(library_id)s and album_key = %(album_key)s and subject_kind = 'album' and is_current
"""
# A refusal leaves the answer standing while another page still proves the album.
_UNPROVEN_SQL = """
      and not exists (select 1 from library.web_release_pages pages
                      where pages.library_id = %(library_id)s and pages.album_key = %(album_key)s
                        and pages.proves_album and pages.rejected_at is null)
"""
# With the proof goes "missing from MusicBrainz", unless the matcher itself says so.
_CLEAR_MISSING_SQL = """
    delete from library.musicbrainz_contribution_flags
    where library_id = %(library_id)s and album_key = %(album_key)s and target_kind = 'album' and source = 'automatic'
      and reason = 'missing_from_musicbrainz'
      and not exists (select 1 from library.local_album_musicbrainz_releases decision
                      where decision.library_id = %(library_id)s and decision.album_key = %(album_key)s
                        and decision.state = 'unresolved' and decision.diagnostic = 'no_title_match')
""" + _UNPROVEN_SQL
# Without the page the album is looked at again, in the group it belongs to; nobody is asked while another page proves it.
_QUEUE_SQL = "select library.requeue_album_research(%(library_id)s, %(album_key)s)"
# One writer of an album's pages at a time: two that each found no page speaking first would both choose theirs.
_LOCK_SQL = "select pg_advisory_xact_lock(hashtextextended('album-haven:album-pages:' || %(library_id)s::text || ':' || %(album_key)s::text, 0))"
# Problematic Files looks at the album again: 0506's triggers miss a page without a kind of match that is added beside the
# one that speaks first.
_MARK_SQL = """
    select library.mark_problematic_album_dirty(library_id, id) from library.local_albums
    where library_id = %(library_id)s and album_key = %(album_key)s
"""
_AUDIT_SQL = """
    insert into app.security_audit_events (
      actor_account_id, target_account_id, event_category, outcome, reason_code, request_ref, occurred_at, metadata)
    values (%(account_id)s, %(account_id)s, 'library_metadata_match', 'success', %(reason_code)s, %(request_ref)s, %(now)s,
            %(metadata)s::jsonb)
"""


# A page without pairs is a link alone; one that was not pasted says nothing more of the album.
_UNPAIRED = {"decided_by": None, "pairs_wait": False, "lacks_lengths": False, "from_search": False, "added_by": BY_CHOICE,
             "label": None, "year": None, "lineup": [], "catalogue_number": None}


class AlbumWebPageRepository:
    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] = pooled_connection) -> None:
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        if not self._database_url:
            raise RuntimeError("Database configuration is required for album web pages.")
        self._connect = connect

    def one_copy(self, *, library_id: int, album_key: str) -> dict[str, object]:
        """The ``tracks`` a page is held against: one copy's, however many the library holds. ``copies``: [(a file of another
        copy, its song's)], as ids. ``file_count``: all files.
        Nobody who waits for the answer waits for the duplicate results: out of date, the files tell copies apart."""
        with self._connect(self._database_url) as connection:
            album = read_one_copy_now(connection, library_id, album_key) or {"tracks": [], "copies": [], "unpaired": []}
        return {"tracks": album["tracks"], "copies": [(track["id"], song["id"]) for track, song in album["copies"]],
                "file_count": sum(len(album[part]) for part in ("tracks", "copies", "unpaired"))}

    def choose(self, *, library_id: int, album_key: str, page: Mapping[str, object], account_id: int, now: datetime,
               request_ref: str, refused: bool = False, asked_at: datetime | None = None,
               discogs_release: Mapping[str, object] | None = None) -> None:
        """``page`` (from ``check_web_page`` or ``check_pasted_text``) becomes one of the album's own pages, and the one that
        speaks first where none with a track list does. ``refused``: it (its ``url`` is enough), added or found, is taken off
        and never proposed for this album again, unless its address is given here once more.
        ``asked_at``: when it was given, for a page Claude read; nothing happens when another was given since.
        ``discogs_release``: the release a Discogs page is of, stored whole for the surfaces that tell its facts."""
        with self._connect(self._database_url) as connection, connection.transaction():
            params = {"library_id": library_id, "album_key": album_key, "account_id": account_id, "now": now,
                      "request_ref": request_ref, "reason_code": "album_web_page_cleared" if refused else "album_web_page_chosen",
                      "metadata": json.dumps({"album_key": album_key, "url": page["url"]}), "url": page["url"]}
            connection.execute(_LOCK_SQL, params)
            if asked_at and connection.execute(STILL_ASKED_SQL, {**params, "requested_at": asked_at}).fetchone() is None:
                return
            if discogs_release:
                upsert_discogs_release(connection, {
                    **discogs_release, "discogs_release_id": discogs_release["release_id"], "discogs_master_id": discogs_release.get("master_id"),
                    "discogs_title": discogs_release["title"], "discogs_year": discogs_release.get("year")}, now)
            if refused:
                taken_off = connection.execute(_REFUSE_SQL, params).fetchone()
                if taken_off is None:
                    return  # Research or another window took it off already.
                keep_pasted_facts(connection, library_id=library_id, album_key=album_key, page=None, url=page["url"], now=now)
                # A link nobody read proved nothing: without it the album stands as before.
                steps = (_DROP_TAG_SOURCE_SQL, _NEXT_FIRST_SQL,
                         *(() if taken_off["unread_link"] else (_RETIRE_ANSWER_SQL + _UNPROVEN_SQL, _CLEAR_MISSING_SQL, _QUEUE_SQL)))
            elif page.get("outcome") == FACTS_ONLY:
                params |= {**_UNPAIRED, **page, "lineup": json.dumps(page["lineup"]), "artists_own": artists_own(page["site"])}
                keep_pasted_facts(connection, library_id=library_id, album_key=album_key, page=page, url=page["url"], now=now)
                steps = (_KEEP_FACTS_SQL,)
                drop_request(connection, library_id, album_key)
            else:
                # An official website is not known as one here: it then counts among the sites that help, for an order alone.
                params |= {**_UNPAIRED, **page, "tracks": json.dumps(page["tracks"]), "cuts": json.dumps(page["cuts"]),
                           "lineup": json.dumps(page.get("lineup") or []),
                           "file_pairs": json.dumps(page["file_pairs"]) if page.get("file_pairs") else None, "artists_own": artists_own(page["site"])}
                connection.execute(_YIELD_SQL, params)
                pasted = params["added_by"] == BY_PASTE
                if pasted:
                    keep_pasted_facts(connection, library_id=library_id, album_key=album_key, page=page, url=page["url"], now=now)
                # What was pasted replaces what an answer read there.
                decided = not pasted and connection.execute(_CHOOSE_DECIDED_SQL, params).rowcount
                steps = (*(() if decided else (_CHOOSE_SQL,)), _RETIRE_ANSWER_SQL)
                drop_request(connection, library_id, album_key)
            if not refused and page.get("match_kind") is None:
                steps = (*steps, _MARK_SQL)
            for sql in (*steps, _AUDIT_SQL):
                connection.execute(sql, params)
        schedule_correction_refresh(self._database_url)  # What the page corrects, or no longer does.
