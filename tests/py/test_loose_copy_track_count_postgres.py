"""DUP-COUNT-01 (owner, 2026-12-06): a gallery card counts one copy of its album, never the copies summed.

ДДТ «Прекрасная Любовь» 2007 holds the whole album (15 tracks) in its folder and ten of those tracks loose
in the artist folder. The album's 25 track rows are one album with two copies: its card shows 15 tracks and
the Duplicate files marker, and Album Details lists the 15 tracks with both copies. Synthetic layout on a
throwaway database only."""
from pathlib import Path

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_problematic_albums import _ready_problematic_index

ALBUM_FOLDER = "ДДТ/2007 - Прекрасная любовь"
LOOSE_NUMBERS = (1, 2, 5, 6, 8, 10, 11, 12, 13, 15)


def _seed_loose_partial_copy(fixture):
    def track(relative, number):
        entry = fixture.entry(relative, artist="ДДТ", album="Прекрасная Любовь")
        entry.update(album_artist="ДДТ", title=f"Песня {number}", track_number=number, year=2007,
                     duration_seconds=200 + number)
        return entry

    fixture.seed(
        *[track(f"{ALBUM_FOLDER}/{number:02d}.flac", number) for number in range(1, 16)],
        *[track(f"ДДТ/{number:02d} - Песня {number}.flac", number) for number in LOOSE_NUMBERS],
    )
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        rows = connection.execute(
            """select albums.album_key, count(tracks.id) as track_rows
               from library.local_albums albums join library.local_tracks tracks on tracks.album_id = albums.id
               where albums.title = 'Прекрасная Любовь' group by albums.album_key"""
        ).fetchall()
    assert [row["track_rows"] for row in rows] == [25], "the layout stores one album with every file's track row"
    return rows[0]["album_key"]


def _cards(payload, album_key):
    return [
        album
        for group in payload.get("artist_groups") or []
        for album in group.get("albums") or []
        if album.get("key") == album_key
    ]


def test_live_a_loose_partial_copy_beside_the_album_folder_is_a_copy_not_more_tracks(watcher_repair_inventory):
    from music_app.services import problematic_index
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    fixture = watcher_repair_inventory
    album_key = _seed_loose_partial_copy(fixture)
    _ready_problematic_index(fixture.config["ALBUM_HAVEN_APP_DATABASE_URL"])
    repository = PostgresLibraryBrowseRepository({**fixture.config, problematic_index.ENABLED_KEY: "1"})

    cards = _cards(repository.build_root_album_browse_payload(), album_key)
    detail = repository.build_album_detail_payload(album_key)

    assert [(card["track_count_preview"], card["has_duplicate_files"]) for card in cards] == [(15, True)], (
        "the card shows the album's 15 tracks and the Duplicate files marker, not 25 tracks"
    )
    assert detail["has_duplicate_files"] is True
    assert [track["track_number"] for track in detail["tracks"]] == list(range(1, 16))
    assert sorted(source["track_count"] for source in detail["duplicate_sources"]) == [10, 15]

    # A save's updated album lists all 25 track rows; it carries the count the card shows (DUP-COUNT-01).
    [saved] = repository.build_album_payloads_by_track_paths(
        {str(Path(fixture.roots[0]["path"]) / ALBUM_FOLDER / "01.flac")})
    assert (len(saved["tracks"]), saved["copy_track_count"]) == (25, 15)
