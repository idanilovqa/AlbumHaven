"""A full relation publication turns the whole library's rows into JSON and sorts them. One call over all of
them can't be interrupted, so every request waited for its whole length (0.7 s for 77,000 rows)."""
import hashlib
import json

import pytest

from music_app.services import foreground_requests, relation_projection_postgres as relations
from music_app.services import gallery_projection_postgres as gallery, library_browse_postgres as browse
from music_app.services import scoped_relation_projection as scoped


def _rows(albums):
    return [
        {"album_id": album, "owner_artist_id": 1, "owner_artist_name": "Ärtist", "track_file_id": album * 11 + track,
         "relative_path": f"Album {album}\\{track}.flac"}
        for album in range(albums, 0, -1) for track in reversed(range(11))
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


@pytest.mark.parametrize("albums", [3, 300])
def test_the_save_can_let_others_have_the_interpreter_at_every_album(monkeypatch, albums):
    calls = []
    monkeypatch.setattr(foreground_requests, "give_way", lambda: calls.append(True))
    monkeypatch.setattr(foreground_requests, "step_aside", lambda *_: pytest.fail("a request may wait for its locks"))

    def count(work):
        calls.clear()
        work()
        return len(calls)

    records = []
    assert count(lambda: records.extend(scoped._fact_records(_rows(albums), dict.fromkeys(range(1, albums + 1), "key")))) >= albums
    assert len(records) == albums
    assert count(lambda: relations.json_by_item(records)) == albums
    assert count(lambda: relations.relation_source_fingerprint(_rows(albums))) >= 2 * 11 * albums
    # Twelve pauses an album: families are no longer built from folders, and that step's pause went with it.
    assert count(lambda: relations.build_relation_views_from_postgres_rows({}, _rows(albums))) >= 12 * albums
    views = {"artists": [f"Artist {number}" for number in range(albums)]}
    assert count(lambda: scoped._view_entries(views)) == 2 * albums


@pytest.mark.parametrize("albums", [3, 300])
def test_a_gallery_republish_gives_way_at_every_album_and_keeps_its_revision(monkeypatch, albums):
    rows = [{"artist_name": f"Artist {number % 7}", "album_key": f"album-{number}", "album_id": number,
             "album_title": f"Tïtle \"{number}\"", "album_release_year": 1990 + number % 5 or None}
            for number in range(1, albums + 1)]
    state = {"gallery_scope": "albums", "visible_library_categories": ["main", "ünsorted"]}
    calls = []
    monkeypatch.setattr(foreground_requests, "give_way", lambda: calls.append(True))
    plain = browse._prepare_root_gallery_snapshot(rows, [], {}, state)
    assert calls == [], "outside a scan nothing gives way"
    entries = [[row["artist_id"], row["artist_name"], row["artist_sort_name"], row["album_key"],
                str(row["album_release_year"]), row["album_title"], browse._album_artist_relationship([row])]
               for row in plain["ordered"]]
    whole = json.dumps([state, entries], sort_keys=True, ensure_ascii=False, default=str)
    assert plain["revision"] == hashlib.sha256(whole.encode()).hexdigest()
    with foreground_requests.giving_the_interpreter_up():
        assert browse._prepare_root_gallery_snapshot(rows, [], {}, state) == plain
        assert len(calls) == 6 * albums
        assert len(gallery.membership_rows(plain)) == albums
    assert len(calls) == 7 * albums
