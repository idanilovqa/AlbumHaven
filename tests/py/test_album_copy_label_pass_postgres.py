"""The one-time copy label pass (0464, section 4) on a throwaway database: synthetic folders only."""
import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401

LABEL = "Duplicate track outside album folder"


def _song(fixture, folder, number, *, album="Lantern Coast", artist="Vesper Quay", title=None):
    entry = fixture.entry(f"{folder}/{number:02d}.flac", artist=artist, album=album)
    entry.update(title=title or f"Coast song {number}", track_number=number, duration_seconds=200 + number)
    return entry


def _seed(fixture):
    """Vesper Quay's two-disc "Lantern Coast", a disc-one copy in a folder of its own (stored with the old label),
    two of its songs in a mixtape folder beside other albums' songs, and an unrelated album with no label."""
    main = [_song(fixture, f"Vesper Quay/2014 - Lantern Coast/Disc {1 if number <= 8 else 2}", number)
            for number in range(1, 12)]
    copy = [_song(fixture, "Hoard/Vesper Quay - Lantern Coast", number) for number in range(1, 9)]
    mixtape = [_song(fixture, "Hoard/Mixtape", number) for number in (3, 4)] + [
        _song(fixture, "Hoard/Mixtape", 10 + number, album=f"Other {number}", artist=f"Band {number}",
              title=f"Other song {number}") for number in (1, 2)]
    quiet = [_song(fixture, "Tidewell/2011 - Quiet Harbor", number, album="Quiet Harbor", artist="Tidewell",
                   title=f"Harbor song {number}") for number in (1, 2, 3)]
    fixture.seed(*main, *copy, *mixtape, *quiet)
    copy_paths = sorted(entry["path"] for entry in copy)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        # As a scan before the copy rule stored it.
        connection.execute(
            """update library.local_track_files set metadata = jsonb_set(metadata,
                 '{scan_cache,file_entry,local_album_membership_problem}', to_jsonb(%(label)s::text))
               where private_path = any(%(paths)s)""", {"label": LABEL, "paths": copy_paths})
        connection.commit()
    return copy_paths, sorted(entry["path"] for entry in mixtape[:2])


def _labels(connection, paths):
    return {row["private_path"]: row["label"] for row in connection.execute(
        """select private_path, metadata #>> '{scan_cache,file_entry,local_album_membership_problem}' as label
           from library.local_track_files where private_path = any(%s)""", (paths,)).fetchall()}


def _album_id(connection, title):
    (row,) = connection.execute("select id from library.local_albums where title = %s", (title,)).fetchall()
    return int(row["id"])


class _Stop(Exception):
    pass


def test_live_the_pass_clears_only_own_folder_copies_resumes_after_a_stop_and_runs_once(watcher_repair_inventory):
    from music_app.services import album_copy_label_pass

    fixture = watcher_repair_inventory
    copy_paths, mixtape_paths = _seed(fixture)
    lines = []

    def stop_after_first_batch(line):
        lines.append(line)
        raise _Stop

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert set(_labels(connection, mixtape_paths).values()) == {LABEL}
        lantern, quiet = _album_id(connection, "Lantern Coast"), _album_id(connection, "Quiet Harbor")
        connection.execute("delete from library.problematic_index_dirty_albums")
        connection.commit()
        with pytest.raises(_Stop):
            album_copy_label_pass.apply(connection, fixture.config, report=stop_after_first_batch, batch_files=4)
        connection.rollback()
        stopped = connection.execute("select * from library.one_time_grouping_passes where pass = 'copy_labels'").fetchone()
        assert (stopped["status"], stopped["done"], stopped["total"]) == ("building", 4, 10)
        assert lines == ["Checked 4 of 10 labelled files (4 cleared in this batch)"]

        resumed = album_copy_label_pass.apply(connection, fixture.config, report=lines.append, batch_files=4)
        assert resumed["ready"] and resumed["read_albums"] == {lantern}, "an album without a label is never read"
        assert lines[1:] == ["Checked 8 of 10 labelled files (4 cleared in this batch)",
                             "Checked 10 of 10 labelled files (0 cleared in this batch)",
                             "Done: 8 files are their album's copy again; the pass is marked ready."]
        assert _labels(connection, copy_paths) == {path: None for path in copy_paths}
        assert set(_labels(connection, mixtape_paths).values()) == {LABEL}, "a folder of other albums keeps it"
        dirty = {int(row["album_id"]) for row in connection.execute(
            "select album_id from library.problematic_index_dirty_albums").fetchall()}
        assert lantern in dirty and quiet not in dirty

        again = album_copy_label_pass.apply(connection, fixture.config, report=lines.append)
        assert again["ready"] and again["read_albums"] == set()
        assert lines[-1] == "The copy label pass already finished; nothing to do."
