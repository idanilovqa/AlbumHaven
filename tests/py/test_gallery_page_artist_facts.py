"""A gallery statement holds no block for collaborations and Discogs stand-ins, and the ones for same-name splits only
for a page that shows such a name: one keyed read finds the artists with such a fact and fills their rows in."""
from __future__ import annotations

import pytest

from music_app.services import library_browse_postgres as browse

STATEMENTS = {
    "gallery page": browse._root_gallery_page_rows_sql,
    "selected artist": browse._selected_artist_sql,
    "selected artist preview": browse._selected_artist_preview_sql,
    "artist preview": browse._artist_preview_rows_sql,
}
BLOCKS = {
    "split": "split_match",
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


def _fact(artist_id, **values):
    return {"artist_id": artist_id, "split": False, "artist_collaboration": None, "artist_discogs_identity_id": None,
            "artist_discogs_country": None, "artist_discogs_genres": None, **values}


def _load(facts, rows=()):
    lean, split = (browse._selected_artist_sql(facts=frozenset(blocks)) for blocks in ((), ("split",)))
    connection = _Connection({browse._PAGE_ARTIST_FACTS_SQL: facts, lean: list(rows), split: list(rows)})
    loaded = browse._rows_with_artist_facts(connection, browse._selected_artist_sql, {"artist_keys": ["avlen"]},
                                            artist_keys=["avlen"])
    assert [call for call in connection.calls if call[0] == browse._PAGE_ARTIST_FACTS_SQL] == [
        (browse._PAGE_ARTIST_FACTS_SQL, {"facts_album_ids": [], "facts_artist_keys": ["avlen"]})]
    ((sql, params),) = connection.calls[1:]
    assert params == {"artist_keys": ["avlen"]}
    return loaded, {lean: "lean", split: "split"}[sql]


def test_a_page_without_such_artists_reads_the_plain_statement_and_keeps_its_rows():
    rows = [{"artist_id": 1, "album_key": "a", "artist_collaboration": None}]
    assert _load([], rows) == (rows, "lean")


def test_a_collaboration_and_a_discogs_stand_in_are_filled_into_their_own_rows_only():
    rows = [{"artist_id": number, "artist_collaboration": None, "artist_discogs_identity_id": None,
             "artist_discogs_country": None, "artist_discogs_genres": None} for number in (1, 2, 3)]
    loaded, form = _load([_fact(1, artist_collaboration=[{"name": "Amberline"}]),
                          _fact(3, artist_discogs_identity_id=77, artist_discogs_country="PL",
                                artist_discogs_genres=["Folk"])], rows)
    assert form == "lean"
    assert loaded == [
        {**rows[0], "artist_collaboration": [{"name": "Amberline"}]}, rows[1],
        {**rows[2], "artist_discogs_identity_id": 77, "artist_discogs_country": "PL", "artist_discogs_genres": ["Folk"]}]


def test_a_split_name_runs_its_own_block():
    assert _load([_fact(4, split=True)])[1] == "split"


def test_every_gallery_reader_asks_for_the_facts_of_its_artists_first():
    connection = _Connection({})
    repository = browse.PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://x"})
    view = browse._root_sidebar_view_state({})
    repository._load_selected_artist_rows(["Avlen"], view, connection=connection)
    repository._load_selected_artist_preview_rows(["Avlen"], view, connection=connection)
    repository._load_artist_preview_rows(["Avlen"], view, connection=connection)
    facts, read = connection.calls[0::2], connection.calls[1::2]
    assert [sql for sql, _params in facts] == [browse._PAGE_ARTIST_FACTS_SQL] * 3
    assert [sql for sql, _params in read] == [
        build(facts=frozenset()) for build in (
            browse._selected_artist_sql, browse._selected_artist_preview_sql, browse._artist_preview_rows_sql)]
