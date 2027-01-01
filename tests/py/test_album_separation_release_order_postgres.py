"""Stored album separation on real isolated PostgreSQL, in its order: a stored MusicBrainz release whose pairs
hold most of every folder's tracks, with no release track taken twice, keeps the family one album; then a
Discogs release when MusicBrainz names none; the folder rule only when neither says anything. The folder rule
reads the tracks' lengths."""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from psycopg.types.json import Jsonb

from music_app.services.album_separation_postgres import refresh_album_separation_parts
from tests.e2e.support import isolatedPostgres
from tests.py.test_album_separation_postgres import _family, library  # noqa: F401 - fixture


def _pairs(tracks, disc):
    return [{"disc_number": 1, "track_number": n, "release_disc": disc, "release_position": n,
             "length_delta_s": 0, "joined": None} for n in range(1, tracks + 1)]


def _musicbrainz_release(connection, library_id, decided, release=None):
    """One release of a disc per decided album ({album_key: tracks}), each album's decision pairing its tracks
    to its own disc. Returns the release."""
    group, release, now = uuid4(), release or uuid4(), datetime.now(timezone.utc)
    connection.execute("insert into integration.musicbrainz_release_groups (mbid,title,refreshed_at) values(%s,%s,%s)"
                       " on conflict do nothing", (group, "Solenium", now))
    media = [{"position": disc, "tracks": [{"position": n, "title": f"Song {n}"} for n in range(1, tracks + 1)]}
             for disc, tracks in enumerate(decided.values(), start=1)]
    connection.execute("""insert into integration.musicbrainz_releases (mbid,release_group_mbid,title,media,refreshed_at)
        values(%s,%s,%s,%s,%s) on conflict do nothing""", (release, group, "Solenium", Jsonb(media), now))
    for disc, (album_key, tracks) in enumerate(decided.items(), start=1):
        connection.execute("""insert into library.local_album_musicbrainz_releases
            (library_id,album_key,state,release_group_mbid,release_mbid,matcher_version,observed_at,
             match_quality,track_pairing,track_order_differs)
            values(%s,%s,'release',%s,%s,1,%s,'reordered',%s,true)""",
                           (library_id, album_key, group, release, now, Jsonb(_pairs(tracks, disc))))
    return release


def _discogs_release(connection, library_id, decided):
    release, now = int(uuid4().int % 10**12) + 1, datetime.now(timezone.utc)
    connection.execute("insert into integration.discogs_releases (id,title,tracks,refreshed_at) values(%s,%s,%s,%s)",
                       (release, "Solenium", Jsonb([{"position": f"{disc}-{n}", "title": f"Song {n}"}
                                                    for disc, tracks in enumerate(decided.values(), start=1)
                                                    for n in range(1, tracks + 1)]), now))
    for disc, (album_key, tracks) in enumerate(decided.items(), start=1):
        connection.execute("""insert into library.local_album_discogs_lookups
            (library_id,album_key,state,discogs_release_id,searched_signature,observed_at,match_quality,track_pairing)
            values(%s,%s,'found',%s,'test',%s,'reordered',%s)""",
                           (library_id, album_key, release, now, Jsonb(_pairs(tracks, disc))))


def _split(connection, library_id, solenium):
    """The folder rule's split, as before any match: the base and its part, {album_key: tracks}."""
    refresh_album_separation_parts(connection, library_id, [solenium["id"]])
    family = _family(connection, library_id, solenium["album_key"])
    assert sorted(family.values()) == [9, 10]
    return family


def test_one_release_pairing_both_parts_joins_the_family_again(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        family = _split(connection, library_id, solenium)
        _musicbrainz_release(connection, library_id, family)
        assert refresh_album_separation_parts(connection, library_id, [solenium["id"]]) != ()
        assert _family(connection, library_id, solenium["album_key"]) == {solenium["album_key"]: 19}


def test_a_compilation_numbered_like_both_folders_does_not_join_them(library):  # noqa: F811
    """A 20-track release the unsplit album was matched to in order: both folders' track 1 would take its
    track 1, so the pairs cannot hold the folders apart and the folder rule separates them."""
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        _musicbrainz_release(connection, library_id, {solenium["album_key"]: 20})
        refresh_album_separation_parts(connection, library_id, [solenium["id"]])
        assert sorted(_family(connection, library_id, solenium["album_key"]).values()) == [9, 10]


def test_a_musicbrainz_release_pairing_one_part_leaves_it_to_the_folder_rule_even_with_a_joining_discogs_one(library):  # noqa: F811,E501
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        family = _split(connection, library_id, solenium)
        base = {solenium["album_key"]: family[solenium["album_key"]]}
        _musicbrainz_release(connection, library_id, base)
        _discogs_release(connection, library_id, family)
        refresh_album_separation_parts(connection, library_id, [solenium["id"]])
        assert sorted(_family(connection, library_id, solenium["album_key"]).values()) == [9, 10]


def test_a_discogs_release_pairing_both_parts_joins_them_when_musicbrainz_names_none(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        family = _split(connection, library_id, solenium)
        _discogs_release(connection, library_id, family)
        refresh_album_separation_parts(connection, library_id, [solenium["id"]])
        assert _family(connection, library_id, solenium["album_key"]) == {solenium["album_key"]: 19}


def test_equal_lengths_at_every_shared_position_keep_the_folders_one_album(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("""update library.local_tracks set duration_seconds = 180 + track_number
            where album_id = %s""", (solenium["id"],))
        assert refresh_album_separation_parts(connection, library_id, [solenium["id"]]) == ()
        assert _family(connection, library_id, solenium["album_key"]) == {solenium["album_key"]: 19}


def _job(connection, library_id, album_id, state, kind="musicbrainz_album_releases"):
    artist_id = connection.execute("select artist_id from library.local_albums where id = %s",
                                   (album_id,)).fetchone()["artist_id"]
    now = datetime.now(timezone.utc)
    connection.execute("""insert into ops.metadata_enrichment_jobs
        (library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
        values (%s, %s, 'artist', %s, 'test', %s, %s, %s, %s)""",
                       (library_id, artist_id, kind, state, now, now, now))


def _jobs(connection, library_id):
    return connection.execute("select count(*) as jobs from ops.metadata_enrichment_jobs where library_id = %s",
                              (library_id,)).fetchone()["jobs"]


MATCHING_ON = {"MUSICBRAINZ_ENRICHMENT_ENABLED": True, "DISCOGS_CONSUMER_KEY": "k", "DISCOGS_CONSUMER_SECRET": "s"}


def test_the_folder_rule_waits_while_a_source_is_working_on_the_album_retry_included(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    for state, kind in (("queued", "musicbrainz_album_releases"), ("retry_wait", "album_discogs_lookup")):
        with isolatedPostgres._connect(setup_url) as connection:
            _job(connection, library_id, solenium["id"], state, kind)
            assert refresh_album_separation_parts(connection, library_id, [solenium["id"]], MATCHING_ON) == ()
            assert _family(connection, library_id, solenium["album_key"]) == {solenium["album_key"]: 19}
            connection.rollback()


def test_a_switched_off_source_or_an_ended_job_never_answers_so_the_folder_rule_decides(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        _job(connection, library_id, solenium["id"], "queued", "album_discogs_lookup")
        refresh_album_separation_parts(connection, library_id, [solenium["id"]], {"MUSICBRAINZ_ENRICHMENT_ENABLED": True})
        assert sorted(_family(connection, library_id, solenium["album_key"]).values()) == [9, 10]
        connection.rollback()
    with isolatedPostgres._connect(setup_url) as connection:
        _job(connection, library_id, solenium["id"], "exhausted")
        refresh_album_separation_parts(connection, library_id, [solenium["id"]], MATCHING_ON)
        assert sorted(_family(connection, library_id, solenium["album_key"]).values()) == [9, 10]


def test_match_split_part_matched_then_two_publications_change_nothing_and_queue_no_matching(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        family = _split(connection, library_id, solenium)
        for album_key, tracks in family.items():
            _musicbrainz_release(connection, library_id, {album_key: tracks})  # each part its own release
        jobs = _jobs(connection, library_id)
        for _ in range(2):
            assert refresh_album_separation_parts(connection, library_id, [solenium["id"]], MATCHING_ON) == ()
        assert _family(connection, library_id, solenium["album_key"]) == family
        assert _jobs(connection, library_id) == jobs


def test_a_rejoin_queues_one_rematch_and_waits_on_it(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        family = _split(connection, library_id, solenium)
        _musicbrainz_release(connection, library_id, family)
        # An artist MusicBrainz compares: only such a family's join is matched again.
        connection.execute("""insert into library.local_artist_musicbrainz_matches
            (library_id, local_artist_id, state, decision_source, evidence_summary)
            select library_id, artist_id, 'not_found', 'automatic', 'test' from library.local_albums
            where id = %s""", (solenium["id"],))
        # The split's own match has ended: one queued job per artist would already cover the joined album.
        connection.execute("""update ops.metadata_enrichment_jobs set state = 'succeeded', completed_at = now()
            where library_id = %s and state = 'queued'""", (library_id,))
        jobs = _jobs(connection, library_id)
        refresh_album_separation_parts(connection, library_id, [solenium["id"]], MATCHING_ON)
        assert _family(connection, library_id, solenium["album_key"]) == {solenium["album_key"]: 19}
        assert _jobs(connection, library_id) == jobs + 1
        # The part's decision went with it; the base's names one folder, but the family waits on its match.
        assert refresh_album_separation_parts(connection, library_id, [solenium["id"]], MATCHING_ON) == ()
        assert _jobs(connection, library_id) == jobs + 1
