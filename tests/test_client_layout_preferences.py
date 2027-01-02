"""Account/client presentation contracts; no live database required for validation."""
from datetime import date

import pytest
from music_app.services.client_layout_preferences import default_preferences, normalize_changes, normalize_profile, PostgresClientLayoutPreferences
from music_app.services.recent_albums import PostgresRecentAlbums


def test_layout_preferences_use_shared_postgres_pool_by_default():
    # The root HTML loads these on every request; a fresh connection costs 130-680 ms on Windows.
    from music_app.services import client_layout_preferences
    from music_app.services.postgres_connections import pooled_connection

    assert client_layout_preferences._connect is pooled_connection


def test_mobile_defaults_are_independent_from_desktop():
    mobile = default_preferences('mobile')
    desktop = default_preferences('web_desktop')
    assert mobile['galleryDisplayPreferences']['defaultGalleryDisplayMode'] == 'list'
    assert mobile['albumOpenMode'] == 'page'
    assert mobile['mobileGridColumns'] == 3
    assert desktop['mobileGridColumns'] == 2
    mobile['gallerySources']['hoard'] = False
    assert desktop['gallerySources']['hoard'] is True
    assert default_preferences('mobile')['gallerySources']['hoard'] is True


@pytest.mark.parametrize('changes', [
    {}, {'capabilities': ['admin']}, {'mobileGridColumns': True}, {'mobileGridColumns': 4},
    {'trackTableScalePercent': 99}, {'trackTableScalePercent': 161}, {'trackTableScalePercent': 1.3},
    {'galleryDisplayPreferences': {'defaultGalleryDisplayMode': 'list'}},
    {'gallerySources': {'main_library': True, 'new_arrivals': True, 'hoard': 1}},
    {'combineSimilarArtists': {'Northlight': 'true'}},
    {'playerAppearance': {'seekbarMode': 'waveform', 'waveformFillColor': 'url(bad)', 'waveformEdgeColor': '#ffffff'}},
])
def test_invalid_or_authorization_shaped_changes_are_rejected(changes):
    with pytest.raises(ValueError):
        normalize_changes(changes)


def test_valid_changes_are_partial_preference_families():
    assert normalize_changes({'mobileGridColumns': 3}) == {'mobileGridColumns': 3}
    assert normalize_changes({'trackTableScalePercent': 160}) == {'trackTableScalePercent': 160}
    assert default_preferences('mobile')['trackTableScalePercent'] == 100
    with pytest.raises(ValueError):
        normalize_profile('other-account')


class Connection:
    def __init__(self, rows):
        self.rows, self.calls = rows, []
    def __enter__(self):
        return self
    def __exit__(self, *_):
        pass
    def execute(self, sql, params=None):
        self.calls.append((sql, params))
        return self
    def fetchall(self):
        return self.rows
    def fetchone(self):
        return {'present': False, 'plays_from': date(2026, 12, 2)}


def test_loading_preferences_requires_and_queries_exact_account():
    connection = Connection([{'client_profile': 'mobile', 'preferences': {'mobileGridColumns': 3}}])
    repository = PostgresClientLayoutPreferences({'ALBUM_HAVEN_APP_DATABASE_URL': 'test'}, connect=lambda _: connection)
    result = repository.load_profiles(account_id=17)
    assert connection.calls[0][1] == (17,)
    assert result['mobile']['mobileGridColumns'] == 3
    assert result['web_desktop']['mobileGridColumns'] == 2
    with pytest.raises(ValueError):
        repository.load_profiles(account_id=None)


def test_page_render_reads_lease_the_shared_pool_instead_of_opening_a_connection():
    # Every HTML page (gallery, Admin, Account) loads layout preferences; a new connection per render
    # cost 110-590 ms on a loaded server against ~15 ms for a pooled read.
    from music_app.services.postgres_connections import pooled_connection

    config = {'ALBUM_HAVEN_APP_DATABASE_URL': 'test'}
    assert PostgresClientLayoutPreferences(config)._connect is pooled_connection
    assert PostgresRecentAlbums(config)._connect is pooled_connection


def test_recent_albums_query_scopes_account_and_library_and_bounds_work():
    connection = Connection([])
    repository = PostgresRecentAlbums({'ALBUM_HAVEN_APP_DATABASE_URL': 'test'}, connect=lambda _: connection)
    assert repository.load(account_id=17, library_id=23) == {
        'albums': [], 'album_count': 0, 'artist_count': 0, 'plays_from': '2026-12-02'}
    sql, parameters = connection.calls[1]
    assert parameters == {'account_id': 17, 'library_id': 23, 'days': 7, 'limit': 24}
    assert 'h.played_at >= now() - make_interval(days => %(days)s)' in sql
    assert 'integration.lastfm_plays' not in sql  # without the Last.fm history table, only the plays kept here
    with pytest.raises(ValueError):
        repository.load(account_id=17, library_id=23, period='decade')
    with pytest.raises(ValueError):
        repository.load(account_id=17, library_id=23, order='; drop table')
    assert 'h.account_id = %(account_id)s and h.library_id = %(library_id)s' in sql
    with pytest.raises(ValueError):
        repository.load(account_id=17, library_id=23, limit=10000)
