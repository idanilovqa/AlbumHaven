"""Carry-over on a split, on real isolated PostgreSQL: when an album separates, each new part takes the album's
ratings, artist identity (with its source), Rules entries and web cover with its recorded origin; a disc rating
goes only to the part holding that disc; the key's album keeps everything. It happens once: a later pass never
copies again over what the user changed or removed on a part. The one-time repair of albums separated before
carry-over copies only what a part lacks and the album held unchanged since the split, and lists the rest."""
from __future__ import annotations

from uuid import uuid4

from psycopg.types.json import Jsonb

from music_app.services.album_part_carry_over import LACKING_SQL, carry_to_parts
from music_app.services.album_separation_postgres import refresh_album_separation_parts
from tests.e2e.support import isolatedPostgres
from tests.py.test_album_separation_postgres import _family, library  # noqa: F401 - fixture

OFF = {"MUSICBRAINZ_ENRICHMENT_ENABLED": False}
WEB_COVER = {"remote_cover_url": "https://covers.example/solenium.jpg", "remote_cover_source": "web",
             "cover_selection_origin": "inherited"}


def _account(connection):
    row = connection.execute("select id from app.accounts order by id limit 1").fetchone()
    return row["id"] if row else connection.execute(
        "insert into app.accounts (display_name) values ('Carry-over Test') returning id").fetchone()["id"]


def _choices(connection, library_id, key, account):
    connection.execute("""insert into app.album_ratings (account_id, library_id, album_key, rating, provenance)
        values (%s, %s, %s, 7, 'user')""", (account, library_id, key))
    for disc, rating in (("1", 9), ("3", 4)):  # every track is on disc 1; no part holds a disc 3
        connection.execute("""insert into app.album_disc_ratings
            (account_id, library_id, album_key, disc_key, rating, provenance) values (%s, %s, %s, %s, %s, 'user')""",
                           (account, library_id, key, disc, rating))
    mbid = uuid4()
    connection.execute("insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at)"
                       " values (%s, 'Avlen', now())", (mbid,))
    connection.execute("""insert into library.local_album_artist_identities
        (library_id, album_key, artist_mbid, decision_source, matcher_version) values (%s, %s, %s, 'manual', 4)""",
                       (library_id, key, mbid))
    connection.execute("insert into library.ignored_versions (library_id, version_key) values (%s, %s)",
                       (library_id, key))
    connection.execute("insert into library.manual_versions (library_id, child_key, parent_key) values (%s, %s, %s)",
                       (library_id, key, key + "-parent"))
    connection.execute("insert into library.ignored_repairs (library_id, repair_key, metadata) values (%s, %s, %s)",
                       (library_id, key + "::problem-album::missing-year", Jsonb({"album_key": key})))
    connection.execute("update library.local_albums set metadata = metadata || %s where library_id = %s"
                       " and album_key = %s", (Jsonb(WEB_COVER), library_id, key))
    return mbid


def _held(connection, library_id, key):
    one = lambda sql: [tuple(row.values()) for row in connection.execute(sql, (library_id, key)).fetchall()]
    return {
        "rating": one("select rating from app.album_ratings where library_id = %s and album_key = %s"),
        "discs": one("select disc_key, rating from app.album_disc_ratings where library_id = %s and album_key = %s"
                     " order by disc_key"),
        "identity": one("select decision_source from library.local_album_artist_identities"
                        " where library_id = %s and album_key = %s"),
        "ignored_version": one("select 1 from library.ignored_versions where library_id = %s and version_key = %s"),
        "manual_parent": one("select parent_key from library.manual_versions where library_id = %s and child_key = %s"),
        "ignored_repairs": one("select repair_key from library.ignored_repairs where library_id = %s"
                               " and metadata ->> 'album_key' = %s"),
        "cover": one("select metadata ->> 'remote_cover_url' as url, metadata ->> 'cover_selection_origin' as origin"
                     " from library.local_albums where library_id = %s and album_key = %s"),
    }


def _due(connection, library_id):
    return {row["album_id"] for row in connection.execute(
        "select album_id from library.album_separation_due where library_id = %s", (library_id,)).fetchall()}


def _split(connection, library_id, solenium):
    refresh_album_separation_parts(connection, library_id, [solenium["id"]], OFF)
    family = _family(connection, library_id, solenium["album_key"])
    assert sorted(family.values()) == [9, 10]
    (part_key,) = set(family) - {solenium["album_key"]}
    return part_key


def test_every_new_part_takes_the_albums_choices_once_and_the_key_keeps_them(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    key = solenium["album_key"]
    with isolatedPostgres._connect(setup_url) as connection:
        account = _account(connection)
        _choices(connection, library_id, key, account)
        before = _held(connection, library_id, key)
        part_key = _split(connection, library_id, solenium)
        assert _held(connection, library_id, key) == before, "the key's album keeps everything"
        assert _held(connection, library_id, part_key) == {
            "rating": [(7,)], "discs": [("1", 9)], "identity": [("manual",)], "ignored_version": [(1,)],
            "manual_parent": [(key + "-parent",)],
            "ignored_repairs": [(part_key + "::problem-album::missing-year",)],
            "cover": [(WEB_COVER["remote_cover_url"], "inherited")],
        }, "every part: rating, the disc it holds, the identity as manual, Rules entries, the cover with its origin"

        # The user changes the part's rating and removes its disc rating and identity: no later pass copies again.
        connection.execute("update app.album_ratings set rating = 3 where library_id = %s and album_key = %s",
                           (library_id, part_key))
        connection.execute("delete from app.album_disc_ratings where library_id = %s and album_key = %s",
                           (library_id, part_key))
        connection.execute("delete from library.local_album_artist_identities where library_id = %s"
                           " and album_key = %s", (library_id, part_key))
        changed = _held(connection, library_id, part_key)
        for _ in range(2):
            refresh_album_separation_parts(connection, library_id, [solenium["id"]], OFF)
        assert _held(connection, library_id, part_key) == changed
        assert changed["rating"] == [(3,)] and changed["discs"] == [] and changed["identity"] == []
        connection.rollback()


def test_the_repair_of_an_earlier_split_copies_only_what_is_proven_and_lists_the_rest(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    key = solenium["album_key"]
    with isolatedPostgres._connect(setup_url) as connection:
        account = _account(connection)
        _choices(connection, library_id, key, account)
        part_key = _split(connection, library_id, solenium)
        # As before carry-over: the part holds nothing of the album's, and the album's rating changed later.
        for table, column in (("app.album_ratings", "album_key"), ("app.album_disc_ratings", "album_key"),
                              ("library.local_album_artist_identities", "album_key"),
                              ("library.ignored_versions", "version_key"), ("library.manual_versions", "child_key")):
            connection.execute(f"delete from {table} where library_id = %s and {column} = %s", (library_id, part_key))
        connection.execute("update library.local_albums set first_seen_at = now() - interval '1 day'"
                           " where library_id = %s and album_key = %s", (library_id, part_key))
        connection.execute("update app.album_disc_ratings set updated_at = now() - interval '2 days'"
                           " where library_id = %s and album_key = %s", (library_id, key))
        for table in ("library.local_album_artist_identities",):
            connection.execute(f"update {table} set updated_at = now() - interval '2 days'"
                               " where library_id = %s and album_key = %s", (library_id, key))
        params = {"library_id": library_id, "base_keys": [key], "part_keys": [part_key]}
        listed = {(row["kind"], row["proven"]) for row in connection.execute(LACKING_SQL, params).fetchall()}
        assert ("album rating", False) in listed and ("artist identity", True) in listed
        carry_to_parts(connection, library_id, [(key, part_key)], proven_only=True)
        held = _held(connection, library_id, part_key)
        assert held["rating"] == [], "the album's rating changed after the split: not copied, listed"
        assert held["discs"] == [("1", 9)] and held["identity"] == [("manual",)], "unchanged since the split: copied"
        connection.rollback()


def _joined_by_one_release(connection, library_id, solenium):
    from tests.py.test_album_separation_release_order_postgres import _musicbrainz_release

    refresh_album_separation_parts(connection, library_id, [solenium["id"]], OFF)
    family = _family(connection, library_id, solenium["album_key"])
    (part_key,) = set(family) - {solenium["album_key"]}
    release = _musicbrainz_release(connection, library_id, family)
    return part_key, release


def _user_cover(connection, library_id, key, url):
    connection.execute("update library.local_albums set metadata = metadata || %s where library_id = %s"
                       " and album_key = %s", (Jsonb({"remote_cover_url": url, "cover_selection_origin": "user"}),
                                                library_id, key))


def test_a_join_carries_what_only_a_part_holds_and_a_decision_by_hand_for_the_joining_release(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    key = solenium["album_key"]
    with isolatedPostgres._connect(setup_url) as connection:
        part_key, release = _joined_by_one_release(connection, library_id, solenium)
        part_id = connection.execute("select id from library.local_albums where library_id = %s and album_key = %s",
                                     (library_id, part_key)).fetchone()["id"]
        connection.execute("update library.local_album_musicbrainz_releases set decision_source = 'manual'"
                           " where library_id = %s and album_key = %s", (library_id, part_key))
        connection.execute("""insert into library.musicbrainz_contribution_flags
            (library_id, target_kind, album_key, source, reason) values (%s, 'album', %s, 'manual', 'owner_marked')""",
                           (library_id, part_key))
        connection.execute("""insert into library.local_album_additional_artworks
            (album_id, slot, position, source_kind, remote_url) values (%s, 1, 1, 'remote', 'https://covers.example/b.jpg')""",
                           (part_id,))
        _user_cover(connection, library_id, part_key, "https://covers.example/front.jpg")

        refresh_album_separation_parts(connection, library_id, [solenium["id"]], OFF)
        assert _family(connection, library_id, key) == {key: 19}, "one album again"
        base = connection.execute("""select albums.id, albums.metadata ->> 'remote_cover_url' as cover,
                albums.metadata ->> 'cover_selection_origin' as origin, decisions.decision_source,
                decisions.release_mbid
            from library.local_albums albums
            join library.local_album_musicbrainz_releases decisions
              on decisions.library_id = albums.library_id and decisions.album_key = albums.album_key
            where albums.library_id = %s and albums.album_key = %s""", (library_id, key)).fetchone()
        assert (base["cover"], base["origin"]) == ("https://covers.example/front.jpg", "user")
        assert (base["decision_source"], base["release_mbid"]) == ("manual", release)
        assert connection.execute("select count(*) as n from library.musicbrainz_contribution_flags"
                                  " where library_id = %s and album_key = %s", (library_id, key)).fetchone()["n"] == 1
        assert [row["remote_url"] for row in connection.execute(
            "select remote_url from library.local_album_additional_artworks where album_id = %s", (base["id"],))
        ] == ["https://covers.example/b.jpg"]
        connection.rollback()


def test_covers_chosen_differently_keep_the_parts_apart_and_the_same_cover_joins_them(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    key = solenium["album_key"]
    with isolatedPostgres._connect(setup_url) as connection:
        part_key, _release = _joined_by_one_release(connection, library_id, solenium)
        _user_cover(connection, library_id, key, "https://covers.example/one.jpg")
        _user_cover(connection, library_id, part_key, "https://covers.example/other.jpg")
        refresh_album_separation_parts(connection, library_id, [solenium["id"]], OFF)
        assert sorted(_family(connection, library_id, key).values()) == [9, 10], "different covers: two albums"
        _user_cover(connection, library_id, part_key, "https://covers.example/one.jpg")
        refresh_album_separation_parts(connection, library_id, [solenium["id"]], OFF)
        assert _family(connection, library_id, key) == {key: 19}, "the same cover chosen: no difference, one album"
        connection.rollback()


def _artbox(*paths, by_app):
    """What an album's row says of several covers in order: the app's own, or the user's."""
    return {"selected_covers": [{"selection_id": str(uuid4()), "kind": "local", "path": path} for path in paths],
            "selected_covers_revision": 1, "cover_revision": "a" * 64,
            **({"cover_selection_origin": "automatic", "selected_covers_by": "app"} if by_app else
               {"cover_selection_origin": "user", "cover_selection_provenance": "explicit"})}


def _set_cover(connection, library_id, key, cover_path, metadata):
    connection.execute("update library.local_albums set cover_path = %s, metadata = metadata || %s"
                       " where library_id = %s and album_key = %s", (cover_path, Jsonb(metadata), library_id, key))


def _shown_cover(connection, library_id, key):
    row = connection.execute("select cover_path, metadata from library.local_albums where library_id = %s"
                             " and album_key = %s", (library_id, key)).fetchone()
    return row["cover_path"], {name: value for name, value in row["metadata"].items() if "cover" in name}


def test_a_parts_chosen_cover_is_the_joined_albums_first_cover_in_place_of_the_apps_own_artbox(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    key = solenium["album_key"]
    chosen = {"cover_selection_origin": "user", "cover_selection_provenance": "explicit", "cover_revision": "b" * 64}
    gone = {**chosen, "absent_cover": {"path": "/covers/chosen.jpg", "cover_revision": "b" * 64, "local_cover_width": 900}}
    for cover_path, metadata in (("/covers/chosen.jpg", {**chosen, "local_cover_width": 900, "local_cover_height": 890}),
                                 (None, gone)):  # A chosen file that is gone for now stays the choice, with its place.
        with isolatedPostgres._connect(setup_url) as connection:
            part_key, _release = _joined_by_one_release(connection, library_id, solenium)
            _set_cover(connection, library_id, key, "/covers/app-one.jpg",
                       {**_artbox("/covers/app-one.jpg", "/covers/app-two.jpg", by_app=True),
                        "local_cover_width": 1400, "local_cover_height": 1400})
            _set_cover(connection, library_id, part_key, cover_path, metadata)
            refresh_album_separation_parts(connection, library_id, [solenium["id"]], OFF)
            assert _family(connection, library_id, key) == {key: 19}, "one album again"
            assert _shown_cover(connection, library_id, key) == (cover_path, metadata), "the choice, and nothing of the app's"
            connection.rollback()


def test_a_join_never_touches_an_artbox_the_user_saved(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    key = solenium["album_key"]
    own = _artbox("/covers/mine-one.jpg", "/covers/mine-two.jpg", by_app=False)
    for parts_cover, joined in (({"cover_selection_origin": "automatic"}, True),
                                ({"cover_selection_origin": "user", "cover_selection_provenance": "explicit"}, False)):
        with isolatedPostgres._connect(setup_url) as connection:
            part_key, _release = _joined_by_one_release(connection, library_id, solenium)
            _set_cover(connection, library_id, key, "/covers/mine-one.jpg", own)
            _set_cover(connection, library_id, part_key, "/covers/parts.jpg", parts_cover)
            refresh_album_separation_parts(connection, library_id, [solenium["id"]], OFF)
            family = _family(connection, library_id, key)
            assert family == {key: 19} if joined else sorted(family.values()) == [9, 10]
            assert _shown_cover(connection, library_id, key) == ("/covers/mine-one.jpg", own)
            connection.rollback()


_OLD_MARK = {"cover_selection_origin": "user", "cover_revision": "c" * 64}  # proves no choice by itself
_CHOSEN = {"cover_selection_origin": "user", "cover_selection_provenance": "explicit", "cover_revision": "b" * 64}


def test_a_cover_really_chosen_wins_a_join_over_the_old_mark_on_either_side(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    key = solenium["album_key"]
    chosen, marked = ("/covers/chosen.jpg", _CHOSEN), ("/covers/marked.jpg", _OLD_MARK)
    for on_album, on_part in ((marked, chosen), (chosen, marked)):
        with isolatedPostgres._connect(setup_url) as connection:
            part_key, _release = _joined_by_one_release(connection, library_id, solenium)
            _set_cover(connection, library_id, key, *on_album)
            _set_cover(connection, library_id, part_key, *on_part)
            refresh_album_separation_parts(connection, library_id, [solenium["id"]], OFF)
            assert _family(connection, library_id, key) == {key: 19}, "the old mark keeps no albums apart"
            assert _shown_cover(connection, library_id, key) == chosen
            connection.rollback()


def test_of_several_emptied_parts_the_one_with_a_cover_really_chosen_gives_it(library):  # noqa: F811
    from music_app.services.album_part_carry_over import carry_on_join

    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    key = solenium["album_key"]
    with isolatedPostgres._connect(setup_url) as connection:
        emptied = []
        for number, cover in enumerate((("/covers/marked.jpg", _OLD_MARK), ("/covers/chosen.jpg", _CHOSEN))):
            part_key = f"{key}::part::{number:012d}"
            emptied.append(connection.execute("""insert into library.local_albums (library_id, artist_id, album_key, title)
                select library_id, artist_id, %s, title from library.local_albums where id = %s returning id""",
                                              (part_key, solenium["id"])).fetchone()["id"])
            _set_cover(connection, library_id, part_key, *cover)
        assert emptied == sorted(emptied), "the marked part comes first by its id"
        carry_on_join(connection, [(0, key, part_id, None) for part_id in emptied])
        assert _shown_cover(connection, library_id, key) == ("/covers/chosen.jpg", _CHOSEN)
        connection.rollback()


def test_saved_artboxes_with_other_further_covers_keep_the_parts_apart_and_the_same_pictures_join_them(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    key = solenium["album_key"]
    front, back, other = "/covers/front.jpg", "/covers/back.jpg", "/covers/other.jpg"
    for parts_covers, joined in (((front, other), False), ((front,), False), ((front, back), True)):
        on_album, on_part = _artbox(front, back, by_app=False), _artbox(*parts_covers, by_app=False)
        with isolatedPostgres._connect(setup_url) as connection:
            part_key, _release = _joined_by_one_release(connection, library_id, solenium)
            _set_cover(connection, library_id, key, front, on_album)
            _set_cover(connection, library_id, part_key, front, on_part)
            refresh_album_separation_parts(connection, library_id, [solenium["id"]], OFF)
            family = _family(connection, library_id, key)
            assert family == {key: 19} if joined else sorted(family.values()) == [9, 10], parts_covers
            assert _shown_cover(connection, library_id, key) == (front, on_album)
            if not joined:
                assert _shown_cover(connection, library_id, part_key) == (front, on_part), "nothing is lost"
            connection.rollback()


def _cover(connection, library_id, key, *, cover_path, url=None):
    metadata = {"cover_selection_origin": "user", **({"remote_cover_url": url} if url else {})}
    connection.execute("update library.local_albums set cover_path = %s, metadata = metadata || %s"
                       " where library_id = %s and album_key = %s", (cover_path, Jsonb(metadata), library_id, key))


def test_a_cover_the_user_chose_goes_to_the_part_whole_so_one_release_joins_them_again(library):  # noqa: F811
    from tests.py.test_album_separation_release_order_postgres import _musicbrainz_release

    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    key = solenium["album_key"]
    for cover in ({"cover_path": "/covers/front.jpg"},
                  {"cover_path": "/covers/web.jpg", "url": "https://covers.example/web.jpg"}):
        with isolatedPostgres._connect(setup_url) as connection:
            _cover(connection, library_id, key, **cover)
            part_key = _split(connection, library_id, solenium)
            assert connection.execute("select cover_path from library.local_albums where library_id = %s"
                                      " and album_key = %s", (library_id, part_key)).fetchone()["cover_path"] \
                == cover["cover_path"], "the part's cover is the album's file"
            _musicbrainz_release(connection, library_id, _family(connection, library_id, key))
            refresh_album_separation_parts(connection, library_id, [solenium["id"]], OFF)
            assert _family(connection, library_id, key) == {key: 19}, cover
            connection.rollback()


def test_a_held_familys_cover_or_artwork_becoming_equal_queues_it_again(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    key = solenium["album_key"]
    with isolatedPostgres._connect(setup_url) as connection:
        part_key = _split(connection, library_id, solenium)
        connection.execute("delete from library.album_separation_due where library_id = %s", (library_id,))
        due = lambda: _due(connection, library_id)
        _cover(connection, library_id, part_key, cover_path="/covers/other.jpg")
        assert solenium["id"] in due(), "a chosen cover of a family with parts queues it"
        connection.execute("delete from library.album_separation_due where library_id = %s", (library_id,))
        connection.execute("update library.local_albums set last_seen_at = now() where library_id = %s"
                           " and album_key = %s", (library_id, part_key))
        assert due() == set(), "a write that changes no cover queues nothing"
        part_id = connection.execute("select id from library.local_albums where library_id = %s and album_key = %s",
                                     (library_id, part_key)).fetchone()["id"]
        connection.execute("""insert into library.local_album_additional_artworks
            (album_id, slot, position, source_kind, remote_url) values (%s, 1, 1, 'remote', 'https://covers.example/b.jpg')""",
                           (part_id,))
        assert solenium["id"] in due(), "additional artwork of a family with parts queues it"
        connection.rollback()


def test_a_held_family_is_queued_again_when_its_further_covers_become_equal_and_then_joins(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    key = solenium["album_key"]
    front, back, other = "/covers/front.jpg", "/covers/back.jpg", "/covers/other.jpg"
    with isolatedPostgres._connect(setup_url) as connection:
        part_key, _release = _joined_by_one_release(connection, library_id, solenium)
        _set_cover(connection, library_id, key, front, _artbox(front, back, by_app=False))
        _set_cover(connection, library_id, part_key, front, _artbox(front, other, by_app=False))
        refresh_album_separation_parts(connection, library_id, [solenium["id"]], OFF)
        assert len(_family(connection, library_id, key)) == 2, "their further covers differ"
        # The same pictures saved again have new ids; that is no other choice.
        for paths, queued in (((front, other), False), ((front, back), True)):
            connection.execute("delete from library.album_separation_due where library_id = %s", (library_id,))
            _set_cover(connection, library_id, part_key, front, _artbox(*paths, by_app=False))
            assert (solenium["id"] in _due(connection, library_id)) is queued, paths
        refresh_album_separation_parts(connection, library_id, [solenium["id"]], OFF)
        assert _family(connection, library_id, key) == {key: 19}
        connection.rollback()


def test_a_held_family_is_queued_again_when_an_old_mark_becomes_a_real_choice_of_the_same_cover(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    key = solenium["album_key"]
    with isolatedPostgres._connect(setup_url) as connection:
        part_key, _release = _joined_by_one_release(connection, library_id, solenium)
        _set_cover(connection, library_id, key, "/covers/album.jpg", _OLD_MARK)
        _set_cover(connection, library_id, part_key, "/covers/part.jpg", _OLD_MARK)
        refresh_album_separation_parts(connection, library_id, [solenium["id"]], OFF)
        assert len(_family(connection, library_id, key)) == 2, "two old marks on different covers"
        # Covers the app adds behind the first change nothing the family is compared by.
        for metadata, queued in (({**_artbox("/covers/part.jpg", "/covers/more.jpg", by_app=True), **_OLD_MARK}, False),
                                 (_CHOSEN, True)):
            connection.execute("delete from library.album_separation_due where library_id = %s", (library_id,))
            _set_cover(connection, library_id, part_key, "/covers/part.jpg", metadata)
            assert (solenium["id"] in _due(connection, library_id)) is queued, metadata
        refresh_album_separation_parts(connection, library_id, [solenium["id"]], OFF)
        assert _family(connection, library_id, key) == {key: 19}
        assert _shown_cover(connection, library_id, key)[0] == "/covers/part.jpg", "the cover really chosen"
        connection.rollback()


def test_three_parts_becoming_two_carry_the_emptied_parts_choices_to_the_part_that_took_its_tracks(library):  # noqa: F811
    from music_app.services.album_part_carry_over import carry_on_join

    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    key = solenium["album_key"]
    with isolatedPostgres._connect(setup_url) as connection:
        part_key = _split(connection, library_id, solenium)
        other_key = key + "::part::0123456789ab"
        other = connection.execute("""insert into library.local_albums (library_id, artist_id, album_key, title)
            select library_id, artist_id, %s, title from library.local_albums where id = %s returning id""",
                                   (other_key, solenium["id"])).fetchone()["id"]
        connection.execute("""insert into library.musicbrainz_contribution_flags
            (library_id, target_kind, album_key, source, reason) values (%s, 'album', %s, 'manual', 'owner_marked')""",
                           (library_id, other_key))
        carry_on_join(connection, [(0, part_key, other, None)])
        assert connection.execute("select count(*) as n from library.musicbrainz_contribution_flags"
                                  " where library_id = %s and album_key = %s", (library_id, part_key)).fetchone()["n"] == 1
        connection.rollback()


def test_the_repair_lists_what_it_would_copy_per_part_and_only_what_a_part_lacks(library):  # noqa: F811
    from music_app.services.album_part_carry_over import repair_earlier_splits

    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    key = solenium["album_key"]
    with isolatedPostgres._connect(setup_url) as connection:
        _choices(connection, library_id, key, _account(connection))
        part_key = _split(connection, library_id, solenium)
        connection.execute("delete from app.album_ratings where library_id = %s and album_key = %s",
                           (library_id, part_key))
        connection.execute("update library.local_albums set first_seen_at = now() + interval '1 hour'"
                           " where library_id = %s and album_key = %s", (library_id, part_key))
        lines: list[str] = []
        listed = repair_earlier_splits(connection, apply=False, report=lines.append, commit=False)
        ours = [item for item in listed if item["part_key"] == part_key]
        assert [(item["kind"], item["value"], item["proven"]) for item in ours] == [("album rating", "7", True)], \
            "only the rating the part lacks: the rest it holds already (copied at the split)"
        assert any("would copy" in line and "album rating" in line for line in lines)
        connection.rollback()


def test_a_null_rating_row_the_user_left_is_a_difference_for_a_join(library):  # noqa: F811
    from tests.py.test_album_separation_release_order_postgres import _musicbrainz_release

    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    key = solenium["album_key"]
    with isolatedPostgres._connect(setup_url) as connection:
        account = _account(connection)
        part_key = _split(connection, library_id, solenium)
        for album_key, rating in ((key, None), (part_key, 8)):
            connection.execute("""insert into app.album_ratings (account_id, library_id, album_key, rating, provenance)
                values (%s, %s, %s, %s, 'user')""", (account, library_id, album_key, rating))
        _musicbrainz_release(connection, library_id, _family(connection, library_id, key))
        refresh_album_separation_parts(connection, library_id, [solenium["id"]], OFF)
        assert sorted(_family(connection, library_id, key).values()) == [9, 10], "not rated by hand vs 8: apart"
        connection.rollback()


def test_a_new_part_never_inherits_its_albums_copy_link(library):  # noqa: F811
    """A copy link (copy_folder_links) is worked out from an album's own tracks, before the split: the part's
    tracks were never checked, so the part takes no link of its album's and is no duplicate by it."""
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    key = solenium["album_key"]
    with isolatedPostgres._connect(setup_url) as connection:
        link = {"album_id": 1, "album_key": "a::source"}
        connection.execute("update library.local_albums set metadata = metadata || %s where id = %s",
                           (Jsonb({"stray_duplicate_of": link, "incomplete_copy_of": link}), solenium["id"]))
        part_key = _split(connection, library_id, solenium)
        metadata = connection.execute("select metadata from library.local_albums where library_id = %s"
                                      " and album_key = %s", (library_id, part_key)).fetchone()["metadata"]
        assert "stray_duplicate_of" not in metadata and "incomplete_copy_of" not in metadata
        connection.rollback()
