"""Conditions asked of many rows at once read by key. Postgres may answer an ``exists()`` inside a column, "or" or "case" by
reading its whole table once the rows are many; a value (``coalesce((select ...), false)``) it can only read row by row."""
from __future__ import annotations

import re

import pytest

from music_app.services.album_genre_gaps import album_has_genre_sql, artist_has_genre_sql
from music_app.services.album_research_postgres import _SWEEP_GENRES_SQL
from music_app.services.track_identity_postgres import _INFER_SQL
from music_app.services.track_songs_postgres import _RELEASES_SQL, _VERSIONS_SQL

# An exists() of a stored table; one of an answer's own elements (jsonb_array_elements) reads no table whole.
_OF_A_TABLE = re.compile(r"exists\s*\(\s*select\s+1\s+from\s+(?:library|integration|ops)\.(\w+)")


def _tables(sql: str) -> list[str]:
    return _OF_A_TABLE.findall(sql)


@pytest.mark.parametrize("sql", [album_has_genre_sql("albums"), artist_has_genre_sql("artists")])
def test_whether_a_genre_is_there_is_a_value_and_never_null(sql: str) -> None:
    assert _tables(sql) == []
    # Each source on its own: without a row it is false, so that "not" of the whole is true and not null.
    assert sql.count("coalesce((") == sql.count("), false)") == 3


def test_the_display_genres_are_read_for_one_artist() -> None:
    # Joined, the view would rank the tags of every artist.
    view = re.search(r"cross join lateral \(select 1 from integration\.musicbrainz_artist_display_genres\s+"
                     r"where artist_mbid = genre_match\.artist_mbid offset 0\)", artist_has_genre_sql("artists"))
    assert view


def test_the_look_for_missing_genres_asks_a_batch_by_key() -> None:
    # The earlier album of the artist compares two columns, which no hash can answer; the due albums are one range.
    assert set(_tables(_SWEEP_GENRES_SQL)) == {"local_albums"}


@pytest.mark.parametrize("sql", [_VERSIONS_SQL, _RELEASES_SQL])
def test_a_songs_page_reads_each_version_and_release_by_key(sql: str) -> None:
    assert _tables(sql) == []


def test_a_version_without_a_file_row_stays_and_one_whose_files_are_gone_leaves() -> None:
    assert re.search(r"where coalesce\(\(select bool_or\(files\.scan_cache_stale is false\) from library\.local_track_files files\s+"
                     r"where files\.track_id = tracks\.id\), true\)", _VERSIONS_SQL)


def test_a_recording_without_a_work_is_a_value() -> None:
    projection = _INFER_SQL[:_INFER_SQL.index("as unlinked")]
    assert _tables(projection) == [] and projection.rstrip().endswith("limit 1), true)")
