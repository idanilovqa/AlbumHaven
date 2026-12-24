"""The functional worker-account reset (tests/e2e/support/worker_account_reset.py) on real Postgres: it
puts the worker account's rows back byte for byte, the app's next reads answer as before the test,
another account's rows stay as they are, and a second restore writes nothing."""

import json

import pytest

from music_app.services.appearance_preferences_postgres import PostgresAppearancePreferencesRepository
from music_app.services.client_layout_preferences import PostgresClientLayoutPreferences
from music_app.services.lastfm import (
    clear_lastfm_settings, get_lastfm_user_timezone, get_saved_lastfm_session, save_lastfm_settings,
    save_lastfm_user_timezone,
)
from tests.e2e.support import isolatedPostgres, worker_account_reset
from tests.py.test_appearance_preferences_postgres import aggregate_write
from tests.py.test_auth_locking_live import auth_lock_inventory  # noqa: F401

TRACK = {"playbackRef": "fixture-track", "title": "Fixture"}
PREFERENCE_TABLES = ("app.user_client_layout_preferences", "app.user_appearance_preferences", "app.playback_last_played")


def _rows(connection, account_id):
    """Every reset table's rows of one account, as the write guard fingerprints them (row text)."""
    return {
        table: sorted(row["fingerprint"] for row in connection.execute(
            f"select md5(saved::text) as fingerprint from {table} saved where saved.account_id = %s", (account_id,),
        ).fetchall())
        for table in PREFERENCE_TABLES
    }


def _reads(fixture, account_id):
    return {
        "layout": PostgresClientLayoutPreferences(fixture.config).load_profiles(account_id=account_id),
        "appearance": PostgresAppearancePreferencesRepository(fixture.config).load_preferences(account_id=account_id),
    }


def test_live_restore_puts_the_worker_rows_back_exactly_and_the_app_reads_them_as_before(auth_lock_inventory):  # noqa: F811
    fixture = auth_lock_inventory
    layout = PostgresClientLayoutPreferences(fixture.config)
    display = {"galleryDisplayPreferences": {"defaultGalleryDisplayMode": "cards", "defaultGalleryScalePercent": 100}}
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert worker_account_reset.worker_account(connection) == fixture.owner_id
        connection.execute("""insert into app.playback_last_played
            (account_id, library_id, track, position_ms, duration_ms, updated_at)
            values (%s, %s, %s::jsonb, 1000, 2000, now() - interval '1 day')""",
            (fixture.owner_id, fixture.library_id, json.dumps(TRACK)))
    layout.save_changes(account_id=fixture.owner_id, profile="web_desktop", changes=display)
    layout.save_changes(account_id=fixture.target_id, profile="web_desktop", changes=display)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        before = _rows(connection, fixture.owner_id)
        snapshot = worker_account_reset.capture(connection, list(PREFERENCE_TABLES))
    reads = _reads(fixture, fixture.owner_id)

    # What a case does: change a saved row, add rows the image lacks, and remove one it had; another
    # account's change is not the reset's to undo.
    covers = {"galleryDisplayPreferences": {"defaultGalleryDisplayMode": "covers", "defaultGalleryScalePercent": 120}}
    layout.save_changes(account_id=fixture.owner_id, profile="web_desktop", changes=covers)
    layout.save_changes(account_id=fixture.owner_id, profile="mobile", changes=covers)
    PostgresAppearancePreferencesRepository(fixture.config).save_preferences(
        account_id=fixture.owner_id, preferences=aggregate_write(main_surface_color="#112233"), expected_revision=0)
    layout.save_changes(account_id=fixture.target_id, profile="web_desktop", changes=covers)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("delete from app.playback_last_played where account_id = %s", (fixture.owner_id,))
        other = _rows(connection, fixture.target_id)
        assert _rows(connection, fixture.owner_id) != before

        counts = worker_account_reset.restore(connection, snapshot)
        assert counts == {
            "app.user_client_layout_preferences": {"deleted": 1, "inserted": 0, "updated": 1},
            "app.user_appearance_preferences": {"deleted": 1, "inserted": 0, "updated": 0},
            "app.playback_last_played": {"deleted": 0, "inserted": 1, "updated": 0},
        }
        assert _rows(connection, fixture.owner_id) == before
        assert _rows(connection, fixture.target_id) == other
        # Restored rows are equal rows: a second restore writes nothing.
        assert all(not sum(table.values()) for table in worker_account_reset.restore(connection, snapshot).values())
    assert _reads(fixture, fixture.owner_id) == reads


def test_live_set_layout_makes_the_worker_layout_rows_exactly_the_given_profiles(auth_lock_inventory):  # noqa: F811
    """A cut performance piece's start (scripts/ci/run-performance-shard.ps1): the rows the app then reads are
    exactly the given ones, a profile not given is deleted, another account is untouched, and a second call
    writes nothing."""
    fixture = auth_lock_inventory
    layout = PostgresClientLayoutPreferences(fixture.config)
    cards = {"galleryDisplayPreferences": {"defaultGalleryDisplayMode": "cards", "defaultGalleryScalePercent": 100}}
    layout.save_changes(account_id=fixture.owner_id, profile="web_desktop", changes=cards)
    layout.save_changes(account_id=fixture.owner_id, profile="tv", changes=cards)
    layout.save_changes(account_id=fixture.target_id, profile="web_desktop", changes=cards)
    profiles = {
        "web_desktop": {"galleryDisplayPreferences": {"defaultGalleryDisplayMode": "covers", "defaultGalleryScalePercent": 100}},
        "mobile": {"galleryDisplayPreferences": {"defaultGalleryDisplayMode": "list", "defaultGalleryScalePercent": 100}},
    }
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        other = _rows(connection, fixture.target_id)
        assert worker_account_reset.set_layout(connection, profiles) == {
            "app.user_client_layout_preferences": {"deleted": 1, "inserted": 1, "updated": 1}}
        saved = {row["client_profile"]: row["preferences"] for row in connection.execute(
            "select client_profile, preferences from app.user_client_layout_preferences where account_id = %s",
            (fixture.owner_id,)).fetchall()}
        assert saved == profiles
        assert _rows(connection, fixture.target_id) == other
        assert worker_account_reset.set_layout(connection, profiles) == {
            "app.user_client_layout_preferences": {"deleted": 0, "inserted": 0, "updated": 0}}


def test_live_restore_refuses_a_capture_of_another_account_or_table(auth_lock_inventory):  # noqa: F811
    fixture = auth_lock_inventory
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        snapshot = worker_account_reset.capture(connection, ["app.user_client_layout_preferences"])
        stray = json.dumps({"account_id": fixture.owner_id, "rows": {"app.user_client_layout_preferences": [
            {"account_id": fixture.target_id, "client_profile": "web_desktop", "preferences": {}, "updated_at": "2026-01-01T00:00:00+00:00"},
        ]}})
        with pytest.raises(RuntimeError, match="another account's row"):
            worker_account_reset.restore(connection, stray)
        with pytest.raises(ValueError, match="not a worker-account reset table"):
            worker_account_reset.capture(connection, ["app.accounts"])
        with pytest.raises(RuntimeError, match="bootstrap owner changed"):
            worker_account_reset.restore(connection, json.dumps({**json.loads(snapshot), "account_id": fixture.target_id}))


def test_live_restore_keeps_each_value_s_exact_text(auth_lock_inventory):  # noqa: F811
    # jsonb keeps a numeric's scale and calls 1.50 equal to 1.5; the guard fingerprints the row text.
    fixture = auth_lock_inventory
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("""insert into app.user_client_layout_preferences (account_id, client_profile, preferences)
            values (%s, 'tv', '{"scale": 1.50}'::jsonb)""", (fixture.owner_id,))
        before = _rows(connection, fixture.owner_id)
        snapshot = worker_account_reset.capture(connection, ["app.user_client_layout_preferences"])
        assert '"scale": 1.50' in snapshot
        connection.execute("""update app.user_client_layout_preferences set preferences = '{"scale": 1.5}'::jsonb
            where account_id = %s and client_profile = 'tv'""", (fixture.owner_id,))
        assert worker_account_reset.restore(connection, snapshot) == {
            "app.user_client_layout_preferences": {"deleted": 0, "inserted": 0, "updated": 1},
        }
        assert _rows(connection, fixture.owner_id) == before


LOOP_TABLES = ["app.saved_loops", "app.saved_loop_orders", "integration.listen_history"]


def _fingerprints(connection, table, where, params):
    return sorted(row["fingerprint"] for row in connection.execute(
        f"select md5(saved::text) as fingerprint from {table} saved where {where}", params).fetchall())


def _loop(connection, fixture, key, parent=None):
    return connection.execute("""insert into app.saved_loops
        (account_id, library_id, loop_key, start_seconds, end_seconds, parent_loop_id, metadata)
        values (%s, %s, %s, 1.250, 2.500, %s, '{"name": "fixture"}'::jsonb) returning id""",
        (fixture.owner_id, fixture.library_id, key, parent)).fetchone()["id"]


def _track(connection, fixture):
    artist = connection.execute("""insert into library.local_artists (library_id, artist_key, name)
        values (%s, 'reset-artist', 'Reset') returning id""", (fixture.library_id,)).fetchone()["id"]
    album = connection.execute("""insert into library.local_albums (library_id, artist_id, album_key, title, metadata)
        values (%s, %s, 'reset-album', 'Reset', '{}') returning id""", (fixture.library_id, artist)).fetchone()["id"]
    return connection.execute("""insert into library.local_tracks (library_id, album_id, artist_id, track_key, title)
        values (%s, %s, %s, 'reset-track', 'Reset') returning id""", (fixture.library_id, album, artist)).fetchone()["id"]


def _sequence(connection, table):
    return connection.execute("select pg_sequence_last_value(pg_get_serial_sequence(%s, 'id')::regclass) as value",
                              (table,)).fetchone()["value"]


def test_live_restore_matches_loops_and_listens_by_key_with_their_identities_peaks_and_parents(auth_lock_inventory):  # noqa: F811
    fixture = auth_lock_inventory
    owner = (fixture.owner_id,)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        parent = _loop(connection, fixture, "image-parent")
        child = _loop(connection, fixture, "image-child", parent)
        kept = _loop(connection, fixture, "image-kept")
        connection.execute("""insert into app.saved_loop_waveform_peaks (saved_loop_id, sample_count, analyzer_version,
            file_size_bytes, modified_at_ns, left_peaks, right_peaks) values (%s, 2, 'v1', 10, 20, '{0.5,1}', '{0.25,1}')""",
            (kept,))
        connection.execute("""insert into integration.listen_history (library_id, account_id, track_key, played_at,
            device_id, session_id, measurement_version, measured_listened_seconds, max_measured_contiguous_seconds,
            last_sequence, finalized) values (%s, %s, 'track', now() - interval '1 hour', gen_random_uuid(),
            gen_random_uuid(), 'rendered-pcm-v1', 12.345678901234567, 12.345678901234567, 3, true)""",
            (fixture.library_id, fixture.owner_id))
        tables = {table: _fingerprints(connection, table, "saved.account_id = %s", owner) for table in LOOP_TABLES}
        peaks = _fingerprints(connection, "app.saved_loop_waveform_peaks", "true", ())
        sequences = {table: _sequence(connection, table) for table in ("app.saved_loops", "integration.listen_history")}
        snapshot = worker_account_reset.capture(connection, LOOP_TABLES)

        # A case cuts a loop from the parent, deletes the parent (its child loses its parent_loop_id), renames
        # the loop that has peaks, orders loops, plays a song and deletes the earlier listen.
        _loop(connection, fixture, "case-cut", parent)
        connection.execute("delete from app.saved_loops where id = %s", (parent,))
        assert connection.execute("select parent_loop_id from app.saved_loops where id = %s", (child,)).fetchone()["parent_loop_id"] is None
        connection.execute("""update app.saved_loops set metadata = '{"name": "renamed"}'::jsonb, updated_at = now()
            where id = %s""", (kept,))
        connection.execute("insert into app.saved_loop_orders (account_id, library_id, track_id) values (%s, %s, %s)",
                           (fixture.owner_id, fixture.library_id, _track(connection, fixture)))
        connection.execute("delete from integration.listen_history where account_id = %s", owner)
        connection.execute("""insert into integration.listen_history (library_id, account_id, track_key, played_at)
            values (%s, %s, 'case-track', now())""", (fixture.library_id, fixture.owner_id))

        counts = worker_account_reset.restore(connection, snapshot)
        assert counts["app.saved_loops"] == {"deleted": 1, "inserted": 1, "updated": 2}
        assert counts["integration.listen_history"] == {"deleted": 1, "inserted": 1, "updated": 0}
        assert counts["app.saved_loop_orders"] == {"deleted": 1, "inserted": 0, "updated": 0}
        assert {table: _fingerprints(connection, table, "saved.account_id = %s", owner) for table in LOOP_TABLES} == tables
        # The renamed loop was updated in place: its peaks row (on delete cascade) is the image's.
        assert _fingerprints(connection, "app.saved_loop_waveform_peaks", "true", ()) == peaks
        # The deleted parent came back under its own id, and the child points at it again.
        assert connection.execute("select parent_loop_id from app.saved_loops where id = %s", (child,)).fetchone()["parent_loop_id"] == parent
        # Identity sequences are left where the case left them: never lower than before.
        after = {table: _sequence(connection, table) for table in sequences}
        assert all(after[table] > sequences[table] for table in sequences)
        assert all(not sum(table.values()) for table in worker_account_reset.restore(connection, snapshot).values())


def test_live_listen_history_is_not_restored_under_a_lastfm_session(auth_lock_inventory):  # noqa: F811
    fixture = auth_lock_inventory
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        snapshot = worker_account_reset.capture(connection, ["integration.listen_history"])
        connection.execute("insert into integration.lastfm_sessions (account_id, provider_username) values (%s, 'fixture')",
                           (fixture.owner_id,))
        with pytest.raises(RuntimeError, match="under a Last.fm session"):
            worker_account_reset.restore(connection, snapshot)


LASTFM_TABLES = ["integration.listen_history", "integration.lastfm_sessions", "integration.lastfm_settings"]


def _connect_lastfm(fixture):
    save_lastfm_settings(fixture.config, {"username": "fixture", "session_key": "fixture-key"}, account_id=fixture.owner_id)
    assert get_saved_lastfm_session(fixture.config, account_id=fixture.owner_id) is not None


def test_live_lastfm_rows_are_restored_only_after_the_app_disconnects(auth_lock_inventory):  # noqa: F811
    fixture = auth_lock_inventory
    owner = (fixture.owner_id,)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        tables = {table: _fingerprints(connection, table, "saved.account_id = %s", owner) for table in LASTFM_TABLES}
        # Listen history first: the restore still puts the Last.fm rows back before it.
        snapshot = worker_account_reset.capture(connection, LASTFM_TABLES)

        # A case connects, plays a song and is scrobbled.
        _connect_lastfm(fixture)
        connection.execute("""insert into integration.listen_history (library_id, account_id, track_key, played_at)
            values (%s, %s, 'case-track', now())""", (fixture.library_id, fixture.owner_id))
        # Committed, as the case's writes are: the app's own connections lock the account row below.
        connection.commit()
        with pytest.raises(RuntimeError, match="connected to Last.fm"):
            worker_account_reset.restore(connection, snapshot)

        # The case disconnects through the app: a settings row and an inactive session stay behind.
        clear_lastfm_settings(fixture.config, account_id=fixture.owner_id)
        counts = worker_account_reset.restore(connection, snapshot)
        assert counts["integration.lastfm_settings"]["deleted"] == 1
        assert counts["integration.lastfm_sessions"]["deleted"] == 1
        assert counts["integration.listen_history"] == {"deleted": 1, "inserted": 0, "updated": 0}
        assert {table: _fingerprints(connection, table, "saved.account_id = %s", owner) for table in LASTFM_TABLES} == tables
        assert get_saved_lastfm_session(fixture.config, account_id=fixture.owner_id) is None
        assert all(not sum(table.values()) for table in worker_account_reset.restore(connection, snapshot).values())


def test_live_lastfm_settings_alone_are_restored_after_integrations_saves_a_timezone(auth_lock_inventory):  # noqa: F811
    fixture = auth_lock_inventory
    owner = (fixture.owner_id,)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        before = _fingerprints(connection, "integration.lastfm_settings", "saved.account_id = %s", owner)
        snapshot = worker_account_reset.capture(connection, ["integration.lastfm_settings"])
        # Opening Integrations saves the detected timezone: a settings row and no session.
        save_lastfm_user_timezone(fixture.config, "Europe/Berlin", account_id=fixture.owner_id)
        assert worker_account_reset.restore(connection, snapshot)["integration.lastfm_settings"]["deleted"] == 1
        connection.commit()  # The app reads through its own connections.
        assert _fingerprints(connection, "integration.lastfm_settings", "saved.account_id = %s", owner) == before
        assert get_lastfm_user_timezone(fixture.config, account_id=fixture.owner_id) == ""

        # A case that connects is refused: its session is not declared, and the guard reports it.
        save_lastfm_user_timezone(fixture.config, "Europe/Berlin", account_id=fixture.owner_id)
        _connect_lastfm(fixture)
        with pytest.raises(RuntimeError, match="connected to Last.fm"):
            worker_account_reset.restore(connection, snapshot)


def test_live_restore_refuses_a_capture_holding_an_active_lastfm_session(auth_lock_inventory):  # noqa: F811
    fixture = auth_lock_inventory
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        _connect_lastfm(fixture)
        snapshot = worker_account_reset.capture(connection, ["integration.lastfm_sessions"])
        clear_lastfm_settings(fixture.config, account_id=fixture.owner_id)
        with pytest.raises(RuntimeError, match="holds an active Last.fm session"):
            worker_account_reset.restore(connection, snapshot)


def test_live_restore_refuses_a_capture_above_its_identity_sequence(auth_lock_inventory):  # noqa: F811
    fixture = auth_lock_inventory
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        last = _sequence(connection, "app.saved_loops") or 0
        stray = json.dumps({"account_id": fixture.owner_id, "rows": {"app.saved_loops": [{
            "id": last + 1000, "account_id": fixture.owner_id, "library_id": fixture.library_id, "loop_key": "stray",
            "start_seconds": 1, "end_seconds": 2, "metadata": {},
            "created_at": "2026-01-01T00:00:00+00:00", "updated_at": "2026-01-01T00:00:00+00:00",
        }]}})
        with pytest.raises(RuntimeError, match="values its sequence never issued"):
            worker_account_reset.restore(connection, stray)


def test_live_playback_claims_are_restored_only_after_the_handover_hub_forgets_the_account(auth_lock_inventory):  # noqa: F811
    fixture = auth_lock_inventory
    owner = (fixture.owner_id,)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        before = _fingerprints(connection, "app.playback_claims", "saved.account_id = %s", owner)
        snapshot = worker_account_reset.capture(connection, ["app.playback_claims"])
        connection.execute("""insert into app.playback_claims
            (account_id, library_id, client_id, client_surface, token_digest, expires_at, track)
            values (%s, %s, gen_random_uuid(), 'private_web', %s, now() + interval '1 minute', '{}'::jsonb)""",
                           (fixture.owner_id, fixture.library_id, bytes(32)))
        connection.commit()
        with pytest.raises(RuntimeError, match="handover hub forgets the account"):
            worker_account_reset.restore(connection, snapshot)

        # A hub that still has the account's socket refuses, and the claim stays as the case left it.
        def busy(_account_id):
            raise RuntimeError("the app refused to forget the account's playback handover (409)")

        with pytest.raises(RuntimeError, match="409"):
            worker_account_reset.restore(connection, snapshot, forget_handover=busy)
        assert _fingerprints(connection, "app.playback_claims", "saved.account_id = %s", owner) != before

        forgotten = []
        counts = worker_account_reset.restore(connection, snapshot, forget_handover=forgotten.append)
        assert forgotten == [fixture.owner_id]
        assert counts["app.playback_claims"]["deleted"] == 1
        assert _fingerprints(connection, "app.playback_claims", "saved.account_id = %s", owner) == before
