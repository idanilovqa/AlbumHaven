"""Album types and artist subsections on real isolated PostgreSQL (migrations 0600 and 0601): the stored type follows
its sources by key, and a layout save is atomic, revisioned and never crosses a fixed section."""
from __future__ import annotations

import itertools
import json
import re
import uuid
from types import SimpleNamespace

import pytest

from music_app.services.album_types_postgres import (
    ALBUM_TYPES, choose_album_types, project_album_type, project_album_types, type_fields,
)
from music_app.services.artist_subsections_postgres import PARENT_SECTIONS, LayoutRejected, save_layout
from music_app.services.library_browse_postgres import _album_musicbrainz_detail
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_artist_migration_postgres import leave_setup_database_migrated  # noqa: F401
from tests.py.test_musicbrainz_release_identity_postgres import _seed

pytestmark = pytest.mark.usefixtures("leave_setup_database_migrated")
_numbers = itertools.count(1)


@pytest.fixture(scope="module")
def library():
    with pytest.MonkeyPatch.context() as patch:
        setup_url, _repository, _ids, _albums = _seed(patch)
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select id from library.libraries where library_kind = 'local'").fetchone()["id"]
        account_id = connection.execute("select account_id from app.bootstrap_owners").fetchone()["account_id"]
    return SimpleNamespace(url=setup_url, id=library_id, account=account_id,
                           config={"ALBUM_HAVEN_APP_DATABASE_URL": setup_url},
                           connect=lambda _url: isolatedPostgres._connect(setup_url))


def _sql(library, statement, params=None):
    with isolatedPostgres._connect(library.url) as connection:
        cursor = connection.execute(statement, params or {})
        return cursor.fetchall() if cursor.description else []


def _artist(library):
    number = next(_numbers)
    return _sql(library, "insert into library.local_artists (library_id, artist_key, name) values (%s, %s, %s)"
                " returning id, artist_key, name", (library.id, f"lantern choir {number}", f"Lantern Choir {number}"))[0]


def _album(library, artist=None):
    key = f"type-album-{next(_numbers)}"
    row = _sql(library, "insert into library.local_albums (library_id, artist_id, album_key, title) values (%s, %s, %s, %s)"
               " returning id", (library.id, artist["id"] if artist else None, key, key))[0]
    return SimpleNamespace(id=row["id"], key=key)


def _group(library, primary="Album", secondary=(), title="Paper Harbour", disambiguation=None):
    mbid = str(uuid.uuid4())
    _sql(library, "insert into integration.musicbrainz_release_groups (mbid, title, primary_type, secondary_types,"
         " disambiguation, refreshed_at) values (%s, %s, %s, %s, %s, now())",
         (mbid, title, primary, list(secondary), disambiguation))
    return mbid


def _decide(library, album, group=None, *, diagnostic="no_title_match", signals=()):
    _sql(library, "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
         " diagnostic, signals, matcher_version, observed_at) values (%s, %s, %s, %s, %s, %s, 1, now())"
         " on conflict (library_id, album_key) do update set state = excluded.state,"
         " release_group_mbid = excluded.release_group_mbid, diagnostic = excluded.diagnostic, signals = excluded.signals",
         (library.id, album.key, "release_group" if group else "unresolved", group,
          None if group else diagnostic, list(signals)))


def _discogs(library, album, formats, *, master=None, table="local_album_discogs_lookups"):
    release = next(_numbers) + 900_000
    _sql(library, "insert into integration.discogs_releases (id, master_id, title, formats, refreshed_at)"
         " values (%s, %s, 'T', %s, now())", (release, master, json.dumps(formats)))
    if table == "local_album_discogs_lookups":
        _sql(library, "insert into library.local_album_discogs_lookups (library_id, album_key, state, discogs_release_id,"
             " searched_signature, observed_at) values (%s, %s, 'found', %s, 'x', now())", (library.id, album.key, release))
    else:
        _sql(library, "insert into library.local_album_discogs_releases (library_id, album_key, discogs_release_id,"
             " observed_at) values (%s, %s, %s, now())", (library.id, album.key, release))
    return release


def _stored(library, album):
    rows = _sql(library, "select album_type, parent_section, source, release_key from library.local_album_types"
                " where album_id = %s", (album.id,))
    return tuple(rows[0].values()) if rows else None


def _typed(library, primary, secondary=(), artist=None):
    album = _album(library, artist)
    group = _group(library, primary, secondary)
    _decide(library, album, group)
    album.group, album.release_key = group, f"mb:{group}"
    return album


@pytest.mark.parametrize("primary,secondary,box,expected", [
    ("Album", [], False, "studio"), ("EP", [], False, "ep"), ("Single", [], False, "single"),
    ("Broadcast", [], False, "broadcast"), ("Other", [], False, "other"), (None, [], False, None), ("", None, False, None),
    ("Album", ["Compilation", "Live"], False, "live"), ("Album", ["Live", "Demo"], False, "demo"),
    ("EP", ["Live"], False, "live"), ("Album", ["Remix", "Soundtrack"], False, "soundtrack"),
    ("Album", ["Compilation", "Soundtrack"], False, "compilation"), ("Album", ["DJ-mix"], False, "dj_mix"),
    ("Album", ["Mixtape/Street"], False, "mixtape_street"), ("Album", ["Spokenword"], False, "spokenword"),
    ("Other", ["Interview"], False, "interview"), ("Other", ["Audiobook"], False, "audiobook"),
    ("Album", ["Audio drama"], False, "other"), ("Single", ["Audio drama"], False, "single"),
    (None, ["Live"], False, "live"), ("Album", ["Split"], False, "split"),
    ("Album", ["Compilation", "Live"], True, "boxset"), (None, [], True, "boxset"),
])
def test_one_type_by_precedence(library, primary, secondary, box, expected):
    assert _sql(library, "select library.album_type_of(%s::text, %s::text[], %s) as found",
                (primary, secondary, box))[0]["found"] == expected


@pytest.mark.parametrize("formats,expected", [
    ([{"name": "CD", "descriptions": ["Album", "Compilation"]}], "compilation"),
    ([{"name": "Vinyl", "descriptions": ["LP", "Album"]}], "studio"), ([{"name": "Vinyl", "descriptions": ["LP"]}], "studio"),
    ([{"name": "Vinyl", "descriptions": ["LP", "EP"]}], "ep"), ([{"name": "CD", "descriptions": ["Mini-Album"]}], "ep"),
    ([{"name": "CD", "descriptions": ["Maxi-Single"]}], "single"),
    ([{"name": "CDr", "descriptions": ["Mixtape"]}], "mixtape_street"), ([{"name": "CD", "descriptions": ["Mixed"]}], "dj_mix"),
    ([{"name": "Box Set", "descriptions": []}, {"name": "CD", "descriptions": ["Album"]}], "boxset"),
    ([{"name": "CD", "descriptions": ["Reissue"]}], None), ([{"name": "CD"}], None), ([], None), (None, None), ({}, None),
])
def test_a_discogs_release_in_the_same_types(library, formats, expected):
    assert _sql(library, "select library.discogs_album_type(%s::jsonb) as found",
                (None if formats is None else json.dumps(formats),))[0]["found"] == expected


def test_the_database_and_the_service_name_the_same_types_and_sections(library):
    checks = {row["conname"]: row["body"] for row in _sql(
        library, "select conname, pg_get_constraintdef(oid) as body from pg_constraint where conname in"
        " ('local_album_type_choices_type_check', 'artist_subsections_parent_section_check')")}
    listed = {name: set(body.split("'")[1::2]) for name, body in checks.items()}
    assert listed == {"local_album_type_choices_type_check": set(ALBUM_TYPES),
                      "artist_subsections_parent_section_check": set(PARENT_SECTIONS)}
    sections = set()
    for album_type in sorted(ALBUM_TYPES):
        album = _album(library)
        _decide(library, album)
        choose_album_types(library.config, {album.key: album_type}, account_id=library.account, connect=library.connect)
        sections.add(_stored(library, album)[1])
    assert sections == PARENT_SECTIONS


def test_the_stored_type_follows_each_source_in_order(library):
    album = _album(library)
    assert _stored(library, album) is None, "still waiting for its lookup"
    _decide(library, album, diagnostic="budget_exhausted")
    assert _stored(library, album) is None, "an unfinished lookup is still waiting"
    _decide(library, album)
    assert _stored(library, album) == ("unknown", "unknown", None, f"album:{album.id}")

    release = _discogs(library, album, [{"name": "CD", "descriptions": ["Compilation"]}], master=71)
    assert _stored(library, album) == ("compilation", "compilation", "discogs", "discogs-master:71")
    _sql(library, "update integration.discogs_releases set formats = '[{\"name\": \"CD\", \"descriptions\": [\"EP\"]}]',"
         " master_id = null where id = %s", (release,))
    assert _stored(library, album) == ("ep", "studio_ep", "discogs", f"discogs-release:{release}")

    group = _group(library, "Album", ["Live"])
    _decide(library, album, group)
    assert _stored(library, album) == ("live", "live", "musicbrainz", f"mb:{group}")
    _sql(library, "update integration.musicbrainz_release_groups set secondary_types = '{Demo}' where mbid = %s", (group,))
    assert _stored(library, album)[0] == "demo"
    # A release group without a type leaves the type to Discogs, and still is the release.
    _sql(library, "update integration.musicbrainz_release_groups set primary_type = null, secondary_types = '{}'"
         " where mbid = %s", (group,))
    assert _stored(library, album) == ("ep", "studio_ep", "discogs", f"mb:{group}")
    _sql(library, "delete from library.local_album_discogs_lookups where album_key = %s", (album.key,))
    assert _stored(library, album)[:3] == ("unknown", "unknown", None)
    _sql(library, "delete from library.local_album_musicbrainz_releases where album_key = %s", (album.key,))
    assert _stored(library, album) is None


def test_a_box_set_is_known_by_its_discs_its_comment_and_its_discogs_format(library):
    by_discs, by_comment, neither = (_album(library) for _ in range(3))
    _decide(library, by_discs, _group(library), signals=["box_set_discs"])
    _decide(library, by_comment, _group(library, secondary=["Compilation"], disambiguation="5‐CD box set"))
    _decide(library, neither, _group(library, title="Unboxed Settings"))
    fallback = _album(library)
    _discogs(library, fallback, [{"name": "Box Set", "descriptions": []}], table="local_album_discogs_releases")
    assert [_stored(library, album)[0] for album in (by_discs, by_comment, neither, fallback)] == [
        "boxset", "boxset", "studio", "boxset"]


def test_only_the_albums_a_write_touches_are_refreshed_and_only_a_change_is_written(library):
    touched, untouched = _typed(library, "Album"), _typed(library, "EP")
    stamp = "select updated_at from library.local_album_types where album_id = %s"
    before = [_sql(library, stamp, (album.id,))[0]["updated_at"] for album in (touched, untouched)]
    _sql(library, "update library.local_album_musicbrainz_releases set observed_at = now() where album_key = %s",
         (touched.key,))
    assert [_sql(library, stamp, (album.id,))[0]["updated_at"] for album in (touched, untouched)] == before
    _sql(library, "update integration.musicbrainz_release_groups set primary_type = 'Single' where mbid = %s", (touched.group,))
    after = [_sql(library, stamp, (album.id,))[0]["updated_at"] for album in (touched, untouched)]
    assert after[0] > before[0] and after[1] == before[1]


def test_an_answer_stored_again_as_it_was_refreshes_nothing_and_a_changed_one_does(library):
    album, group = _typed(library, "Album"), _group(library, "EP")
    # A type that is gone comes back only with a refresh.
    _sql(library, "delete from library.local_album_types where album_id = %s", (album.id,))
    _decide(library, album, album.group)
    assert _stored(library, album) is None
    for change, expected in (((group, ()), "ep"), ((group, ("box_set_discs",)), "boxset"), ((None, ()), "unknown")):
        _decide(library, album, change[0], signals=change[1])
        assert _stored(library, album)[0] == expected
    release = _discogs(library, album, [{"name": "CD", "descriptions": ["Single"]}])
    assert _stored(library, album)[0] == "single"
    _sql(library, "delete from library.local_album_types where album_id = %s", (album.id,))
    _sql(library, "update library.local_album_discogs_lookups set observed_at = now() where discogs_release_id = %s", (release,))
    assert _stored(library, album) is None
    # A lookup that ran out of its budget is unfinished, so the album waits for its type again.
    other = _album(library)
    _decide(library, other)
    _decide(library, other, diagnostic="budget_exhausted")
    assert _stored(library, other) is None


_MATCHED = [("refresh_album_types_by_key", place, table, "library_id, album_key", "1, 'album-' || n") for place, table in enumerate((
    "library.local_album_musicbrainz_releases", "library.local_album_discogs_lookups", "library.local_album_discogs_releases"))]
_MATCHED.append(("refresh_album_types_by_discogs_release", 0, "integration.discogs_releases", "id", "n"))


def _plan_nodes(plan):
    yield plan
    for child in plan.get("Plans", ()):
        yield from _plan_nodes(child)


@pytest.mark.parametrize("function, place, table, key, values", _MATCHED, ids=[row[2] for row in _MATCHED])
def test_many_changed_rows_are_matched_once_by_a_plan_made_for_one(library, function, place, table, key, values):
    """The function's own statement, over tables in place of a trigger's two, with the plan a session keeps."""
    source = _sql(library, "select prosrc from pg_proc where oid = %s::regprocedure", (f"library.{function}()",))[0]["prosrc"]
    joins = [part for part in re.sub(r"--[^\n]*", "", source).split(";") if re.search(r"new_rows\s+\w+\s+join\s+old_rows", part)]
    statement = joins[place][re.search(r"\b(with|select)\b", joins[place]).start():]
    statement = re.sub(r"\binto [\w, ]+?(?=\s+from\b)", "", statement)
    with isolatedPostgres._connect(library.url) as connection:
        for rows in ("old_rows", "new_rows"):
            connection.execute(f"create temp table {rows} on commit drop as select * from {table} limit 0")
            connection.execute(f"insert into {rows} ({key}) select {values} from generate_series(1, 1) n")
            connection.execute(f"analyze {rows}")
        connection.execute("set local plan_cache_mode = force_generic_plan")
        connection.execute(f"prepare matched as {statement}")
        connection.execute("execute matched")
        for rows in ("old_rows", "new_rows"):
            connection.execute(f"insert into {rows} ({key}) select {values} from generate_series(2, 500) n")
        plan = connection.execute("explain (analyze, format json) execute matched").fetchone()["QUERY PLAN"][0]["Plan"]
        connection.execute("deallocate matched")
        connection.rollback()
    nodes = list(_plan_nodes(plan))
    assert "Full" in {node.get("Join Type") for node in nodes}, plan
    assert sum(node.get("Rows Removed by Join Filter", 0) for node in nodes) == 0, "each row meets its own other form alone"


def test_a_session_that_changed_one_answer_then_refreshes_every_album_of_a_large_change(library):
    albums = [_typed(library, "Album") for _number in range(40)]
    found = [_album(library) for _number in range(40)]
    releases = [_discogs(library, album, [{"name": "CD", "descriptions": ["Album"]}]) for album in found]
    decide = "update library.local_album_musicbrainz_releases set signals = array['box_set_discs'] where album_key = any(%s)"
    reformat = "update integration.discogs_releases set formats = %s where id = any(%s)"
    single = json.dumps([{"name": "CD", "descriptions": ["Single"]}])
    with isolatedPostgres._connect(library.url) as connection:
        connection.execute(decide, ([albums[0].key],))
        connection.execute(reformat, (single, releases[:1]))
        connection.execute(decide, ([album.key for album in albums],))
        connection.execute(reformat, (single, releases))
    assert {_stored(library, album)[0] for album in albums} == {"boxset"}
    assert {_stored(library, album)[0] for album in found} == {"single"}


def test_a_matched_album_becoming_and_leaving_unknown_is_marked_for_problematic_files_with_its_label(library):
    from tests.py.test_musicbrainz_release_identity_postgres import _album_labels

    album = _album(library)
    marked = "select 1 from library.problematic_index_dirty_albums where album_id = %s"
    clear = "delete from library.problematic_index_dirty_albums where album_id = %s"

    def labels():
        with isolatedPostgres._connect(library.url) as connection:
            return (_album_labels(connection, library.id, album.id) or {}).get("labels") or []

    # Not matched: it has no type for that reason alone, so nothing is said of it and the index has nothing to redo.
    _sql(library, clear, (album.id,))
    _decide(library, album)
    assert _stored(library, album)[0] == "unknown" and not _sql(library, marked, (album.id,))
    assert "MBID: Unknown album type" not in labels()
    # Matched with a release group that has no type: the type stays unknown, the album is marked, the label is there.
    _sql(library, clear, (album.id,))
    _decide(library, album, _group(library, None))
    assert _stored(library, album)[0] == "unknown" and _sql(library, marked, (album.id,))
    assert labels() == ["MBID: Unknown album type"]
    # The match is taken away again, and the label with it.
    _sql(library, clear, (album.id,))
    _decide(library, album)
    assert _sql(library, marked, (album.id,)) and "MBID: Unknown album type" not in labels()
    # Matched once more: the user's choice takes the label off.
    _decide(library, album, _group(library, None))
    assert labels() == ["MBID: Unknown album type"]
    _sql(library, clear, (album.id,))
    assert choose_album_types(library.config, {album.key: "live"}, account_id=library.account, connect=library.connect) == {
        album.key: {"type_key": "live", "release_key": _stored(library, album)[3], "type_chosen": True}}
    assert _sql(library, marked, (album.id,)) and "MBID: Unknown album type" not in labels()
    # A typed album changing type is no matter of Problematic Files.
    _sql(library, clear, (album.id,))
    choose_album_types(library.config, {album.key: "ep"}, account_id=library.account, connect=library.connect)
    assert not _sql(library, marked, (album.id,))


def test_the_users_choice_outranks_a_later_answer_and_can_be_taken_back(library):
    album, typed = _album(library), _typed(library, "Album")
    _decide(library, album)
    choose = lambda choices: choose_album_types(library.config, choices, account_id=library.account, connect=library.connect)
    assert choose({album.key: "audiobook", typed.key: "live"}) is None, "a typed album refuses the whole save"
    assert _stored(library, album)[0] == "unknown"
    assert choose({"no-such-album": "live"}) is None
    choose({album.key: "audiobook"})
    _decide(library, album, _group(library, "Single"))
    assert _stored(library, album)[:3] == ("audiobook", "audiobook", "user")
    assert choose({album.key: None})[album.key]["type_key"] == "single"


def _beside(library, blocked, *, then):
    """Run `blocked` on a thread, wait until it waits for a lock, run `then`, and return what `blocked` answered."""
    import threading
    import time

    answer = []
    thread = threading.Thread(target=lambda: answer.append(blocked()))
    thread.start()
    deadline = time.monotonic() + 20
    # Any role sees the locks of another; what another role's session waits for, it does not.
    while not _sql(library, "select 1 from pg_locks join pg_stat_activity using (pid)"
                   " where not granted and datname = current_database()"):
        assert thread.is_alive() and time.monotonic() < deadline, "the second writer never waited for the first"
        time.sleep(0.05)
    then()
    thread.join(30)
    assert answer, "the second writer never finished"
    return answer[0]


def test_a_choice_and_a_source_s_answer_for_one_album_take_turns(library):
    choose = lambda choices: choose_album_types(library.config, choices, account_id=library.account, connect=library.connect)
    stays = lambda album: _sql(library, "select album_type from library.local_album_type_choices where album_id = %s", (album.id,))

    # The source is first: its type is stored and the choice, which never saw it, is refused and stores nothing.
    album, single = _album(library), _group(library, "Single")
    _decide(library, album)
    with isolatedPostgres._connect(library.url) as source:
        source.execute("update library.local_album_musicbrainz_releases set state = 'release_group', diagnostic = null,"
                       " release_group_mbid = %s where library_id = %s and album_key = %s", (single, library.id, album.key))
        assert _beside(library, lambda: choose({album.key: "demo"}), then=source.commit) is None
    assert (_stored(library, album)[0], _stored(library, album)[2], stays(album)) == ("single", "musicbrainz", [])

    # The choice is first: it is stored and shown, and the source's answer is kept under it, not lost.
    album, live = _album(library), _group(library, "Album", ["Live"])
    _decide(library, album)
    with isolatedPostgres._connect(library.url) as chooser:
        chooser.execute("select library.lock_choosable_album_types(%s)", ([album.id],))
        chooser.execute("insert into library.local_album_type_choices (album_id, album_type, chosen_by) values (%s, 'demo', %s)",
                        (album.id, library.account))
        _beside(library, lambda: _decide(library, album, live), then=chooser.commit)
    assert (_stored(library, album)[0], _stored(library, album)[2]) == ("demo", "user")
    assert choose({album.key: None})[album.key]["type_key"] == "live"


def _save(library, artist, revision, sections, albums=None):
    return save_layout(library.config, artist_id=artist["id"], revision=revision, sections=sections, albums=albums or {},
                       account_id=library.account, connect=library.connect)


def _section(ref, parent, name):
    return {"id": ref, "parent": parent, "name": name}


def test_a_layout_is_created_renamed_reassigned_and_deleted_as_one_save_each(library):
    artist = _artist(library)
    first, second = (_typed(library, "Album", artist=artist) for _ in range(2))
    saved, layout = _save(library, artist, 0, [_section("a", "studio_ep", "Early"), _section("b", "studio_ep", "Late")],
                          {first.release_key: "a", second.release_key: "b"})
    early, late = layout["sections"]
    assert saved and layout["revision"] == 1 and (early["name"], late["name"]) == ("Early", "Late")
    assert layout["albums"] == {first.release_key: early["id"], second.release_key: late["id"]}

    # Two names swap in one save; one album moves and one leaves.
    saved, layout = _save(library, artist, 1, [{**early, "name": "Late"}, {**late, "name": "Early"}],
                          {first.release_key: late["id"], second.release_key: None})
    assert saved and [section["name"] for section in layout["sections"]] == ["Late", "Early"]
    assert layout["albums"] == {first.release_key: late["id"]}

    saved, layout = _save(library, artist, 2, [{**early, "name": "Late"}])
    assert saved and layout["albums"] == {} and layout["revision"] == 3


def test_a_save_that_names_one_album_leaves_every_other_placement_as_it_was(library):
    artist = _artist(library)
    first, second, third = (_typed(library, "Album", artist=artist) for _ in range(3))
    _saved, layout = _save(library, artist, 0, [_section("a", "studio_ep", "Early"), _section("b", "studio_ep", "Late")],
                           {first.release_key: "a", second.release_key: "b"})
    early, late = layout["sections"]
    # The page showed only the third album (a search narrowed it): the save names that one alone.
    saved, layout = _save(library, artist, 1, [early, late], {third.release_key: early["id"]})
    assert saved and layout["albums"] == {
        first.release_key: early["id"], second.release_key: late["id"], third.release_key: early["id"]}


def test_a_stale_save_writes_nothing_and_returns_the_stored_layout(library):
    artist = _artist(library)
    _saved, stored = _save(library, artist, 0, [_section("a", "live", "Bootlegs")])
    assert _save(library, artist, 0, [_section("b", "live", "Radio")]) == (False, stored)
    assert _save(library, {"id": 2**40}, 0, []) == (False, None)


def test_an_album_never_joins_a_subsection_of_another_section(library):
    artist = _artist(library)
    live, unknown = _typed(library, "Album", ["Live"], artist), _album(library, artist)
    _decide(library, unknown)
    _saved, stored = _save(library, artist, 0, [_section("a", "studio_ep", "Early")])
    early = stored["sections"][0]
    for release_key in (live.release_key, f"album:{unknown.id}", "mb:none"):
        with pytest.raises(LayoutRejected) as rejected:
            _save(library, artist, 1, [early, _section("b", "live", "Radio")], {release_key: early["id"]})
        assert rejected.value.release_keys == [release_key]
    with pytest.raises(LayoutRejected):
        _save(library, artist, 1, [{**early, "parent": "live"}], {live.release_key: early["id"]})
    other = _artist(library)
    with pytest.raises(LayoutRejected):  # another artist's subsection
        _save(library, other, 0, [early])
    view = project_album_types(library.config, {"selected_artist": artist["name"]}, connect=library.connect)
    assert view["artist_sections"] == [{"artist": artist["name"], **stored}], "a refused save leaves no part of itself"


def test_an_assignment_survives_a_new_parent_and_follows_its_album_to_a_found_release(library):
    artist = _artist(library)
    album = _album(library, artist)
    _decide(library, album)
    choose_album_types(library.config, {album.key: "studio"}, account_id=library.account, connect=library.connect)
    _saved, layout = _save(library, artist, 0, [_section("a", "studio_ep", "Early")], {f"album:{album.id}": "a"})
    early = layout["sections"][0]["id"]
    group = _group(library, "Album")
    _decide(library, album, group)
    layout = lambda: project_album_types(library.config, {"selected_artist": artist["name"]},
                                         connect=library.connect)["artist_sections"][0]
    assert layout()["albums"] == {f"mb:{group}": early}
    # Its section changes: the assignment stays as it was for the user to decide.
    choose_album_types(library.config, {album.key: "live"}, account_id=library.account, connect=library.connect)
    assert layout()["albums"] == {f"mb:{group}": early}
    # While another album is that release, a re-decided album leaves the assignment with it.
    twin = _album(library, artist)
    _decide(library, twin, group)
    _decide(library, album, _group(library, "Album"))
    assert layout()["albums"] == {f"mb:{group}": early}


def test_a_view_gets_types_and_its_artists_layouts_in_two_statements_however_many_albums(library):
    artist, relative = _artist(library), _artist(library)
    albums = [_typed(library, "EP", artist=artist) for _ in range(3)]
    waiting = _album(library, artist)
    statements = []

    class Counting:
        def __init__(self, connection):
            self.connection = connection

        def __enter__(self):
            self.opened = self.connection.__enter__()
            return self

        def __exit__(self, *raised):
            return self.connection.__exit__(*raised)

        def execute(self, statement, params):
            statements.append(statement)
            return self.opened.execute(statement, params)

    cards = [{"key": album.key, "name": "T", "album_artist": artist["name"]} for album in [*albums, waiting]]
    view = {"selected_artist": artist["name"].upper(), "artist_groups": [{"artist": "x", "albums": cards}],
            "family_artist_groups": [{"artist": relative["name"], "albums": []}],
            "primary_artist_groups": [{"albums": [dict(cards[0])]}]}
    project_album_types(library.config, view, connect=lambda url: Counting(library.connect(url)))
    assert len(statements) == 2
    assert view["primary_artist_groups"][0]["albums"][0]["type_key"] == "ep"
    assert [card.get("type_key") for card in cards] == ["ep", "ep", "ep", None]
    assert view["artist_sections"] == [
        {"artist": name, "artist_id": owner["id"], "revision": 0, "sections": [], "albums": {}}
        for name, owner in ((artist["name"].upper(), artist), (relative["name"], relative))]
    assert "artist_sections" not in project_album_types(library.config, {"albums": []}, connect=library.connect)


def test_the_runtime_role_reads_types_and_saves_choices_and_layouts(library):
    artist = _artist(library)
    album = _album(library, artist)
    _decide(library, album)
    runtime_url = isolatedPostgres.resolve_isolated_database_urls()[1]
    runtime = lambda _url: isolatedPostgres._connect(runtime_url)
    assert choose_album_types(library.config, {album.key: "demo"}, account_id=library.account, connect=runtime)
    saved, _layout = save_layout(library.config, artist_id=artist["id"], revision=0, account_id=library.account,
                                 sections=[_section("a", "demo", "Tapes")], albums={f"album:{album.id}": "a"},
                                 connect=runtime)
    assert saved
    with isolatedPostgres._connect(runtime_url) as connection:
        rights = connection.execute("select array(select kind from unnest(array['select', 'insert', 'update', 'delete',"
                                    " 'truncate']) kind where has_table_privilege('library.local_album_types', kind)) as kinds")
        assert rights.fetchone()["kinds"] == ["select"], "only the refresh writes types"


def test_one_albums_own_payload_gets_the_type_the_user_chose_with_one_read(library):
    album = _album(library)
    _decide(library, album)
    choose_album_types(library.config, {album.key: "single"}, account_id=library.account, connect=library.connect)
    statements = []

    class Counting:
        def __init__(self, connection):
            self.connection = connection

        def __enter__(self):
            self.opened = self.connection.__enter__()
            return self

        def __exit__(self, *raised):
            return self.connection.__exit__(*raised)

        def execute(self, statement, params):
            statements.append(statement)
            return self.opened.execute(statement, params)

    detail = project_album_type(library.config, {"key": album.key}, connect=lambda url: Counting(library.connect(url)))
    assert detail == {"key": album.key, "type_key": "single", "release_key": f"album:{album.id}", "type_chosen": True}
    assert len(statements) == 1
    # Album Details has the same from the one statement behind its blocks, whatever else the album lacks.
    with isolatedPostgres._connect(library.url) as connection:
        stored = _album_musicbrainz_detail(connection, album.id)["type"]
        assert {"key": album.key, **type_fields(stored)} == detail
    # An entry that is no album of the library (a CUE sheet, a loose group) is left as it is.
    assert project_album_type(library.config, {"key": "cue-sheet::none"}, connect=library.connect) == {"key": "cue-sheet::none"}
    assert project_album_type(library.config, None, connect=library.connect) is None
