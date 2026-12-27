"""A bonus disc's main album on a real isolated Postgres: the lowest-keyed album of the same artist decided to the same
release group on no single disc, or none. Read through 0465's index of bonus-disc decisions."""
from __future__ import annotations

from music_app.services import musicbrainz_corrections_postgres as corrections
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_corrections_scale_postgres import _add_albums
from tests.py.test_musicbrainz_release_identity_postgres import GROUP, NOW, _seed

_MAIN_SQL = f"""
    select {corrections._main_album_key_sql("decision", "bonus")} as main
    from library.local_album_musicbrainz_releases decision
    join library.local_albums bonus on bonus.library_id = decision.library_id and bonus.album_key = decision.album_key
    where decision.album_key = 'scale::3'"""
# Each album's bonus discs as the comparison reads them.
_BONUS_SQL = f"""
    select albums.album_key, {corrections._BONUS_DISCS_SQL} as bonus
    from library.local_albums albums
    join library.local_album_musicbrainz_releases decision
      on decision.library_id = albums.library_id and decision.album_key = albums.album_key
    where albums.album_key in ('scale::1', 'scale::2', 'scale::3') order by albums.album_key"""


def _answers(connection):
    bonus = {row["album_key"]: [disc["album_key"] for disc in row["bonus"] or []]
             for row in connection.execute(_BONUS_SQL).fetchall()}
    return connection.execute(_MAIN_SQL).fetchone()["main"], bonus


def test_a_bonus_disc_names_the_lowest_of_two_main_albums_and_none_once_they_are_gone(monkeypatch):
    setup_url, *_rest = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, 'Scale', %s)", (GROUP, NOW))
    _add_albums(setup_url, 1, 3)
    with isolatedPostgres._connect(setup_url) as connection:
        # Albums 1 and 2 are both whole editions of one group; album 3 is decided as its second disc.
        connection.execute("update integration.musicbrainz_releases set release_group_mbid = %s where mbid in"
                           " (select release_mbid from library.local_album_musicbrainz_releases"
                           "  where album_key in ('scale::1', 'scale::2', 'scale::3'))", (GROUP,))
        connection.execute("update library.local_album_musicbrainz_releases set release_group_mbid = %s"
                           " where album_key in ('scale::1', 'scale::2', 'scale::3')", (GROUP,))
        connection.execute("update library.local_album_musicbrainz_releases set disc_position = 2,"
                           " diagnostic = 'bonus_disc_of_local_album' where album_key = 'scale::3'")
        assert _answers(connection) == ("scale::1", {"scale::1": ["scale::3"], "scale::2": [], "scale::3": []})
        # Both are now decided as a single disc of the edition: the bonus disc has no main album, and no album lists it.
        connection.execute("update library.local_album_musicbrainz_releases set disc_position = 1"
                           " where album_key in ('scale::1', 'scale::2')")
        assert _answers(connection) == (None, {"scale::1": [], "scale::2": [], "scale::3": []})
