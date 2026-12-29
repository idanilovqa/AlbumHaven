"""The "matcher is done with this album" condition, as text: its aliases and its keyed shape."""
from music_app.services import musicbrainz_matching_done as done
from music_app.services.musicbrainz_release_identity_postgres import last_scoped


def test_the_condition_reads_the_callers_aliases_and_takes_no_parameters():
    sql = done.matching_done_sql("listed", "stored")

    assert "listed.library_id" in sql and "tracks.album_id = listed.id" in sql
    assert "stored.decision_source = 'manual'" in sql and "stored.state in ('release', 'release_group')" in sql
    # A version that re-checks named albums only leaves the others done.
    assert f"stored.matcher_version < {last_scoped('uncertain')}" in sql
    assert "%(" not in sql, "a caller joins it into its own statement without new parameters"
    assert " albums." not in sql and "decision." not in sql.replace("stored.decision_source", "")


def test_an_album_the_matcher_compares_is_read_by_the_albums_own_tracks():
    sql = done.compared_album_sql("listed")

    assert sql.startswith("exists (select 1 from library.local_tracks tracks")
    assert "tracks.library_id = listed.library_id and tracks.album_id = listed.id" in sql


def test_no_albums_asks_nothing():
    class Connection:
        def execute(self, *_args):
            raise AssertionError("no statement for no albums")

    assert done.matching_done(Connection(), library_id=1, album_ids=[]) == set()
