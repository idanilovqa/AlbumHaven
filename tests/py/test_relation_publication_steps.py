"""A full relation publication turns the whole library's rows into JSON and sorts them. One call over all of
them can't be interrupted, so every request waited for its whole length (0.7 s for 77,000 rows)."""
import hashlib
import json

import pytest

from music_app.services import relation_projection_postgres as relations


def _rows(albums):
    return [
        {"album_id": album, "owner_artist_id": 1, "owner_artist_name": "Ärtist", "track_file_id": album * 11 + track,
         "relative_path": f"Album {album}\\{track}.flac"}
        for album in reversed(range(albums)) for track in reversed(range(11))
    ]


@pytest.mark.parametrize("albums", [3, 300])
def test_no_json_call_covers_more_than_one_item(monkeypatch, albums):
    records = [{"album_id": album, "source_rows": _rows(1), "name": 'A "quoted" Ä'} for album in range(albums)]
    adapted = relations._jsonb(records)
    whole, longest, dumps = json.dumps(records), [], json.dumps

    def counted(value, **options):
        longest.append(len(value) if isinstance(value, list) else 1)
        return dumps(value, **options)

    monkeypatch.setattr(relations.json, "dumps", counted)
    assert adapted.dumps(adapted.obj) == whole
    assert longest == [1] * albums


def test_a_value_that_is_no_list_is_written_as_before():
    assert relations._jsonb({"a": 1}).dumps is None
    adapted = relations._jsonb([])
    assert adapted.dumps(adapted.obj) == "[]"


@pytest.mark.parametrize("albums", [3, 300])
def test_no_sort_of_the_fingerprint_covers_more_than_the_album_ids(monkeypatch, albums):
    rows = _rows(albums)
    facts = sorted(
        (row["album_id"], 1, "Ärtist", "", False, 0, "", "", False, "", row["track_file_id"], "", "", "",
         row["relative_path"], "") for row in rows
    )
    expected = hashlib.sha256(json.dumps(facts, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    sizes = []

    def counted(values):
        values = list(values)
        sizes.append(len(values))
        return sorted(values)

    monkeypatch.setattr(relations, "sorted", counted, raising=False)
    assert relations.relation_source_fingerprint(rows + rows[:5]) == expected
    assert max(sizes) <= max(11, albums)
