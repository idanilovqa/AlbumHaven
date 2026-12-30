"""Trial, never merged: what the look for moved songs with a chosen picture adds to a full scan's publication.

Made-up songs, 20 per album, each with a file number. A first scan into an empty library, then a scan that writes
every song again, one in which nothing changed, and one with one moved album that has a chosen picture. Printed: the publication, the look (with its share), and the plan of one batch.
"""
import hashlib
import json
import os
import time
from pathlib import Path

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.bounded_interactions import scanned_table_rows
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)


def _nodes(plan):
    yield f"{plan['Node Type']} {plan.get('Index Name') or plan.get('Relation Name') or ''}".strip()
    for child in plan.get("Plans", ()):
        yield from _nodes(child)


@pytest.mark.parametrize("songs", [40_000, 160_000])
def test_trial_the_look_before_a_full_scan(watcher_repair_inventory, monkeypatch, songs):  # noqa: F811
    from music_app.services import moved_track_files, scan_cache_persistence

    fixture = watcher_repair_inventory
    first = fixture.entry("Artist 0000/Album 00000/00.flac")
    root = first["path"][:-len("Artist 0000/Album 00000/00.flac")]
    entries = {}
    for number in range(songs):
        album = number // 20
        artist, title = f"Artist {album % 1500:04d}", f"Album {album:05d}"
        path = f"{root}{artist}\\{title}\\{number % 20:02d}.flac"
        entries[path] = {**first, "path": path, "artist": artist, "album_artist": artist, "album": title,
                         "title": f"Song {number}", "track_number": number % 20 + 1,
                         "file_volume_id": 7, "file_object_id": number + 1}
    look, looks = scan_cache_persistence.pictures_of_moves, []

    def timed(connection, rows):
        started = time.perf_counter()
        found = look(connection, rows)
        looks.append((len(rows), time.perf_counter() - started))
        return found

    monkeypatch.setattr(scan_cache_persistence, "pictures_of_moves", timed)
    lines = []
    old, new = Path(first["path"]).parent, Path(first["path"]).parent.with_name("Album 00000 Moved")

    def move_the_first_album():
        os.replace(old, new)
        (new / "chosen.jpg").write_bytes(b"picture")
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            assert connection.execute(
                """update library.local_albums a set cover_path = %s, metadata = a.metadata || %s::jsonb
                   from library.local_tracks t where t.album_id = a.id and t.track_key = %s""",
                (str(old / "chosen.jpg"), json.dumps({"cover_selection_origin": "user", "cover_revision":
                 hashlib.sha256(b"picture").hexdigest()}), first["path"])).rowcount == 1
        return {str(new / Path(path).name) if Path(path).parent == old else path: entry
                for path, entry in entries.items()}

    again = {"mtime": first["mtime"] + 5}
    for name, changed, prepare in (
            ("first scan", {}, lambda: entries), ("every song written again", again, lambda: entries),
            ("nothing changed", again, lambda: entries), ("one album moved", again, move_the_first_album)):
        scanned = {path: {**entry, **changed, "path": path} for path, entry in prepare().items()}
        started = time.perf_counter()
        fixture.adapter.save_snapshot(
            scanned, "watcher-repair", 1.0,
            observed_library_root_ids={each["id"] for each in fixture.roots})
        whole, (rows, spent) = time.perf_counter() - started, looks[-1]
        assert rows == {"nothing changed": 0, "one album moved": 20}.get(name, songs), (name, rows)
        lines.append(f"[scan-look] {songs} songs, {name}: publication {whole:.1f} s, look {spent:.2f} s for {rows} "
                     f"files = {spent / whole * 100:.2f} %")
    batch = json.dumps([{"new_path": path, "file_volume_id": 7, "file_object_id": str(entry["file_object_id"])}
                        for path, entry in list(entries.items())[-1000:]])
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        plan = next(iter(connection.execute("explain (analyze, format json) " + moved_track_files._CHOSEN_MOVES_SQL,
                                            {"incoming": batch}).fetchone().values()))[0]
    lines.append(f"[scan-look] {songs} songs, plan of 1000 files: {plan['Execution Time']:.1f} ms, "
                 f"{scanned_table_rows(plan['Plan'])} rows read, {list(_nodes(plan['Plan']))}")
    print("\n".join(lines))
    pytest.fail("trial: shows its numbers")
