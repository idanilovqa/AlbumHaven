"""Real-Postgres proof that track moves retire the album rows they empty."""

from __future__ import annotations

import pytest

from music_app.services.empty_local_album_retirement import (
    ALBUM_OWNED_CHILD_TABLES,
    GUARDED_ALBUM_CHILD_TABLES,
)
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


_USER_STATE = {
    "additional_artwork": """insert into library.local_album_additional_artworks (
        album_id, slot, source_kind, remote_url)
        values (%(album_id)s, 1, 'remote', 'https://example.test/owner-art.jpg')""",
    "cover_origin": """update library.local_albums set metadata = metadata
        || '{"cover_selection_origin": "user"}' where id = %(album_id)s""",
    "explicit_cover": """update library.local_albums set metadata = metadata
        || '{"cover_selection_provenance": "explicit"}' where id = %(album_id)s""",
    "album_mbid": """update library.local_albums
        set mbid = 'f4eb8346-052d-4a5c-8393-cba3aeadb4d9' where id = %(album_id)s""",
    "mbid_review": """update library.local_albums
        set mbid_assertion_state = 'low_confidence' where id = %(album_id)s""",
    "mbid_assertion": """insert into library.local_mbid_assertions (
        library_id, album_id, target_kind, target_key, evidence_source, mbid_assertion_state)
        values (%(library_id)s, %(album_id)s, 'album', %(album_key)s, 'owner', 'asserted')""",
    "manual_version": """insert into library.manual_versions (library_id, child_key, parent_key)
        values (%(library_id)s, %(album_key)s, 'owner::parent')""",
    "ignored_version": """insert into library.ignored_versions (library_id, version_key)
        values (%(library_id)s, %(album_key)s)""",
    "separate_release": """insert into library.separate_releases (library_id, release_key)
        values (%(library_id)s, %(album_key)s)""",
    "release_unlink": """insert into library.local_album_release_unlinks (library_id, album_key, unlinked_at)
        values (%(library_id)s, %(album_key)s, now())""",
    "cover_lookup_task": """insert into ops.cover_lookup_tasks (library_id, task_key, status, album_key)
        values (%(library_id)s, 'retirement-guard', 'completed', %(album_key)s)""",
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
}


def _apply_state(fixture, source, statement):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        library_id = connection.execute(
            "select library_id from library.local_albums where id = %s", (source["id"],)
        ).fetchone()["library_id"]
        connection.execute(statement, {
            "album_id": source["id"], "album_key": source["album_key"], "library_id": library_id,
        })


@pytest.mark.parametrize("state", sorted(_USER_STATE))
def test_live_emptied_album_with_user_state_is_kept(watcher_repair_inventory, state):
    fixture = watcher_repair_inventory
    source = _seed_edition_album(fixture)
    _apply_state(fixture, source, _USER_STATE[state])

    fixture.seed(*_edition_entries(fixture, ""))

    _assert_moved_to_new_row(fixture, source, source_kept=True)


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


def _rate_disc(fixture, album_key, disc_key, rating):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("""
            insert into app.album_disc_ratings (account_id, library_id, album_key, disc_key, rating, provenance)
            select owner.account_id, album.library_id, album.album_key, %s, %s, 'file_tag_scan'
            from app.bootstrap_owners as owner, library.local_albums as album
            where album.album_key = %s
        """, (disc_key, rating, album_key))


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


def test_live_split_move_keeps_disc_rated_emptied_album(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    source = _seed_edition_album(fixture)
    _rate_disc(fixture, source["album_key"], "bonus disc", 6)
    first, second = _edition_entries(fixture, "")

    fixture.seed(first, {**second, "edition": "Live"})

    assert source["id"] in {album["id"] for album in _albums(fixture)}
    assert _disc_ratings(fixture) == [(source["album_key"], "bonus disc", 6)]


def test_live_conflicting_successor_rating_keeps_emptied_album(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    source = _seed_edition_album(fixture)
    first, second = _edition_entries(fixture, "")
    fixture.seed(*_edition_entries(fixture, "Bonus EP")[:1], second)
    successor_key = _successor_key(fixture, source)
    _rate(fixture, source["album_key"], 8, "file_tag_scan")
    _rate(fixture, successor_key, 3, "explicit_import")

    fixture.seed(first, second)

    by_id = {album["id"]: album for album in _albums(fixture)}
    assert by_id[source["id"]]["track_count"] == 0
    assert _ratings(fixture) == sorted([
        (source["album_key"], 8, "file_tag_scan"), (successor_key, 3, "explicit_import"),
    ])


def test_live_split_move_keeps_rated_emptied_album(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    source = _seed_edition_album(fixture)
    _rate(fixture, source["album_key"], 8, "file_tag_scan")
    first, second = _edition_entries(fixture, "")

    fixture.seed(first, {**second, "edition": "Live"})

    by_id = {album["id"]: album for album in _albums(fixture)}
    assert by_id[source["id"]]["track_count"] == 0
    assert sorted(album["track_count"] for album in by_id.values()) == [0, 1, 1]
    assert _ratings(fixture) == [(source["album_key"], 8, "file_tag_scan")]


def test_live_split_move_without_user_state_retires_emptied_album(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    source = _seed_edition_album(fixture)
    first, second = _edition_entries(fixture, "")

    fixture.seed(first, {**second, "edition": "Live"})

    assert source["id"] not in {album["id"] for album in _albums(fixture)}


def test_live_every_album_child_table_is_classified(watcher_repair_inventory):
    with isolatedPostgres._connect(watcher_repair_inventory.setup_url) as connection:
        children = {
            row["child"] for row in connection.execute("""
                select child.relnamespace::regnamespace::text || '.' || child.relname as child
                from pg_constraint
                join pg_class as child on child.oid = pg_constraint.conrelid
                where contype = 'f' and confrelid = 'library.local_albums'::regclass
            """).fetchall()
        }
    assert children == ALBUM_OWNED_CHILD_TABLES | GUARDED_ALBUM_CHILD_TABLES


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


def test_live_edit_tags_renaming_an_album_onto_another_retires_the_emptied_row(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    joined = _two_track_album(fixture, "Quiet Harbour", "Quiet Harbour")
    fixture.seed(*joined, *_two_track_album(fixture, "Lantern Field", "Lantern Field"))
    source_id = _album_id(fixture, "Quiet Harbour")

    _edit_album_tag(fixture, joined, "Lantern Field")

    albums = {album["id"]: album for album in _albums(fixture)}
    assert source_id not in albums, "the emptied row is retired in the save's transaction"
    assert [album["track_count"] for album in albums.values()] == [4]


def test_live_edit_tags_renaming_onto_another_keeps_an_emptied_row_with_a_decision(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    joined = _two_track_album(fixture, "Quiet Harbour", "Quiet Harbour")
    fixture.seed(*joined, *_two_track_album(fixture, "Lantern Field", "Lantern Field"))
    source = next(album for album in _albums(fixture) if album["album_key"].endswith("::quiet harbour"))
    source_id = source["id"]
    _apply_state(fixture, source, _USER_STATE["manual_version"])

    _edit_album_tag(fixture, joined, "Lantern Field")

    assert source_id in {album["id"] for album in _albums(fixture)}, "a user decision keeps the row"


def test_live_edit_tags_blanking_an_album_tag_retires_the_emptied_row(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    blanked = _two_track_album(fixture, "Quiet Harbour", "Quiet Harbour")
    fixture.seed(*blanked, *_two_track_album(fixture, "Lantern Field", "Lantern Field"))
    source_id = _album_id(fixture, "Quiet Harbour")

    _edit_album_tag(fixture, blanked, "")

    assert source_id not in {album["id"] for album in _albums(fixture)}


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


def test_live_backfill_retires_undecided_empty_rows_once(watcher_repair_inventory, monkeypatch):
    from music_app.services import empty_album_retirement_backfill as backfill

    fixture = watcher_repair_inventory
    albums = _empty_rows_left_by_earlier_code(fixture)
    _apply_state(fixture, albums["paper comet"], _USER_STATE["manual_version"])
    monkeypatch.setattr(backfill, "BATCH_SIZE", 2)  # keyed batches resume where the last one stopped
    batches = []
    original = backfill.retire_batch
    monkeypatch.setattr(backfill, "retire_batch", lambda *a, **k: batches.append(1) or original(*a, **k))

    assert _backfill(fixture) is True
    assert len(batches) == 2

    left = {album["id"]: album["track_count"] for album in _albums(fixture)}
    assert albums["quiet harbour"]["id"] not in left
    assert left == {albums["lantern field"]["id"]: 2, albums["paper comet"]["id"]: 0}
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        marker = connection.execute("select * from library.empty_album_retirement_backfill").fetchone()
    assert (marker["checked_albums"], marker["retired_albums"], marker["kept_albums"]) == (3, 1, 1)
    assert marker["completed_at"] is not None

    # Completed once: a later start reads the marker and touches nothing, even an empty row made since.
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("delete from library.local_tracks where album_id = %s", (albums["lantern field"]["id"],))
    batches.clear()
    assert _backfill(fixture) is True
    assert batches == []
    assert albums["lantern field"]["id"] in {album["id"] for album in _albums(fixture)}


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


def test_live_edit_tags_joining_two_albums_onto_a_third_retires_both_emptied_rows(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    joined = [*_two_track_album(fixture, "Quiet Harbour", "Quiet Harbour"),
              *_two_track_album(fixture, "Paper Comet", "Paper Comet")]
    fixture.seed(*joined, *_two_track_album(fixture, "Lantern Field", "Lantern Field"))
    sources = {_album_id(fixture, "Quiet Harbour"), _album_id(fixture, "Paper Comet")}

    _edit_album_tag(fixture, joined, "Lantern Field")

    albums = _albums(fixture)
    assert not sources & {album["id"] for album in albums}
    assert [album["track_count"] for album in albums] == [6]
