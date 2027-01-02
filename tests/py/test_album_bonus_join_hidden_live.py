"""While a bonus-only join is applied, the bonus album keeps its row (so Undo gives back the same album) but holds no
song, and that row shows nowhere: not in the gallery, its artist's counts (a split name's albums per MusicBrainz
artist included) or search, Problematic Files (also when it holds a label of its own) or the Edits Queue, and the
matcher and the Discogs lookup do not take it as an album to match. An old link to it opens the main album, and a
listen of a bonus song counts for the main album. Its main album's row removed, the empty row goes too. A rating
given to the joined album stays on the main album through Undo, and the bonus album gets back its own. All on
isolated PostgreSQL, through real scans."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from psycopg.types.json import Jsonb

from tests.e2e.support import isolatedPostgres
from tests.py.test_album_bonus_join_apply_live import _logged, _on, _rate, _rating, _songs
from tests.py.test_album_bonus_join_scan_live import _albums, _entries, _gallery, _join
from tests.py.test_isolated_postgres_live import (  # noqa: F401 (live fixture)
    _finish_live_reconciliation,
    watcher_repair_inventory,
)
from tests.py.live_route_scans import settle_background_writes
from music_app.services import gallery_membership_catch_up
from music_app.services.album_bonus_joins import songs_signature
from music_app.services.album_separation_drain import drain


def _connect(fixture):
    return lambda _url: isolatedPostgres._connect(fixture.runtime_url)


def _undo_join(fixture, library_id, event_type="album_bonus_join"):
    from music_app.services.musicbrainz_history_undo import HistoryUndo

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        (joined,) = _logged(connection, library_id, event_type)
    undo = HistoryUndo(fixture.config, connect=isolatedPostgres._connect)
    assert asyncio.run(undo.undo(joined["undo_ref"], actor_account_id=None)) == {"undone": True}
    # What the Undo queued ends here, never in a later test.
    settle_background_writes()
    gallery_membership_catch_up.wait_for_background_work()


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
    pairing = [{"local_track_id": song["id"], "disc_number": song["disc_number"] or 1,
                "track_number": song["track_number"], "release_disc": 1, "release_position": n}
               for n, song in enumerate(_songs(connection, album["track_ids"]), start=1)]
    connection.execute("""insert into library.local_album_musicbrainz_releases
        (library_id,album_key,state,release_group_mbid,release_mbid,matcher_version,observed_at,match_quality,
         track_pairing)
        values(%s,%s,'release',%s,%s,1,%s,'order_exact',%s)""",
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
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        # A label of its own, which alone lists an album in Problematic Files, and the mark that reads it again.
        connection.execute("""insert into library.musicbrainz_contribution_flags
            (library_id, target_kind, album_key, source, reason)
            values (%s, 'album', %s, 'automatic', 'missing_from_musicbrainz')""", (library_id, bonus["album_key"]))
        connection.execute("""insert into library.problematic_index_dirty_albums (library_id, album_id)
            values (%s, %s) on conflict do nothing""", (library_id, bonus["id"]))
        connection.commit()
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
    # The card's own songs prove the album; without them a lineage that loops stays invalid.
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        paths = {row["private_path"] for row in connection.execute(
            "select private_path from library.local_track_files where track_id = any(%s)",
            (bonus["track_ids"],)).fetchall()}
    assert lineage.resolve(album_id=bonus["id"], album_key=bonus["album_key"])["status"] == "invalid"
    resolved = lineage.resolve(album_id=bonus["id"], album_key=bonus["album_key"], track_paths=paths)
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
        # A matched artist whose main album MusicBrainz lacks: both queues have that album to ask about.
        band = uuid4()
        connection.execute("insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at)"
                           " values (%s, 'Owner', now())", (band,))
        connection.execute("insert into library.local_artist_musicbrainz_matches (library_id, local_artist_id,"
                           " artist_mbid, state, decision_source, evidence_summary)"
                           " values (%s, %s, %s, 'matched', 'automatic', 'test')", (library_id, artist_id, band))
        connection.execute("insert into library.local_album_musicbrainz_releases (library_id, album_key, state,"
                           " diagnostic, matcher_version, observed_at)"
                           " values (%s, %s, 'unresolved', 'no_title_match', 1, now())", (library_id, main["album_key"]))
        connection.commit()

    corrections.refresh(album_ids=[bonus["id"]])
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _correction_rows(connection, library_id, bonus) == 0, "an album without songs has none to correct"

    now = datetime.now(timezone.utc)
    # The join's own move queued the artist's album comparison, so asking again adds none; the Discogs lookup is not.
    for repository, added, load in (
            (MusicBrainzReleaseIdentityPostgresRepository(fixture.config, connect=_connect(fixture)), 0,
             lambda repository, job: [album["id"] for context in repository.load_context(
                 job_id=job["id"], worker_id="w") for album in context["albums"]]),
            (AlbumDiscogsLookupPostgresRepository(fixture.config, connect=_connect(fixture)), 1,
             lambda repository, job: [album["id"] for album in repository.load_albums(
                 job_id=job["id"], worker_id="w", limit=20, observed_at=now)])):
        assert repository.enqueue(reason="test", local_artist_id=artist_id, observed_at=now) == added
        job = repository.claim_due_job(worker_id="w", now=now, lease_duration=timedelta(minutes=10))
        assert load(repository, job) == [main["id"]], type(repository).__name__

    _undo_join(fixture, library_id)
    corrections.refresh(album_ids=[bonus["id"]])
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _correction_rows(connection, library_id, bonus) > 0, "back on its album, its corrections come back"


def test_live_the_row_of_a_main_album_deleted_while_joined_queues_its_bonus_album_which_leaves_too(
        watcher_repair_inventory):
    """0484's trigger on a deleted album row, whichever writer deletes it (a removed library folder cascades to
    its albums): here by SQL, the trigger being what is under test. The pass then ends the join and retires the
    bonus album's empty row. (A main album whose files go missing ends its join before any removal:
    test_album_bonus_join_scan_live.)"""
    fixture = watcher_repair_inventory
    _main_entries, _bonus_entries, library_id, main, bonus = _join(fixture)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("delete from library.local_tracks where album_id = %s", (main["id"],))
        connection.execute("delete from library.local_albums where id = %s", (main["id"],))
        assert connection.execute(
            "select count(distinct album_id) as count from library.album_separation_due where library_id = %s and album_id = %s",
            (library_id, bonus["id"])).fetchone()["count"] == 1, "queued by the deletion"
        connection.commit()
    drain(fixture.config, connect=isolatedPostgres._connect)
    _finish_live_reconciliation(fixture.config)  # the deletion's own publication, which its writer queues

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _albums(connection, "Solenium", "Solenium Extras") == {}, "no ghost of the bonus album"
        assert _gallery(connection, library_id, main["album_key"], bonus["album_key"]) == set()
        stored = connection.execute("select state, reason, applied_at from library.album_bonus_joins"
                                    " where library_id = %s and bonus_album_key = %s",
                                    (library_id, bonus["album_key"])).fetchone()
        assert (stored["state"], stored["reason"], stored["applied_at"]) == ("apart", "album_changed", None)


def test_live_a_split_name_counts_the_joined_album_once_for_its_musicbrainz_artist(watcher_repair_inventory):
    """The artist header of a name whose albums belong to two MusicBrainz artists counts each one's albums: the
    emptied bonus album, which keeps its own identity row, is not one of them."""
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    from tests.py.test_isolated_postgres_live import _find_artist_projections

    fixture = watcher_repair_inventory
    _main_entries, _bonus_entries, library_id, main, bonus = _join(
        fixture, fixture.entry("Library/Farside/01.flac", album="Farside"),
        fixture.entry("Library/Open/01.flac", album="Open"))
    northern, southern = "00000000-0000-4000-8000-000000000b01", "00000000-0000-4000-8000-000000000b02"
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        farside = _albums(connection, "Farside")["Farside"]
        artist_id = connection.execute("select artist_id from library.local_albums where id = %s",
                                       (main["id"],)).fetchone()["artist_id"]
        for mbid, disambiguation in ((northern, "northern band"), (southern, "southern band")):
            connection.execute("insert into integration.musicbrainz_artists (mbid, canonical_name, disambiguation,"
                               " refreshed_at) values (%s, 'Twin Name', %s, now())", (mbid, disambiguation))
        for album, mbid in ((main, northern), (bonus, northern), (farside, southern)):
            connection.execute("insert into library.local_album_artist_identities (library_id, album_key, artist_mbid,"
                               " matcher_version) values (%s, %s, %s, 4)", (library_id, album["album_key"], mbid))
        connection.execute(
            "insert into library.local_artist_musicbrainz_matches (library_id, local_artist_id, state, decision_source,"
            " evidence_summary) values (%s, %s, 'per_album', 'automatic', 'Your albums belong to 2 MusicBrainz artists.')",
            (library_id, artist_id))
        connection.commit()

    payload = PostgresLibraryBrowseRepository(fixture.config).build_selected_artist_payload(
        query_params={"artist": "Owner"})

    identities = [projection["identities"] for projection in _find_artist_projections(payload)
                  if "identities" in projection]
    assert identities and all(
        {(item["artist_mbid"], item["album_count"]) for item in found} == {(northern, 1), (southern, 1)}
        for found in identities), identities


def test_live_a_listen_of_a_bonus_song_counts_for_the_album_it_is_on(watcher_repair_inventory):
    """Listens name songs: Recently played shows the main album while the join is applied, and the bonus album
    again after Undo."""
    from music_app.services.recent_albums import PostgresRecentAlbums

    fixture = watcher_repair_inventory
    _main_entries, _bonus_entries, library_id, main, bonus = _join(fixture)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        account_id = connection.execute("select account_id from app.bootstrap_owners"
                                        " where owner_key = 'local-bootstrap-owner'").fetchone()["account_id"]
        connection.execute("insert into integration.listen_history (library_id, account_id, track_id, track_key,"
                           " played_at) values (%s, %s, %s, 'bonus-song', now())",
                           (library_id, account_id, bonus["track_ids"][0]))
        connection.commit()
    recent = PostgresRecentAlbums(fixture.config, connect=_connect(fixture))

    assert [album["key"] for album in recent.load(account_id=account_id, library_id=library_id)] == [main["album_key"]]
    _undo_join(fixture, library_id)
    assert [album["key"] for album in recent.load(account_id=account_id, library_id=library_id)] == [bonus["album_key"]]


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


def _kept_without_songs(connection, library_id):
    return connection.execute("select count(*) as count from library.local_albums_without_songs"
                              " where library_id = %s", (library_id,)).fetchone()["count"]


def test_live_a_joined_bonus_album_is_not_listed_as_kept_without_songs_and_undo_shows_it_again(
        watcher_repair_inventory):
    """The bonus album's row stays by its own rule (album_bonus_joins): the list of albums kept without songs for
    a rename never holds it, so nothing hides it once Undo gave it back its songs."""
    fixture = watcher_repair_inventory
    _main_entries, _bonus_entries, library_id, main, bonus = _join(fixture)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _kept_without_songs(connection, library_id) == 0
        assert _gallery(connection, library_id, main["album_key"], bonus["album_key"]) == {main["album_key"]}

    _undo_join(fixture, library_id)

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _on(connection, bonus["track_ids"]) == {bonus["album_key"]}
        assert _kept_without_songs(connection, library_id) == 0
        assert _gallery(connection, library_id, main["album_key"], bonus["album_key"]) == {
            main["album_key"], bonus["album_key"]}
