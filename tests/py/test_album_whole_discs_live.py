"""Two folders tagged as the parts of one album, with cut titles, are the two whole discs of one release: from the
separation pass on they are one album, headed by both discs' names, its title corrected to the release's. Through a
real scan, the matcher's own join rule and the corrections, on isolated PostgreSQL."""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from psycopg.types.json import Jsonb

from tests.e2e.support import isolatedPostgres
from tests.py.test_album_bonus_join_apply_live import _headings, _on, _songs
from tests.py.test_album_bonus_join_hidden_live import _connect, _undo_join
from tests.py.test_album_bonus_join_scan_live import _albums, _entries, _gallery, _rescan
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from music_app.services.album_bonus_joins import add_bonus_joins
from music_app.services.album_separation_drain import drain

TITLE = "Solenium and the Quiet Harbour"
CUT = ("Solenium and the Quiet (CD 1)", "Solenium and the Quiet (CD 2)")
DISCS = ("Morning Shift", "Night Shift")


def _match(connection, albums):
    """Stores the release of two named discs and each album's match to one of them, as the matcher stores them;
    returns the matcher's outcome with its joins of the two."""
    release = {"id": str(uuid4()), "title": TITLE, "media": []}
    group, now, grouped, results = str(uuid4()), datetime.now(timezone.utc), [], []
    for position, (album, name) in enumerate(zip(albums, DISCS), start=1):
        songs = sorted(_songs(connection, album["track_ids"]), key=lambda song: song["track_number"])
        release["media"].append({"position": position, "title": name, "tracks": [
            {"position": song["track_number"], "title": song["title"], "length": 1000 * int(song["duration_seconds"])}
            for song in songs]})
        grouped.append({"id": album["id"], "title": CUT[position - 1], "tracks": songs})
        results.append({"state": "release", "release_group_mbid": group, "release_mbid": release["id"],
                        "disc_position": position})
    connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                       " values (%s, %s, %s)", (group, TITLE, now))
    connection.execute("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit,"
                       " media, refreshed_at) values (%s, %s, %s, '[]', %s, %s)",
                       (release["id"], group, TITLE, Jsonb(release["media"]), now))
    names = [{"position": position, "name": name} for position, name in enumerate(DISCS, start=1)]
    for album, local, result in zip(albums, grouped, results):
        pairing = [{"local_track_id": song["id"], "disc_number": song["disc_number"] or 1,
                    "track_number": song["track_number"], "release_disc": result["disc_position"],
                    "release_position": song["track_number"]} for song in local["tracks"]]
        connection.execute("""insert into library.local_album_musicbrainz_releases (library_id, album_key, state,
              release_group_mbid, release_mbid, disc_position, disc_names, matcher_version, observed_at, match_quality,
              track_pairing)
            values (%s, %s, 'release', %s, %s, %s, %s, 1, %s, 'order_exact', %s)""",
            (album["library_id"], album["album_key"], group, release["id"], result["disc_position"], Jsonb(names), now,
             Jsonb(pairing)))
    outcome = {"classification": "complete", "albums": results, "releases": {release["id"]: release}}
    add_bonus_joins(grouped, outcome)
    return outcome, now


def _corrected(connection, album):
    """The album's title as corrected, the disc names proposed for its songs and the numbers proposed for them."""
    shown = connection.execute("select corrected_title from library.local_albums where id = %s",
                               (album["id"],)).fetchone()["corrected_title"]
    rows = connection.execute(
        "select field, local_track_id, proposed_value from library.local_album_musicbrainz_correction_rows"
        " where library_id = %s and album_key = %s", (album["library_id"], album["album_key"])).fetchall()
    names = {row["proposed_value"] for row in rows if row["field"] == "disc_subtitle"}
    return shown, names, {(row["field"], row["local_track_id"], row["proposed_value"]) for row in rows
                          if row["field"] in ("disc_number", "track_number") and row["proposed_value"] != "1"}


def test_live_two_cut_titled_folders_are_one_album_of_two_named_discs_under_the_releases_title(
        watcher_repair_inventory): 
    from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository
    from music_app.services.musicbrainz_release_identity_postgres import _store_bonus_joins

    fixture = watcher_repair_inventory
    fixture.seed(*_entries(fixture, CUT[0], 4, folder="Solenium One"),
                 *_entries(fixture, CUT[1], 3, folder="Solenium Two"))
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        found = _albums(connection, *CUT)
        first, second = (found[title] for title in CUT)
        library_id, keys = first["library_id"], (first["album_key"], second["album_key"])
        outcome, now = _match(connection, [first, second])
        assert [(join["state"], join["main_album_id"], join["bonus_disc"]) for join in outcome["bonus_joins"]] == [
            ("joined", first["id"], 2)], "the matcher's rule joins the second disc to the first"
        _store_bonus_joins(connection, [outcome], [first["id"], second["id"]], now)
        connection.commit()
    drain(fixture.config, connect=isolatedPostgres._connect)
    corrections = MusicBrainzCorrectionsPostgresRepository(fixture.config, connect=_connect(fixture))
    corrections.refresh(album_ids=[first["id"], second["id"]])

    for step in ("the join", "a full scan after it"):
        with isolatedPostgres._connect(fixture.runtime_url) as connection:
            assert _on(connection, [*first["track_ids"], *second["track_ids"]]) == {first["album_key"]}, step
            assert _gallery(connection, library_id, *keys) == {first["album_key"]}, f"one card after {step}"
            assert _headings(connection, first) == ({DISCS[1]}, {1: [DISCS[0]]}), step
            assert _corrected(connection, first) == (
                TITLE, set(DISCS), {("disc_number", track_id, "2") for track_id in second["track_ids"]}), step
        _rescan(fixture)
        drain(fixture.config, connect=isolatedPostgres._connect)
        corrections.refresh(album_ids=[first["id"], second["id"]])

    _undo_join(fixture, library_id)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _on(connection, second["track_ids"]) == {second["album_key"]}, "Undo gives the second disc back"
        assert _on(connection, first["track_ids"]) == {first["album_key"]}
        assert _gallery(connection, library_id, *keys) == set(keys)
