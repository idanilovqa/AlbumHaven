"""PR #159 review H3: the auto-removal check is one set-based, indexed read inside the publication transaction."""
from types import SimpleNamespace

from music_app.services import missing_album_auto_removal as removal


def _sql():
    return " ".join(removal._UNTOUCHED_DELETED_SQL.split())


def test_tag_edit_intents_are_matched_by_their_indexed_path_not_by_text_search():
    sql = _sql()
    assert "strpos" not in sql
    assert "intent.changes @> jsonb_build_array(jsonb_build_object('path', files.private_path))" in sql


def test_each_reference_is_read_once_for_the_candidate_set_not_per_file():
    sql = _sql()
    assert "candidate.track_id" not in sql, "no correlated per-track subquery"
    assert "o.library_id = files.library_id and o.track_key = files.private_path" in sql
    for table, column in (("app.track_preferences p", "p.track_key"), ("integration.listen_history h", "h.track_key"),
                          ("integration.pending_scrobbles s", "s.track_key"),
                          ("integration.lastfm_loved_tracks l", "l.track_key")):
        assert f"join {table} on {column} = files.private_path" in sql
        assert f"join {table} on {table.split()[-1]}.track_id = t.track_id" in sql


def test_albums_and_loose_tracks_come_from_one_read_and_are_removed_in_order():
    executed = []

    class Connection:
        def execute(self, sql, params):
            executed.append((sql, params))
            if sql is removal._UNTOUCHED_DELETED_SQL:
                rows = [{"album_key": "a::b", "track_id": None}, {"album_key": None, "track_id": 7}]
            elif "confirm_missing_album_removal" in sql:
                rows = [{"removed_album_count": 1}]
            else:
                rows = [{"removed_track_count": 1}]
            return SimpleNamespace(fetchall=lambda: rows, fetchone=lambda: rows[0])

    assert removal.remove_untouched_deleted(Connection(), [3, 2, 3]) == removal.AutoRemoval(["a::b"], [7])
    assert [params for sql, params in executed] == [{"file_ids": [2, 3]}, {"album_key": "a::b"}, {"track_id": 7}]
