"""Every track of a CUE sheet is on the disc of the image it plays (real Postgres).

The image's disc comes from its own tag or from the disc marker in its album title, so two one-image discs of one
album list as disc 1 and disc 2, not as one disc with repeated track numbers.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_cue_scan_publication_live import _publish_scan
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

_ARTIST = "Harbor Ensemble"


def _image(fixture, folder: str, *, album: str, titles: list[str], disc: int | None = None):
    image = fixture.entry(f"{_ARTIST}/{folder}/image.flac", album=album, artist=_ARTIST)
    image.update(album_artist=_ARTIST, title=f"Image {folder}", track_number=1, disc_number=disc,
                 duration_seconds=60 * len(titles))
    Path(image["path"]).with_name("image.cue").write_text(
        f'PERFORMER "{_ARTIST}"\nTITLE "{album}"\nFILE "image.flac" WAVE\n' + "".join(
            f'  TRACK {number:02d} AUDIO\n    TITLE "{title}"\n    INDEX 01 {number - 1:02d}:00:00\n'
            for number, title in enumerate(titles, start=1)), encoding="utf-8")
    return image


def _cue_tracks(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return connection.execute("""
            select track.id, track.track_key, track.album_id, track.disc_number, track.track_number, track.title,
                   program.id as program_id, program.revision_sha256
            from library.cue_track_segments segment
            join library.local_tracks track on track.id = segment.track_id
            join library.cue_programs program on program.id = segment.program_id and program.is_active
            order by track.disc_number nulls first, track.track_number""").fetchall()


def _tracklist(fixture, album_id: int):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    payload = PostgresLibraryBrowseRepository(
        fixture.config, connect=isolatedPostgres._connect).build_album_detail_payload_by_id(album_id)
    return [(track.get("disc_number"), track.get("track_number"), track["title"]) for track in payload["tracks"]]


def test_live_two_disc_images_of_one_album_list_their_sheets_tracks_by_disc(watcher_repair_inventory, monkeypatch):
    fixture = watcher_repair_inventory
    images = [_image(fixture, f"Low Tide/CD{disc}", album=f"Low Tide (CD{disc})", titles=titles)
              for disc, titles in ((1, ["Buoy", "Current"]), (2, ["Dune", "Ebb"]))]
    _publish_scan(fixture, images, monkeypatch)

    expected = [(1, 1, "Buoy"), (1, 2, "Current"), (2, 1, "Dune"), (2, 2, "Ebb")]
    tracks = _cue_tracks(fixture)
    assert [(row["disc_number"], row["track_number"], row["title"]) for row in tracks] == expected
    assert len({row["album_id"] for row in tracks}) == 1
    assert _tracklist(fixture, tracks[0]["album_id"]) == expected

    # Tracks stored without a disc by an earlier version: the next scan meets the unchanged sheets and sets it.
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("update library.local_tracks set disc_number = null where track_key like 'cue:%'")
        connection.commit()
    _publish_scan(fixture, images, monkeypatch)
    assert _cue_tracks(fixture) == tracks, "same tracks, sheets and albums, on their discs again"


def test_live_a_single_image_without_a_disc_gives_its_tracks_none(watcher_repair_inventory, monkeypatch):
    fixture = watcher_repair_inventory
    _publish_scan(fixture, [_image(fixture, "Lone Shoal", album="Lone Shoal", titles=["Reef", "Sand"])], monkeypatch)
    assert [(row["disc_number"], row["title"]) for row in _cue_tracks(fixture)] == [(None, "Reef"), (None, "Sand")]


def _save_through_edit_tags(fixture, image, changed):
    fixture.adapter.persist_structural_tag_edit(
        changed_paths={image["path"]}, previous_file_entries={image["path"]: image},
        updated_file_entries={image["path"]: changed},
        changed_field_names={field for field in ("album", "disc_number") if image[field] != changed[field]})


def _save_through_inventory(fixture, image, changed):
    fixture.adapter.save_snapshot({image["path"]: changed}, "watcher-repair", 2.0,
                                  observed_library_root_ids={root["id"] for root in fixture.roots})


@pytest.mark.parametrize(("save", "changes"), [
    (_save_through_edit_tags, {"disc_number": 2}),
    (_save_through_edit_tags, {"disc_number": 2, "album": "Slack Water Revised"}),
    (_save_through_inventory, {"disc_number": 2}),
], ids=["edit-disc", "edit-disc-and-album", "inventory"])
def test_live_an_images_new_disc_reaches_its_unchanged_sheets_tracks(
        watcher_repair_inventory, monkeypatch, save, changes):
    fixture = watcher_repair_inventory
    image = _image(fixture, "Slack Water", album="Slack Water", titles=["Gull", "Heron"], disc=1)
    other = _image(fixture, "Other Water", album="Other Water", titles=["Ibis"], disc=1)
    _publish_scan(fixture, [image, other], monkeypatch)
    before = {row["title"]: row for row in _cue_tracks(fixture)}
    assert {row["disc_number"] for row in before.values()} == {1}
    # A corrected disc of one track, saved in the app.
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("""
            insert into library.cue_corrections
              (library_id, track_id, account_id, base_program_id, correction_kind, payload)
            select track.library_id, track.id, lib.owner_account_id, %s, 'metadata',
                   '{"fields": {"disc_number": 5}}'::jsonb
            from library.local_tracks track join library.libraries lib on lib.id = track.library_id
            where track.id = %s""", (before["Heron"]["program_id"], before["Heron"]["id"]))
        connection.commit()

    save(fixture, image, {**image, **changes})

    after = {row["title"]: row for row in _cue_tracks(fixture)}
    assert {title: row["disc_number"] for title, row in after.items()} == {"Gull": 2, "Heron": 2, "Ibis": 1}
    assert {title: (row["id"], row["track_key"], row["revision_sha256"]) for title, row in after.items()} == {
        title: (row["id"], row["track_key"], row["revision_sha256"]) for title, row in before.items()}
    assert _tracklist(fixture, after["Gull"]["album_id"]) == [(2, 1, "Gull"), (5, 2, "Heron")], (
        "the corrected disc still wins over the image's")
