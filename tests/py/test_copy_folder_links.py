"""The relation pass's copy-link step costs one statement per pass (the root-change worker's budget)."""
from __future__ import annotations


class _Connection:
    def __init__(self, rows):
        self.statements, self._rows = [], rows

    def execute(self, sql, params=None):
        self.statements.append((sql, params))
        rows = self._rows

        class Cursor:
            def fetchall(self):
                return rows
        return Cursor()


def test_a_relation_pass_classifies_and_relinks_its_albums_in_one_statement():
    from music_app.services import copy_folder_links

    connection = _Connection([{"id": 7}, {"id": 9}])
    changed = copy_folder_links.refresh_copy_folders_and_links(connection, 1, [9, 7, 0, None, 7])
    assert len(connection.statements) == 1
    sql, params = connection.statements[0]
    assert params["album_ids"] == [7, 9] and params["library_id"] == 1
    # The relink reads the classes this statement counts, not only the stored ones its own write cannot show.
    assert "local_folder_copy_classes" in sql and "counted" in sql.split("in_containers", 1)[1]
    assert changed == {7, 9}


def test_a_pass_without_albums_reads_nothing():
    from music_app.services import copy_folder_links

    connection = _Connection([])
    assert copy_folder_links.refresh_copy_folders_and_links(connection, 1, [0, None]) == set()
    assert connection.statements == []
