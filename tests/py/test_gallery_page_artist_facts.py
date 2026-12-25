"""A gallery statement holds the blocks for same-name splits, collaborations and Discogs stand-ins only for a page
whose artists have such a fact; the corrections read of a gallery response names its library, so that the index on
(library_id, album_key) answers it."""
from __future__ import annotations

import pytest

from music_app.services import library_browse_postgres as browse
from music_app.services import musicbrainz_correction_display as display

STATEMENTS = {
    "gallery page": browse._root_gallery_page_rows_sql,
    "selected artist": browse._selected_artist_sql,
    "selected artist preview": browse._selected_artist_preview_sql,
    "artist preview": browse._artist_preview_rows_sql,
}
BLOCKS = {
    "split": "split_album_groups",
    "collaboration": "library.local_artist_musicbrainz_collaborations",
    "discogs": "integration.discogs_artists",
}


class _Connection:
    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def __enter__(self):
        return self

    def __exit__(self, *_error):
        return False

    def execute(self, sql, params=None):
        self.calls.append((sql, params))
        rows = self.answers.get(sql, [])
        return type("Cursor", (), {"fetchall": lambda _self: rows})()


@pytest.mark.parametrize("statement", STATEMENTS)
@pytest.mark.parametrize("fact", BLOCKS)
def test_a_statement_holds_only_the_blocks_its_page_needs(statement, fact):
    build = STATEMENTS[statement]
    assert build(facts=frozenset()).count(BLOCKS[fact]) == 0
    only = build(facts=frozenset({fact}))
    assert BLOCKS[fact] in only
    assert not [other for other, block in BLOCKS.items() if other != fact and block in only]
    assert build() == build(facts=browse._ARTIST_FACTS), "named without facts, it answers every artist"


@pytest.mark.parametrize("statement", STATEMENTS)
def test_every_form_of_a_statement_answers_the_same_columns(statement):
    for facts in (frozenset(), browse._ARTIST_FACTS):
        sql = STATEMENTS[statement](facts=facts)
        for column in ("artist_name", "artist_group_label", "artist_mbid", "artist_collaboration",
                       "artist_discogs_identity_id", "artist_discogs_country", "artist_discogs_genres"):
            assert f"as {column}" in sql, column


def test_the_facts_come_from_one_keyed_read():
    none = _Connection({browse._PAGE_ARTIST_FACTS_SQL: [{"split": False, "collaboration": False, "discogs": False}]})
    assert browse._page_artist_facts(none, album_ids=[3, 4]) == frozenset()
    assert [params for _sql, params in none.calls] == [{"facts_album_ids": [3, 4], "facts_artist_keys": []}]
    split = _Connection({browse._PAGE_ARTIST_FACTS_SQL: [{"split": True, "collaboration": False, "discogs": False}]})
    assert browse._page_artist_facts(split, artist_keys=["avelok"]) == {"split"}
    assert browse._page_artist_facts(_Connection({})) == browse._ARTIST_FACTS, "no answer leaves every block in"


def test_a_page_load_uses_the_statement_its_artists_need():
    plain = [{"split": False, "collaboration": False, "discogs": False}]
    connection = _Connection({browse._PAGE_ARTIST_FACTS_SQL: plain})
    repository = browse.PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://x"})
    view = browse._root_sidebar_view_state({})
    repository._load_selected_artist_rows(["Avlen"], view, connection=connection)
    repository._load_selected_artist_preview_rows(["Avlen"], view, connection=connection)
    repository._load_artist_preview_rows(["Avlen"], view, connection=connection)
    facts, read = connection.calls[0::2], connection.calls[1::2]
    assert [sql for sql, _params in facts] == [browse._PAGE_ARTIST_FACTS_SQL] * 3
    assert [sql for sql, _params in read] == [
        browse._selected_artist_sql(frozenset()), browse._selected_artist_preview_sql(frozenset()),
        browse._artist_preview_rows_sql(facts=frozenset())]


def test_the_corrections_read_names_its_library():
    connection = _Connection({})
    display.project_correction_display({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://x"}, {
        "albums": [{"key": "a", "name": "A", "album_artist": "Avlen"}]}, connect=lambda _url: connection)
    ((sql, _params),) = connection.calls
    where = " ".join(sql.split()).rsplit(" where ", 1)[1]
    assert where.startswith("albums.library_id = (select library_id from active_library) and albums.album_key = any(")
