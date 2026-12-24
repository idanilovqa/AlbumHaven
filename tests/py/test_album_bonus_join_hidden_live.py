"""While a bonus-only join is applied, the bonus album keeps its row (so Undo gives back the same album) but holds no
song, and that row shows nowhere: not in the gallery, its artist's counts or search, Problematic Files or the Edits
Queue, and the matcher and the Discogs lookup do not take it as an album to match. An old link to it opens the main
album. Its main album removed, the empty row goes too. A rating given to the joined album stays on the main album
through Undo, and the bonus album gets back its own. All on isolated PostgreSQL, through real scans."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from psycopg.types.json import Jsonb

from tests.e2e.support import isolatedPostgres
from tests.py.test_album_bonus_join_apply_live import _logged, _on, _rate, _rating, _songs
from tests.py.test_album_bonus_join_scan_live import _albums, _entries, _gallery, _join
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from music_app.services.album_bonus_joins import songs_signature
from music_app.services.album_separation_drain import drain


def _connect(fixture):
    return lambda _url: isolatedPostgres._connect(fixture.runtime_url)


def _undo_join(fixture, library_id):
    from music_app.services.musicbrainz_history_undo import HistoryUndo

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        (joined,) = _logged(connection, library_id, "album_bonus_join")
    undo = HistoryUndo(fixture.config, connect=isolatedPostgres._connect)
    assert asyncio.run(undo.undo(joined["undo_ref"], actor_account_id=None)) == {"undone": True}


def _decide(connection, library_id, album, count):
    """A MusicBrainz release decision for the album whose song titles differ from the files' (so the Edits Queue
    has corrections for it)."""
    group, release, now = uuid4(), uuid4(), datetime.now(timezone.utc)
    connection.execute("insert into integration.musicbrainz_release_groups (mbid,title,refreshed_at) values(%s,%s,%s)",
                       (group, "Solenium Extras", now))
    media = [{"position": 1, "tracks": [{"position": n, "title": f"Extra Track {n}", "length": 1000 * (200 + n)}
                                        for n in range(1, count + 1)]}]
    connection.execute("insert into integration.musicbrainz_releases (mbid,release_group_mbid,title,media,refreshed_at)"
                       " values(%s,%s,%s,%s,%s)", (release, group, "Solenium Extras", Jsonb(media), now))
    pairing = [{"local_track_id": track_id, "disc_position": 1, "track_position": n}
               for n, track_id in enumerate(album["track_ids"], start=1)]
    connection.execute("""insert into library.local_album_musicbrainz_releases
        (library_id,album_key,state,release_group_mbid,release_mbid,matcher_version,observed_at,match_quality,
         track_pairing)
        values(%s,%s,'release',%s,%s,1,%s,'exact',%s)""",
                       (library_id, album["album_key"], group, release, now, Jsonb(pairing)))


def _correction_rows(connection, library_id, album):
    return connection.execute(
        "select count(*) as count from library.local_album_musicbrainz_correction_rows"
        " where library_id = %s and album_key = %s", (library_id, album["album_key"])).fetchone()["count"]


def test_live_a_joined_bonus_album_shows_nowhere_and_an_old_link_opens_the_main_album(
        watcher_repair_inventory, monkeypatch):
    from music_app.services import library_browse_postgres as browse
    from music_app.services import problematic_index
    from music_app.services.album_identity_lineage_postgres import AlbumIdentityLineageRepository

    fixture = watcher_repair_inventory
    _main_entries, _bonus_entries, library_id, main, bonus = _join(fixture)
    monkeypatch.setenv("ALBUM_HAVEN_PROBLEMATIC_INDEX_ENABLED", "1")
    monkeypatch.setattr(problematic_index, "queue_maintenance", lambda _repository: None)
    problematic_index.refresh(browse.PostgresLibraryBrowseRepository(fixture.config))

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _on(connection, bonus["track_ids"]) == {main["album_key"]}
        # The gallery, the artist page and all artists, and search all read the gallery projection.
        assert _gallery(connection, library_id, main["album_key"], bonus["album_key"]) == {main["album_key"]}
        assert connection.execute(
            "select count(*) as count from library.gallery_membership_entries where library_id = %s"
            " and album_key = %s", (library_id, bonus["album_key"])).fetchone()["count"] == 0
        artist_counts = {row["album_count"] for row in connection.execute(
            "select count(distinct album_key) as album_count from library.gallery_membership_entries"
            " where library_id = %s and album_key = any(%s) group by scope_key, artist_id",
            (library_id, [main["album_key"], bonus["album_key"]])).fetchall()}
        assert artist_counts == {1}, "its artist counts one album"
        # Problematic Files, Loose Tracks and duplicate cards are items of the Problematic Files index.
        assert connection.execute(
            "select count(*) as count from library.problematic_index_items where library_id = %s"
            " and (album_id = %s or item::text like %s)",
            (library_id, bonus["id"], f'%{bonus["album_key"]}%')).fetchone()["count"] == 0

    lineage = AlbumIdentityLineageRepository(fixture.config, connect=_connect(fixture))
    resolved = lineage.resolve(album_id=bonus["id"], album_key=bonus["album_key"])
    assert resolved["status"] == "resolved" and resolved["album"]["album_id"] == main["id"], resolved

    _undo_join(fixture, library_id)
    resolved = lineage.resolve(album_id=bonus["id"], album_key=bonus["album_key"])
    assert resolved["status"] == "current" and resolved["album"]["album_id"] == bonus["id"], resolved


def test_live_a_joined_bonus_album_is_not_matched_and_its_corrections_wait_for_undo(watcher_repair_inventory):
    from music_app.services.musicbrainz_album_discogs_lookup_postgres import AlbumDiscogsLookupPostgresRepository
    from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository
    from music_app.services.musicbrainz_release_identity_postgres import MusicBrainzReleaseIdentityPostgresRepository

    fixture = watcher_repair_inventory
    corrections = MusicBrainzCorrectionsPostgresRepository(fixture.config, connect=_connect(fixture))
    _main_entries, _bonus_entries, library_id, main, bonus = _join(fixture)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        _decide(connection, library_id, bonus, len(bonus["track_ids"]))
        artist_id = connection.execute("select artist_id from library.local_albums where id = %s",
                                       (bonus["id"],)).fetchone()["artist_id"]
        connection.commit()

    corrections.refresh(album_ids=[bonus["id"]])
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _correction_rows(connection, library_id, bonus) == 0, "an album without songs has none to correct"

    now = datetime.now(timezone.utc)
    for repository, load in (
            (MusicBrainzReleaseIdentityPostgresRepository(fixture.config, connect=_connect(fixture)),
             lambda repository, job: [album["id"] for context in repository.load_context(
                 job_id=job["id"], worker_id="w") for album in context["albums"]]),
            (AlbumDiscogsLookupPostgresRepository(fixture.config, connect=_connect(fixture)),
             lambda repository, job: [album["id"] for album in repository.load_albums(
                 job_id=job["id"], worker_id="w", limit=20, observed_at=now)])):
        assert repository.enqueue(reason="test", local_artist_id=artist_id, observed_at=now) == 1
        job = repository.claim_due_job(worker_id="w", now=now, lease_duration=timedelta(minutes=10))
        assert bonus["id"] not in load(repository, job), type(repository).__name__

    _undo_join(fixture, library_id)
    corrections.refresh(album_ids=[bonus["id"]])
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _correction_rows(connection, library_id, bonus) > 0, "back on its album, its corrections come back"


def test_live_a_bonus_album_whose_main_album_is_deleted_leaves_no_empty_row(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    main_entries, bonus_entries, library_id, main, bonus = _join(fixture)
    loaded, _last_scan, _relations, _built_at, error = fixture.adapter.load_snapshot("watcher-repair")
    assert error is None
    gone = {entry["path"] for entry in (*main_entries, *bonus_entries)}
    fixture.adapter.save_snapshot({path: entry for path, entry in loaded.items() if path not in gone},
                                  "watcher-repair", 3.0, observed_library_root_ids={root["id"] for root in fixture.roots})
    drain(fixture.config, connect=isolatedPostgres._connect)

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _gallery(connection, library_id, main["album_key"], bonus["album_key"]) == set()
        left = _albums(connection, "Solenium", "Solenium Extras")
        assert "Solenium Extras" not in left or "Solenium" in left, "the bonus row never outlives its main album"
        # The main album's row removed with its songs (as the removal of an album whose files are gone does).
        connection.execute("delete from library.local_tracks where album_id = %s", (main["id"],))
        connection.execute("delete from library.local_albums where id = %s", (main["id"],))
        connection.commit()
    drain(fixture.config, connect=isolatedPostgres._connect)

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _albums(connection, "Solenium", "Solenium Extras") == {}, "no ghost of the bonus album"


def test_live_a_rating_given_to_the_joined_album_stays_on_the_main_album_through_undo(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    _main_entries, _bonus_entries, library_id, main, bonus = _join(fixture)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        _rate(connection, library_id, main, 9)
        connection.commit()

    _undo_join(fixture, library_id)

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _on(connection, bonus["track_ids"]) == {bonus["album_key"]}
        assert _rating(connection, library_id, main) == 9, "the joined album's new rating stays"
        assert _rating(connection, library_id, bonus) is None, "the bonus album held none of its own"


def test_live_the_bonus_album_gets_back_its_own_rating_and_the_main_album_keeps_its_new_one(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    main_entries, bonus_entries = _entries(fixture, "Solenium", 3), _entries(fixture, "Solenium Extras", 2)
    fixture.seed(*main_entries, *bonus_entries)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        albums = _albums(connection, "Solenium", "Solenium Extras")
        main, bonus = albums["Solenium"], albums["Solenium Extras"]
        library_id = main["library_id"]
        _rate(connection, library_id, bonus, 8)
        connection.execute("""insert into library.album_bonus_joins (library_id, bonus_album_key, state,
              main_album_key, release_mbid, bonus_track_ids, bonus_signature, main_signature)
            values (%s, %s, 'joined', %s, gen_random_uuid(), %s, %s, %s)""",
            (library_id, bonus["album_key"], main["album_key"], bonus["track_ids"],
             songs_signature(_songs(connection, bonus["track_ids"])),
             songs_signature(_songs(connection, main["track_ids"]))))
        connection.commit()
    drain(fixture.config, connect=isolatedPostgres._connect)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _rating(connection, library_id, main) == 8, "carried to the main album"
        _rate(connection, library_id, main, 9)
        connection.commit()

    _undo_join(fixture, library_id)

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _rating(connection, library_id, main) == 9, "rated again on the joined album: it stays"
        assert _rating(connection, library_id, bonus) == 8, "the bonus album's own"
