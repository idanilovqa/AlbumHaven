"""Real-Postgres proof that track moves retire the album rows they empty."""

from __future__ import annotations

import json

import pytest

from music_app.services.empty_local_album_retirement import ALBUM_CHILD_TABLES, ALBUM_OUTLIVING_TABLES
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401


def _edition_entries(fixture, edition):
    return [
        {**fixture.entry(f"Owner/Silent Running/0{number}.flac", album="Silent Running"),
         "track_number": number, "edition": edition}
        for number in (1, 2)
    ]


def _albums(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return connection.execute("""
            select album.id, album.album_key, album.metadata ->> 'edition' as edition,
                   count(track.id) as track_count
            from library.local_albums as album
            left join library.local_tracks as track on track.album_id = album.id
            group by album.id order by album.id
        """).fetchall()


def _seed_edition_album(fixture):
    fixture.seed(*_edition_entries(fixture, "Bonus EP"))
    (source,) = _albums(fixture)
    assert (source["edition"], source["track_count"]) == ("Bonus EP", 2)
    return source


def _assert_moved_to_new_row(fixture, source, *, source_kept):
    albums = _albums(fixture)
    successors = [album for album in albums if album["id"] != source["id"]]
    assert [(album["edition"], album["track_count"]) for album in successors] == [(None, 2)]
    kept = [album for album in albums if album["id"] == source["id"]]
    assert [album["track_count"] for album in kept] == ([0] if source_kept else [])


def test_live_full_scan_edition_change_retires_emptied_album(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    source = _seed_edition_album(fixture)

    fixture.seed(*_edition_entries(fixture, ""))

    _assert_moved_to_new_row(fixture, source, source_kept=False)


def test_live_watcher_retag_retires_emptied_album(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    source = _seed_edition_album(fixture)
    retagged = _edition_entries(fixture, "")

    result = fixture.adapter.persist_targeted_inventory_mutation(
        root_id="repair-main",
        active_file_entries={entry["path"]: entry for entry in retagged},
    )

    _assert_moved_to_new_row(fixture, source, source_kept=False)
    assert source["album_key"] in result["affected_album_keys"]


def test_live_partial_move_keeps_source_album(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    source = _seed_edition_album(fixture)
    first, second = _edition_entries(fixture, "Bonus EP")

    fixture.seed(first, {**second, "edition": ""})

    by_id = {album["id"]: album for album in _albums(fixture)}
    assert by_id[source["id"]]["track_count"] == 1
    assert sorted(album["track_count"] for album in by_id.values()) == [1, 1]


def test_live_missing_album_with_stale_tracks_is_not_retired(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    source = _seed_edition_album(fixture)
    _rate(fixture, source["album_key"], 8, "explicit_import")

    fixture.seed()

    (album,) = _albums(fixture)
    assert (album["id"], album["track_count"]) == (source["id"], 2)


# An album row with no track goes whatever it holds, the owner's choices
# included; each kind of state below goes with it.
_USER_STATE = {
    "additional_artwork": """insert into library.local_album_additional_artworks (
        album_id, slot, source_kind, remote_url)
        values (%(album_id)s, 1, 'remote', 'https://example.test/owner-art.jpg')""",
    "explicit_cover": """update library.local_albums set metadata = metadata
        || '{"cover_selection_provenance": "explicit"}' where id = %(album_id)s""",
    "manual_album_mbid": """update library.local_albums
        set mbid = 'f4eb8346-052d-4a5c-8393-cba3aeadb4d9', evidence_source = 'manual_musicbrainz_review'
        where id = %(album_id)s""",
    "manual_mbid_assertion": """insert into library.local_mbid_assertions (
        library_id, album_id, target_kind, target_key, evidence_source, mbid_assertion_state)
        values (%(library_id)s, %(album_id)s, 'album', %(album_key)s, 'manual_musicbrainz_review', 'confirmed')""",
    "explicit_rating": """insert into app.album_ratings (account_id, library_id, album_key, rating, provenance)
        select owner.account_id, %(library_id)s, %(album_key)s, 8, 'explicit_import'
        from app.bootstrap_owners as owner where owner.owner_key = 'local-bootstrap-owner'""",
    "manual_version": """insert into library.manual_versions (library_id, child_key, parent_key)
        values (%(library_id)s, %(album_key)s, 'owner::parent')""",
    "ignored_version": """insert into library.ignored_versions (library_id, version_key)
        values (%(library_id)s, %(album_key)s)""",
    "separate_release": """insert into library.separate_releases (library_id, release_key)
        values (%(library_id)s, %(album_key)s)""",
    "release_unlink": """insert into library.local_album_release_unlinks (library_id, album_key, unlinked_at)
        values (%(library_id)s, %(album_key)s, now())""",
    "musicbrainz_lookup_request": """insert into ops.musicbrainz_lookup_requests (
        library_id, target_kind, local_artist_id, album_key, mode, state, requested_at)
        select library_id, 'album', artist_id, album_key, 'queue', 'queued', now()
        from library.local_albums where id = %(album_id)s""",
    "musicbrainz_correction_decision": """insert into library.local_album_musicbrainz_correction_decisions (
        library_id, album_key, field, current_value, proposed_value, decision, decided_at)
        values (%(library_id)s, %(album_key)s, 'album', 'Silent Running', 'Silent Runnings', 'undone', now())""",
    "musicbrainz_correction": """with release as (
          insert into integration.musicbrainz_releases (mbid, title, refreshed_at)
          values ('7b0d4c2e-0000-4000-8000-00000000c0de', 'Silent Running', now()) returning mbid)
        insert into ops.musicbrainz_correction_queue (library_id, album_key, release_mbid, corrections, queued_at)
        select %(library_id)s, %(album_key)s, mbid,
               '[{"field": "album", "current": "Silent Running", "proposed": "Silent Runnings"}]', now()
        from release""",
    "musicbrainz_tag_exception": """with release as (
          insert into integration.musicbrainz_releases (mbid, title, refreshed_at)
          values ('7b0d4c2e-0000-4000-8000-00000000c0df', 'Silent Running', now()) returning mbid)
        insert into library.local_album_tag_exceptions (library_id, album_key, field, user_value,
          musicbrainz_value, release_mbid, created_at, origin)
        select %(library_id)s, %(album_key)s, 'album', 'Silent Running', 'Silent Runnings', mbid, now(),
               'confirmed_edit'
        from release""",
    "musicbrainz_release_unlink": """insert into library.local_album_release_unlinks (
        library_id, album_key, unlinked_at) values (%(library_id)s, %(album_key)s, now())""",
}


_AUTOMATIC_STATE = {
    # A legacy "user" origin without explicit provenance is not proof of an in-app choice.
    "cover_origin_without_provenance": """update library.local_albums set metadata = metadata
        || '{"cover_selection_origin": "user"}' where id = %(album_id)s""",
    "automatic_album_mbid": """update library.local_albums
        set mbid = 'f4eb8346-052d-4a5c-8393-cba3aeadb4d9', evidence_source = 'lastfm.public.albums',
            mbid_assertion_state = 'asserted' where id = %(album_id)s""",
    "mbid_review": """update library.local_albums
        set mbid_assertion_state = 'low_confidence' where id = %(album_id)s""",
    "automatic_mbid_assertion": """insert into library.local_mbid_assertions (
        library_id, album_id, target_kind, target_key, evidence_source, mbid_assertion_state)
        values (%(library_id)s, %(album_id)s, 'album', %(album_key)s, 'lastfm.public.albums', 'asserted')""",
    "tag_rating": """insert into app.album_ratings (account_id, library_id, album_key, rating, provenance)
        select owner.account_id, %(library_id)s, %(album_key)s, 8, 'file_tag_scan'
        from app.bootstrap_owners as owner where owner.owner_key = 'local-bootstrap-owner'""",
    "tag_disc_rating": """insert into app.album_disc_ratings (account_id, library_id, album_key, disc_key, rating,
          provenance)
        select owner.account_id, %(library_id)s, %(album_key)s, 'bonus disc', 6, 'file_tag_scan'
        from app.bootstrap_owners as owner where owner.owner_key = 'local-bootstrap-owner'""",
    "cover_lookup_notification": """insert into ops.cover_lookup_tasks (library_id, task_key, status, album_key,
          metadata)
        values (%(library_id)s, 'retirement-guard', 'completed', %(album_key)s,
                '{"source_family": "runtime_cover_lookup_notifications_adapter"}')""",
}


def _apply_state(fixture, source, statement):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        library_id = connection.execute(
            "select library_id from library.local_albums where id = %s", (source["id"],)
        ).fetchone()["library_id"]
        connection.execute(statement, {
            "album_id": source["id"], "album_key": source["album_key"], "library_id": library_id,
        })


_ALL_STATE = {**_USER_STATE, **_AUTOMATIC_STATE}


def _rows_keyed_by(fixture, album_key):
    """Rows that name the album by key without a foreign key: version and separate-release marks."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return connection.execute("""
            select (select count(*) from library.manual_versions where %(key)s in (child_key, parent_key))
                 + (select count(*) from library.ignored_versions where version_key = %(key)s)
                 + (select count(*) from library.separate_releases where release_key = %(key)s) as rows""",
            {"key": album_key}).fetchone()["rows"]


@pytest.mark.parametrize("state", sorted(_ALL_STATE))
@pytest.mark.parametrize("move", ["join", "split"])
def test_live_emptied_album_is_retired_whatever_it_holds(watcher_repair_inventory, state, move):
    fixture = watcher_repair_inventory
    source = _seed_edition_album(fixture)
    _apply_state(fixture, source, _ALL_STATE[state])
    first, second = _edition_entries(fixture, "")

    fixture.seed(first, {**second, "edition": "Live" if move == "split" else ""})

    assert source["id"] not in {album["id"] for album in _albums(fixture)}
    assert _rows_keyed_by(fixture, source["album_key"]) == 0


def _delete_beside(fixture, source, others, *, others_marked=False, marked=False, family=False):
    """Deletes the album's row beside ``others`` albums of another artist, in a transaction taken back. The
    rows the deletion read of the album table and of the marks, its own triggers' reads included, and how many
    marks of the album it left."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        names = {"id": source["id"], "key": source["album_key"], "others": others}
        # Of another artist: the deletion counts the albums its own artist has left.
        connection.execute("""with artist as (
              insert into library.local_artists (library_id, artist_key, name)
              select library_id, 'unrelated', 'Unrelated' from library.local_albums where id = %(id)s
              returning id, library_id)
            insert into library.local_albums (library_id, artist_id, album_key, title)
            select library_id, id, 'unrelated::' || number, 'Unrelated ' || number
            from artist, generate_series(1, %(others)s) as number""", names)
        if others_marked:
            # Without the marks' own triggers: each would read every album to look for the ones its key names.
            connection.execute("alter table library.separate_releases disable trigger user")
            connection.execute("""insert into library.separate_releases (library_id, release_key)
                select library_id, album_key from library.local_albums where starts_with(album_key, 'unrelated::')""")
            connection.execute("alter table library.separate_releases enable trigger user")
        if family:
            connection.execute("""insert into library.local_albums (library_id, artist_id, album_key, title)
                select library_id, artist_id, album_key || '::live', title || ' Live'
                from library.local_albums where id = %(id)s""", names)
        if marked:
            connection.execute("""insert into library.separate_releases (library_id, release_key)
                select library_id, album_key from library.local_albums where id = %(id)s""", names)
        connection.execute("delete from library.local_tracks where album_id = %(id)s", names)
        connection.execute("analyze library.local_albums, library.separate_releases")
        read = """select sum(coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0))::bigint as read
                  from pg_stat_xact_user_tables
                  where schemaname = 'library' and relname in ('local_albums', 'separate_releases')"""
        before = connection.execute(read).fetchone()["read"]
        connection.execute("delete from library.local_albums where id = %(id)s", names)
        counted = connection.execute(read).fetchone()["read"] - before
        left = connection.execute("""select count(*) as marks from library.separate_releases
                                     where release_key = %(key)s""", names).fetchone()["marks"]
        connection.rollback()
    return counted, left


@pytest.mark.parametrize("others_marked", [False, True])
def test_live_deleting_an_album_without_a_separate_release_mark_reads_no_other_album_or_mark(
        watcher_repair_inventory, others_marked):
    """The mark is looked for first, by its key. Asked with the albums in one statement, whether every album was read
    depended on the plan the session kept: test_postgres_migrations has the order they are asked in."""
    fixture = watcher_repair_inventory
    source = _seed_edition_album(fixture)

    reads = {others: _delete_beside(fixture, source, others, others_marked=others_marked)[0]
             for others in (500, 2_000)}

    assert max(reads.values()) < 100, reads


@pytest.mark.parametrize("family", [False, True])
def test_live_a_separate_release_mark_goes_with_the_last_album_of_its_family(watcher_repair_inventory, family):
    fixture = watcher_repair_inventory
    source = _seed_edition_album(fixture)

    _read, left = _delete_beside(fixture, source, 3, marked=True, family=family)

    assert left == (1 if family else 0), "a mark another album is still under stays"


def test_live_emptied_album_retirement_deletes_its_pasted_images(watcher_repair_inventory):
    """Owner (2026-11-29): Cover Look Up's pasted images are no user decision on the album row; an emptied
    album is retired, and its pasted images go with it."""
    fixture = watcher_repair_inventory
    source = _seed_edition_album(fixture)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(
            """insert into library.cover_lookup_pasted_images
                 (account_id, album_id, content_sha256, mime_type, image)
               select owners.account_id, %(album_id)s, repeat('a', 64), 'image/png', '\\x89504e47'::bytea
               from app.bootstrap_owners as owners where owners.owner_key = 'local-bootstrap-owner'""",
            {"album_id": source["id"]},
        )

    fixture.seed(*_edition_entries(fixture, ""))

    _assert_moved_to_new_row(fixture, source, source_kept=False)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert connection.execute(
            "select count(*) as n from library.cover_lookup_pasted_images where album_id = %s", (source["id"],)
        ).fetchone()["n"] == 0


def _rate(fixture, album_key, rating, provenance):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("""
            insert into app.album_ratings (account_id, library_id, album_key, rating, provenance)
            select owner.account_id, album.library_id, album.album_key, %s, %s
            from app.bootstrap_owners as owner, library.local_albums as album
            where album.album_key = %s
        """, (rating, provenance, album_key))


def _ratings(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return sorted(
            (row["album_key"], row["rating"], row["provenance"])
            for row in connection.execute(
                "select album_key, rating, provenance from app.album_ratings"
            ).fetchall()
        )


def _successor_key(fixture, source):
    (successor,) = [album for album in _albums(fixture) if album["id"] != source["id"]]
    return successor["album_key"]


@pytest.mark.parametrize("provenance", ["file_tag_scan", "explicit_import"])
def test_live_move_carries_rating_to_successor_before_retiring(watcher_repair_inventory, provenance):
    fixture = watcher_repair_inventory
    source = _seed_edition_album(fixture)
    _rate(fixture, source["album_key"], 8, provenance)

    fixture.seed(*_edition_entries(fixture, ""))

    _assert_moved_to_new_row(fixture, source, source_kept=False)
    assert _ratings(fixture) == [(_successor_key(fixture, source), 8, provenance)]


def _rate_disc(fixture, album_key, disc_key, rating, provenance="file_tag_scan"):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("""
            insert into app.album_disc_ratings (account_id, library_id, album_key, disc_key, rating, provenance)
            select owner.account_id, album.library_id, album.album_key, %s, %s, %s
            from app.bootstrap_owners as owner, library.local_albums as album
            where album.album_key = %s
        """, (disc_key, rating, provenance, album_key))


def _disc_ratings(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return sorted(
            (row["album_key"], row["disc_key"], row["rating"])
            for row in connection.execute("select album_key, disc_key, rating from app.album_disc_ratings").fetchall()
        )


def test_live_move_carries_disc_ratings_to_successor_before_retiring(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    source = _seed_edition_album(fixture)
    _rate_disc(fixture, source["album_key"], "2", 9)

    fixture.seed(*_edition_entries(fixture, ""))

    _assert_moved_to_new_row(fixture, source, source_kept=False)
    assert _disc_ratings(fixture) == [(_successor_key(fixture, source), "2", 9)]


def test_live_move_carries_the_album_s_musicbrainz_artist_identity(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    source = _seed_edition_album(fixture)
    artist_mbid = "00000000-0000-4000-8000-0000000000c1"
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at) values (%s, 'Amarok', now())",
                           (artist_mbid,))
        connection.execute(
            "insert into library.local_album_artist_identities (library_id, album_key, artist_mbid, matcher_version)"
            " select library_id, album_key, %s, 4 from library.local_albums where id = %s", (artist_mbid, source["id"]))

    fixture.seed(*_edition_entries(fixture, ""))

    _assert_moved_to_new_row(fixture, source, source_kept=False)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        carried = connection.execute(
            "select album_key, artist_mbid::text as mbid from library.local_album_artist_identities").fetchall()
    assert [(row["album_key"], row["mbid"]) for row in carried] == [(_successor_key(fixture, source), artist_mbid)]


def test_live_split_move_retires_a_disc_rated_emptied_album(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    source = _seed_edition_album(fixture)
    _rate_disc(fixture, source["album_key"], "bonus disc", 6, "explicit_import")
    first, second = _edition_entries(fixture, "")

    fixture.seed(first, {**second, "edition": "Live"})

    assert source["id"] not in {album["id"] for album in _albums(fixture)}
    assert _disc_ratings(fixture) == [], "no single successor to carry it to"


def test_live_an_album_that_songs_join_keeps_its_own_rating_and_theirs_stays_with_their_album(
        watcher_repair_inventory):
    """Songs that join an album which already held songs bring nothing to it: it shows its own rating, and their
    album's row stays, empty, with its rating, for the songs to come back to."""
    fixture = watcher_repair_inventory
    source = _seed_edition_album(fixture)
    first, second = _edition_entries(fixture, "")
    fixture.seed(*_edition_entries(fixture, "Bonus EP")[:1], second)
    successor_key = _successor_key(fixture, source)
    _rate(fixture, source["album_key"], 8, "explicit_import")
    _rate(fixture, successor_key, 3, "explicit_import")

    fixture.seed(first, second)

    assert source["id"] in {album["id"] for album in _albums(fixture)}, "the row is kept for its songs"
    assert sorted(_ratings(fixture)) == sorted([
        (source["album_key"], 8, "explicit_import"), (successor_key, 3, "explicit_import")])


def _dropped(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return [row["payload"]["message"] for row in connection.execute(
            "select payload from ops.log_history_events where payload ->> 'event_type' = 'album_rating_dropped'"
            " order by revision").fetchall()]


def test_live_no_rating_is_dropped_when_songs_join_an_album_with_its_own(watcher_repair_inventory):
    """Nothing is dropped, so Log History has nothing to name: each album keeps its own rating."""
    fixture = watcher_repair_inventory
    source = _seed_edition_album(fixture)
    first, second = _edition_entries(fixture, "")
    fixture.seed(*_edition_entries(fixture, "Bonus EP")[:1], second)
    successor_key = _successor_key(fixture, source)
    _rate(fixture, source["album_key"], 8, "explicit_import")
    _rate(fixture, successor_key, 3, "explicit_import")

    fixture.seed(first, second)

    assert _dropped(fixture) == []


def test_live_an_album_marked_not_rated_stays_so_when_rated_songs_join_it(watcher_repair_inventory):
    """The album the songs join stays marked not rated, and their album keeps its 8: nothing is dropped."""
    fixture = watcher_repair_inventory
    source = _seed_edition_album(fixture)
    first, second = _edition_entries(fixture, "")
    fixture.seed(*_edition_entries(fixture, "Bonus EP")[:1], second)
    successor_key = _successor_key(fixture, source)
    _rate(fixture, source["album_key"], 8, "explicit_import")
    _rate(fixture, successor_key, None, "explicit_import")

    fixture.seed(first, second)

    assert sorted(_ratings(fixture), key=str) == sorted([
        (source["album_key"], 8, "explicit_import"), (successor_key, None, "explicit_import")], key=str)
    assert _dropped(fixture) == []


def test_live_a_rating_no_single_album_could_take_is_written_to_log_history(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    source = _seed_edition_album(fixture)
    _rate_disc(fixture, source["album_key"], "bonus disc", 6, "explicit_import")
    first, second = _edition_entries(fixture, "")

    fixture.seed(first, {**second, "edition": "Live"})

    assert _dropped(fixture) == ["Disc bonus disc rating 6 dropped: no single album took its files."]


def test_live_split_move_without_user_state_retires_emptied_album(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    source = _seed_edition_album(fixture)
    first, second = _edition_entries(fixture, "")

    fixture.seed(first, {**second, "edition": "Live"})

    assert source["id"] not in {album["id"] for album in _albums(fixture)}


def test_live_an_emptied_albums_look_up_by_sound_goes_with_it_and_its_songs_keep_their_sound(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    source = _seed_edition_album(fixture)
    _apply_state(fixture, source, """
        with looked_up as (
          insert into library.sound_lookups (library_id, album_key, result, release_group_mbid, release_group_title,
                                             songs, asked, agreeing, approved_at, due_at, finished_at)
          values (%(library_id)s, %(album_key)s, 'suggested', '33333333-3333-4333-8333-333333333333', 'Silent Running',
                  2, 2, 2, now(), now(), now()))
        insert into library.track_sounds (library_id, track_id, file_size_bytes, modified_at_ns, seconds, fingerprint,
                                          answer, asked_at)
        select %(library_id)s, track.id, 1, 1, 200, 'AQAAA', 'unknown', now()
        from library.local_tracks as track where track.album_id = %(album_id)s""")

    fixture.seed(*_edition_entries(fixture, ""))

    _assert_moved_to_new_row(fixture, source, source_kept=False)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        left = connection.execute("""
            select (select count(*) from library.sound_lookups) as lookups,
                   (select count(*) from library.track_sounds as sound
                    join library.local_tracks as track on track.id = sound.track_id
                    join library.local_albums as album on album.id = track.album_id
                    where album.id <> %s) as sounds""", (source["id"],)).fetchone()
    # The suggestion and its approval were the retired album's; the album the songs went to is looked up anew, from
    # the songs' stored sounds, without asking the service again.
    assert (left["lookups"], left["sounds"]) == (0, 2)


def test_live_every_album_child_table_is_classified(watcher_repair_inventory):
    with isolatedPostgres._connect(watcher_repair_inventory.setup_url) as connection:
        # Whether retiring the album leaves the table's rows: its foreign key clears their album key ('n').
        outlives = {
            row["child"]: row["outlives"] for row in connection.execute("""
                select child.relnamespace::regnamespace::text || '.' || child.relname as child,
                       bool_and(confdeltype = 'n') as outlives
                from pg_constraint
                join pg_class as child on child.oid = pg_constraint.conrelid
                where contype = 'f' and confrelid = 'library.local_albums'::regclass
                group by 1
            """).fetchall()
        }
    assert not ALBUM_CHILD_TABLES & ALBUM_OUTLIVING_TABLES
    assert set(outlives) == ALBUM_CHILD_TABLES | ALBUM_OUTLIVING_TABLES
    # A table named as outliving keeps its rows; one that would lose them is not listed there.
    assert {child for child in ALBUM_OUTLIVING_TABLES if not outlives[child]} == set()
    assert outlives["library.local_album_musicbrainz_correction_groups"] is False


def test_live_missing_candidates_query_is_an_anti_join_not_a_per_file_rescan(watcher_repair_inventory):
    # Owner (11-16): a quick scan sat 25 minutes in "Refreshing artist relations": an OR beside the
    # NOT EXISTS made Postgres rescan the whole current-path array for every one of 163k files.
    from music_app.services.scan_cache_persistence import _SOURCE, _scan_missing_candidates_sql

    fixture = watcher_repair_inventory
    fixture.seed(*_edition_entries(fixture, "Bonus EP"))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        roots = [row["root_id"] for row in connection.execute(
            "select coalesce(nullif(metadata ->> 'root_id', ''), '') as root_id from library.library_roots"
        ).fetchall()]
        plan = "\n".join(next(iter(row.values())) for row in connection.execute(
            "explain " + _scan_missing_candidates_sql(),
            {"current_paths": ["C:/Music/a.flac", "C:/Music/b.flac"], "source": _SOURCE,
             "observed_root_ids": roots, "unreachable_root_ids": []},
        ).fetchall())

    assert "Anti Join" in plan, plan
    assert "SubPlan" not in plan, plan


# Edit Tags moves tracks outside the scan's upsert: renaming an album onto an existing one, or blanking its album
# tag, emptied the source row and left it behind.
def _two_track_album(fixture, folder, album):
    entries = []
    for number in (1, 2):
        entry = fixture.entry(f"Owner/{folder}/0{number}.flac", album=album)
        entry.update(track_number=number, title=f"{album} Song {number}")
        entries.append(entry)
    return entries


def _edit_album_tag(fixture, entries, album):
    fixture.adapter.persist_structural_tag_edit(
        changed_paths={entry["path"] for entry in entries},
        previous_file_entries={entry["path"]: dict(entry) for entry in entries},
        updated_file_entries={entry["path"]: {**entry, "album": album} for entry in entries},
        changed_field_names={"album"}, rebuild_relation_projection=True,
    )


def _album_id(fixture, title):
    return next(album["id"] for album in _albums(fixture) if album["album_key"].endswith(f"::{title.casefold()}"))


def test_live_edit_tags_renaming_an_album_onto_another_keeps_the_emptied_row_for_its_songs(watcher_repair_inventory):
    """Also an album nobody decided anything about: its row stays, empty, while its songs are on the other album,
    so that album can be told which of its songs came from where."""
    fixture = watcher_repair_inventory
    joined = _two_track_album(fixture, "Quiet Harbour", "Quiet Harbour")
    fixture.seed(*joined, *_two_track_album(fixture, "Lantern Field", "Lantern Field"))
    source_id = _album_id(fixture, "Quiet Harbour")

    _edit_album_tag(fixture, joined, "Lantern Field")

    albums = {album["id"]: album for album in _albums(fixture)}
    assert albums[source_id]["track_count"] == 0, "the emptied row is kept for its songs"
    assert sorted(album["track_count"] for album in albums.values()) == [0, 4]


def test_live_edit_tags_renaming_onto_another_keeps_an_emptied_row_with_a_decision(watcher_repair_inventory):
    """An album that holds something a person decided is kept, empty, with it, when Edit Tags puts its songs onto
    another album's name: the other album gets nothing of it, and the songs find it again when renamed back."""
    fixture = watcher_repair_inventory
    joined = _two_track_album(fixture, "Quiet Harbour", "Quiet Harbour")
    fixture.seed(*joined, *_two_track_album(fixture, "Lantern Field", "Lantern Field"))
    source = next(album for album in _albums(fixture) if album["album_key"].endswith("::quiet harbour"))
    source_id = source["id"]
    _apply_state(fixture, source, _USER_STATE["manual_version"])

    _edit_album_tag(fixture, joined, "Lantern Field")

    assert source_id in {album["id"] for album in _albums(fixture)}, "the row is kept with what it holds"
    assert _rows_keyed_by(fixture, source["album_key"]) > 0


def test_live_edit_tags_blanking_an_album_tag_retires_the_emptied_row(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    blanked = _two_track_album(fixture, "Quiet Harbour", "Quiet Harbour")
    fixture.seed(*blanked, *_two_track_album(fixture, "Lantern Field", "Lantern Field"))
    source_id = _album_id(fixture, "Quiet Harbour")

    _edit_album_tag(fixture, blanked, "")

    assert source_id not in {album["id"] for album in _albums(fixture)}


def test_live_edit_tags_blanking_one_tracks_album_tag_keeps_the_album_and_its_rating(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    tracks = _two_track_album(fixture, "Quiet Harbour", "Quiet Harbour")
    fixture.seed(*tracks)
    (source,) = _albums(fixture)
    _apply_state(fixture, source, _USER_STATE["explicit_rating"])

    _edit_album_tag(fixture, tracks[:1], "")

    assert source["id"] in {album["id"] for album in _albums(fixture)}
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        ratings = connection.execute("select rating from app.album_ratings where album_key = %s",
                                     (source["album_key"],)).fetchall()
    assert [row["rating"] for row in ratings] == [8]


def _empty_rows_left_by_earlier_code(fixture):
    """Two albums whose tracks are gone and one that keeps them, as rows written before saves retired them."""
    fixture.seed(*_two_track_album(fixture, "Quiet Harbour", "Quiet Harbour"),
                 *_two_track_album(fixture, "Lantern Field", "Lantern Field"),
                 *_two_track_album(fixture, "Paper Comet", "Paper Comet"))
    albums = {album["album_key"].rsplit("::", 1)[-1]: album for album in _albums(fixture)}
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        for title in ("quiet harbour", "paper comet"):
            connection.execute("delete from library.local_tracks where album_id = %s", (albums[title]["id"],))
    return albums


def _backfill(fixture, **options):
    from music_app.services.empty_album_retirement_backfill import EmptyAlbumRetirementBackfill

    return EmptyAlbumRetirementBackfill(fixture.config, connect=isolatedPostgres._connect).run(**options)


def test_live_backfill_retires_every_empty_row_once(watcher_repair_inventory, monkeypatch):
    from music_app.services import empty_album_retirement_backfill as backfill

    fixture = watcher_repair_inventory
    albums = _empty_rows_left_by_earlier_code(fixture)
    _apply_state(fixture, albums["paper comet"], _USER_STATE["manual_version"])
    monkeypatch.setattr(backfill, "BATCH_SIZE", 2)  # keyed batches resume where the last one stopped
    batches = []
    original = backfill.retire_batch
    monkeypatch.setattr(backfill, "retire_batch", lambda *a, **k: batches.append(1) or original(*a, **k))

    assert _backfill(fixture) is True
    # Two of tracks (no CUE track among them), two of albums, one of the single artist, one finding no outcome.
    assert len(batches) == 6

    left = {album["id"]: album["track_count"] for album in _albums(fixture)}
    assert albums["quiet harbour"]["id"] not in left
    assert left == {albums["lantern field"]["id"]: 2}, "the owner's version mark does not keep an empty row"
    assert _rows_keyed_by(fixture, albums["paper comet"]["album_key"]) == 0
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        marker = connection.execute("select * from library.empty_album_retirement_backfill").fetchone()
    assert (marker["checked_albums"], marker["retired_albums"]) == (3, 2)
    assert (marker["checked_artists"], marker["retired_artists"], marker["kept_artists"]) == (1, 0, 0)
    assert marker["completed_at"] is not None

    # Completed once: a later start reads the marker and touches nothing, even an empty row made since.
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("delete from library.local_tracks where album_id = %s", (albums["lantern field"]["id"],))
    batches.clear()
    assert _backfill(fixture) is True
    assert batches == []
    assert albums["lantern field"]["id"] in {album["id"] for album in _albums(fixture)}


def _lock_free_at_each_wait(fixture, monkeypatch):
    """Whether another session could take the publication lock, at each wait of a pass."""
    from music_app.services import foreground_requests

    free = []

    def wait(_stop, _scan_running):
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            free.append(connection.execute(
                "select pg_try_advisory_xact_lock(hashtext('album-haven:local-inventory-publication')) as free"
            ).fetchone()["free"])

    monkeypatch.setattr(foreground_requests, "wait_for_requests_and_scan", wait)
    return free


def test_live_backfill_leaves_the_publication_lock_free_while_it_waits(watcher_repair_inventory, monkeypatch):
    """Its first read opened a transaction, and every batch's lock stayed taken until the whole pass had ended."""
    from music_app.services import empty_album_retirement_backfill as backfill

    fixture = watcher_repair_inventory
    _empty_rows_left_by_earlier_code(fixture)
    monkeypatch.setattr(backfill, "BATCH_SIZE", 2)
    free = _lock_free_at_each_wait(fixture, monkeypatch)

    assert _backfill(fixture) is True
    assert free == [True] * 5, "after each of the six batches but the last"


def test_live_grouping_passes_leave_the_publication_lock_free_while_a_scan_holds_them(
        watcher_repair_inventory, monkeypatch):
    from music_app.services.one_time_grouping_passes import GroupingPasses

    fixture = watcher_repair_inventory
    fixture.seed(*_two_track_album(fixture, "Quiet Harbour", "Lantern Field"))
    free, asked = _lock_free_at_each_wait(fixture, monkeypatch), []

    def scan_running():
        asked.append(1)
        return len(asked) % 2 == 0  # a scan starts after every batch

    runner = GroupingPasses(fixture.config, connect=isolatedPostgres._connect, scan_running=scan_running)
    assert runner.run() is True
    assert free and all(free)


def test_live_backfill_waits_for_an_in_flight_tag_edit(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    albums = _empty_rows_left_by_earlier_code(fixture)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("""
            insert into library.tag_edit_intents (id, library_root_identity, status, changes)
            values ('5d1f3a52-0000-4000-8000-000000000431', 'repair-main', 'prepared',
                    '[{"path": "C:/__retirement__/01.flac"}]')""")

    assert _backfill(fixture) is False
    assert albums["quiet harbour"]["id"] in {album["id"] for album in _albums(fixture)}

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("update library.tag_edit_intents set status = 'completed', completed_at = now()")
    assert _backfill(fixture) is True
    assert albums["quiet harbour"]["id"] not in {album["id"] for album in _albums(fixture)}


def test_live_edit_tags_splitting_an_album_in_two_leaves_no_empty_row(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    first, second = _two_track_album(fixture, "Quiet Harbour", "Quiet Harbour")
    fixture.seed(first, second)
    updated = {first["path"]: {**first, "album": "Lantern Field"}, second["path"]: {**second, "album": "Paper Comet"}}

    fixture.adapter.persist_structural_tag_edit(
        changed_paths=set(updated), previous_file_entries={entry["path"]: dict(entry) for entry in (first, second)},
        updated_file_entries=updated, changed_field_names={"album"}, rebuild_relation_projection=True,
    )

    assert sorted(album["track_count"] for album in _albums(fixture)) == [1, 1]


def _song_rows(fixture):
    """The waiting songs' rows: (the album each belongs to, the album it is on, whether only its origin is kept)."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return sorted((row["album_key"].split("::")[-1], row["joined_album_key"].split("::")[-1], row["origin_only"])
                      for row in connection.execute("select * from library.local_album_song_returns").fetchall())


def _foreign_songs(fixture):
    """Each album's title with the files of its songs that belong to another album."""
    from music_app.services.mixed_track_list import foreign_songs_sql

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return {row["title"]: sorted(song["path"] for song in row["songs"] or ()) for row in connection.execute(
            f"select album.title, {foreign_songs_sql('album')} as songs from library.local_albums album").fetchall()}


def test_live_songs_split_off_to_a_new_name_and_renamed_back_are_the_albums_own_again(watcher_repair_inventory):
    """An album name typed wrong and corrected: the songs went to a name no album had and came back. Their album
    is as it was, holds no song of another album, and the album of the wrong name is gone."""
    fixture = watcher_repair_inventory
    first, second = _two_track_album(fixture, "Quiet Harbour", "Quiet Harbour")
    fixture.seed(first, second)

    _edit_album_tag(fixture, [second], "Quiet Harbor")
    assert _song_rows(fixture) == [("quiet harbour", "quiet harbor", True)], "where the song came from is kept"
    assert _foreign_songs(fixture) == {"Quiet Harbour": [], "Quiet Harbor": []}, "a new album's songs are its own"

    _edit_album_tag(fixture, [{**second, "album": "Quiet Harbor"}], "Quiet Harbour")

    assert [(album["album_key"].split("::")[-1], album["track_count"]) for album in _albums(fixture)] == [
        ("quiet harbour", 2)], "no row is kept for a song that went home"
    assert _song_rows(fixture) == []
    assert _foreign_songs(fixture) == {"Quiet Harbour": []}


def test_live_songs_moved_to_an_album_in_two_saves_and_all_renamed_back_leave_their_album_as_it_was(
        watcher_repair_inventory):
    """The second save's songs join an album that is there by then; they still came from their own album, and
    going back they are its own again, with no row kept for the album they were on."""
    fixture = watcher_repair_inventory
    first, second = _two_track_album(fixture, "Quiet Harbour", "Quiet Harbour")
    third = {**fixture.entry("Owner/Quiet Harbour/03.flac", album="Quiet Harbour"), "track_number": 3,
             "title": "Quiet Harbour Song 3"}
    fixture.seed(first, second, third)
    _edit_album_tag(fixture, [second], "Paper Comet")
    _edit_album_tag(fixture, [third], "Paper Comet")
    assert _song_rows(fixture) == [("quiet harbour", "paper comet", True)] * 2

    _edit_album_tag(fixture, [{**second, "album": "Paper Comet"}], "Quiet Harbour")
    assert _song_rows(fixture) == [("quiet harbour", "paper comet", True)], "the song that went home is forgotten"
    _edit_album_tag(fixture, [{**third, "album": "Paper Comet"}], "Quiet Harbour")

    assert [(album["album_key"].split("::")[-1], album["track_count"]) for album in _albums(fixture)] == [
        ("quiet harbour", 3)]
    assert _song_rows(fixture) == []
    assert _foreign_songs(fixture) == {"Quiet Harbour": []}


def test_live_a_song_split_off_and_renamed_onto_another_album_than_its_own_is_foreign_there(watcher_repair_inventory):
    """Only the album a song came from takes it back as its own: on any other album that held songs it is a song
    of the album it was last on, whose row is kept for it."""
    fixture = watcher_repair_inventory
    first, second = _two_track_album(fixture, "Quiet Harbour", "Quiet Harbour")
    fixture.seed(first, second, *_two_track_album(fixture, "Lantern Field", "Lantern Field"))
    _edit_album_tag(fixture, [second], "Paper Comet")

    _edit_album_tag(fixture, [{**second, "album": "Paper Comet"}], "Lantern Field")

    assert sorted((album["album_key"].split("::")[-1], album["track_count"]) for album in _albums(fixture)) == [
        ("lantern field", 3), ("paper comet", 0), ("quiet harbour", 1)]
    assert ("paper comet", "lantern field", False) in _song_rows(fixture)
    assert _foreign_songs(fixture) == {"Quiet Harbour": [], "Paper Comet": [], "Lantern Field": [second["path"]]}


def test_live_edit_tags_joining_two_albums_onto_a_third_keeps_both_emptied_rows(watcher_repair_inventory):
    """Each of the two albums is kept, empty, for its own songs: all of them joined one album that held songs."""
    fixture = watcher_repair_inventory
    joined = [*_two_track_album(fixture, "Quiet Harbour", "Quiet Harbour"),
              *_two_track_album(fixture, "Paper Comet", "Paper Comet")]
    fixture.seed(*joined, *_two_track_album(fixture, "Lantern Field", "Lantern Field"))
    sources = {_album_id(fixture, "Quiet Harbour"), _album_id(fixture, "Paper Comet")}

    _edit_album_tag(fixture, joined, "Lantern Field")

    albums = _albums(fixture)
    assert sources <= {album["id"] for album in albums if album["track_count"] == 0}
    assert sorted(album["track_count"] for album in albums) == [0, 0, 6]


def test_live_backfill_then_retires_artists_left_with_nothing_unless_the_owner_chose_something(
        watcher_repair_inventory):
    fixture = watcher_repair_inventory
    fixture.seed(*_two_track_album(fixture, "Lantern Field", "Lantern Field"))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        # Artist rows earlier code left with no album, track or credit; the owner flagged one of them.
        left = {row["name"]: row["id"] for row in connection.execute("""
            insert into library.local_artists (library_id, artist_key, name, sort_name, metadata)
            select owner.library_id, lower(names.name), names.name, names.name, '{}'::jsonb
            from library.local_artists as owner, (values ('Glass Orchard'), ('Copper Lane')) as names(name)
            where owner.name = 'Owner' returning id, name""")}
        connection.execute("""
            insert into library.musicbrainz_contribution_flags (library_id, target_kind, local_artist_id, source, reason)
            select library_id, 'artist', id, 'manual', 'owner_marked' from library.local_artists where id = %s""",
            (left["Copper Lane"],))

    assert _backfill(fixture) is True

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        names = {row["name"] for row in connection.execute("select name from library.local_artists")}
        marker = connection.execute("select * from library.empty_album_retirement_backfill").fetchone()
    assert names == {"Owner", "Copper Lane"}
    assert (marker["checked_artists"], marker["retired_artists"], marker["kept_artists"]) == (3, 1, 1)


def _record_cover_outcomes(fixture, *album_ids):
    from music_app.services.cover_provider_outcomes_postgres import persist_cover_provider_outcomes

    for album_id in album_ids:
        persist_cover_provider_outcomes(fixture.config, album_id=album_id, album_key="",
                                        outcomes={"search_spotify": {"category": "no_candidate"}},
                                        connect=isolatedPostgres._connect)


def _cover_outcome_album_ids(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return {int(row["task_key"].split(":")[0]) for row in connection.execute("""
            select task_key from ops.cover_lookup_tasks
            where metadata ->> 'source_family' = 'automatic_cover_provider_outcomes_v1'""")}


def _record_cover_notifications(fixture, *album_ids):
    """A finished cover lookup in the cover-lookup drawer for each album."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("""
            insert into ops.cover_lookup_tasks (library_id, task_key, status, album_key, metadata)
            select album.library_id, 'lookup-' || album.id, 'completed', album.album_key,
                   '{"source_family": "runtime_cover_lookup_notifications_adapter"}'::jsonb
            from library.local_albums as album where album.id = any(%s)""", (list(album_ids),))


def _cover_notification_keys(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return {row["task_key"] for row in connection.execute(
            "select task_key from ops.cover_lookup_tasks where task_key like 'lookup-%' or task_key like 'archived-%'")}


def test_live_an_album_kept_for_its_songs_keeps_its_cover_outcomes_and_notification(watcher_repair_inventory):
    """The album's row stays while its songs are on the album they joined, and so do what was found for its
    cover and its Cover Look Up notification: the album that was joined takes neither. (A retired album's
    outcomes go with it: the backfill test below and the kept row's own retirement.)"""
    fixture = watcher_repair_inventory
    joined = _two_track_album(fixture, "Quiet Harbour", "Quiet Harbour")
    fixture.seed(*joined, *_two_track_album(fixture, "Lantern Field", "Lantern Field"))
    source_id, kept_id = _album_id(fixture, "Quiet Harbour"), _album_id(fixture, "Lantern Field")
    _record_cover_outcomes(fixture, source_id, kept_id)
    _record_cover_notifications(fixture, source_id, kept_id)

    _edit_album_tag(fixture, joined, "Lantern Field")

    assert _cover_outcome_album_ids(fixture) == {source_id, kept_id}
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        album_of = {row["task_key"]: row["album_key"] for row in connection.execute(
            "select task_key, album_key from ops.cover_lookup_tasks where task_key like 'lookup-%'")}
        key_of = {row["id"]: row["album_key"] for row in connection.execute(
            "select id, album_key from library.local_albums where id = any(%s)", ([source_id, kept_id],))}
    assert album_of == {f"lookup-{album_id}": key_of[album_id] for album_id in (source_id, kept_id)}, (
        "a notification moved to the album its songs joined")


def test_live_two_albums_renamed_to_one_new_name_end_and_their_notifications_and_ratings_go_along(
        watcher_repair_inventory):
    """No album was there under the new name, so neither album is kept for its songs: one album holds all four
    songs, with both notifications and, for an album nobody rated under that name, a rating they brought."""
    fixture = watcher_repair_inventory
    renamed = [*_two_track_album(fixture, "Quiet Harbour", "Quiet Harbour"),
               *_two_track_album(fixture, "Paper Comet", "Paper Comet")]
    fixture.seed(*renamed)
    sources = [_album_id(fixture, "Quiet Harbour"), _album_id(fixture, "Paper Comet")]
    _record_cover_notifications(fixture, *sources)
    _rate(fixture, next(album["album_key"] for album in _albums(fixture) if album["id"] == sources[1]), 7,
          "file_tag_scan")

    _edit_album_tag(fixture, renamed, "Lantern Field")

    (album,) = _albums(fixture)
    assert album["track_count"] == 4 and album["album_key"].endswith("::lantern field")
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        album_of = {row["task_key"]: row["album_key"] for row in connection.execute(
            "select task_key, album_key from ops.cover_lookup_tasks where task_key like 'lookup-%'")}
    assert album_of == {f"lookup-{album_id}": album["album_key"] for album_id in sources}, (
        "a notification stayed behind with an album that ended")
    assert _ratings(fixture) == [(album["album_key"], 7, "file_tag_scan")]


def test_live_an_album_edited_along_with_the_songs_that_join_it_still_keeps_its_own(watcher_repair_inventory):
    """Both albums are selected and given the name one of them has: that album was there under its name and holds
    songs of its own, so the other is kept, empty, with its rating, and brings none."""
    fixture = watcher_repair_inventory
    joined = _two_track_album(fixture, "Quiet Harbour", "Quiet Harbour")
    own = _two_track_album(fixture, "Lantern Field", "Lantern Field")
    fixture.seed(*joined, *own)
    source = next(album for album in _albums(fixture) if album["album_key"].endswith("::quiet harbour"))
    _rate(fixture, source["album_key"], 7, "file_tag_scan")

    _edit_album_tag(fixture, [*joined, *own], "Lantern Field")

    albums = {album["id"]: album for album in _albums(fixture)}
    assert albums[source["id"]]["track_count"] == 0, "the emptied row is kept for its songs"
    assert sorted(album["track_count"] for album in albums.values()) == [0, 4]
    assert _ratings(fixture) == [(source["album_key"], 7, "file_tag_scan")], "the joined album took a rating"


def test_live_backfill_finally_deletes_cover_outcomes_of_albums_already_gone(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    fixture.seed(*_two_track_album(fixture, "Lantern Field", "Lantern Field"))
    kept_id = _album_id(fixture, "Lantern Field")
    gone_id = kept_id + 1000  # an album earlier code deleted without its outcomes
    _record_cover_outcomes(fixture, kept_id, gone_id)
    _record_cover_notifications(fixture, kept_id)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        # A drawer notification of an album earlier code deleted without it.
        connection.execute("""
            insert into ops.cover_lookup_tasks (library_id, task_key, status, album_key, metadata)
            select library_id, 'lookup-gone', 'completed', 'gone-artist::gone-album',
                   '{"source_family": "runtime_cover_lookup_notifications_adapter"}'::jsonb
            from library.local_albums where id = %s""", (kept_id,))
        # Notifications migration 0100 archived, one for an album since gone, one for a live one.
        connection.execute("""
            insert into ops.cover_lookup_tasks (library_id, task_key, status, album_key, metadata)
            select album.library_id, 'archived-' || names.suffix, 'completed', names.album_key,
                   '{"source_family": "obsolete_cover_lookup_notifications"}'::jsonb
            from library.local_albums as album,
                 (values ('gone', 'gone-artist::gone-album'), ('live', null)) as names(suffix, album_key)
            where album.id = %s""", (kept_id,))
        connection.execute("""
            update ops.cover_lookup_tasks set album_key = album.album_key from library.local_albums as album
            where album.id = %s and task_key = 'archived-live'""", (kept_id,))

    assert _backfill(fixture) is True

    assert _cover_outcome_album_ids(fixture) == {kept_id}
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        marker = connection.execute("select * from library.empty_album_retirement_backfill").fetchone()
    assert _cover_notification_keys(fixture) == {"archived-live", f"lookup-{kept_id}"}
    assert (marker["checked_cover_tasks"], marker["retired_cover_outcomes"]) == (6, 3)


def test_live_backfill_keeps_a_notification_whose_saved_tracks_are_still_in_the_library(watcher_repair_inventory):
    """A renamed or split album leaves its drawer notification under the old album key; the drawer finds the
    album again through the tracks the notification saved. Only one whose tracks are gone as well is a leftover."""
    fixture = watcher_repair_inventory
    fixture.seed(*_two_track_album(fixture, "Lantern Field", "Lantern Field"))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        paths = [row["private_path"] for row in connection.execute(
            "select private_path from library.local_track_files order by private_path")]
        assert len(paths) == 2
        gone = [path + ".gone" for path in paths]
        connection.execute("""
            insert into ops.cover_lookup_tasks (library_id, task_key, status, album_key, metadata)
            select library.id, saved.task_key, 'completed', 'old-artist::' || saved.task_key, saved.metadata::jsonb
            from (select id from library.libraries order by id limit 1) as library,
                 (values ('lookup-renamed', %s), ('lookup-renamed-payload', %s), ('lookup-split', %s),
                         ('lookup-deleted', %s), ('lookup-no-tracks', %s)) as saved(task_key, metadata)""", [
            json.dumps({"source_family": "runtime_cover_lookup_notifications_adapter", **metadata})
            for metadata in ({"track_paths": paths}, {"source_payload": {"track_paths": paths}},
                             {"track_paths": [paths[0], gone[1]]}, {"track_paths": gone}, {})])

    assert _backfill(fixture) is True

    assert _cover_notification_keys(fixture) == {"lookup-renamed", "lookup-renamed-payload", "lookup-split"}


def test_live_backfill_first_retires_cue_tracks_left_with_nothing_to_play(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    fixture.seed(*_two_track_album(fixture, "Lantern Field", "Lantern Field"))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        # CUE tracks earlier code left after a newer sheet retired their segments; the owner kept one in a loop.
        left = {row["track_key"]: row["id"] for row in connection.execute("""
            insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, metadata)
            select track.library_id, track.album_id, track.artist_id, keys.track_key, 'Old Segment', '{}'::jsonb
            from (select * from library.local_tracks limit 1) as track,
                 (values ('cue:retired-plain'), ('cue:retired-preferred')) as keys(track_key)
            returning id, track_key""")}
        connection.execute("""
            insert into app.track_preferences (account_id, library_id, track_id, track_key, rating)
            select owners.account_id, track.library_id, track.id, track.track_key, 4
            from library.local_tracks as track, app.bootstrap_owners as owners
            where track.id = %s and owners.owner_key = 'local-bootstrap-owner'""", (left["cue:retired-preferred"],))

    assert _backfill(fixture) is True

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        keys = {row["track_key"] for row in connection.execute(
            "select track_key from library.local_tracks where track_key like 'cue:%'")}
        marker = connection.execute("select * from library.empty_album_retirement_backfill").fetchone()
    assert keys == {"cue:retired-preferred"}
    assert marker["retired_cue_tracks"] == 1


def test_live_0763_reopens_only_the_artist_phase_of_a_finished_pass(watcher_repair_inventory):
    """A database that finished 0431's pass may hold an artist whose manual choice was undone since. 0763 sends the
    pass back through its artist phase alone (shown on /status as before)."""
    from pathlib import Path

    fixture = watcher_repair_inventory
    fixture.seed(*_two_track_album(fixture, "Lantern Field", "Lantern Field"))
    assert _backfill(fixture) is True
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        before = connection.execute("select * from library.empty_album_retirement_backfill").fetchone()
        connection.execute("""
            with left_behind as (
              insert into library.local_artists (library_id, artist_key, name)
              select artists.library_id, added.key, added.name
              from (select library_id from library.local_artists limit 1) artists,
                   (values ('quiet echo', 'Quiet Echo'), ('hand linked', 'Hand Linked')) added(key, name)
              returning id, library_id, name)
            insert into library.local_artist_family_links (library_id, artist_id, related_artist_id, source_family)
            select left_behind.library_id, left_behind.id, other.id, 'manual'
            from left_behind join library.local_artists other on other.library_id = left_behind.library_id
            where left_behind.name = 'Hand Linked' limit 1""")
        connection.execute((Path(__file__).parents[2] / "migrations" / "postgres"
                            / "0763_retire_artists_whose_last_manual_choice_goes.sql").read_text(encoding="utf-8"))

    assert _backfill(fixture) is True

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        after = connection.execute("select * from library.empty_album_retirement_backfill").fetchone()
        names = {row["name"] for row in connection.execute("select name from library.local_artists")}
    assert "Quiet Echo" not in names
    assert "Hand Linked" in names, "a link made by hand keeps its artist"
    assert after["completed_at"] is not None and after["artists_completed_at"] is not None
    assert (after["cue_tracks_completed_at"], after["albums_completed_at"]) == (
        before["cue_tracks_completed_at"], before["albums_completed_at"]), "only the artist phase runs again"
    assert after["retired_artists"] == before["retired_artists"] + 1
