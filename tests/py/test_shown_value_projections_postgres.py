"""A decision on a correction changes what an album shows, on real isolated PostgreSQL: nothing the app has built of the
whole library is built again for it."""
from __future__ import annotations

import inspect

import pytest

from music_app.services import library_browse_postgres as browse, problematic_index, state
from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_corrections_postgres import _BONUS_ITEM, _bonus_disc, _corrections, _kept_apart, decide_album
from tests.py.test_musicbrainz_release_identity_postgres import NOW

ALBUM = "rel-cedar"


def follow_shown_values(library_state, config, keys):
    state.invalidate_shown_value_projections(library_state, config, affected_album_keys=keys)


def decide_and_look(monkeypatch, follow):
    """Undo, Redo and Approve of one album, each followed by ``follow``, as the app does; the Rules stay as built and as
    a rebuild would give them."""
    setup_url, repository, _ids = _corrections(monkeypatch)
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url, "ALBUM_HAVEN_PERSISTENCE_LIBRARY_BROWSE": "postgres"}
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("insert into library.ignored_versions (library_id, version_key)"
                           " select library_id, album_key from library.local_albums where album_key = %s", (ALBUM,))
    for name in ("_UTILITY_PROJECTION_CACHE", "_UTILITY_PROJECTION_GENERATIONS", "_UTILITY_COVER_CHANGES",
                 "_UTILITY_PROJECTION_REWARM"):
        monkeypatch.setattr(browse, name, {})
    queued, timers = [], []
    monkeypatch.setattr(state, "library_browse_postgres_is_effective", lambda _config: True)
    monkeypatch.setattr(state, "queue_journaled_relation_drain", lambda _config: queued.append("gallery"))
    monkeypatch.setattr(problematic_index, "queue_maintenance", lambda _repository: queued.append("problematic files"))
    monkeypatch.setattr(browse.PostgresLibraryBrowseRepository, "queue_utility_projection_prewarm",
                        lambda _self, kind: queued.append(kind))

    class Rewarm:
        def __init__(self, _seconds, _run, args):
            timers.append(args[0])

        def start(self):
            pass

    monkeypatch.setattr(browse, "Timer", Rewarm)
    pages = browse.PostgresLibraryBrowseRepository(config, connect=isolatedPostgres._connect)
    rules = pages.build_utility_rules_payload()
    assert ALBUM in str(rules), "the album is under a rule"
    for kind in ("duplicate-absence", "relation-alias-maps"):
        browse._UTILITY_PROJECTION_CACHE[(setup_url, kind)] = {"fingerprint": "built"}
    browse._UTILITY_PROJECTION_REWARM[(setup_url, "rules")] = lambda: None
    built = dict(browse._UTILITY_PROJECTION_CACHE)

    library_state = {}
    repository._on_change = lambda keys: follow(library_state, config, keys)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    repository.refresh(observed_at=NOW)
    for action, section in (("undo", "applied"), ("redo", "applied"), ("approve", "review")):
        before = _shown(setup_url)
        library_state["_view_payload_root_browse_cache"] = {"gallery": "as shown before"}
        queued.clear()
        assert decide_album(service, action, ALBUM, section) > 0
        if action == "approve":
            # A waiting change is shown at once; Approve only lets it be written, so there is nothing to follow.
            assert _shown(setup_url) == before and queued == [], "approve changes nothing the album shows"
            assert library_state["_view_payload_root_browse_cache"], "approve: the gallery stays as it is"
        else:
            assert _shown(setup_url) != before, f"{action} changes what the album shows"
            assert library_state["_view_payload_root_browse_cache"] == {}, f"{action}: the gallery shows the new values"
            assert library_state["targeted_inventory_album_keys"] == (ALBUM,)
            assert queued == ["gallery", "problematic files", "loose-tracks"], f"{action}: the marked albums are evaluated"
        kept = browse._UTILITY_PROJECTION_CACHE
        assert {key[1] for key, value in built.items() if kept.get(key) is not value} == set(), \
            f"{action}: nothing built of the whole library is dropped"
        assert timers == [], f"{action}: no rebuild is planned"
        assert pages._load_utility_rules_rows() and browse._utility_rules_projection_payload(
            pages._load_utility_rules_rows()) == rules, f"{action}: a rebuild would give the same Rules"


def _shown(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        tracks = connection.execute("select track_key, corrected_title, corrected_artist from library.local_tracks"
                                    " where track_key like 'rel-cedar-%' order by track_key").fetchall()
        albums = connection.execute("select corrected_title, corrected_album_artist, corrected_release_year"
                                    " from library.local_albums where album_key = %s", (ALBUM,)).fetchall()
    return [tuple(row.values()) for row in (*tracks, *albums)]


def test_undo_redo_and_approve_keep_what_is_built_of_the_whole_library(monkeypatch):
    decide_and_look(monkeypatch, follow_shown_values)


def test_the_check_fails_where_a_decision_drops_the_whole_librarys_projections(monkeypatch):
    # As a decision was followed before: every projection dropped, and the Rules built again seconds later.
    def drop_all(library_state, config, keys):
        follow_shown_values(library_state, config, keys)
        browse.invalidate_postgres_utility_projection_cache()

    with pytest.raises(AssertionError, match="nothing built of the whole library is dropped"):
        decide_and_look(monkeypatch, drop_all)


def _library_wide_sources(setup_url):
    """What the kept projections are built from: every album, song and file with its place, the Rules and the aliases."""
    pages = browse.PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": setup_url},
                                                   connect=isolatedPostgres._connect)
    with isolatedPostgres._connect(setup_url) as connection:
        songs = connection.execute(
            "select albums.album_key, tracks.id, tracks.disc_number, tracks.track_number, tracks.title, files.private_path"
            " from library.local_albums albums left join library.local_tracks tracks on tracks.album_id = albums.id"
            " left join library.local_track_files files on files.track_id = tracks.id"
            " order by albums.album_key, tracks.id, files.private_path").fetchall()
        aliases = pages._load_live_relation_alias_maps(connection=connection)
    return {"songs": [tuple(row.values()) for row in songs], "aliases": aliases,
            "rules": browse._utility_rules_projection_payload(pages._load_utility_rules_rows())}


def test_undo_and_redo_of_a_bonus_disc_move_no_song_so_what_is_built_of_the_library_still_holds(monkeypatch):
    # The item's decision only keeps the pair apart or lets it be joined again. Songs change their album when the files
    # are written, or when Log History takes a joined disc apart: both publish their albums themselves.
    setup_url, repository, _ids = _corrections(monkeypatch)
    _bonus_disc(setup_url)
    repository.refresh(observed_at=NOW)
    before = _library_wide_sources(setup_url)
    assert {row[0] for row in before["songs"]} >= {"rel-cedar", "rel-harbor"}

    for decision, state_before, apart in (("undone", "pending", 1), ("redo", "undone", 0)):
        assert repository.decide(decision=decision, from_states=(state_before,), rows=[_BONUS_ITEM],
                                 actor_account_id=None, observed_at=NOW) == 1
        assert len(_kept_apart(setup_url)) == apart, f"{decision} was taken"
        assert _library_wide_sources(setup_url) == before, f"{decision} moves no song"


def test_the_app_follows_changed_shown_values_that_way():
    import music_app

    source = inspect.getsource(music_app.create_asgi_app)
    follow = source[source.index("enable_background_correction_refresh(\n"):]
    assert "on_change=lambda album_keys: invalidate_shown_value_projections(" in follow[:500]
