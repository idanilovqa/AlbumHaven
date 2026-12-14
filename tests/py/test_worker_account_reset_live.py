"""The functional worker-account reset (tests/e2e/support/worker_account_reset.py) on real Postgres: it
puts the worker account's rows back byte for byte, the app's next reads answer as before the test,
another account's rows stay as they are, and a second restore writes nothing."""

import json

import pytest

from music_app.services.appearance_preferences_postgres import PostgresAppearancePreferencesRepository
from music_app.services.client_layout_preferences import PostgresClientLayoutPreferences
from tests.e2e.support import isolatedPostgres, worker_account_reset
from tests.py.test_appearance_preferences_postgres import aggregate_write
from tests.py.test_auth_locking_live import auth_lock_inventory  # noqa: F401

TRACK = {"playbackRef": "fixture-track", "title": "Fixture"}


def _rows(connection, account_id):
    """Every reset table's rows of one account, as the write guard fingerprints them (row text)."""
    return {
        table: sorted(row["fingerprint"] for row in connection.execute(
            f"select md5(saved::text) as fingerprint from {table} saved where saved.account_id = %s", (account_id,),
        ).fetchall())
        for table in worker_account_reset.TABLES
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
        snapshot = worker_account_reset.capture(connection, list(worker_account_reset.TABLES))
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
            "app.user_client_layout_preferences": {"deleted": 2, "inserted": 1},
            "app.user_appearance_preferences": {"deleted": 1, "inserted": 0},
            "app.playback_last_played": {"deleted": 0, "inserted": 1},
        }
        assert _rows(connection, fixture.owner_id) == before
        assert _rows(connection, fixture.target_id) == other
        # Restored rows are equal rows: a second restore writes nothing.
        assert all(not sum(table.values()) for table in worker_account_reset.restore(connection, snapshot).values())
    assert _reads(fixture, fixture.owner_id) == reads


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
            worker_account_reset.capture(connection, ["integration.lastfm_settings"])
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
            "app.user_client_layout_preferences": {"deleted": 1, "inserted": 1},
        }
        assert _rows(connection, fixture.owner_id) == before
