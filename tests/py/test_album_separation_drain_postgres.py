"""The album separation pass (0464) on real isolated PostgreSQL: the triggers queue what changed, the pass drains
it batch by batch and never feeds itself, a change committed meanwhile is kept, a family still being matched is
not read again until its job ends, parts whose ratings differ stay apart, and a join holds without new matching.

The fixture builds no relation index, so the publication is recorded here: the scoped publication itself is
proven by the relation projection's own real-Postgres tests."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from music_app.services import album_separation_drain as separation
from music_app.services.album_separation_postgres import matching_parameters
from tests.e2e.support import isolatedPostgres
from tests.py.test_album_separation_postgres import _family, library  # noqa: F401 - fixture
from tests.py.test_album_separation_release_order_postgres import MATCHING_ON, _job, _jobs, _musicbrainz_release

OFF = {"MUSICBRAINZ_ENRICHMENT_ENABLED": False}


def _due(connection, library_id, *, waiting=False):
    return {row["album_id"] for row in connection.execute(
        "select album_id from library.album_separation_due where library_id = %s and waiting = %s",
        (library_id, waiting)).fetchall()}


def _drain(connection, config=OFF, published=None):
    """Every batch until none is due; the publications it asked for."""
    published = [] if published is None else published
    while separation.drain_batch(connection, config, limit=50,
                                 publish=lambda _c, **values: published.append(values)) is not None:
        pass
    return published


def _album_ids(connection, library_id, base_key):
    return {row["id"] for row in connection.execute(
        "select id from library.local_albums where library_id = %s and split_part(album_key, '::part::', 1) = %s",
        (library_id, base_key)).fetchall()}


def test_the_pass_empties_the_queue_never_feeds_itself_and_a_second_pass_reads_nothing(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        assert solenium["id"] in _due(connection, library_id), "the fixture's tracks queued their albums"
        published = _drain(connection)
        assert sorted(_family(connection, library_id, solenium["album_key"]).values()) == [9, 10]
        assert [values["reason"] for values in published] == [separation.REASON]
        assert _due(connection, library_id) == set(), "the split's own moves are cleared with its batch"
        assert separation.drain_batch(connection, OFF) is None


def test_the_pass_takes_the_locks_saves_wait_for_only_for_albums_it_changes(library):  # noqa: F811
    """A save holds both publication locks here: a pass that asks for one waits for it, and ends at the timeout."""
    import psycopg

    from music_app.services import relation_projection_postgres as relations

    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection, isolatedPostgres._connect(setup_url) as save:
        waiting = _album_ids(connection, library_id, solenium["album_key"])
        connection.execute("delete from library.album_separation_due where album_id = any(%s)", (list(waiting),))
        connection.commit()
        assert len(_due(connection, library_id)) > 1
        save.execute(relations.inventory_publication_advisory_lock_sql(caller="tag_edit"))
        save.execute(relations.relation_projection_advisory_lock_sql())
        connection.execute("set lock_timeout = '1s'")
        connection.commit()
        _drain(connection)
        assert _due(connection, library_id) == set(), "albums the pass leaves as they are never wait for a save"
        assert separation.drain_batch(connection, OFF) is None
        connection.execute("select library.queue_album_separation(array[%s]::bigint[], array[%s]::bigint[])",
                           (library_id, solenium["id"]))
        connection.commit()
        with pytest.raises(psycopg.errors.LockNotAvailable):
            _drain(connection)
        connection.rollback()
        assert solenium["id"] in _due(connection, library_id), "an album that separates waits, and stays queued"
        save.rollback()
        assert len(_drain(connection)) == 1
        assert sorted(_family(connection, library_id, solenium["album_key"]).values()) == [9, 10]
        # Decided again with the same outcome: nothing to write, so no lock either.
        connection.execute("select library.queue_album_separation(array_agg(%s::bigint), array_agg(id))"
                           " from unnest(%s::bigint[]) id",
                           (library_id, sorted(_album_ids(connection, library_id, solenium["album_key"]))))
        connection.commit()
        save.execute(relations.inventory_publication_advisory_lock_sql(caller="tag_edit"))
        assert _drain(connection) == [] and _due(connection, library_id) == set()


def _inventory_changes(connection, library_id):
    """The library's inventory revision, and the revisions its change events named to open pages."""
    revision = connection.execute("""select coalesce(metadata ->> 'inventory_mutation_revision', '0')::int as revision
        from library.libraries where id = %s""", (library_id,)).fetchone()["revision"]
    named = connection.execute("""select refs -> 'inventory_revisions' as revisions from library.change_events
        where library_id = %s and 'inventory' = any(kinds) order by revision""", (library_id,)).fetchall()
    return revision, [int(value) for row in named for value in row["revisions"] or ()]


def test_open_pages_hear_of_the_albums_a_pass_changed_once_and_of_nothing_else(library):  # noqa: F811
    from music_app.services.gallery_membership_catch_up import ANNOUNCE_CONFIG_KEY

    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    announced = []
    with isolatedPostgres._connect(setup_url) as connection, isolatedPostgres._connect(setup_url) as reader:
        def announce(revision, album_keys):
            # Told once it is committed: another connection reads the revision already.
            announced.append((revision, {key.split("::part::")[0] for key in album_keys},
                              _inventory_changes(reader, library_id)[0]))
            reader.rollback()

        config = {**OFF, ANNOUNCE_CONFIG_KEY: announce}
        before, named_before = _inventory_changes(connection, library_id)
        assert len(_drain(connection, config)) == 1
        revision, named = _inventory_changes(connection, library_id)
        assert revision == before + 1 and named[len(named_before):] == [revision]
        assert announced == [(revision, {solenium["album_key"]}, revision)]

        # Decided again with the same outcome: no page reads anything again.
        connection.execute("select library.queue_album_separation(array[%s]::bigint[], array[%s]::bigint[])",
                           (library_id, solenium["id"]))
        connection.commit()
        assert _drain(connection, config) == [] and _due(connection, library_id) == set()
        assert _inventory_changes(connection, library_id) == (revision, named) and len(announced) == 1


def test_in_the_worker_web_hears_of_the_changed_albums_with_their_transaction(library, monkeypatch):  # noqa: F811
    import json
    from types import SimpleNamespace

    from music_app.services import (
        gallery_projection_postgres, musicbrainz_corrections_postgres, relation_projection_postgres,
        scoped_relation_projection)
    from music_app.services.gallery_membership_catch_up import ANNOUNCE_CONFIG_KEY, INVENTORY_REVISION_ANNOUNCEMENT
    from music_app.worker.listener import WEB_CHANNEL

    setup_url, library_id, _root_id, _albums = library
    monkeypatch.setattr(scoped_relation_projection, "publish_affected_relation_projection", lambda _c, **_values: None)
    monkeypatch.setattr(gallery_projection_postgres, "queue_journaled_relation_drain", lambda *_a, **_k: None)
    monkeypatch.setattr(musicbrainz_corrections_postgres, "request_correction_refresh", lambda *_a, **_k: None)
    monkeypatch.setattr(relation_projection_postgres, "_connect", isolatedPostgres._connect)
    in_process = []
    config = {**OFF, "ALBUM_HAVEN_APP_DATABASE_URL": setup_url,
              ANNOUNCE_CONFIG_KEY: lambda revision, _keys: in_process.append(revision)}
    with isolatedPostgres._connect(setup_url) as web:
        web.autocommit = True
        web.execute(f"listen {WEB_CHANNEL}")
        separation.run_drain_job(SimpleNamespace(
            config=config, checkpoint=lambda: None, progress=lambda **_values: None))
        heard = [json.loads(notice.payload) for notice in web.notifies(timeout=5, stop_after=1)]
        assert heard == [{"kind": INVENTORY_REVISION_ANNOUNCEMENT, "revision": _inventory_changes(web, library_id)[0]}]
    assert in_process == [], "the worker tells web through Postgres, not its own process"


def _every_album_changes(connection, monkeypatch, library_id):
    """Four due albums, decided one in a transaction and one in a batch, each changing its own key; their keys."""
    monkeypatch.setattr(separation, "LOCKED_ALBUMS", 1)
    keys = {row["id"]: row["album_key"] for row in connection.execute("""select id, album_key from library.local_albums
        where library_id = %s and title like 'Other %%' order by id limit 4""", (library_id,)).fetchall()}
    # A song in a second folder too: an album in one folder is cleared without a decision.
    connection.execute("""insert into library.local_track_files (track_id, library_root_id, private_path, metadata)
        select tracks.id, files.library_root_id, files.private_path || '-second/song.flac', files.metadata
        from library.local_tracks tracks join library.local_track_files files on files.track_id = tracks.id
        where tracks.album_id = any(%s)""", (list(keys),))
    connection.execute("delete from library.album_separation_due where not album_id = any(%s)", (list(keys),))
    connection.commit()
    batch = separation.drain_batch
    monkeypatch.setattr(separation, "TAKE_ALBUMS", 1)
    monkeypatch.setattr(separation, "REST_MAX_SECONDS", 0.0)
    monkeypatch.setattr(separation, "drain_batch", lambda connection, config, **options: batch(
        connection, config, **{**options, "limit": 1},
        look=lambda _c, _library, album_ids, _config: (set(album_ids), set()),
        refresh=lambda _c, _library, album_ids, *_rest: tuple(keys[album_id] for album_id in album_ids),
        publish=lambda _c, **_values: None))
    return list(keys.values())


def _quiet_end(monkeypatch):
    from music_app.services import gallery_projection_postgres, musicbrainz_corrections_postgres

    monkeypatch.setattr(gallery_projection_postgres, "queue_journaled_relation_drain", lambda *_a, **_k: None)
    monkeypatch.setattr(musicbrainz_corrections_postgres, "request_correction_refresh", lambda *_a, **_k: None)


@pytest.mark.parametrize(("seconds", "told"), [(3600.0, [1, 3]), (0.0, [1, 1, 1, 1])])
def test_a_long_pass_tells_open_pages_at_once_then_now_and_then_and_at_its_end(
        library, monkeypatch, seconds, told):  # noqa: F811
    """The first changed album at once, the others together, the last one always; each as often as the interval lets."""
    from music_app.services.gallery_membership_catch_up import ANNOUNCE_CONFIG_KEY

    setup_url, library_id, _root_id, _albums = library
    announced = []
    monkeypatch.setattr(separation, "ANNOUNCE_SECONDS", seconds)
    _quiet_end(monkeypatch)
    with isolatedPostgres._connect(setup_url) as reader:
        keys = _every_album_changes(reader, monkeypatch, library_id)
        before, _named = _inventory_changes(reader, library_id)
        reader.commit()
        totals = separation.drain(
            {**OFF, ANNOUNCE_CONFIG_KEY: lambda revision, album_keys: announced.append((revision, album_keys))},
            connect=lambda _url: isolatedPostgres._connect(setup_url))
        assert (totals["changed"], totals["batches"]) == (4, 4)
        assert [len(album_keys) for _revision, album_keys in announced] == told
        assert [key for _revision, album_keys in announced for key in album_keys] == keys
        revision, named = _inventory_changes(reader, library_id)
        assert revision == before + len(told)
        assert named[-len(told):] == [told_revision for told_revision, _keys in announced]


def test_a_stopped_pass_tells_of_the_albums_it_had_changed(library, monkeypatch):  # noqa: F811
    from music_app.services.gallery_membership_catch_up import ANNOUNCE_CONFIG_KEY

    setup_url, library_id, _root_id, _albums = library
    announced, checks = [], []
    monkeypatch.setattr(separation, "ANNOUNCE_SECONDS", 3600.0)

    def stop_after_two():
        checks.append(None)
        if len(checks) == 2:
            raise KeyboardInterrupt

    with isolatedPostgres._connect(setup_url) as reader:
        keys = _every_album_changes(reader, monkeypatch, library_id)
        with pytest.raises(KeyboardInterrupt):
            separation.drain({**OFF, ANNOUNCE_CONFIG_KEY: lambda _revision, album_keys: announced.append(album_keys)},
                             connect=lambda _url: isolatedPostgres._connect(setup_url), checkpoint=stop_after_two)
        assert announced == [(keys[0],), (keys[1],)]
        assert len(_due(reader, library_id)) == 2, "the albums it did not reach stay queued"


def test_the_locks_are_let_go_between_a_few_albums(library, monkeypatch):  # noqa: F811
    setup_url, library_id, _root_id, _albums = library
    monkeypatch.setattr(separation, "LOCKED_ALBUMS", 2)
    given = []
    with isolatedPostgres._connect(setup_url) as connection:
        due = sorted(_due(connection, library_id))[:5]
        separation.drain_batch(
            connection, OFF, look=lambda _c, _library, album_ids, _config: (set(due), set()),
            refresh=lambda _c, _library, album_ids, *_rest: given.append(list(album_ids)) or (),
            publish=lambda _c, **_values: None)
    assert given == [due[:2], due[2:4], due[4:]], "each its own transaction, under locks of its own"


def test_a_change_committed_while_a_batch_runs_stays_queued(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    other = albums["Other 000"]
    with isolatedPostgres._connect(setup_url) as connection, isolatedPostgres._connect(setup_url) as writer:
        from music_app.services.album_separation_postgres import refresh_album_separation_parts

        def refresh_then_another_writer(*arguments):
            changed = refresh_album_separation_parts(*arguments)
            # Another writer's change to that album, as its trigger queues it.
            writer.execute("select library.queue_album_separation(array[%s]::bigint[], array[%s]::bigint[])",
                           (library_id, other["id"]))
            writer.commit()
            return changed

        while separation.drain_batch(connection, OFF, limit=500, refresh=refresh_then_another_writer,
                                     publish=lambda _c, **_values: None) is not None:
            if other["id"] in _due(connection, library_id):
                break
        assert other["id"] in _due(connection, library_id), "the other writer's change is not lost"


def test_a_change_committed_between_the_read_and_the_clear_stays_queued(library):  # noqa: F811
    """The marks of an album that stays as it is are cleared without the publication locks: a write may commit after
    the batch read them. Its mark is a row of its own, and only the marks read are cleared."""
    setup_url, library_id, _root_id, albums = library
    other = albums["Other 000"]
    marks = "select count(*) as marks from library.album_separation_due where library_id = %s and album_id = %s"
    with isolatedPostgres._connect(setup_url) as connection, isolatedPostgres._connect(setup_url) as writer:
        written = []

        def look_then_another_writer(_connection, _library, album_ids, _config):
            assert other["id"] not in album_ids, "read as an album that can not separate"
            writer.execute("update library.local_tracks set title = title || ' (saved)' where album_id = %s",
                           (other["id"],))
            writer.commit()
            written.append(writer.execute(marks, (library_id, other["id"])).fetchone()["marks"])
            writer.commit()
            return set(), set()

        separation.drain_batch(connection, OFF, look=look_then_another_writer)
        assert written == [2], "the mark that was read, and the write's own"
        assert _due(connection, library_id) == {other["id"]}, "every mark read is cleared, the write's stays"
        assert connection.execute(marks, (library_id, other["id"])).fetchone()["marks"] == 1


def test_a_scan_and_a_look_up_that_mark_the_same_albums_in_another_order_never_wait_for_each_other(library):  # noqa: F811
    """Each writer's transaction marks one album with its first statement and the other's with its second. A full
    rescan ended with "deadlock detected" when both wrote one row for each album."""
    setup_url, library_id, _root_id, albums = library
    first, second = albums["Other 000"], albums["Other 001"]
    with isolatedPostgres._connect(setup_url) as connection:
        _drain(connection)

    def scanned(connection, album):
        connection.execute("update library.local_tracks set title = title || ' (scanned)' where album_id = %s",
                           (album["id"],))

    def looked_up(connection, album):
        connection.execute("""insert into library.local_album_discogs_lookups
            (library_id, album_key, state, searched_signature, observed_at) values (%s, %s, 'not_found', 'test', now())""",
                           (library_id, album["album_key"]))

    with isolatedPostgres._connect(setup_url) as scan, isolatedPostgres._connect(setup_url) as look_up:
        for connection in (scan, look_up):
            connection.execute("set lock_timeout = '2s'")
        scanned(scan, second)
        looked_up(look_up, first)
        scanned(scan, first)
        looked_up(look_up, second)
        look_up.commit()
        scan.commit()
        assert _due(scan, library_id) == {first["id"], second["id"]}
        _drain(scan)
        assert _due(scan, library_id) == set(), "both writers' marks are cleared"


def test_an_album_in_one_folder_is_cleared_without_reading_its_songs(library):  # noqa: F811
    """Only an album that could separate is decided: after a first fill the pass read every song of every album."""
    setup_url, library_id, _root_id, albums = library
    decided = []

    def look(connection, library, album_ids, config):
        decided.extend(album_ids)
        return separation.albums_to_write(connection, library, album_ids, config)

    with isolatedPostgres._connect(setup_url) as connection:
        due = _due(connection, library_id)
        folders = {row["album_id"]: row["folders"] for row in connection.execute(
            """select tracks.album_id, count(distinct regexp_replace(files.private_path, '[^\\/]*$', '')) as folders
               from library.local_tracks tracks join library.local_track_files files on files.track_id = tracks.id
               where tracks.library_id = %s group by tracks.album_id""", (library_id,)).fetchall()}
        batches = 0
        while separation.drain_batch(connection, OFF, look=look, publish=lambda _c, **_values: None) is not None:
            batches += 1
        assert _due(connection, library_id) == set() and batches == 1
        assert set(decided) == {album_id for album_id in due if folders.get(album_id, 0) > 1}
        assert albums["Solenium"]["id"] in decided and albums["Other 000"]["id"] not in decided
        # A part is decided with its family though its own songs lie in one folder, and so is the family's base album.
        parts = _album_ids(connection, library_id, albums["Solenium"]["album_key"])
        assert len(parts) == 2
        decided.clear()
        connection.execute("select library.queue_album_separation(array_agg(%s::bigint), array_agg(id))"
                           " from unnest(%s::bigint[]) id", (library_id, sorted(parts)))
        separation.drain_batch(connection, OFF, look=look, publish=lambda _c, **_values: None)
        assert set(decided) == parts


def test_a_family_being_matched_waits_out_of_the_queue_until_its_job_ends(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        _job(connection, library_id, solenium["id"], "queued")
        connection.commit()
        _drain(connection, MATCHING_ON)
        assert len(_family(connection, library_id, solenium["album_key"])) == 1, "not split while matched"
        assert solenium["id"] in _due(connection, library_id, waiting=True)
        assert separation.drain_batch(connection, MATCHING_ON) is None, "a waiting family is not read again"
        # The job ends without a result: nothing else changes, and the family is due and decided at once.
        connection.execute("""update ops.metadata_enrichment_jobs set state = 'exhausted'
            where library_id = %s and job_kind = 'musicbrainz_album_releases'""", (library_id,))
        connection.commit()
        assert solenium["id"] in _due(connection, library_id)
        _drain(connection, MATCHING_ON)
        assert sorted(_family(connection, library_id, solenium["album_key"]).values()) == [9, 10]


def _account(connection):
    row = connection.execute("select id from app.accounts order by id limit 1").fetchone()
    if row is None:
        row = connection.execute("insert into app.accounts (display_name) values ('Separation Test') returning id"
                                 ).fetchone()
    return row["id"]


def _rate(connection, library_id, album_key, rating):
    connection.execute("""insert into app.album_ratings (account_id, library_id, album_key, rating, provenance)
        values (%s, %s, %s, %s, 'user')
        on conflict (account_id, library_id, album_key) do update set rating = excluded.rating""",
                       (_account(connection), library_id, album_key, rating))


def test_parts_rated_differently_stay_apart_and_are_read_again_only_when_a_rating_changes(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        _drain(connection)
        family = _family(connection, library_id, solenium["album_key"])
        (part_key,) = set(family) - {solenium["album_key"]}
        _rate(connection, library_id, solenium["album_key"], 6)
        _rate(connection, library_id, part_key, 9)
        _musicbrainz_release(connection, library_id, family)  # one release now covers both parts
        connection.commit()
        _drain(connection)
        assert _family(connection, library_id, solenium["album_key"]) == family, "they stay two albums"
        assert separation.drain_batch(connection, OFF) is None, "and are not read again"
        _rate(connection, library_id, part_key, 6)  # equal ratings: the release joins them
        connection.commit()
        assert _due(connection, library_id) >= _album_ids(connection, library_id, solenium["album_key"])
        _drain(connection)
        assert _family(connection, library_id, solenium["album_key"]) == {solenium["album_key"]: 19}
        ratings = connection.execute("select album_key, rating from app.album_ratings where library_id = %s",
                                     (library_id,)).fetchall()
        assert [(row["album_key"], row["rating"]) for row in ratings] == [(solenium["album_key"], 6)]


def test_a_joined_familys_rematch_that_pairs_one_folder_changes_nothing_and_starts_no_job(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        _drain(connection)
        family = _family(connection, library_id, solenium["album_key"])
        release = _musicbrainz_release(connection, library_id, family)
        connection.commit()
        _drain(connection)
        assert _family(connection, library_id, solenium["album_key"]) == {solenium["album_key"]: 19}
        joined = connection.execute("select source, release from library.album_separation_joins"
                                    " where library_id = %s and album_key = %s",
                                    (library_id, solenium["album_key"])).fetchone()
        assert (joined["source"], joined["release"]) == ("musicbrainz", str(release))
        # The rematch of the whole album pairs only the base folder's tracks, and its job ends.
        connection.execute("""update library.local_album_musicbrainz_releases
            set track_pairing = (select jsonb_agg(pair) from jsonb_array_elements(track_pairing) pair
                                 where (pair ->> 'track_number')::int <= 4), observed_at = %s
            where library_id = %s and album_key = %s""",
                           (datetime.now(timezone.utc), library_id, solenium["album_key"]))
        connection.execute("""update ops.metadata_enrichment_jobs set state = 'needs_review'
            where library_id = %s and state in ('queued', 'leased', 'retry_wait')""", (library_id,))
        connection.commit()
        jobs = _jobs(connection, library_id)
        for _ in range(2):
            _drain(connection, MATCHING_ON)
            assert _family(connection, library_id, solenium["album_key"]) == {solenium["album_key"]: 19}
        assert _jobs(connection, library_id) == jobs, "no matching started again"


def _as_the_relation_pass_reads(connection, library_id, album_ids, config=OFF):
    """Decide and store the albums' separation from the relation pass's own read (its JSON facts column)."""
    from music_app.services.album_separation_postgres import matching_parameters, store_album_separation_parts
    from music_app.services.scoped_relation_projection import separation_tracks_select

    rows = connection.execute(
        f"select {separation_tracks_select('%(album_ids)s::bigint[]', whole_journal=False)} as tracks",
        {"library_id": library_id, "album_ids": album_ids, **matching_parameters(config)}).fetchone()["tracks"]
    return store_album_separation_parts(connection, library_id, rows)


def test_a_join_the_drain_recorded_holds_through_the_relation_passs_read_of_fractional_lengths(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    key = solenium["album_key"]
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_tracks set duration_seconds = 180.5 + id %% 7"
                           " where album_id = %s", (solenium["id"],))
        connection.commit()
        _drain(connection)
        family = _family(connection, library_id, key)
        _musicbrainz_release(connection, library_id, family)
        connection.commit()
        _drain(connection)
        assert _family(connection, library_id, key) == {key: 19}
        # The whole album's rematch pairs only its first folder: only the record holds it.
        connection.execute("""update library.local_album_musicbrainz_releases
            set track_pairing = (select jsonb_agg(pair) from jsonb_array_elements(track_pairing) pair
                                 where (pair ->> 'track_number')::int <= 4)
            where library_id = %s and album_key = %s""", (library_id, key))
        connection.execute("delete from library.local_album_musicbrainz_releases where library_id = %s"
                           " and album_key <> %s and split_part(album_key, '::part::', 1) = %s", (library_id, key, key))
        assert _as_the_relation_pass_reads(connection, library_id, [solenium["id"]]) == ()
        assert _family(connection, library_id, key) == {key: 19}
        assert connection.execute("select count(*) as n from library.album_separation_joins where library_id = %s"
                                  " and album_key = %s", (library_id, key)).fetchone()["n"] == 1
        connection.rollback()


def test_a_job_that_ends_while_a_batch_decides_its_family_waiting_wakes_it(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection, isolatedPostgres._connect(setup_url) as writer:
        _job(connection, library_id, solenium["id"], "queued")
        connection.commit()

        def decide_then_the_job_ends(*arguments):
            decided = separation.albums_to_write(*arguments)
            writer.execute("update ops.metadata_enrichment_jobs set state = 'exhausted'"
                           " where library_id = %s and state = 'queued'", (library_id,))
            writer.commit()
            return decided

        while separation.drain_batch(connection, MATCHING_ON, limit=500, look=decide_then_the_job_ends,
                                     publish=lambda _c, **_values: None) is not None:
            if solenium["id"] in _due(connection, library_id) | _due(connection, library_id, waiting=True):
                break
        assert solenium["id"] in _due(connection, library_id), "due again, not parked as waiting"
        _drain(connection, MATCHING_ON)
        assert sorted(_family(connection, library_id, solenium["album_key"]).values()) == [9, 10]


def test_a_family_waiting_on_a_siblings_own_job_wakes_when_that_job_ends(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    key = solenium["album_key"]
    with isolatedPostgres._connect(setup_url) as connection:
        _drain(connection)
        (part_key,) = set(_family(connection, library_id, key)) - {key}
        connection.execute("update library.local_albums set artist_id = null where library_id = %s"
                           " and split_part(album_key, '::part::', 1) = %s", (library_id, key))
        part_id = connection.execute("select id from library.local_albums where library_id = %s and album_key = %s",
                                     (library_id, part_key)).fetchone()["id"]
        now = datetime.now(timezone.utc)
        connection.execute("""insert into ops.metadata_enrichment_jobs
            (library_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
            values (%s, %s, 'album', 'musicbrainz_album_releases', 'test', 'queued', %s, %s, %s)""",
                           (library_id, part_id, now, now, now))
        connection.execute("delete from library.album_separation_due where library_id = %s", (library_id,))
        connection.execute("select library.queue_album_separation(array[%s]::bigint[], array[%s]::bigint[])",
                           (library_id, solenium["id"]))
        connection.commit()
        _drain(connection, MATCHING_ON)
        assert _due(connection, library_id, waiting=True) == {solenium["id"]}, "only the base was queued"
        connection.execute("update ops.metadata_enrichment_jobs set state = 'succeeded' where library_id = %s"
                           " and local_album_id = %s", (library_id, part_id))
        connection.commit()
        assert solenium["id"] in _due(connection, library_id), "the sibling's job ended: the family is due"


def test_nothing_of_an_album_that_is_gone_stays_in_the_queue(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    # The artist's job is awaited by both of the artist's albums that lie in two folders.
    present = {solenium["id"], albums["Interleaved"]["id"]}
    gone, also_gone = 900_000_001, 900_000_002  # ids no album has: a removed album's marks have no foreign key
    mark = ("insert into library.album_separation_due (library_id, album_id, marked_xid, waiting)"
            " values (%s, %s, %s::xid8, %s)")
    with isolatedPostgres._connect(setup_url) as connection:
        _job(connection, library_id, solenium["id"], "queued")
        connection.commit()
        _drain(connection, MATCHING_ON)
        for album_id, xid, waiting in ((gone, "3", True), (gone, "4", False), (also_gone, "3", True)):
            connection.execute(mark, (library_id, album_id, xid, waiting))
        connection.commit()
        # The write that removes an album marks it once more, and takes its earlier marks along.
        connection.execute("select library.queue_album_separation(array[%s]::bigint[], array[%s]::bigint[])",
                           (library_id, gone))
        separation.drop_marks_of_gone_albums(connection)
        connection.commit()
        assert _due(connection, library_id) == set()
        assert _due(connection, library_id, waiting=True) == present | {also_gone}
        # A pass finds the waiting mark of an album a scan removed; the present albums go on waiting.
        separation.wake_for_switched_off_sources(connection, MATCHING_ON)
        assert _due(connection, library_id, waiting=True) == present


def test_a_switched_off_source_or_a_changed_artist_match_wakes_waiting_families(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        _job(connection, library_id, solenium["id"], "queued")
        connection.commit()
        _drain(connection, MATCHING_ON)
        separation.wake_for_switched_off_sources(connection, MATCHING_ON)
        assert solenium["id"] in _due(connection, library_id, waiting=True)
        separation.wake_for_switched_off_sources(connection, OFF)
        assert solenium["id"] in _due(connection, library_id), "MusicBrainz switched off: due again"

        _drain(connection, MATCHING_ON)
        assert solenium["id"] in _due(connection, library_id, waiting=True)
        artist_id = connection.execute("select artist_id from library.local_albums where id = %s",
                                       (solenium["id"],)).fetchone()["artist_id"]
        connection.execute("""insert into library.local_artist_musicbrainz_matches
            (library_id, local_artist_id, state, decision_source, evidence_summary)
            values (%s, %s, 'not_found', 'automatic', 'x')""", (library_id, artist_id))
        connection.commit()
        assert solenium["id"] in _due(connection, library_id), "the artist's match changed: due again"


def test_an_old_ended_job_never_answers_for_an_album_scanned_after_it_and_a_later_one_does(library):  # noqa: F811
    """An artist MusicBrainz compares, whose job ended yesterday: a new album waits for its own matching. A job
    that ended after the album was scanned, without a decision, is its answer: the folder rule decides."""
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        artist_id = connection.execute("select artist_id from library.local_albums where id = %s",
                                       (solenium["id"],)).fetchone()["artist_id"]
        connection.execute("""insert into library.local_artist_musicbrainz_matches
            (library_id, local_artist_id, state, decision_source, evidence_summary)
            values (%s, %s, 'not_found', 'automatic', 'x')""", (library_id, artist_id))
        for state in ("succeeded", "needs_review", "exhausted"):
            _job(connection, library_id, solenium["id"], state)
        connection.execute("""update ops.metadata_enrichment_jobs
            set completed_at = now() - interval '1 day', updated_at = now() - interval '1 day'
            where library_id = %s and local_artist_id = %s""", (library_id, artist_id))
        connection.commit()
        _drain(connection, MATCHING_ON)
        assert len(_family(connection, library_id, solenium["album_key"])) == 1, "not split before it was asked"
        assert solenium["id"] in _due(connection, library_id, waiting=True)

        connection.execute("""update ops.metadata_enrichment_jobs set completed_at = now() + interval '1 minute'
            where library_id = %s and local_artist_id = %s and state = 'succeeded'""", (library_id, artist_id))
        connection.execute("select library.queue_album_separation(array[%s]::bigint[], array[%s]::bigint[])",
                           (library_id, solenium["id"]))
        connection.commit()
        _drain(connection, MATCHING_ON)
        assert sorted(_family(connection, library_id, solenium["album_key"]).values()) == [9, 10]


def test_a_file_dated_in_the_future_never_keeps_its_album_waiting(library):  # noqa: F811
    """A file's modification time counts no later than when the scan saw it: a wrong clock or a copied file never
    makes an album newer than every job that ends after it."""
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        artist_id = connection.execute("select artist_id from library.local_albums where id = %s",
                                       (solenium["id"],)).fetchone()["artist_id"]
        connection.execute("""insert into library.local_artist_musicbrainz_matches
            (library_id, local_artist_id, state, decision_source, evidence_summary)
            values (%s, %s, 'not_found', 'automatic', 'x')""", (library_id, artist_id))
        connection.execute("""update library.local_track_files files set modified_at = now() + interval '10 years'
            from library.local_tracks tracks where tracks.id = files.track_id and tracks.album_id = %s""",
                           (solenium["id"],))
        _job(connection, library_id, solenium["id"], "succeeded")
        connection.execute("""update ops.metadata_enrichment_jobs set completed_at = now() + interval '1 minute'
            where library_id = %s and local_artist_id = %s""", (library_id, artist_id))
        connection.execute("select library.queue_album_separation(array[%s]::bigint[], array[%s]::bigint[])",
                           (library_id, solenium["id"]))
        connection.commit()
        _drain(connection, MATCHING_ON)
        assert sorted(_family(connection, library_id, solenium["album_key"]).values()) == [9, 10]


def test_the_queues_marks_are_read_once_however_old_its_statistics_are(library):  # noqa: F811
    """The server may have analyzed the queue while it held a mark or two: the planner then takes it for tiny. The
    write's read of its own marks joined the queue to itself and read it whole for every mark."""
    setup_url, library_id, _root_id, _albums = library
    read = {}
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.album_separation_due")
        connection.execute("insert into library.album_separation_due (library_id, album_id) values (%s, 1000000)", (library_id,))
        connection.execute("analyze library.album_separation_due")
    for marks in (200, 800):
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute("delete from library.album_separation_due")
            connection.execute("""insert into library.album_separation_due (library_id, album_id)
                select %s, 1000000 + number from generate_series(1, %s) number""", (library_id, marks))

            def rows():
                return connection.execute("""select coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0) as read
                    from pg_stat_xact_user_tables where relname = 'album_separation_due'""").fetchone()["read"]

            for what, statement, parameters in (
                    ("the write's own", separation._own_families_sql(),
                     {"limit": 1001, **matching_parameters(OFF)}),
                    ("of albums that are gone", separation._DROP_GONE_SQL, {}),
                    ("a batch of the pass", separation._TAKE_SQL, {"library_id": library_id, "limit": 500})):
                before = rows()
                with connection.transaction(force_rollback=True):
                    connection.execute(statement, parameters)
                    read[what, marks] = rows() - before
            connection.rollback()
    print(read)
    for what in {what for what, _marks in read}:
        assert read[what, 800] <= 5 * 800, (what, read)
