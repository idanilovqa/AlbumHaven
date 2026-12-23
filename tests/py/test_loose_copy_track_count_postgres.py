"""DUP-COUNT-01 (owner, 2026-12-06; rule decided 2026-12-09): a gallery card counts the album's own tracks.

ДДТ «Прекрасная Любовь» 2007 holds the whole album (15 tracks) in its folder and ten of those tracks loose
in the artist folder. Owner, 2026-12-09: a strict subset of an album's tracks outside the album folder is not
a copy; its files are only flagged "Duplicate track outside album folder". The card shows 15 tracks and no
Duplicate files marker, the stored duplicate result holds no second copy, and Album Details lists the 15
tracks. Synthetic layout on a throwaway database only."""
import json
from pathlib import Path

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_problematic_albums import _ready_problematic_index

ALBUM_FOLDER = "ДДТ/2007 - Прекрасная любовь"
LOOSE_NUMBERS = (1, 2, 5, 6, 8, 10, 11, 12, 13, 15)
OUTSIDE_COPY_REASON = "Duplicate track outside album folder"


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


def test_live_a_loose_partial_copy_beside_the_album_folder_is_flagged_not_a_copy(watcher_repair_inventory):
    from music_app.services import problematic_index
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    fixture = watcher_repair_inventory
    album_key = _seed_loose_partial_copy(fixture)
    _ready_problematic_index(fixture.config["ALBUM_HAVEN_APP_DATABASE_URL"])
    repository = PostgresLibraryBrowseRepository({**fixture.config, problematic_index.ENABLED_KEY: "1"})

    # The gallery shows the card from its published page, as the root gallery does.
    from music_app.services import gallery_projection_postgres as gallery
    from music_app.services import relation_projection_postgres as relations

    assert relations.ensure_relation_projection_ready(fixture.config, connect=isolatedPostgres._connect).get("ready")
    gallery.ensure_gallery_projection_ready(fixture.config, connect=isolatedPostgres._connect)
    cards = _cards(repository.build_root_startup_preview_payload(query_params={"gallery_page_size": 50}), album_key)
    detail = repository.build_album_detail_payload(album_key)

    assert [(card["track_count_preview"], card["has_duplicate_files"]) for card in cards] == [(15, False)], (
        "the card shows the album's 15 tracks, not 25, and no Duplicate files marker"
    )
    assert detail["has_duplicate_files"] is False
    assert [track["track_number"] for track in detail["tracks"]] == list(range(1, 16))
    assert not detail.get("duplicate_sources"), "the loose subset is not a second copy"

    music = Path(fixture.roots[0]["path"])
    loose_paths = {str(music / f"ДДТ/{number:02d} - Песня {number}.flac") for number in LOOSE_NUMBERS}
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        stored = connection.execute(
            """select results.result from library.album_duplicate_results results
               join library.local_albums albums on albums.id = results.album_id
               where albums.album_key = %s""",
            (album_key,),
        ).fetchall()
        flags = {
            row["private_path"]: row["problem"]
            for row in connection.execute(
                """select files.private_path,
                          files.metadata #>> '{scan_cache,file_entry,local_album_membership_problem}' as problem
                   from library.local_track_files files
                   join library.local_tracks tracks on tracks.id = files.track_id
                   join library.local_albums albums on albums.id = tracks.album_id
                   where albums.album_key = %s""",
                (album_key,),
            ).fetchall()
        }
    results = [json.loads(row["result"]) if isinstance(row["result"], str) else row["result"] or {} for row in stored]
    assert all(len(result.get("duplicate_sources") or []) < 2 for result in results), (
        "the stored duplicate result holds no second copy"
    )
    assert {path for path, problem in flags.items() if problem == OUTSIDE_COPY_REASON} == loose_paths, (
        "exactly the ten loose files are flagged as a duplicate track outside the album folder"
    )

    # A save's updated album holds the album folder's 15 tracks, the flagged loose files left out, and no copy count.
    [saved] = repository.build_album_payloads_by_track_paths({str(music / ALBUM_FOLDER / "01.flac")})
    assert (len(saved["tracks"]), saved["copy_track_count"]) == (15, None)
