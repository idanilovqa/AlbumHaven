"""The Edits Queue page statement on real isolated PostgreSQL: it answers exactly as the statement before it did, and
its work is the page's own rows and tracks, whatever else the queue holds.

The statement before read the page's track list once for every listed row. A page of 1,200 rows took over a minute.
"""
from __future__ import annotations

import json

from music_app.services import musicbrainz_corrections_postgres as store
from music_app.services.musicbrainz_release_identity_postgres import COMPARED_TRACK_SQL
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_release_identity_postgres import NOW, _seed

KINDS = ["case", "accents", "track_title", "album_title", store.WHOLE_ALBUM_GROUP]
PAGE_ALBUMS = 30

# The statement as it was, kept as the answer to compare with: one scan of the page's tracks per listed row.
_BEFORE_SQL = store._LISTED_SQL + f"""
    , page_albums as materialized (
      select albums.*, artists.name as artist_name, stored.source, stored.release_mbid::text as release_mbid,
             stored.discogs_release_id
      from keys
      cross join lateral (
        select id, library_id, album_key, artist_id, title, release_year, cover_path, corrected_title,
               corrected_album_artist, corrected_release_year,
               coalesce(corrected_edition, metadata ->> 'edition') as shown_edition
        from library.local_albums where library_id = keys.library_id and album_key = keys.album_key offset 0
      ) albums
      left join lateral (select name from library.local_artists where id = albums.artist_id offset 0) artists on true
      left join lateral (
        select source, release_mbid, discogs_release_id from library.local_album_musicbrainz_corrections
        where library_id = keys.library_id and album_key = keys.album_key offset 0
      ) stored on true
    ), page_tracks as (
      select tracks.album_id, tracks.track_number, tracks.title,
             case when coalesce(tracks.disc_number, 0) > 0 then tracks.disc_number
                  when bool_or(coalesce(tracks.disc_number, 0) > 0) over (partition by tracks.album_id) then 0
                  else 1 end as disc_number
      from page_albums
      cross join lateral (select * from library.local_tracks where album_id = page_albums.id offset 0) tracks
      where {COMPARED_TRACK_SQL}
    )
    select listed.grouping as kind, listed.album_key, local.title as album_title, local.artist_name,
           local.release_year as year, local.cover_path, local.source, local.release_mbid, local.discogs_release_id,
           (select count(*)::integer from page_tracks where page_tracks.album_id = local.id) as track_count,
           coalesce(local.corrected_release_year, local.release_year) as folder_year,
           coalesce(local.corrected_album_artist, local.artist_name) as folder_artist,
           coalesce(local.corrected_title, local.title) as folder_album,
           local.shown_edition as folder_edition,
           json_agg(json_build_object('field', listed.field, 'disc_number', listed.disc_number,
                                      'track_number', listed.track_number, 'current_value', listed.current_value,
                                      'proposed_value', listed.proposed_value, 'kind', listed.kind,
                                      'mode', listed.mode, 'state', listed.state, 'made', listed.made,
                                      'old_files', listed.old_files, 'track_title', track.title, 'extra', listed.extra,
                                      'reason', null, 'local_track_id', listed.local_track_id,
                                      'move_parent', null, 'move_folder', null, 'move_folder_custom', null)
                    order by listed.disc_number, listed.track_number, listed.field) as rows
    from listed
    join page_albums local on local.library_id = listed.library_id and local.album_key = listed.album_key
    left join lateral (
      select min(page_tracks.title) as title from page_tracks
      where listed.track_number > 0 and page_tracks.album_id = local.id
        and page_tracks.disc_number = listed.disc_number and page_tracks.track_number = listed.track_number
    ) track on true
    where listed.section = %(section)s and listed.grouping = any(%(kinds)s::text[]) and not listed.cleared
      and listed.leaves_at > %(now)s
    group by listed.grouping, listed.album_key, local.id, local.title, local.artist_name, local.release_year,
             local.cover_path, local.source, local.release_mbid, local.discogs_release_id, local.corrected_release_year,
             local.corrected_album_artist, local.corrected_title, local.shown_edition;
"""


def _add_queue_albums(setup_url, first, last):
    """Albums ``first``..``last`` in the queue, each with 4 to 23 tracks (discs tagged, untagged or mixed, a number
    twice, a number missing), a row for every track place and two album rows, of four kinds, waiting and automatic."""
    params = {"first": first, "last": last, "now": NOW}
    numbered = "generate_series(%(first)s::int, %(last)s::int) g"
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.local_albums (library_id, artist_id, album_key, title, release_year, metadata)"
            " select artists.library_id, artists.id, 'page::' || g, 'Page Album ' || g, 1990 + g %% 30, '{}'::jsonb"
            f" from {numbered} cross join (select id, library_id from library.local_artists"
            "                               where artist_key = 'rel-amber') artists", params)
        connection.execute(
            "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
            " track_number, metadata)"
            " select albums.library_id, albums.id, albums.artist_id, albums.album_key || '-' || t,"
            "        'song ' || t || ' of ' || g,"
            "        case g %% 4 when 0 then (t - 1) / 12 + 1 when 1 then null when 2 then case when t > 12 then 2 end"
            "             else 0 end,"
            "        case when g %% 11 = 0 and t = 3 then null when g %% 7 = 0 and t = 2 then 1 else (t - 1) %% 12 + 1 end,"
            "        '{}'::jsonb"
            f" from {numbered} join library.local_albums albums on albums.album_key = 'page::' || g"
            " cross join lateral generate_series(1, 4 + g %% 20) t", params)
        connection.execute(
            "insert into library.local_album_musicbrainz_corrections (library_id, album_key, signature, release_mbid,"
            " correction_count, computed_at, review_whole)"
            " select albums.library_id, albums.album_key, 'page', md5('page' || g)::uuid, 6 + g %% 20, %(now)s, g %% 9 = 0"
            f" from {numbered} join library.local_albums albums on albums.album_key = 'page::' || g", params)
        connection.execute(
            "insert into library.local_album_musicbrainz_correction_rows (library_id, album_key, field, disc_number,"
            " track_number, current_value, proposed_value, kind, mode)"
            " select albums.library_id, albums.album_key,"
            "        case when t = 0 then (array['album', 'album_artist'])[k] else 'title' end,"
            "        case when t = 0 then 0 when g %% 4 = 0 then (t - 1) / 12 + 1 when g %% 4 = 2 and t > 12 then 2"
            "             when g %% 4 = 2 then 0 else 1 end,"
            "        case when t = 0 then 0 else (t - 1) %% 12 + 1 end, 'v' || g || '-' || t, 'V' || g || '-' || t,"
            "        (array['case', 'accents', 'track_title', 'album_title'])[(g + t + k) %% 4 + 1],"
            "        case when (g + t) %% 2 = 0 then 'auto' else 'review' end"
            f" from {numbered} join library.local_albums albums on albums.album_key = 'page::' || g"
            " cross join generate_series(0, 4 + g %% 20) t"
            " cross join generate_series(1, case when t = 0 then 2 else 1 end) k", params)
        connection.execute("analyze")


def _row_place(row):
    return row["disc_number"], row["track_number"], row["field"], row["current_value"]


def _page(setup_url, sql, section):
    with isolatedPostgres._connect(setup_url) as connection:
        return [dict(row) for row in connection.execute(sql, {
            "section": section, "sections": [section], "patterns": None, "kinds": KINDS, "now": NOW, "may_write": True,
            "album_keys": [f"page::{number}" for number in range(1, PAGE_ALBUMS + 1)]}).fetchall()]


def test_the_page_statement_answers_as_the_one_before_it_for_every_kind_disc_and_track_place(monkeypatch):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    _add_queue_albums(setup_url, 1, PAGE_ALBUMS)

    for section in ("review", "applied"):
        listed = [album for read in _page(setup_url, store._KIND_PAGE_SQL, section) for album in store._kind_albums(read)]
        assert {album.pop("section") for album in listed} == {section}
        assert all(album["rows"] == sorted(album["rows"], key=_row_place) for album in listed), "rows in their order"
        # The statement before knew no joined artist rows, and these albums, without a track artist change, have none.
        assert {row.pop("artists_joined") for album in listed for row in album["rows"]} == {False}
        # Nor whether an album is a compilation, which names a found track's new folder: none of these is.
        assert {album.pop("folder_compilation") for album in listed} == {False}
        # Nor a release found by sound, and none of these is one.
        assert {row.pop("sound") for album in listed for row in album["rows"]} == {None}
        # Nor the write that wrote a row (none did here), nor whether the app shows a waiting change already.
        assert {row.pop("undo_ref") for album in listed for row in album["rows"]} == {None}
        assert {row.pop("shown") for album in listed for row in album["rows"]} <= {False, section == "review"}
        # Nor did it give the title by the tags beside the one the app shows: the same, with nothing corrected.
        assert all(album.pop("tag_title") == album["album_title"] for album in listed)
        # Nor what Write to files writes next: nothing here, waiting or applied where files are not written.
        # Nor whether an album title was typed and kept against the match: none was here.
        assert {row.pop(name) for name in ("held", "to_write", "shown_only", "by_hand") for album in listed
                for row in album["rows"]} == {False}
        # Nor did it name its rows: a Shift-click covers no change stored after the list was read, told by their ids.
        with isolatedPostgres._connect(setup_url) as connection:
            stored = {row["id"]: (row["album_key"], *_row_place(row)) for row in map(dict, connection.execute(
                "select * from library.local_album_musicbrainz_correction_rows").fetchall())}
        named = [(row.pop("row_id"), (album["album_key"], *_row_place(row))) for album in listed for row in album["rows"]]
        assert named and all(stored[row_id] == place for row_id, place in named), "each row names its own stored change"
        assert len({row_id for row_id, _place in named}) == len(named)
        # Two rows of one place and field came in either order before; they are compared in one order.
        after, before = (sorted(json.dumps({**album, "rows": sorted(album["rows"], key=_row_place)}, sort_keys=True,
                                           default=str) for album in albums)
                         for albums in (listed, _page(setup_url, _BEFORE_SQL, section)))
        rows = [row for album in after for row in json.loads(album)["rows"]]

        assert after == before, section
        assert len({json.loads(album)["kind"] for album in after}) >= 4, "several kinds are listed"
        assert {row["disc_number"] for row in rows} == {0, 1, 2}, "album rows, untagged and tagged discs"
        assert any(row["track_title"] for row in rows) and any(
            row["track_number"] > 0 and row["track_title"] is None for row in rows), "found and missing track places"
        assert all(json.loads(album)["track_count"] >= 4 for album in after)


def test_an_album_its_artist_and_its_songs_are_named_as_the_app_shows_them(monkeypatch):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    _add_queue_albums(setup_url, 1, 2)

    def named():
        [album] = [album for read in _page(setup_url, store._KIND_PAGE_SQL, "review") if read["album_key"] == "page::1"
                   for album in store._kind_albums(read)][:1]
        return album["album_title"], album["artist_name"]

    def songs():
        return {(row["disc_number"], row["track_number"]): row["track_title"]
                for section in ("review", "applied") for read in _page(setup_url, store._KIND_PAGE_SQL, section)
                if read["album_key"] == "page::1" for album in store._kind_albums(read) for row in album["rows"]
                if row["track_title"]}

    tagged, tagged_songs = named(), songs()
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_albums set corrected_title = 'Harbour Meadow',"
                           " corrected_album_artist = 'Copper Tide' where album_key = 'page::1'")
        connection.execute("update library.local_tracks set corrected_title = 'Salt Roads ' || id where album_id ="
                           " (select id from library.local_albums where album_key = 'page::1')")
    assert named() == ("Harbour Meadow", "Copper Tide") != tagged
    now = songs()
    assert tagged_songs and now.keys() == tagged_songs.keys()
    # The order, and the cursor of the next page, stay those of the stored groups: by the title in the tags.
    [read] = [read for read in _page(setup_url, store._KIND_PAGE_SQL, "review") if read["album_key"] == "page::1"]
    assert store._page_album(store._kind_albums(read)[0], None)["sort_title"] == tagged[0].lower()
    assert all(title.startswith("Salt Roads ") for title in now.values())


def _work(setup_url, section):
    """Every row the statement's steps produced or threw away, over all their repeats: its executor work."""
    with isolatedPostgres._connect(setup_url) as connection:
        plan = connection.execute("explain (analyze, format json) " + store._KIND_PAGE_SQL, {
            "section": section, "sections": [section], "patterns": None, "kinds": KINDS, "now": NOW, "may_write": True,
            "album_keys": [f"page::{number}" for number in range(1, PAGE_ALBUMS + 1)]}).fetchone()
    top = next(iter(dict(plan).values()))[0]["Plan"]

    def visit(node):
        own = (node.get("Actual Rows", 0) + node.get("Rows Removed by Filter", 0)
               + node.get("Rows Removed by Join Filter", 0)) * node.get("Actual Loops", 1)
        return own + sum(visit(child) for child in node.get("Plans", ()))
    return int(visit(top))


def test_the_page_statements_work_is_its_own_rows_and_tracks_whatever_else_the_queue_holds(monkeypatch):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    _add_queue_albums(setup_url, 1, PAGE_ALBUMS * 2)
    with isolatedPostgres._connect(setup_url) as connection:
        size = dict(connection.execute(
            "select (select count(*) from library.local_album_musicbrainz_correction_rows rows"
            "        where rows.album_key = any(%(keys)s)) as rows,"
            "       (select count(*) from library.local_tracks tracks join library.local_albums albums"
            "          on albums.id = tracks.album_id where albums.album_key = any(%(keys)s)) as tracks",
            {"keys": [f"page::{number}" for number in range(1, PAGE_ALBUMS + 1)]}).fetchone())
    small = {section: _work(setup_url, section) for section in ("review", "applied")}

    # Ten times the queue, the same page.
    _add_queue_albums(setup_url, PAGE_ALBUMS * 2 + 1, PAGE_ALBUMS * 20)
    large = {section: _work(setup_url, section) for section in ("review", "applied")}

    # A queue of a few albums may be read whole (it is that small); a larger one never adds work.
    assert all(large[section] <= small[section] for section in small), (small, large)
    # Each row and each track of the page passes a fixed number of steps; a scan of the page per row would be
    # rows x tracks (about 200,000 here).
    budget = 40 * (size["rows"] + size["tracks"])
    assert all(work <= budget for work in (*small.values(), *large.values())), (small, large, size)
