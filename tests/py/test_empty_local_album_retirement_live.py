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


# Album research on one album: what the user chose or gave, and what was paid for.
_RELEASE = "00000000-0000-4000-8000-0000000000e1"
_RESEARCH = """
    insert into library.album_page_requests (library_id, album_key, url, state, message, requested_at, next_attempt_at)
      values (%(library_id)s, %(key)s, 'https://given.example/1', 'failed', 'It did not open.', now(), now());
    insert into library.web_release_pages (library_id, album_key, url, site, observed_at, chosen_at, added_by, added_at)
      values (%(library_id)s, %(key)s, 'https://shop.example/1', 'shop.example', now(), now(), 'chosen', now());
    insert into library.web_release_pages (library_id, album_key, url, site, observed_at, rejected_at)
      values (%(library_id)s, %(key)s, 'https://wrong.example/1', 'wrong.example', now(), now());
    insert into library.album_tag_sources (library_id, album_key, source, reference, chosen_at)
      values (%(library_id)s, %(key)s, 'web', 'https://shop.example/1', now());
    insert into library.web_facts (library_id, subject_kind, album_key, disc_number, track_number, field, value, role, url, site, read_at,
                                   confidence, provider, model)
      values (%(library_id)s, 'release', %(key)s, null, null, 'label', 'Tin Roof', null, 'https://shop.example/1', 'shop.example', now(), 'high',
              'claude', 'm'),
             (%(library_id)s, 'track', %(key)s, 1, 1, 'person', 'Ada Lind', 'composer', 'https://shop.example/1', 'shop.example', now(), 'high',
              'claude', 'm');
    insert into library.research_answers (library_id, subject_kind, album_key, evidence_signature, is_current, asked_state, round, verdict,
                                          reason, provider, model, answered_at)
      values (%(library_id)s, 'album', %(key)s, repeat('a', 32), true, 'unresolved', 2, 'not_sure', 'r', 'claude', 'm', now()),
             (%(library_id)s, 'album', %(key)s, repeat('b', 32), false, 'unresolved', 1, 'not_found', 'r', 'claude', 'm', now());
    insert into library.research_steps (library_id, album_key, asked_at, round, provider, url, opened)
      values (%(library_id)s, %(key)s, now(), 1, 'claude', 'https://shop.example/1', true);
    insert into library.album_page_copies (library_id, album_key, url, page_hash, answer, model, asked_at)
      values (%(library_id)s, %(key)s, 'https://shop.example/1', repeat('c', 64), '{}', 'm', now());
    insert into library.genre_gaps (library_id, album_key, lacks, asked_at) values (%(library_id)s, %(key)s, array['album'], now());
    insert into library.research_asked_tracks (track_id, genre_asked_at)
      select tracks.id, now() from library.local_albums albums join library.local_tracks tracks on tracks.album_id = albums.id
      where albums.library_id = %(library_id)s and albums.album_key = %(key)s
      on conflict (track_id) do update set genre_asked_at = excluded.genre_asked_at
"""
_RESEARCH_ROWS = {
    "request": "select album_key, url as value from library.album_page_requests",
    "page": "select album_key, url || case when chosen_at is not null then ' chosen' when rejected_at is not null then ' refused' else '' end"
            " as value from library.web_release_pages",
    "tag source": "select album_key, reference as value from library.album_tag_sources",
    "fact": "select album_key, value from library.web_facts",
    "answer": "select album_key, id || case when is_current then ' current' else '' end as value from library.research_answers",
    "step": "select album_key, url as value from library.research_steps",
    "copy": "select album_key, url as value from library.album_page_copies",
    "state": "select album_key, state as value from library.album_research_states",
    "genre": "select album_key, (asked_at is not null)::text as value from library.genre_gaps",
}


def _give_research(connection, library_id, album_key):
    for statement in _RESEARCH.split(";"):
        connection.execute(statement, {"library_id": library_id, "key": album_key})


def _research_of(connection, album_key):
    return {name: sorted(row["value"] for row in connection.execute(sql).fetchall() if row["album_key"] == album_key)
            for name, sql in _RESEARCH_ROWS.items()}


def _research(fixture, album_key, give=False):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        if give:
            library_id = connection.execute("select library_id from library.local_albums where album_key = %s", (album_key,)).fetchone()["library_id"]
            _give_research(connection, library_id, album_key)
        return _research_of(connection, album_key)


def test_live_move_carries_the_tag_source_the_given_page_and_every_paid_answer(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    source = _seed_edition_album(fixture)
    held = _research(fixture, source["album_key"], give=True)
    assert all(held.values()) and held["state"] == ["searched"], held

    fixture.seed(*_edition_entries(fixture, ""))

    _assert_moved_to_new_row(fixture, source, source_kept=False)
    assert _research(fixture, _successor_key(fixture, source)) == held


def test_live_an_album_joined_to_another_keeps_the_others_own_and_gives_no_song_another_song_s_facts(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    source = _seed_edition_album(fixture)
    first, second = _edition_entries(fixture, "")
    others = [{**fixture.entry(f"Owner/Silent Running/1{number}.flac", album="Silent Running"), "track_number": 10 + number, "edition": ""}
              for number in range(5)]
    fixture.seed(*_edition_entries(fixture, "Bonus EP"), *others)
    successor_key = _successor_key(fixture, source)
    held = _research(fixture, source["album_key"], give=True)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums where album_key = %s", (successor_key,)).fetchone()["library_id"]
        connection.execute("insert into library.web_release_pages (library_id, album_key, url, site, observed_at, chosen_at)"
                           " values (%s, %s, 'https://own.example/1', 'own.example', now(), now())", (library_id, successor_key))
        connection.execute("insert into library.album_research_states (library_id, album_key, state) values (%s, %s, 'waiting')"
                           " on conflict (library_id, album_key) do update set state = 'waiting'", (library_id, successor_key))

    fixture.seed(first, second, *others)

    assert source["id"] not in {album["id"] for album in _albums(fixture)}
    joined = _research(fixture, successor_key)
    assert joined["page"] == ["https://own.example/1 chosen", "https://shop.example/1", "https://wrong.example/1 refused"]
    assert joined["fact"] == ["Tin Roof"], "the other album's first song is no song of this fact"
    assert joined["state"] == ["waiting"] and joined["genre"] == [], "most of its files were never asked about"
    assert (joined["answer"], joined["tag source"], joined["request"]) == (held["answer"], held["tag source"], held["request"])


def test_live_an_album_whose_files_went_to_several_gives_each_part_what_is_true_of_it_and_loses_no_paid_answer(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    source = _seed_edition_album(fixture)
    held = _research(fixture, source["album_key"], give=True)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("insert into library.web_facts (library_id, subject_kind, album_key, field, value, url, site, read_at, confidence,"
                           " provider, model, basis) select library_id, 'release', album_key, 'genre', 'Dub', 'https://shop.example/1',"
                           " 'shop.example', now(), 'high', 'claude', 'm', 'stated' from library.local_albums where id = %s", (source["id"],))
    first, second = _edition_entries(fixture, "")

    fixture.seed(first, {**second, "edition": "Live"})

    parts = {album["edition"]: _research(fixture, album["album_key"]) for album in _albums(fixture)}
    assert source["id"] not in {album["id"] for album in _albums(fixture)} and set(parts) == {None, "Live"}
    (after, other) = sorted(parts.values(), key=lambda part: not part["answer"])
    # One part goes on with the history: every paid answer once, none of them said of the part.
    assert after["answer"] == sorted(answer.removesuffix(" current") for answer in held["answer"]) and other["answer"] == []
    assert (after["step"], other["step"]) == (held["step"], [])
    assert after["page"] == ["https://shop.example/1", "https://wrong.example/1 refused"] and other["page"] == ["https://wrong.example/1 refused"]
    # Asked before, and another question now: nothing asks about either by itself.
    assert after["state"] == other["state"] == ["changed"]
    assert after["copy"] == other["copy"] == held["copy"]
    # A song's fact goes with the song, a genre to each part, the label to the one that goes on.
    assert {fact for part in parts.values() for fact in part["fact"]} == {"Ada Lind", "Dub", "Tin Roof"}
    assert "Ada Lind" in parts[None]["fact"] and "Ada Lind" not in parts["Live"]["fact"]
    assert "Dub" in after["fact"] and "Dub" in other["fact"] and "Tin Roof" in after["fact"] and "Tin Roof" not in other["fact"]
    # The given page and the chosen source are a release that no part is for certain.
    assert not any(part[kind] for part in parts.values() for kind in ("request", "tag source"))


def test_live_split_move_retires_a_disc_rated_emptied_album(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    source = _seed_edition_album(fixture)
    _rate_disc(fixture, source["album_key"], "bonus disc", 6, "explicit_import")
    first, second = _edition_entries(fixture, "")

    fixture.seed(first, {**second, "edition": "Live"})

    assert source["id"] not in {album["id"] for album in _albums(fixture)}
    assert _disc_ratings(fixture) == [], "no single successor to carry it to"


def test_live_a_successor_s_own_rating_wins_and_the_emptied_album_is_retired(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    source = _seed_edition_album(fixture)
    first, second = _edition_entries(fixture, "")
    fixture.seed(*_edition_entries(fixture, "Bonus EP")[:1], second)
    successor_key = _successor_key(fixture, source)
    _rate(fixture, source["album_key"], 8, "explicit_import")
    _rate(fixture, successor_key, 3, "explicit_import")

    fixture.seed(first, second)

    assert source["id"] not in {album["id"] for album in _albums(fixture)}
    assert _ratings(fixture) == [(successor_key, 3, "explicit_import")]


def _dropped(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return [row["payload"]["message"] for row in connection.execute(
            "select payload from ops.log_history_events where payload ->> 'event_type' = 'album_rating_dropped'"
            " order by revision").fetchall()]


def test_live_a_rating_dropped_for_the_successor_s_own_is_written_to_log_history(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    source = _seed_edition_album(fixture)
    first, second = _edition_entries(fixture, "")
    fixture.seed(*_edition_entries(fixture, "Bonus EP")[:1], second)
    successor_key = _successor_key(fixture, source)
    _rate(fixture, source["album_key"], 8, "explicit_import")
    _rate(fixture, successor_key, 3, "explicit_import")

    fixture.seed(first, second)

    assert _dropped(fixture) == ["Rating 8 dropped: 3 stayed on the album its files joined."]


def test_live_a_rating_dropped_for_a_row_left_not_rated_is_written_to_log_history(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    source = _seed_edition_album(fixture)
    first, second = _edition_entries(fixture, "")
    fixture.seed(*_edition_entries(fixture, "Bonus EP")[:1], second)
    successor_key = _successor_key(fixture, source)
    _rate(fixture, source["album_key"], 8, "explicit_import")
    _rate(fixture, successor_key, None, "explicit_import")

    fixture.seed(first, second)

    assert _ratings(fixture) == [(successor_key, None, "explicit_import")]
    assert _dropped(fixture) == ["Rating 8 dropped: the album its files joined is marked not rated."]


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


def test_live_edit_tags_renaming_an_album_onto_another_retires_the_emptied_row(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    joined = _two_track_album(fixture, "Quiet Harbour", "Quiet Harbour")
    fixture.seed(*joined, *_two_track_album(fixture, "Lantern Field", "Lantern Field"))
    source_id = _album_id(fixture, "Quiet Harbour")

    _edit_album_tag(fixture, joined, "Lantern Field")

    albums = {album["id"]: album for album in _albums(fixture)}
    assert source_id not in albums, "the emptied row is retired in the save's transaction"
    assert [album["track_count"] for album in albums.values()] == [4]


def test_live_edit_tags_renaming_onto_another_retires_an_emptied_row_with_a_decision(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    joined = _two_track_album(fixture, "Quiet Harbour", "Quiet Harbour")
    fixture.seed(*joined, *_two_track_album(fixture, "Lantern Field", "Lantern Field"))
    source = next(album for album in _albums(fixture) if album["album_key"].endswith("::quiet harbour"))
    source_id = source["id"]
    _apply_state(fixture, source, _USER_STATE["manual_version"])

    _edit_album_tag(fixture, joined, "Lantern Field")

    assert source_id not in {album["id"] for album in _albums(fixture)}, "an empty row goes whatever it holds"
    assert _rows_keyed_by(fixture, source["album_key"]) == 0


def _choose_type(fixture, album_id, album_type):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("insert into library.local_album_type_choices (album_id, album_type, chosen_by, chosen_at)"
                           " select %s, %s, account_id, '2026-01-02T03:04:05Z' from app.bootstrap_owners"
                           " where owner_key = 'local-bootstrap-owner'", (album_id, album_type))


def _chosen_types(fixture):
    """Each chosen type with whether it still names its user and time, and what the album shows."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return [tuple(row.values()) for row in connection.execute(
            "select choices.album_id, choices.album_type, choices.chosen_by is not null"
            " and choices.chosen_at = '2026-01-02T03:04:05Z' as kept, types.album_type as shown, types.source"
            " from library.local_album_type_choices choices left join library.local_album_types types using (album_id)"
            " order by choices.album_id").fetchall()]


def _rename_outside_the_app(fixture, entries, album):
    """The files come back with another album tag: they move to a row of their own."""
    fixture.seed(*[{**entry, "album": album} for entry in entries])


_RENAMES = pytest.mark.parametrize("rename", [_edit_album_tag, _rename_outside_the_app])


@_RENAMES
def test_live_a_renamed_album_keeps_the_type_the_user_chose(watcher_repair_inventory, rename):
    fixture = watcher_repair_inventory
    renamed = _two_track_album(fixture, "Quiet Harbour", "Quiet Harbour")
    fixture.seed(*renamed)
    source_id = _album_id(fixture, "Quiet Harbour")
    _choose_type(fixture, source_id, "demo")

    rename(fixture, renamed, "Paper Harbour")

    assert [album["track_count"] for album in _albums(fixture)] == [2]
    assert _chosen_types(fixture) == [(_album_id(fixture, "Paper Harbour"), "demo", True, "demo", "user")]


def test_live_edit_tags_joining_an_album_takes_its_chosen_type_along_unless_the_other_has_one(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    first = _two_track_album(fixture, "Quiet Harbour", "Quiet Harbour")
    second = _two_track_album(fixture, "Copper Field", "Copper Field")
    fixture.seed(*first, *second, *_two_track_album(fixture, "Lantern Field", "Lantern Field"))
    successor_id = _album_id(fixture, "Lantern Field")
    _choose_type(fixture, _album_id(fixture, "Quiet Harbour"), "demo")
    _choose_type(fixture, _album_id(fixture, "Copper Field"), "live")

    _edit_album_tag(fixture, first, "Lantern Field")
    assert (successor_id, "demo", True, "demo", "user") in _chosen_types(fixture)

    _edit_album_tag(fixture, second, "Lantern Field")
    assert _chosen_types(fixture) == [(successor_id, "demo", True, "demo", "user")]


def test_live_a_joined_album_s_chosen_type_does_not_replace_the_type_a_source_gave_the_other(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    joined = _two_track_album(fixture, "Quiet Harbour", "Quiet Harbour")
    fixture.seed(*joined, *_two_track_album(fixture, "Lantern Field", "Lantern Field"))
    successor_id = _album_id(fixture, "Lantern Field")
    _choose_type(fixture, _album_id(fixture, "Quiet Harbour"), "demo")
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, primary_type, refreshed_at)"
                           " values ('00000000-0000-4000-8000-0000000000a6', 'Lantern Field', 'EP', now())")
        connection.execute("insert into library.local_album_musicbrainz_releases (library_id, album_key, state,"
                           " release_group_mbid, matcher_version, observed_at) select library_id, album_key,"
                           " 'release_group', '00000000-0000-4000-8000-0000000000a6', 4, now()"
                           " from library.local_albums where id = %s", (successor_id,))

    _edit_album_tag(fixture, joined, "Lantern Field")

    assert _chosen_types(fixture) == []
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert connection.execute("select album_type, source from library.local_album_types where album_id = %s",
                                  (successor_id,)).fetchone() == {"album_type": "ep", "source": "musicbrainz"}


def _place_in_a_subsection(fixture, album_id):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("insert into library.artist_section_layouts (library_id, local_artist_id, revision)"
                           " select library_id, artist_id, 1 from library.local_albums where id = %s", (album_id,))
        connection.execute("""
            with section as (
              insert into library.artist_subsections (library_id, local_artist_id, parent_section, name)
              select library_id, artist_id, 'demo', 'Tapes' from library.local_albums where id = %s
              returning library_id, local_artist_id, id)
            insert into library.artist_subsection_albums (library_id, local_artist_id, release_key, subsection_id)
            select library_id, local_artist_id, 'album:' || %s, id from section""", (album_id, album_id))


def _placed(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return {row["release_key"] for row in connection.execute(
            "select release_key from library.artist_subsection_albums").fetchall()}


@_RENAMES
def test_live_a_renamed_album_without_a_release_keeps_its_place_in_a_subsection(watcher_repair_inventory, rename):
    """Its place names its own row; that of an album with a release names the release."""
    fixture = watcher_repair_inventory
    renamed = _two_track_album(fixture, "Quiet Harbour", "Quiet Harbour")
    fixture.seed(*renamed)
    source_id = _album_id(fixture, "Quiet Harbour")
    _choose_type(fixture, source_id, "demo")
    _place_in_a_subsection(fixture, source_id)

    rename(fixture, renamed, "Paper Harbour")

    assert _placed(fixture) == {f"album:{_album_id(fixture, 'Paper Harbour')}"}


def test_live_each_part_of_a_split_album_keeps_its_chosen_type_and_its_place_in_a_subsection(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    first, second = _two_track_album(fixture, "Quiet Harbour", "Quiet Harbour")
    fixture.seed(first, second)
    source_id = _album_id(fixture, "Quiet Harbour")
    _choose_type(fixture, source_id, "demo")
    _place_in_a_subsection(fixture, source_id)

    fixture.seed({**first, "album": "Lantern Field"}, {**second, "album": "Paper Comet"})

    parts = [_album_id(fixture, title) for title in ("Lantern Field", "Paper Comet")]
    assert source_id not in {album["id"] for album in _albums(fixture)}
    assert _chosen_types(fixture) == [(part, "demo", True, "demo", "user") for part in sorted(parts)]
    assert _placed(fixture) == {f"album:{part}" for part in parts}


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


def test_live_retiring_an_album_deletes_its_cover_outcomes_and_notifications(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    joined = _two_track_album(fixture, "Quiet Harbour", "Quiet Harbour")
    fixture.seed(*joined, *_two_track_album(fixture, "Lantern Field", "Lantern Field"))
    source_id, kept_id = _album_id(fixture, "Quiet Harbour"), _album_id(fixture, "Lantern Field")
    _record_cover_outcomes(fixture, source_id, kept_id)
    _record_cover_notifications(fixture, source_id, kept_id)

    _edit_album_tag(fixture, joined, "Lantern Field")

    assert _cover_outcome_album_ids(fixture) == {kept_id}
    # The save moves the merged album's notification onto the album it joined, so none is left pointing at it.
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        album_keys = {row["album_key"] for row in connection.execute(
            "select album_key from ops.cover_lookup_tasks where task_key like 'lookup-%'")}
        kept_key = connection.execute(
            "select album_key from library.local_albums where id = %s", (kept_id,)).fetchone()["album_key"]
    assert album_keys == {kept_key}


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
