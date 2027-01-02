"""The separation pass applies a stored bonus-only join on real isolated PostgreSQL (album_bonus_join_apply): the
bonus songs move onto the main album in one change, no file moves, the empty bonus album's row is kept and one
Log History entry names the join for Undo; while user choices differ the join stays decided and not applied; a
join whose main album is gone ends, and an applied one puts its songs back; a join the user took apart puts
its songs back on their own album, the matcher's next decision does not join them again, and the pass never
overwrites it. The bonus album keeps its row, id and key throughout, and an album rating carried to a main album
that held none goes back with it unless it was changed since."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from music_app.services import album_separation_drain as separation
from music_app.services.album_bonus_join_apply import apply_bonus_joins
from music_app.services.album_bonus_joins import songs_signature
from tests.e2e.support import isolatedPostgres

OFF = {"MUSICBRAINZ_ENRICHMENT_ENABLED": False}


@pytest.fixture
def pair():
    if not os.environ.get(isolatedPostgres.SETUP_DATABASE_ENV):
        pytest.skip("Dedicated isolated Postgres URLs not configured.")
    setup_url, runtime_url = isolatedPostgres.resolve_isolated_database_urls()
    isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
    token = "bonus-join-" + uuid4().hex
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("""select libraries.id from app.bootstrap_owners owners
            join library.libraries libraries on libraries.owner_account_id=owners.account_id
            where owners.owner_key='local-bootstrap-owner' and libraries.name='Local Library'
              and libraries.library_kind='local'""").fetchone()["id"]
        root_id = connection.execute("""insert into library.library_roots (library_id,root_path,root_kind,is_active)
            values(%s,%s,'main_library',true) returning id""", (library_id, "/" + token)).fetchone()["id"]
        artist_id = connection.execute("""insert into library.local_artists (library_id,artist_key,name)
            values(%s,%s,'Vessel Choir') returning id""", (library_id, token)).fetchone()["id"]
        albums = {}
        for name, count in (("Solenium", 3), ("Solenium Extras", 2)):
            row = dict(connection.execute("""insert into library.local_albums (library_id,artist_id,album_key,title)
                values(%s,%s,%s,%s) returning id, album_key""",
                (library_id, artist_id, f"{token}::{name.casefold()}", name)).fetchone())
            row["track_ids"] = []
            for number in range(1, count + 1):
                track_id = connection.execute("""insert into library.local_tracks
                    (library_id,album_id,artist_id,track_key,title,disc_number,track_number,duration_seconds)
                    values(%s,%s,%s,%s,%s,1,%s,200) returning id""",
                    (library_id, row["id"], artist_id, f"{token}-{name}-{number}", f"{name} {number}",
                     number)).fetchone()["id"]
                connection.execute("""insert into library.local_track_files (track_id,library_root_id,private_path,metadata)
                    values(%s,%s,%s,%s)""", (track_id, root_id, f"/{token}/{name}/{number:02d}.flac",
                                             Jsonb({"scan_cache": {}})))
                row["track_ids"].append(track_id)
            albums[name] = row
        connection.commit()
    yield setup_url, library_id, albums["Solenium"], albums["Solenium Extras"]


def _songs(connection, track_ids):
    return [dict(row) for row in connection.execute(
        "select id, title, disc_number, track_number, duration_seconds from library.local_tracks"
        " where id = any(%s) order by id", (track_ids,)).fetchall()]


def _record(connection, library_id, main, bonus, **changes):
    values = {"state": "joined", "reason": None, "main_album_key": main["album_key"],
              "release_mbid": str(uuid4()), "main_signature": songs_signature(_songs(connection, main["track_ids"])),
              **changes}
    connection.execute("""insert into library.album_bonus_joins (library_id, bonus_album_key, state, reason,
          main_album_key, release_mbid, bonus_track_ids, bonus_signature, main_signature)
        values (%(library_id)s, %(bonus)s, %(state)s, %(reason)s, %(main_album_key)s, %(release_mbid)s, %(ids)s,
                %(bonus_signature)s, %(main_signature)s)""",
        {**values, "library_id": library_id, "bonus": bonus["album_key"], "ids": bonus["track_ids"],
         "bonus_signature": songs_signature(_songs(connection, bonus["track_ids"]))})


def _on(connection, track_ids):
    return {row["album_key"] for row in connection.execute(
        "select albums.album_key from library.local_tracks tracks join library.local_albums albums"
        " on albums.id = tracks.album_id where tracks.id = any(%s)", (track_ids,)).fetchall()}


def _album(connection, library_id, key):
    return connection.execute("select id, title from library.local_albums where library_id = %s and album_key = %s",
                              (library_id, key)).fetchone()


def _stored(connection, library_id, bonus):
    return connection.execute("select * from library.album_bonus_joins where library_id = %s and bonus_album_key = %s",
                              (library_id, bonus["album_key"])).fetchone()


def _logged(connection, library_id, event_type):
    return [row["payload"] for row in connection.execute(
        "select payload from ops.log_history_events where library_id = %s and payload ->> 'event_type' = %s",
        (library_id, event_type)).fetchall()]


def test_live_a_stored_join_moves_the_bonus_songs_onto_the_main_album_in_one_change(pair):
    setup_url, library_id, main, bonus = pair
    with isolatedPostgres._connect(setup_url) as connection:
        _record(connection, library_id, main, bonus)
        connection.commit()
        due = {row["album_id"] for row in connection.execute(
            "select album_id from library.album_separation_due where library_id = %s", (library_id,)).fetchall()}
        assert {main["id"], bonus["id"]} <= due, "the written decision queues both albums for the pass"

        changed = apply_bonus_joins(connection, library_id, [bonus["id"]])

        assert main["album_key"] in changed
        assert _on(connection, bonus["track_ids"]) == {main["album_key"]}
        assert _on(connection, main["track_ids"]) == {main["album_key"]}
        assert _album(connection, library_id, bonus["album_key"])["id"] == bonus["id"], "the bonus album row stays"
        assert _album(connection, library_id, main["album_key"])["title"] == "Solenium"
        stored = _stored(connection, library_id, bonus)
        assert stored["state"] == "joined"
        (entry,) = _logged(connection, library_id, "album_bonus_join")
        assert entry["album"] == "Solenium" and entry["count"] == 2
        assert entry["undo_ref"] == f"bonus_join:{stored['id']}"
        assert entry["file_names"] == ["01.flac", "02.flac"], "names only, never a folder"
        assert apply_bonus_joins(connection, library_id, [main["id"]]) == (), "applied once"
        connection.rollback()


def test_live_an_album_without_any_release_shows_its_joined_songs_as_their_bonus_disc(pair):
    """Neither album is matched: the files' own numbers joined them, and no MusicBrainz or Discogs row names the
    main album. Album Details still lists the bonus songs as a disc of their own."""
    from music_app.services import library_browse_postgres as browse

    setup_url, library_id, main, bonus = pair
    with isolatedPostgres._connect(setup_url) as connection:
        before, _links, _discs = browse._album_release_pages(connection, main["id"])
        assert before == []
        _record(connection, library_id, main, bonus, release_mbid=None)
        connection.execute("update library.album_bonus_joins set bonus_disc = 2 where library_id = %s"
                           " and bonus_album_key = %s", (library_id, bonus["album_key"]))
        apply_bonus_joins(connection, library_id, [bonus["id"]])

        placed, links, _discs = browse._album_release_pages(connection, main["id"])
        assert links == []
        assert [(item["path"][-7:], item["joined_position"], item["edition_disc"]) for item in placed] == [
            ("01.flac", 1, {"number": 2, "title": "Bonus Disc"}), ("02.flac", 2, {"number": 2, "title": "Bonus Disc"})]
        assert all("Solenium Extras" in item["path"] and item["joined_bonus"] for item in placed)
        connection.rollback()


def _release(connection, group, *titles):
    mbid = str(uuid4())
    connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                       " values (%s, 'Solenium', now()) on conflict (mbid) do nothing", (group,))
    connection.execute("""insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit, media,
          refreshed_at) values (%s, %s, 'Solenium', '[]', %s, now())""",
        (mbid, group, Jsonb([{"position": place, "title": title, "tracks": []} for place, title in enumerate(titles, 1)])))
    return mbid


def _decided(connection, library_id, album, group, release, disc, names):
    connection.execute("""insert into library.local_album_musicbrainz_releases (library_id, album_key, state,
          release_group_mbid, release_mbid, disc_position, disc_names, matcher_version, observed_at)
        values (%s, %s, 'release', %s, %s, %s, %s, 1, now())""",
        (library_id, album["album_key"], group, release, disc, Jsonb(names)))


def _headings(connection, main):
    from music_app.services import library_browse_postgres as browse

    placed, _links, discs = browse._album_release_pages(connection, main["id"])
    return {item["edition_disc"]["title"] for item in placed}, discs.get("main_discs")


def test_live_a_disc_joined_by_its_name_bears_its_title_on_the_release_both_albums_are_matched_to(pair):
    """Such a join names no edition. The disc's name comes from the bonus album's own release."""
    from music_app.services import musicbrainz_corrections_postgres as corrections

    setup_url, library_id, main, bonus = pair
    with isolatedPostgres._connect(setup_url) as connection:
        group = str(uuid4())
        release = _release(connection, group, None, "Origins of Tide")
        names = [{"position": 2, "name": "Origins of Tide"}]
        _decided(connection, library_id, main, group, release, 1, names)
        _decided(connection, library_id, bonus, group, release, 2, names)
        _record(connection, library_id, main, bonus, release_mbid=None)
        connection.execute("update library.album_bonus_joins set bonus_disc = 2 where library_id = %s"
                           " and bonus_album_key = %s", (library_id, bonus["album_key"]))
        apply_bonus_joins(connection, library_id, [bonus["id"]])

        assert _headings(connection, main) == ({"Origins of Tide"}, None), "the first disc has no name there"
        (joined,) = connection.execute(f"select {corrections._JOINED_DISCS_SQL} as joined from library.local_albums"
                                       " albums where albums.id = %s", (main["id"],)).fetchone()["joined"]
        assert (joined["disc_title"], joined["track_ids"]) == ("Origins of Tide", bonus["track_ids"])
        connection.rollback()


def test_live_a_join_s_edition_names_the_joined_disc_and_the_album_s_first_disc(pair):
    setup_url, library_id, main, bonus = pair
    with isolatedPostgres._connect(setup_url) as connection:
        group = str(uuid4())
        edition = _release(connection, group, "Ember", "Ash")
        _decided(connection, library_id, main, group, _release(connection, group, None), None, [])
        _record(connection, library_id, main, bonus, release_mbid=edition)
        connection.execute("update library.album_bonus_joins set bonus_disc = 2, bonus_places = %s where library_id = %s"
                           " and bonus_album_key = %s",
                           (Jsonb([{"track_id": track_id, "disc": 2, "position": place}
                                   for place, track_id in enumerate(bonus["track_ids"], 1)]), library_id, bonus["album_key"]))
        apply_bonus_joins(connection, library_id, [bonus["id"]])

        assert _headings(connection, main) == ({"Ash"}, {1: ["Ember"]})
        connection.rollback()


def test_live_a_listen_on_a_joined_disc_names_the_main_album(pair):
    """Now playing, the scrobble and the saved listen take their names from this one function, whether the listen
    names its song by its file (web, Android) or as a CUE sheet's track."""
    from contextlib import nullcontext

    from music_app.services.musicbrainz_correction_display import with_corrected_listen_names

    setup_url, library_id, main, bonus = pair
    with isolatedPostgres._connect(setup_url) as connection:
        def listened(album, tag, *, library=library_id):
            track_id = album["track_ids"][0]
            path = connection.execute("select private_path from library.local_track_files where track_id = %s",
                                      (track_id,)).fetchone()["private_path"]
            tags = {"title": "Song", "artist": "Owner", "album": tag, "album_artist": "Owner"}
            named = [with_corrected_listen_names({"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, {**tags, **song},
                                                 library_id=library, connect=lambda _url: nullcontext(connection))
                     for song in ({"path": path}, {"canonical_match": {"library_track_id": str(track_id)}})]
            assert all({**name, "album": tag}.items() >= tags.items() for name in named), "nothing else is renamed"
            return {name["album"] for name in named}

        _record(connection, library_id, main, bonus)
        assert listened(bonus, "Solenium Extras") == {"Solenium Extras"}, "a join not applied yet names nothing"
        apply_bonus_joins(connection, library_id, [bonus["id"]])
        assert listened(bonus, "Solenium Extras") == {"Solenium"}
        assert listened(main, "Solenium as tagged") == {"Solenium as tagged"}, "the album's own songs keep their tag"
        assert listened(bonus, "Solenium Extras", library=library_id + 1) == {"Solenium Extras"}
        connection.execute("update library.local_albums set corrected_title = 'Solénium' where id = %s", (main["id"],))
        assert listened(bonus, "Solenium Extras") == {"Solénium"}, "the title the app shows"

        _take_apart(connection, library_id, bonus)
        assert listened(bonus, "Solenium Extras") == {"Solenium Extras"}, "taken apart, the disc is an album again"
        connection.rollback()


def _account(connection):
    return connection.execute("select account_id from app.bootstrap_owners"
                              " where owner_key = 'local-bootstrap-owner'").fetchone()["account_id"]


def _rate(connection, library_id, album, rating):
    connection.execute("""insert into app.album_ratings (library_id, album_key, account_id, rating, provenance)
        values (%s, %s, %s, %s, 'user') on conflict (account_id, library_id, album_key)
        do update set rating = excluded.rating, updated_at = clock_timestamp()""",
        (library_id, album["album_key"], _account(connection), rating))


def _rating(connection, library_id, album):
    row = connection.execute("select rating from app.album_ratings where library_id = %s and album_key = %s",
                             (library_id, album["album_key"])).fetchone()
    return None if row is None else row["rating"]


def _take_apart(connection, library_id, bonus):
    connection.execute("update library.album_bonus_joins set state = 'apart', reason = 'user_apart'"
                       " where library_id = %s and bonus_album_key = %s", (library_id, bonus["album_key"]))
    return apply_bonus_joins(connection, library_id, [bonus["id"]])


def test_live_differing_ratings_keep_the_albums_apart(pair):
    setup_url, library_id, main, bonus = pair
    with isolatedPostgres._connect(setup_url) as connection:
        _rate(connection, library_id, main, 6)
        _rate(connection, library_id, bonus, 8)
        _record(connection, library_id, main, bonus)

        assert apply_bonus_joins(connection, library_id, [bonus["id"]]) == ()

        assert _on(connection, bonus["track_ids"]) == {bonus["album_key"]}
        stored = _stored(connection, library_id, bonus)
        assert (stored["state"], stored["applied_at"]) == ("joined", None), "decided, and not applied"

        # The differing rating gone, the pass applies the join the next time it sees the albums.
        connection.execute("delete from app.album_ratings where library_id = %s and album_key = %s",
                           (library_id, bonus["album_key"]))
        assert apply_bonus_joins(connection, library_id, [bonus["id"]]) != ()
        assert _on(connection, bonus["track_ids"]) == {main["album_key"]}
        connection.rollback()


def _cover(connection, album, path, *, chosen):
    """A cover marked the user's; ``chosen`` adds the record of its selection in the app."""
    fields = {"cover_selection_origin": "user", **({"cover_selection_provenance": "explicit"} if chosen else {})}
    connection.execute("update library.local_albums set cover_path = %s, metadata = metadata || %s where id = %s",
                       (path, Jsonb(fields), album["id"]))


def _cover_of(connection, album):
    return connection.execute("select cover_path from library.local_albums where id = %s",
                              (album["id"],)).fetchone()["cover_path"]


def _cover_state(connection, album):
    """The album's cover and what its row says of how it got it."""
    row = connection.execute(
        "select cover_path, metadata ->> 'cover_selection_origin' as origin,"
        " metadata ->> 'cover_selection_provenance' as provenance, metadata ? 'cover_before_join' as remembers"
        " from library.local_albums where id = %s", (album["id"],)).fetchone()
    return row["cover_path"], row["origin"], row["provenance"], row["remembers"]


MAIN_COVER, BONUS_COVER = "/covers/main.jpg", "/covers/bonus.jpg"


@pytest.mark.parametrize(("chosen_main", "chosen_bonus", "shown"), [
    (True, False, MAIN_COVER), (False, True, BONUS_COVER), (False, False, MAIN_COVER)],
    ids=["the main album's was chosen", "the bonus album's was chosen", "neither was chosen"])
def test_live_albums_with_differing_covers_join_and_show_the_one_chosen_in_the_app_else_the_main_album_s(
        pair, chosen_main, chosen_bonus, shown):
    setup_url, library_id, main, bonus = pair
    with isolatedPostgres._connect(setup_url) as connection:
        _cover(connection, main, MAIN_COVER, chosen=chosen_main)
        _cover(connection, bonus, BONUS_COVER, chosen=chosen_bonus)
        before = _cover_state(connection, main), _cover_state(connection, bonus)
        _record(connection, library_id, main, bonus)

        assert apply_bonus_joins(connection, library_id, [bonus["id"]]) != ()

        assert _on(connection, bonus["track_ids"]) == {main["album_key"]}
        assert _cover_of(connection, main) == shown
        # No cover is marked chosen that was not: the joined album's marks are those of the cover it shows.
        assert _cover_state(connection, main)[1:3] == ("user", "explicit" if chosen_main or chosen_bonus else None)
        assert _cover_state(connection, bonus) == before[1], "the bonus album's row keeps its own"

        _take_apart(connection, library_id, bonus)

        assert _on(connection, bonus["track_ids"]) == {bonus["album_key"]}
        assert (_cover_state(connection, main), _cover_state(connection, bonus)) == before, "each cover as it was"
        connection.rollback()


def test_live_a_main_album_without_a_cover_shows_the_bonus_album_s_and_none_again_when_taken_apart(pair):
    setup_url, library_id, main, bonus = pair
    with isolatedPostgres._connect(setup_url) as connection:
        _cover(connection, bonus, BONUS_COVER, chosen=False)
        before = _cover_state(connection, main)
        assert before[0] is None
        _record(connection, library_id, main, bonus)

        apply_bonus_joins(connection, library_id, [bonus["id"]])

        assert _cover_state(connection, main)[:3] == (BONUS_COVER, "user", None), "shown, and not marked chosen"
        assert _cover_of(connection, bonus) == BONUS_COVER

        _take_apart(connection, library_id, bonus)

        assert _cover_state(connection, main) == before
        connection.rollback()


def test_live_a_cover_given_the_joined_album_since_stays_when_the_join_is_taken_apart(pair):
    setup_url, library_id, main, bonus = pair
    with isolatedPostgres._connect(setup_url) as connection:
        _cover(connection, main, MAIN_COVER, chosen=False)
        _cover(connection, bonus, BONUS_COVER, chosen=True)
        _record(connection, library_id, main, bonus)
        apply_bonus_joins(connection, library_id, [bonus["id"]])
        assert _cover_of(connection, main) == BONUS_COVER
        _cover(connection, main, "/covers/later.jpg", chosen=True)

        _take_apart(connection, library_id, bonus)

        assert _cover_state(connection, main) == ("/covers/later.jpg", "user", "explicit", False)
        connection.rollback()


def _selected(connection, album):
    """The paths of the album's saved cover selection in their order; None without one."""
    saved = connection.execute("select metadata -> 'selected_covers' as covers from library.local_albums where id = %s",
                               (album["id"],)).fetchone()["covers"]
    return None if saved is None else [cover["path"] for cover in saved]


def test_live_two_covers_chosen_in_the_app_that_differ_join_and_the_album_shows_both_the_main_album_s_first(pair):
    setup_url, library_id, main, bonus = pair
    with isolatedPostgres._connect(setup_url) as connection:
        _cover(connection, main, MAIN_COVER, chosen=True)
        _cover(connection, bonus, BONUS_COVER, chosen=True)
        before = _cover_state(connection, main), _cover_state(connection, bonus)
        _record(connection, library_id, main, bonus)

        assert apply_bonus_joins(connection, library_id, [bonus["id"]]) != ()

        assert _on(connection, bonus["track_ids"]) == {main["album_key"]}
        assert _selected(connection, main) == [MAIN_COVER, BONUS_COVER]
        assert _cover_state(connection, main)[:3] == (MAIN_COVER, "user", "explicit"), "its main cover stays its own"
        assert (_cover_state(connection, bonus), _selected(connection, bonus)) == (before[1], None)

        _take_apart(connection, library_id, bonus)

        assert _on(connection, bonus["track_ids"]) == {bonus["album_key"]}
        assert (_cover_state(connection, main), _cover_state(connection, bonus)) == before
        assert (_selected(connection, main), _selected(connection, bonus)) == (None, None), "one cover each, as before"
        connection.rollback()


def _listed(connection, library_id, path, signature):
    """The stored cover listing of the picture's folder names it with its picture signature."""
    import os

    from music_app.services.local_cover_inventory import root_key

    connection.execute(
        "insert into library.local_cover_inventories (library_id, root_path, candidates) values (%s, %s, %s)",
        (library_id, root_key(os.path.dirname(path)), Jsonb([{"path": path, "picture_signature": signature}])))


@pytest.mark.parametrize("case", ["the same file", "the same picture in two files"])
def test_live_two_covers_chosen_in_the_app_that_are_one_picture_join_under_one_cover(pair, case):
    import base64

    setup_url, library_id, main, bonus = pair
    other = MAIN_COVER if case == "the same file" else "/covers/disc two/front.jpg"
    with isolatedPostgres._connect(setup_url) as connection:
        _cover(connection, main, MAIN_COVER, chosen=True)
        _cover(connection, bonus, other, chosen=True)
        if other != MAIN_COVER:
            signature = "v1:600:600:" + base64.b64encode(bytes([90]) * 768).decode("ascii")
            _listed(connection, library_id, MAIN_COVER, signature)
            _listed(connection, library_id, other, signature)
        before = _cover_state(connection, main)
        _record(connection, library_id, main, bonus)

        assert apply_bonus_joins(connection, library_id, [bonus["id"]]) != ()

        assert _on(connection, bonus["track_ids"]) == {main["album_key"]}
        assert (_cover_state(connection, main), _selected(connection, main)) == (before, None)
        connection.rollback()


def test_live_covers_saved_on_the_joined_album_since_stay_when_the_join_is_taken_apart(pair):
    setup_url, library_id, main, bonus = pair
    with isolatedPostgres._connect(setup_url) as connection:
        _cover(connection, main, MAIN_COVER, chosen=True)
        _cover(connection, bonus, BONUS_COVER, chosen=True)
        _record(connection, library_id, main, bonus)
        apply_bonus_joins(connection, library_id, [bonus["id"]])
        connection.execute(
            "update library.local_albums set metadata = jsonb_set(metadata, '{selected_covers}',"
            " jsonb_build_array(metadata -> 'selected_covers' -> 1, metadata -> 'selected_covers' -> 0)) where id = %s",
            (main["id"],))

        _take_apart(connection, library_id, bonus)

        assert _selected(connection, main) == [BONUS_COVER, MAIN_COVER]
        assert _cover_state(connection, main)[3] is False
        connection.rollback()


def test_live_a_join_decided_again_while_not_applied_queues_its_albums_for_the_pass(pair):
    """The matcher's next decision of a join the pass could not apply makes the pass look again (0484); the pass's
    own record of applying one does not."""
    setup_url, library_id, main, bonus = pair

    def queued(connection):
        return {row["album_id"] for row in connection.execute(
            "select album_id from library.album_separation_due where library_id = %s and album_id = any(%s)",
            (library_id, [main["id"], bonus["id"]])).fetchall()}

    def clear(connection):
        connection.execute("delete from library.album_separation_due where library_id = %s", (library_id,))

    with isolatedPostgres._connect(setup_url) as connection:
        _record(connection, library_id, main, bonus)
        assert queued(connection) == {main["id"], bonus["id"]}, "a new decision"
        clear(connection)
        connection.execute("update library.album_bonus_joins set decided_at = now() + interval '1 minute'"
                           " where library_id = %s and bonus_album_key = %s", (library_id, bonus["album_key"]))
        assert queued(connection) == {main["id"], bonus["id"]}, "decided again, still not applied"
        apply_bonus_joins(connection, library_id, [bonus["id"]])
        clear(connection)
        connection.execute("update library.album_bonus_joins set carried = null"
                           " where library_id = %s and bonus_album_key = %s", (library_id, bonus["album_key"]))
        assert queued(connection) == set(), "the pass's own bookkeeping queues nothing"
        connection.rollback()


def test_live_a_rating_only_the_bonus_album_holds_is_carried_and_goes_back_unless_changed(pair):
    setup_url, library_id, main, bonus = pair
    with isolatedPostgres._connect(setup_url) as connection:
        _rate(connection, library_id, bonus, 8)
        _record(connection, library_id, main, bonus)
        apply_bonus_joins(connection, library_id, [bonus["id"]])
        assert _rating(connection, library_id, main) == 8, "carried to the main album, which held none"
        assert _rating(connection, library_id, bonus) == 8, "the bonus album keeps its own"

        _take_apart(connection, library_id, bonus)

        assert _on(connection, bonus["track_ids"]) == {bonus["album_key"]}
        assert _rating(connection, library_id, main) is None, "unchanged since, it leaves the main album"
        assert _rating(connection, library_id, bonus) == 8
        connection.rollback()

    with isolatedPostgres._connect(setup_url) as connection:
        _rate(connection, library_id, bonus, 8)
        _record(connection, library_id, main, bonus)
        apply_bonus_joins(connection, library_id, [bonus["id"]])
        _rate(connection, library_id, main, 9)

        _take_apart(connection, library_id, bonus)

        assert _rating(connection, library_id, main) == 9, "changed on the joined album, it stays there"
        assert _rating(connection, library_id, bonus) == 8
        connection.rollback()


def test_live_a_join_whose_main_album_is_gone_ends(pair):
    setup_url, library_id, main, bonus = pair
    with isolatedPostgres._connect(setup_url) as connection:
        _record(connection, library_id, main, bonus)
        connection.execute("update library.local_albums set album_key = album_key || ' (remaster)' where id = %s",
                           (main["id"],))

        apply_bonus_joins(connection, library_id, [bonus["id"]])

        assert _on(connection, bonus["track_ids"]) == {bonus["album_key"]}
        stored = _stored(connection, library_id, bonus)
        assert (stored["state"], stored["reason"]) == ("apart", "album_changed")
        connection.rollback()


def _rekey(connection, library_id, album, key):
    """The album's row given another key and title in place, as a scan adopting another key does; its mark kept."""
    connection.execute("delete from library.album_separation_due where library_id = %s", (library_id,))
    connection.execute("""with rated as (
          update app.album_ratings ratings set album_key = %(key)s, updated_at = now() from library.local_albums albums
          where albums.id = %(id)s and ratings.library_id = albums.library_id and ratings.album_key = albums.album_key)
        update library.local_albums set album_key = %(key)s, title = title || ' Harbour' where id = %(id)s""",
        {"key": key, "id": album["id"]})


def test_live_an_applied_join_follows_its_main_album_given_another_key_in_place(pair):
    """The change queues the bonus album (0484); the join names the album by its new key, the bonus songs stay on it,
    nothing is logged, and the join's Undo still gives the songs back with the rating the join had carried."""
    setup_url, library_id, main, bonus = pair
    renamed = main["album_key"] + " harbour"
    with isolatedPostgres._connect(setup_url) as connection:
        _rate(connection, library_id, bonus, 7)
        _record(connection, library_id, main, bonus)
        apply_bonus_joins(connection, library_id, [bonus["id"]])
        assert _stored(connection, library_id, bonus)["main_track_ids"] == sorted(main["track_ids"])
        _rekey(connection, library_id, main, renamed)
        assert connection.execute("select count(*) as count from library.album_separation_due"
                                  " where library_id = %s and album_id = %s",
                                  (library_id, bonus["id"])).fetchone()["count"] == 1, "queued by the new key"
        moved = _stored(connection, library_id, bonus)
        assert (moved["state"], moved["main_album_key"]) == ("joined", renamed), "before the pass: the page shows the disc"
        assert [held["rating"] for held in moved["carried"]] == [7], "the carried rating is still known"

        assert apply_bonus_joins(connection, library_id, [bonus["id"]]) == (), "no song moved: nothing to publish"

        assert _on(connection, [*main["track_ids"], *bonus["track_ids"]]) == {renamed}
        stored = _stored(connection, library_id, bonus)
        assert (stored["state"], stored["main_album_key"], stored["main_album_id"], stored["main_title"]) == (
            "joined", renamed, main["id"], "Solenium")
        assert stored["applied_at"] is not None and len(_logged(connection, library_id, "album_bonus_join")) == 1
        assert _logged(connection, library_id, "album_bonus_join_ended") == []
        assert _rating(connection, library_id, {"album_key": renamed}) == 7

        _take_apart(connection, library_id, bonus)
        apply_bonus_joins(connection, library_id, [bonus["id"]])
        assert _on(connection, bonus["track_ids"]) == {bonus["album_key"]}
        assert _rating(connection, library_id, {"album_key": renamed}) is None, "the carried rating leaves again"
        assert _rating(connection, library_id, bonus) == 7

        # Taken apart, it stays apart whatever the main album is called next.
        _rekey(connection, library_id, main, renamed + " ii")
        apply_bonus_joins(connection, library_id, [main["id"], bonus["id"]])
        assert _on(connection, bonus["track_ids"]) == {bonus["album_key"]}
        assert _stored(connection, library_id, bonus)["reason"] == "user_apart"
        connection.rollback()


def _new_album(connection, library_id, main, name, tracks):
    """An album ``name`` of the main album's artist, given ``tracks``."""
    row = connection.execute("""insert into library.local_albums (library_id, artist_id, album_key, title)
        select library_id, artist_id, album_key || ' ' || lower(%s), %s from library.local_albums where id = %s
        returning id, album_key""", (name, name, main["id"])).fetchone()
    connection.execute("update library.local_tracks set album_id = %s where id = any(%s)", (row["id"], list(tracks)))
    return dict(row)


def test_live_two_joined_discs_follow_their_main_album_and_its_rating_goes_along(pair):
    """The songs moved to a new album row, as a tag save does: neither disc counts as the main album's own song, both
    follow, and the row left empty goes with its rating carried."""
    setup_url, library_id, main, bonus = pair
    with isolatedPostgres._connect(setup_url) as connection:
        second = _second_bonus(connection, library_id, main)
        for disc in (bonus, second):
            _record(connection, library_id, main, disc)
        apply_bonus_joins(connection, library_id, [bonus["id"], second["id"]])
        connection.execute("update library.album_bonus_joins set bonus_disc = case bonus_album_key when %s then 2 else 3 end"
                           " where library_id = %s", (bonus["album_key"], library_id))
        _rate(connection, library_id, main, 9)
        renamed = _new_album(connection, library_id, main, "Solenium Harbour", main["track_ids"])

        apply_bonus_joins(connection, library_id, [main["id"], renamed["id"]])

        assert _on(connection, [*bonus["track_ids"], *second["track_ids"]]) == {renamed["album_key"]}
        assert _album(connection, library_id, main["album_key"]) is None, "no empty row under the old title"
        assert _rating(connection, library_id, renamed) == 9
        for disc in (bonus, second):
            assert _stored(connection, library_id, disc)["main_album_id"] == renamed["id"]
        connection.rollback()


@pytest.mark.parametrize("case", ["split", "split in two saves", "a disc 2 of its own there"])
def test_live_a_join_does_not_follow_a_split_main_album_or_onto_one_that_has_its_disc(pair, case):
    setup_url, library_id, main, bonus = pair
    with isolatedPostgres._connect(setup_url) as connection:
        _record(connection, library_id, main, bonus)
        connection.execute("update library.album_bonus_joins set bonus_disc = 2 where library_id = %s", (library_id,))
        apply_bonus_joins(connection, library_id, [bonus["id"]])
        first, rest = main["track_ids"][:1], main["track_ids"][1:]
        if case.startswith("split"):
            one = _new_album(connection, library_id, main, "Harbour One", first)
            if case != "split":
                apply_bonus_joins(connection, library_id, [main["id"], one["id"]])
                assert _on(connection, bonus["track_ids"]) == {main["album_key"]}, "a part stays: the join stands"
            other = _new_album(connection, library_id, main, "Harbour Two", rest)
        else:
            other = _new_album(connection, library_id, main, "Harbour", main["track_ids"])
            connection.execute("""insert into library.local_tracks (library_id, album_id, artist_id, track_key, title,
                  disc_number, track_number) select library_id, album_id, artist_id, track_key || '-two', 'Other', 2, 1
                from library.local_tracks where id = %s""", (main["track_ids"][0],))

        apply_bonus_joins(connection, library_id, [main["id"], other["id"]])

        assert _on(connection, bonus["track_ids"]) == {bonus["album_key"]}
        stored = _stored(connection, library_id, bonus)
        assert (stored["state"], stored["reason"]) == ("apart", "album_changed")
        assert (stored["main_track_ids"], stored["main_title"]) == (None, None), "a later join names its own album's songs"
        connection.rollback()


def test_live_the_pass_never_overwrites_a_join_the_user_takes_apart_meanwhile(pair):
    """Undo records user_apart in its own transaction while a write's pass reads the record: the pass waits for
    the record, reads it as committed, and leaves the user's decision."""
    from concurrent.futures import ThreadPoolExecutor

    setup_url, library_id, main, bonus = pair
    with isolatedPostgres._connect(setup_url) as connection:
        _record(connection, library_id, main, bonus)
        connection.execute("update library.local_albums set album_key = album_key || ' (remaster)' where id = %s",
                           (main["id"],))
        connection.commit()  # joined, never applied, its main album gone: the pass would record it apart

    def pass_step():
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute("set local lock_timeout = '30s'")
            changed = apply_bonus_joins(connection, library_id, [bonus["id"]])
            connection.commit()
            return changed

    with isolatedPostgres._connect(setup_url) as undo, ThreadPoolExecutor(max_workers=1) as pool:
        undo.execute("update library.album_bonus_joins set state = 'apart', reason = 'user_apart'"
                     " where library_id = %s and bonus_album_key = %s", (library_id, bonus["album_key"]))
        waiting = pool.submit(pass_step)
        assert not waiting.done() and _waits_for_a_lock(setup_url), "the pass waits for the record"
        undo.commit()
        assert waiting.result(timeout=60) == ()

    with isolatedPostgres._connect(setup_url) as connection:
        stored = _stored(connection, library_id, bonus)
        assert (stored["state"], stored["reason"]) == ("apart", "user_apart")
        connection.execute("delete from library.album_bonus_joins where library_id = %s and bonus_album_key = %s",
                           (library_id, bonus["album_key"]))
        connection.commit()


def _waits_for_a_lock(setup_url, seconds=20):
    import time

    with isolatedPostgres._connect(setup_url) as connection:
        connection.autocommit = True
        for _attempt in range(seconds * 10):
            if connection.execute("select count(*) as count from pg_locks where not granted").fetchone()["count"]:
                return True
            time.sleep(0.1)
    return False


def test_live_a_join_taken_apart_puts_the_songs_back_and_the_matcher_does_not_join_it_again(pair):
    from music_app.services.musicbrainz_release_identity_postgres import _store_bonus_joins

    setup_url, library_id, main, bonus = pair
    with isolatedPostgres._connect(setup_url) as connection:
        _record(connection, library_id, main, bonus)
        apply_bonus_joins(connection, library_id, [bonus["id"]])
        connection.execute("update library.album_bonus_joins set state = 'apart', reason = 'user_apart'"
                           " where library_id = %s and bonus_album_key = %s", (library_id, bonus["album_key"]))
        connection.commit()
        while separation.drain_batch(connection, OFF, limit=50, publish=lambda _c, **_values: None) is not None:
            pass

        assert _on(connection, bonus["track_ids"]) == {bonus["album_key"]}
        remade = _album(connection, library_id, bonus["album_key"])
        assert remade["id"] == bonus["id"] and remade["title"] == "Solenium Extras", "the same album"
        assert _on(connection, main["track_ids"]) == {main["album_key"]}

        decided = {"state": "joined", "reason": None, "bonus_album_id": remade["id"], "main_album_id": main["id"],
                   "release_mbid": str(uuid4()), "bonus_track_ids": bonus["track_ids"],
                   "bonus_signature": songs_signature(_songs(connection, bonus["track_ids"])),
                   "main_signature": songs_signature(_songs(connection, main["track_ids"]))}
        _store_bonus_joins(connection, [{"bonus_joins": [decided]}], [remade["id"], main["id"]],
                           datetime.now(timezone.utc))
        stored = _stored(connection, library_id, bonus)
        assert (stored["state"], stored["reason"]) == ("apart", "user_apart")
        assert apply_bonus_joins(connection, library_id, [remade["id"]]) == ()
        connection.rollback()


def test_live_an_applied_join_whose_bonus_songs_are_gone_ends_and_leaves_no_empty_row(pair):
    """The main album keeps its own songs while the bonus songs' tracks go (their files were deleted): the join
    ends, the emptied bonus album row is retired and the rating carried to the main album leaves it."""
    setup_url, library_id, main, bonus = pair
    with isolatedPostgres._connect(setup_url) as connection:
        _rate(connection, library_id, bonus, 8)
        _record(connection, library_id, main, bonus)
        apply_bonus_joins(connection, library_id, [bonus["id"]])
        assert _rating(connection, library_id, main) == 8
        connection.execute("delete from library.local_tracks where id = any(%s)", (bonus["track_ids"],))

        apply_bonus_joins(connection, library_id, [main["id"]])

        stored = _stored(connection, library_id, bonus)
        assert stored is None or (stored["state"], stored["reason"], stored["applied_at"], stored["carried"]) == (
            "apart", "album_changed", None, None)
        assert _album(connection, library_id, bonus["album_key"]) is None, "no empty bonus album row stays"
        assert _rating(connection, library_id, main) is None, "the carried rating left the main album"
        assert _on(connection, main["track_ids"]) == {main["album_key"]}
        connection.rollback()


def _second_bonus(connection, library_id, main, name="Solenium Rarities"):
    """One more album of the main album's artist, with one song and its file."""
    artist_id = connection.execute("select artist_id from library.local_albums where id = %s",
                                   (main["id"],)).fetchone()["artist_id"]
    root_id = connection.execute("select library_root_id from library.local_track_files where track_id = %s",
                                 (main["track_ids"][0],)).fetchone()["library_root_id"]
    token = main["album_key"].split("::")[0]
    row = dict(connection.execute("""insert into library.local_albums (library_id,artist_id,album_key,title)
        values(%s,%s,%s,%s) returning id, album_key""",
        (library_id, artist_id, f"{token}::{name.casefold()}", name)).fetchone())
    track_id = connection.execute("""insert into library.local_tracks
        (library_id,album_id,artist_id,track_key,title,disc_number,track_number,duration_seconds)
        values(%s,%s,%s,%s,%s,1,1,200) returning id""",
        (library_id, row["id"], artist_id, f"{token}-{name}-1", f"{name} 1")).fetchone()["id"]
    connection.execute("""insert into library.local_track_files (track_id,library_root_id,private_path,metadata)
        values(%s,%s,%s,%s)""", (track_id, root_id, f"/{token}/{name}/01.flac", Jsonb({"scan_cache": {}})))
    row["track_ids"] = [track_id]
    return row


def test_live_two_bonus_albums_rated_by_one_account_join_one_main_album_in_one_batch(pair):
    """Both bonus albums carry a rating of the same account and the main album holds none: one rating is carried,
    by one record, and the batch does not fail on the main album's one rating per account."""
    setup_url, library_id, main, bonus = pair
    with isolatedPostgres._connect(setup_url) as connection:
        second = _second_bonus(connection, library_id, main)
        for album in (bonus, second):
            _rate(connection, library_id, album, 8)
            _record(connection, library_id, main, album)

        apply_bonus_joins(connection, library_id, [bonus["id"], second["id"]])

        assert _on(connection, bonus["track_ids"] + second["track_ids"]) == {main["album_key"]}
        ratings = connection.execute("select rating from app.album_ratings where library_id = %s and album_key = %s",
                                     (library_id, main["album_key"])).fetchall()
        assert [row["rating"] for row in ratings] == [8], "one rating for the account"
        carried = [_stored(connection, library_id, album)["carried"] for album in (bonus, second)]
        assert sorted(len(value or []) for value in carried) == [0, 1], "carried by one record only"
        connection.rollback()


def test_live_a_join_the_user_took_apart_stays_apart_when_the_bonus_album_gets_another_key(pair):
    """The user's Undo holds for the songs, not for the key the bonus album had: after a re-key (a scan adopting
    its canonical key, an album-tag edit) the matcher's joined decision is stored apart, as the user left it."""
    from music_app.services.musicbrainz_release_identity_postgres import _store_bonus_joins

    setup_url, library_id, main, bonus = pair
    with isolatedPostgres._connect(setup_url) as connection:
        _record(connection, library_id, main, bonus)
        apply_bonus_joins(connection, library_id, [bonus["id"]])
        _take_apart(connection, library_id, bonus)
        assert _on(connection, bonus["track_ids"]) == {bonus["album_key"]}
        rekeyed = {**bonus, "album_key": bonus["album_key"] + " (canonical)"}
        connection.execute("update library.local_albums set album_key = %s where id = %s",
                           (rekeyed["album_key"], bonus["id"]))

        decided = {"state": "joined", "reason": None, "bonus_album_id": bonus["id"], "main_album_id": main["id"],
                   "release_mbid": str(uuid4()), "bonus_track_ids": bonus["track_ids"],
                   "bonus_signature": songs_signature(_songs(connection, bonus["track_ids"])),
                   "main_signature": songs_signature(_songs(connection, main["track_ids"]))}
        _store_bonus_joins(connection, [{"bonus_joins": [decided]}], [bonus["id"], main["id"]],
                           datetime.now(timezone.utc))

        stored = _stored(connection, library_id, rekeyed)
        assert (stored["state"], stored["reason"], stored["main_album_key"]) == ("apart", "user_apart", None)
        assert _stored(connection, library_id, bonus) is None, "no record is left under the key it had"
        assert apply_bonus_joins(connection, library_id, [bonus["id"], main["id"]]) == ()
        assert _on(connection, bonus["track_ids"]) == {rekeyed["album_key"]}, "still its own album"
        connection.rollback()


def test_live_the_one_time_pass_queues_a_join_stored_before_stored_joins_queued_themselves(pair):
    """A join stored by 0476 alone waits in no queue: the one-time pass (album_bonus_join_queue_pass) queues its
    two albums for the separation pass, once, and leaves applied joins and joins kept apart alone."""
    from music_app.services import album_bonus_join_queue_pass as queue_pass
    from music_app.services import album_separation_drain

    setup_url, library_id, main, bonus = pair
    woken = []
    with isolatedPostgres._connect(setup_url) as connection:
        second = _second_bonus(connection, library_id, main)
        _record(connection, library_id, main, bonus)
        _record(connection, library_id, main, second, state="apart", reason="songs_overlap", main_album_key=None,
                main_signature=None, release_mbid=None)
        connection.execute("delete from library.album_separation_due where library_id = %s", (library_id,))
        connection.execute("delete from library.one_time_grouping_passes where pass = 'bonus_joins'")
        queue_drain, album_separation_drain.queue_drain = album_separation_drain.queue_drain, woken.append
        try:
            result = queue_pass.apply(connection, {}, report=lambda _line: None)
        finally:
            album_separation_drain.queue_drain = queue_drain

        assert (result["ready"], result["queued"]) == (True, 1)
        queued = {row["album_id"] for row in connection.execute(
            "select album_id from library.album_separation_due where library_id = %s", (library_id,)).fetchall()}
        assert queued == {main["id"], bonus["id"]}, "the joined record's two albums, not the one kept apart"
        assert woken == [{}]
        assert apply_bonus_joins(connection, library_id, sorted(queued)) == tuple(
            sorted((bonus["album_key"], main["album_key"])))
        assert _on(connection, bonus["track_ids"]) == {main["album_key"]}
        connection.rollback()


def test_live_the_one_time_pass_runs_again_for_joins_that_waited_while_their_covers_differed(pair):
    """A library that finished the pass before covers nobody chose stopped holding a join apart runs it once more."""
    from music_app.services import album_bonus_join_queue_pass as queue_pass
    from music_app.services import album_separation_drain

    setup_url, library_id, main, bonus = pair
    with isolatedPostgres._connect(setup_url) as connection:
        _cover(connection, main, MAIN_COVER, chosen=False)
        _cover(connection, bonus, BONUS_COVER, chosen=False)
        _record(connection, library_id, main, bonus)
        connection.execute("delete from library.album_separation_due where library_id = %s", (library_id,))
        connection.execute("delete from library.one_time_grouping_passes where pass = 'bonus_joins'")
        connection.execute(
            "insert into library.one_time_grouping_passes (library_id, pass, version, status, total, done, changed)"
            " values (%s, 'bonus_joins', 4, 'ready', 1, 1, 0)", (library_id,))
        queue_drain, album_separation_drain.queue_drain = album_separation_drain.queue_drain, lambda _config: None
        try:
            result = queue_pass.apply(connection, {}, report=lambda _line: None)
        finally:
            album_separation_drain.queue_drain = queue_drain

        assert (result["ready"], result["queued"]) == (True, 1)
        queued = sorted(row["album_id"] for row in connection.execute(
            "select album_id from library.album_separation_due where library_id = %s", (library_id,)).fetchall())
        assert queued == sorted((main["id"], bonus["id"]))
        assert apply_bonus_joins(connection, library_id, queued) != ()
        assert _on(connection, bonus["track_ids"]) == {main["album_key"]}
        assert _cover_of(connection, main) == MAIN_COVER
        connection.rollback()


def test_live_the_one_time_pass_names_the_main_songs_of_joins_applied_before_only_where_they_are_as_decided(pair):
    """0951 alone names no songs. The pass names those of a main album unchanged since its join; one changed since stays
    without and ends by the old rule when it is renamed, while the other follows."""
    from music_app.services import album_bonus_join_queue_pass as queue_pass

    setup_url, library_id, main, bonus = pair
    with isolatedPostgres._connect(setup_url) as connection:
        changed_main = _second_bonus(connection, library_id, main, "Tidal Glass")
        changed_disc = _second_bonus(connection, library_id, main, "Tidal Glass Extras")
        _record(connection, library_id, main, bonus)
        _record(connection, library_id, changed_main, changed_disc)
        apply_bonus_joins(connection, library_id, [bonus["id"], changed_disc["id"]])
        connection.execute("update library.album_bonus_joins set main_track_ids = null where library_id = %s", (library_id,))
        connection.execute("update library.local_tracks set title = 'Another Title' where id = %s",
                           (changed_main["track_ids"][0],))
        # A save of either album before the pass names no more than the pass does.
        apply_bonus_joins(connection, library_id, [changed_main["id"]])
        assert _stored(connection, library_id, changed_disc)["main_track_ids"] is None
        connection.execute("delete from library.one_time_grouping_passes where pass = 'bonus_joins'")

        assert queue_pass.apply(connection, {}, report=lambda _line: None)["ready"] is True

        assert _stored(connection, library_id, bonus)["main_track_ids"] == sorted(main["track_ids"])
        assert _stored(connection, library_id, changed_disc)["main_track_ids"] is None
        for album in (main, changed_main):
            _rekey(connection, library_id, album, album["album_key"] + " harbour")
        assert _stored(connection, library_id, changed_disc)["main_album_key"] == changed_main["album_key"], (
            "without named songs the save moves no join: the pass decides")
        apply_bonus_joins(connection, library_id, [bonus["id"], changed_disc["id"], main["id"], changed_main["id"]])
        assert _on(connection, bonus["track_ids"]) == {main["album_key"] + " harbour"}
        assert _on(connection, changed_disc["track_ids"]) == {changed_disc["album_key"]}
        assert _stored(connection, library_id, changed_disc)["reason"] == "album_changed"
        connection.rollback()


def test_live_a_song_of_a_join_taken_apart_does_not_keep_another_album_apart_while_its_own_album_remains(pair):
    """The user's choice follows the album through a re-key, not one song to another album: while the album taken
    apart still has its row, a different album holding one of its former songs is decided on its own."""
    from music_app.services.musicbrainz_release_identity_postgres import _store_bonus_joins

    setup_url, library_id, main, bonus = pair
    with isolatedPostgres._connect(setup_url) as connection:
        _record(connection, library_id, main, bonus)
        apply_bonus_joins(connection, library_id, [bonus["id"]])
        _take_apart(connection, library_id, bonus)
        second = _second_bonus(connection, library_id, main)
        moved = bonus["track_ids"][0]
        connection.execute("update library.local_tracks set album_id = %s where id = %s", (second["id"], moved))
        songs = second["track_ids"] + [moved]

        decided = {"state": "joined", "reason": None, "bonus_album_id": second["id"], "main_album_id": main["id"],
                   "release_mbid": str(uuid4()), "bonus_track_ids": songs,
                   "bonus_signature": songs_signature(_songs(connection, songs)),
                   "main_signature": songs_signature(_songs(connection, main["track_ids"]))}
        _store_bonus_joins(connection, [{"bonus_joins": [decided]}], [second["id"], main["id"]],
                           datetime.now(timezone.utc))

        assert _stored(connection, library_id, second)["state"] == "joined", "decided on its own"
        assert _stored(connection, library_id, bonus)["reason"] == "user_apart", "the user's record stays"
        connection.rollback()


def _whole_discs(connection, main, *discs):
    """The matcher's decisions for albums that are the later whole discs of the release ``main`` is the first of."""
    release = str(uuid4())
    return [{"state": "joined", "reason": None, "bonus_album_id": disc["id"], "main_album_id": main["id"],
             "release_mbid": release, "bonus_track_ids": disc["track_ids"], "bonus_disc": number,
             "whole_disc": True, "bonus_signature": songs_signature(_songs(connection, disc["track_ids"])),
             "main_signature": songs_signature(_songs(connection, main["track_ids"]))}
            for number, disc in enumerate(discs, start=2)]


@pytest.mark.parametrize("taken_apart", [False, True], ids=["no disc taken apart", "the user took one disc apart"])
def test_live_whole_discs_of_one_release_join_together_and_none_joins_anew_while_the_user_holds_one_apart(
        pair, taken_apart):
    """Three albums are the three whole discs of one release. They are stored joined together. While the user holds
    one of the later discs apart, the other, not joined yet, is stored apart as a main disc, and the user's record is
    not touched."""
    from music_app.services.musicbrainz_release_identity_postgres import _store_bonus_joins

    setup_url, library_id, main, bonus = pair
    with isolatedPostgres._connect(setup_url) as connection:
        third = _second_bonus(connection, library_id, main)
        if taken_apart:
            _record(connection, library_id, main, bonus)
            apply_bonus_joins(connection, library_id, [bonus["id"]])
            _take_apart(connection, library_id, bonus)

        _store_bonus_joins(connection, [{"bonus_joins": _whole_discs(connection, main, bonus, third)}],
                           [bonus["id"], third["id"], main["id"]], datetime.now(timezone.utc))

        stored = {name: _stored(connection, library_id, disc) for name, disc in (("second", bonus), ("third", third))}
        if taken_apart:
            assert (stored["second"]["state"], stored["second"]["reason"]) == ("apart", "user_apart")
            assert (stored["third"]["state"], stored["third"]["reason"], stored["third"]["main_album_key"]) == (
                "apart", "main_disc", None), "no new join of the other disc"
        else:
            assert [(row["state"], row["bonus_disc"]) for row in stored.values()] == [("joined", 2), ("joined", 3)]
        connection.rollback()


def test_live_undoing_one_disc_of_three_joined_whole_discs_leaves_the_other_joined_and_matching_changes_nothing(pair):
    """Three whole discs of one release are one album. The user undoes one: that disc alone is its own album again,
    the other two stay one album, and the next matching and pass change neither."""
    from music_app.services.musicbrainz_release_identity_postgres import _store_bonus_joins

    setup_url, library_id, main, bonus = pair
    with isolatedPostgres._connect(setup_url) as connection:
        third = _second_bonus(connection, library_id, main)
        albums = [bonus["id"], third["id"], main["id"]]
        decisions = _whole_discs(connection, main, bonus, third)
        _store_bonus_joins(connection, [{"bonus_joins": decisions}], albums, datetime.now(timezone.utc))
        apply_bonus_joins(connection, library_id, albums)
        assert _on(connection, [*main["track_ids"], *bonus["track_ids"], *third["track_ids"]]) == {main["album_key"]}

        _take_apart(connection, library_id, bonus)

        for step in ("the undo", "the next matching and pass"):
            assert _on(connection, bonus["track_ids"]) == {bonus["album_key"]}, step
            assert _on(connection, [*main["track_ids"], *third["track_ids"]]) == {main["album_key"]}, step
            undone, standing = _stored(connection, library_id, bonus), _stored(connection, library_id, third)
            assert (undone["state"], undone["reason"]) == ("apart", "user_apart"), step
            assert (standing["state"], standing["reason"], standing["applied_at"] is not None) == (
                "joined", None, True), step
            # The matcher decides the set as before: it knows nothing of the user's record.
            _store_bonus_joins(connection, [{"bonus_joins": decisions}], albums, datetime.now(timezone.utc))
            apply_bonus_joins(connection, library_id, albums)
        connection.rollback()


def test_live_songs_the_user_put_on_a_third_album_stay_there_and_the_bonus_albums_rating_follows_them(pair):
    """The join ends without moving a song: the songs stay on the album they were put on, the emptied bonus album
    is retired into it, and the rating the user gave the bonus album is that album's now, not dropped."""
    setup_url, library_id, main, bonus = pair
    with isolatedPostgres._connect(setup_url) as connection:
        third = _second_bonus(connection, library_id, main, name="Another Album")
        _rate(connection, library_id, bonus, 8)
        _record(connection, library_id, main, bonus)
        apply_bonus_joins(connection, library_id, [bonus["id"]])
        connection.execute("update library.local_tracks set album_id = %s where id = any(%s)",
                           (third["id"], bonus["track_ids"]))

        assert apply_bonus_joins(connection, library_id, [main["id"]]) == (), "no song moves"

        assert _on(connection, bonus["track_ids"]) == {third["album_key"]}, "the user's move stands"
        assert _album(connection, library_id, bonus["album_key"]) is None, "retired into the album its songs are on"
        assert _rating(connection, library_id, third) == 8, "the user's rating follows the songs"
        assert _rating(connection, library_id, main) is None, "the carried copy left the main album"
        (ended,) = _logged(connection, library_id, "album_bonus_join_ended")
        assert "Another Album" in ended["message"] and "are gone" not in ended["message"]
        connection.rollback()


def test_live_a_join_taken_apart_stays_apart_for_an_album_holding_most_of_its_songs(pair):
    """The user's choice follows the songs: an album that holds more than half of the songs of a join taken apart
    is that album, whether or not a row is left under the key it had."""
    from music_app.services.musicbrainz_release_identity_postgres import _store_bonus_joins

    setup_url, library_id, main, bonus = pair
    with isolatedPostgres._connect(setup_url) as connection:
        _record(connection, library_id, main, bonus)
        apply_bonus_joins(connection, library_id, [bonus["id"]])
        _take_apart(connection, library_id, bonus)
        renamed = _second_bonus(connection, library_id, main, name="Solenium Extras II")
        connection.execute("update library.local_tracks set album_id = %s where id = any(%s)",
                           (bonus["id"], renamed["track_ids"]))  # one song stays under the key it had
        connection.execute("update library.local_tracks set album_id = %s where id = any(%s)",
                           (renamed["id"], bonus["track_ids"]))

        decided = {"state": "joined", "reason": None, "bonus_album_id": renamed["id"], "main_album_id": main["id"],
                   "release_mbid": str(uuid4()), "bonus_track_ids": bonus["track_ids"],
                   "bonus_signature": songs_signature(_songs(connection, bonus["track_ids"])),
                   "main_signature": songs_signature(_songs(connection, main["track_ids"]))}
        _store_bonus_joins(connection, [{"bonus_joins": [decided]}], [renamed["id"], main["id"]],
                           datetime.now(timezone.utc))

        stored = _stored(connection, library_id, renamed)
        assert (stored["state"], stored["reason"]) == ("apart", "user_apart")
        assert apply_bonus_joins(connection, library_id, [renamed["id"], main["id"]]) == ()
        assert _on(connection, bonus["track_ids"]) == {renamed["album_key"]}
        connection.rollback()


def _joined_before(connection, library_id, main, bonus):
    """The bonus songs joined once before as a part album of the main album, which kept its empty row; that join
    was never ended. Returns the album with the record's id."""
    row = dict(connection.execute("""insert into library.local_albums (library_id, artist_id, album_key, title)
        select library_id, artist_id, album_key || '::part::0123456789ab', title from library.local_albums
        where id = %s returning id, album_key""", (main["id"],)).fetchone())
    row["join_id"] = connection.execute("""insert into library.album_bonus_joins (library_id, bonus_album_key, state,
          main_album_key, main_album_id, main_title, main_track_ids, release_mbid, bonus_track_ids, bonus_signature,
          main_signature, applied_at)
        select library_id, %s, state, main_album_key, %s, 'Solenium', main_track_ids, release_mbid, bonus_track_ids,
               bonus_signature, main_signature, now() - interval '1 day'
        from library.album_bonus_joins where library_id = %s and bonus_album_key = %s returning id""",
        (row["album_key"], main["id"], library_id, bonus["album_key"])).fetchone()["id"]
    return row


@pytest.mark.parametrize("given", ["the bonus album", "the main album"])
def test_live_songs_joined_again_under_another_title_are_in_the_later_join_alone(pair, given):
    """Whichever of the albums the pass is given, the earlier join ends: no song moves, no Log History line says so,
    its empty album goes and its rating follows the songs to the main album."""
    setup_url, library_id, main, bonus = pair
    with isolatedPostgres._connect(setup_url) as connection:
        _record(connection, library_id, main, bonus)
        if given == "the main album":
            apply_bonus_joins(connection, library_id, [bonus["id"]])
        earlier = _joined_before(connection, library_id, main, bonus)
        _rate(connection, library_id, earlier, 4)

        apply_bonus_joins(connection, library_id, [bonus["id"] if given == "the bonus album" else main["id"]])

        assert _on(connection, bonus["track_ids"]) == {main["album_key"]}
        stored = _stored(connection, library_id, bonus)
        assert (stored["state"], stored["applied_at"] is not None) == ("joined", True)
        ended = _stored(connection, library_id, earlier)
        assert (ended["state"], ended["reason"], ended["applied_at"]) == ("apart", "album_changed", None)
        assert _album(connection, library_id, earlier["album_key"]) is None
        assert _rating(connection, library_id, main) == 4
        assert len(_logged(connection, library_id, "album_bonus_join")) == 1
        assert _logged(connection, library_id, "album_bonus_join_ended") == []
        assert apply_bonus_joins(connection, library_id, [main["id"], bonus["id"]]) == ()
        connection.rollback()


def test_live_the_one_time_pass_queues_the_main_album_of_songs_joined_twice(pair):
    from music_app.services import album_bonus_join_queue_pass as queue_pass
    from music_app.services import album_separation_drain

    setup_url, library_id, main, bonus = pair
    with isolatedPostgres._connect(setup_url) as connection:
        _record(connection, library_id, main, bonus)
        apply_bonus_joins(connection, library_id, [bonus["id"]])
        earlier = _joined_before(connection, library_id, main, bonus)
        connection.execute("delete from library.album_separation_due where library_id = %s", (library_id,))
        connection.execute("delete from library.one_time_grouping_passes where pass = 'bonus_joins'")
        queue_drain, album_separation_drain.queue_drain = album_separation_drain.queue_drain, lambda _config: None
        try:
            result = queue_pass.apply(connection, {}, report=lambda _line: None)
        finally:
            album_separation_drain.queue_drain = queue_drain

        assert (result["ready"], result["queued"]) == (True, 1)
        assert [row["album_id"] for row in connection.execute(
            "select album_id from library.album_separation_due where library_id = %s and not waiting",
            (library_id,)).fetchall()] == [main["id"]]
        apply_bonus_joins(connection, library_id, [main["id"]])
        assert _stored(connection, library_id, earlier)["state"] == "apart"
        connection.rollback()
