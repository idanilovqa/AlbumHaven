"""Home's Recent and Last.fm: the page's own settings reach the read, and the background read keeps going."""
from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch

from music_app import worker
from music_app.routes import client_layout_asgi
from music_app.services import recent_lastfm

LASTFM_ON = {"LASTFM_API_ENABLED": True, "LASTFM_API_KEY": "key", "LASTFM_API_SECRET": "secret"}


def test_opening_home_reads_lastfm_with_the_apps_own_lastfm_settings():
    """Owner (2026-12-30): Home never asked Last.fm, because the read was given the sign-in settings only."""
    seen = {}

    class Reader(recent_lastfm.RecentLastfmPlays):
        def refresh(self, **scope):
            seen.update(scope, enabled=recent_lastfm.lastfm_api_enabled(self._config), database=self._database_url)
            return 3

    request = SimpleNamespace(
        state=SimpleNamespace(current_actor=SimpleNamespace(account_id=1)),
        app=SimpleNamespace(state=SimpleNamespace(
            config=LASTFM_ON, auth_policy_config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://test"})))
    with patch.object(client_layout_asgi, "RecentLastfmPlays", Reader), \
            patch.object(client_layout_asgi, "_library_scope", lambda *_args: 2):
        response = client_layout_asgi.refresh_recent_from_lastfm(request)
    assert response.body == b'{"new_plays":3}'
    assert seen == {"account_id": 1, "library_id": 2, "enabled": True, "database": "postgresql://test"}


def _run_job(refresh, due=(1, 9)):
    queued, warnings = [], []
    connection = SimpleNamespace(execute=lambda *_args: SimpleNamespace(
        fetchone=lambda: {"account_id": due[0], "library_id": due[1]} if due else None))
    context = SimpleNamespace(config=LASTFM_ON, checkpoint=lambda: None,
                              logger=SimpleNamespace(warning=lambda *args: warnings.append(args)))
    with patch.object(worker, "connection_factory", lambda _config: lambda: nullcontext(connection)), \
            patch.object(worker, "enqueue", lambda _config, kind, **options: queued.append((kind, options))), \
            patch.object(recent_lastfm.RecentLastfmPlays, "refresh", refresh), \
            patch.object(recent_lastfm.RecentLastfmPlays, "read_older", lambda _self, **_scope: 0):
        recent_lastfm.run_recent_lastfm_job(context)
    return queued, warnings


def _next(seconds):
    return [(recent_lastfm.RECENT_LASTFM_JOB_KIND, {"dedupe_key": "next", "delay_seconds": seconds})]


def test_each_background_run_reads_one_due_account_and_the_next_follows_at_once():
    read = []
    queued, warnings = _run_job(lambda _self, **scope: read.append(tuple(scope.values())))
    assert (read, queued, warnings) == ([(1, 9)], _next(recent_lastfm.NEXT_ACCOUNT_SECONDS), [])


def test_with_no_account_due_the_next_look_is_a_minute_later():
    read = []
    queued, _warnings = _run_job(lambda _self, **scope: read.append(scope), due=None)
    assert (read, queued) == ([], _next(recent_lastfm.IDLE_SECONDS))


def test_one_accounts_failure_stops_neither_the_others_nor_the_next_run():
    def refresh(_self, **_scope):
        raise RuntimeError("Last.fm is down")

    queued, warnings = _run_job(refresh)
    assert (queued, len(warnings)) == (_next(recent_lastfm.NEXT_ACCOUNT_SECONDS), 1)


def test_the_years_older_plays_are_read_page_by_page_and_a_stopped_read_goes_on():
    """Owner (2027-01-01): Last 6 months and Last year knew the plays of the last 30 days only."""
    day, now = 86400, 1_800_000_000
    played = [now - ago * day for ago in (1, 2, 2, 50, 200, 360, 400)]  # two plays in one second stand on a page's edge
    kept, saved, asked = [], {"read_from": None}, []

    def page(_config, *, session, after, before):
        del session
        asked.append(before)
        left = sorted((play for play in played if after < play < before), reverse=True)
        return [SimpleNamespace(timestamp=play, artist="A", track="T", album="") for play in left[:2]], -(-len(left) // 2)

    def execute(sql, parameters):
        if sql is recent_lastfm._SAVE_READ_FROM_SQL:
            saved["read_from"] = parameters["read_from"]
        elif sql is recent_lastfm._STORE_SQL:
            kept.extend(parameters["times"])
        return SimpleNamespace(fetchone=lambda: dict(saved), rowcount=0)

    connection = SimpleNamespace(execute=lambda sql, parameters=None: execute(sql, parameters))
    plays = recent_lastfm.RecentLastfmPlays({**LASTFM_ON, "ALBUM_HAVEN_APP_DATABASE_URL": "x"}, connect=lambda _url: nullcontext(connection))
    stops = iter([None, RuntimeError("stopped")])

    def stop_after_one_page():
        if stop := next(stops):
            raise stop

    with patch.object(recent_lastfm, "get_lastfm_scrobbles_between", page), \
            patch.object(recent_lastfm, "get_saved_lastfm_session", lambda *_args, **_scope: object()), \
            patch.object(recent_lastfm.time, "time", lambda: now):
        scope = {"account_id": 1, "library_id": 2}
        try:
            plays.read_older(**scope, checkpoint=stop_after_one_page)
        except RuntimeError:
            pass
        assert len(asked) == 1 and saved["read_from"] < now
        plays.read_older(**scope, checkpoint=lambda: None)
        assert set(kept) == {play for play in played if play > now - recent_lastfm.KEEP_DAYS * day}
        assert saved["read_from"] == now - recent_lastfm.KEEP_DAYS * day
        asked.clear()
        plays.read_older(**scope, checkpoint=lambda: None)
        assert asked == []  # once per account


def test_nothing_is_queued_at_startup_where_lastfm_is_not_set_up():
    queued = []
    with patch.object(worker, "enqueue", lambda _config, kind, **options: queued.append(kind)):
        recent_lastfm.ensure_recent_lastfm_queued({})
        assert queued == []
        recent_lastfm.ensure_recent_lastfm_queued(LASTFM_ON)
    assert queued == [recent_lastfm.RECENT_LASTFM_JOB_KIND]


def test_the_long_release_jobs_never_hold_up_the_plays():
    from music_app.worker import load_registry

    kinds = load_registry().kinds
    plays = kinds[recent_lastfm.RECENT_LASTFM_JOB_KIND].lane
    assert plays not in {kinds["releases.refresh"].lane, kinds["releases.covers"].lane}
