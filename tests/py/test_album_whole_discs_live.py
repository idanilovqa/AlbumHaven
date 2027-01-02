"""Two folders tagged as the parts of one album, with cut titles, are the two whole discs of one release: from the
separation pass on they are one album, headed by both discs' names, its title corrected to the release's. Through a
real scan, the matcher's own join rule and the corrections, on isolated PostgreSQL."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from tests.e2e.support import isolatedPostgres
from tests.py.test_album_bonus_join_apply_live import _headings, _logged, _on, _songs
from tests.py.test_album_bonus_join_hidden_live import _connect, _undo_join
from tests.py.test_album_bonus_join_scan_live import _albums, _entries, _gallery, _rescan
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from music_app.services import relation_projection_postgres as relations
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
        if step == "the join":
            _rescan(fixture)
            relations.ensure_relation_projection_ready(fixture.config, connect=isolatedPostgres._connect)
            drain(fixture.config, connect=isolatedPostgres._connect)
            corrections.refresh(album_ids=[first["id"], second["id"]])

    # Pressed after the scan and before the Gallery took it in: nothing but the Undo itself brings the disc there.
    _undo_join(fixture, library_id, "album_disc_join")
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert {event_type: [entry["action"] for entry in _logged(connection, library_id, event_type)]
                for event_type in ("album_disc_join", "album_disc_join_undo", "album_bonus_join",
                                   "album_bonus_join_undo")} == {
            "album_disc_join": ["Disc joined to album"], "album_disc_join_undo": ["Disc put back on its album"],
            "album_bonus_join": [], "album_bonus_join_undo": []}
        assert _on(connection, second["track_ids"]) == {second["album_key"]}, "Undo gives the second disc back"
        assert _on(connection, first["track_ids"]) == {first["album_key"]}
        assert _gallery(connection, library_id, *keys) == set(keys)


def test_live_a_joined_discs_folder_takes_the_title_the_app_shows_and_keeps_the_answer_and_the_folder_given(
        watcher_repair_inventory):
    from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository
    from music_app.services.musicbrainz_release_identity_postgres import _store_bonus_joins

    fixture = watcher_repair_inventory
    fixture.seed(*_entries(fixture, CUT[0], 4, folder="Solenium One"),
                 *_entries(fixture, CUT[1], 3, folder="Solenium Two"))
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        found = _albums(connection, *CUT)
        first, second = (found[title] for title in CUT)
        outcome, now = _match(connection, [first, second])
        _store_bonus_joins(connection, [outcome], [first["id"], second["id"]], now)
        connection.commit()
    drain(fixture.config, connect=isolatedPostgres._connect)
    corrections = MusicBrainzCorrectionsPostgresRepository(fixture.config, connect=_connect(fixture))
    corrections.refresh(album_ids=[first["id"], second["id"]])

    def listed(field):
        return [{"album_key": first["album_key"], **row} for row in corrections.album_rows(album_key=first["album_key"])
                if row["field"] == field]

    def discs(title, state):
        rows = sorted(listed("folder"), key=lambda row: row["proposed_value"])
        assert [(row["proposed_value"].partition(" - ")[2] or row["proposed_value"], row["state"]) for row in rows] == [
            (f"{title}/CD1", state), (f"{title}/CD2", state)]
        return rows

    def decide(decision, states, rows):
        assert corrections.decide(decision=decision, from_states=states, actor_account_id=None, observed_at=now,
                                  rows=rows) == len(rows)

    shown = discs(TITLE, "pending")
    track_id = min(first["track_ids"])
    assert corrections.save_move_target(album_key=first["album_key"], local_track_id=track_id, parent_path="X:/Shelf",
                                        folder_name=".", folder_name_custom=False, actor_account_id=None, observed_at=now)
    decide("approved", ("pending",), shown)
    title = listed("album")
    for decision, states, name in (("undone", ("pending", "applied", "approved"), CUT[0]), ("redo", ("undone",), TITLE)):
        decide(decision, states, title)
        discs(name, "approved")
        with isolatedPostgres._connect(fixture.runtime_url) as connection:
            assert [row["decision"] for row in connection.execute(
                "select decision from library.local_album_musicbrainz_correction_decisions where library_id = %s"
                " and album_key = %s and field = 'folder'", (first["library_id"], first["album_key"])).fetchall()] == [
                "approved", "approved"], "the answers went along: none is left under the other name"
            assert [(row["local_track_id"], row["parent_path"]) for row in connection.execute(
                "select local_track_id, parent_path from library.local_album_musicbrainz_move_targets"
                " where library_id = %s and album_key = %s", (first["library_id"], first["album_key"])).fetchall()] == [
                (track_id, "X:/Shelf")], "the folder given stays"
    # A write that began before the title was undone and redone tells its failure by the name it knew.
    before = [{**row, "proposed_value": row["proposed_value"].replace(TITLE, CUT[0])} for row in shown]
    corrections.record_write_outcome(library_id=first["library_id"], album_key=first["album_key"], rows=before,
                                     reason="The disc stayed.", observed_at=now)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert {(row["proposed_value"], row["reason"]) for row in connection.execute(
            "select proposed_value, reason from library.local_album_musicbrainz_correction_failures"
            " where library_id = %s and album_key = %s", (first["library_id"], first["album_key"])).fetchall()} == {
            (row["proposed_value"], "The disc stayed.") for row in shown}
    # Compared anew, as after a write or a scan: the same.
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("update library.local_album_musicbrainz_corrections set signature = 'before'"
                           " where library_id = %s and album_key = %s", (first["library_id"], first["album_key"]))
        connection.commit()
    corrections.refresh(album_ids=[first["id"]])
    discs(TITLE, "approved")


@pytest.mark.parametrize("ended", [False, True], ids=["its own album is gone", "the join has ended"])
def test_live_an_undo_of_a_joined_disc_that_cannot_be_done_speaks_of_the_disc(watcher_repair_inventory, ended):
    from music_app.services.musicbrainz_history_undo import DISC_ALBUM_GONE, DISC_ALREADY_APART, HistoryUndo
    from music_app.services.musicbrainz_release_identity_postgres import _store_bonus_joins

    fixture = watcher_repair_inventory
    fixture.seed(*_entries(fixture, CUT[0], 4, folder="Solenium One"),
                 *_entries(fixture, CUT[1], 3, folder="Solenium Two"))
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        albums = _albums(connection, *CUT)
        first, second = albums[CUT[0]], albums[CUT[1]]
        library_id = first["library_id"]
        outcome, now = _match(connection, [first, second])
        _store_bonus_joins(connection, [outcome], [first["id"], second["id"]], now)
        connection.commit()
    drain(fixture.config, connect=isolatedPostgres._connect)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        (joined,) = _logged(connection, library_id, "album_disc_join")
        if ended:  # As the matcher stores a set it finds no longer whole: apart, without places.
            connection.execute("""update library.album_bonus_joins set state = 'apart', reason = 'album_changed',
                main_album_key = null, main_signature = null, release_mbid = null, bonus_places = null, bonus_disc = null,
                applied_at = null
                where library_id = %s and bonus_album_key = %s""", (library_id, second["album_key"]))
        else:
            connection.execute("delete from library.local_albums where id = %s", (second["id"],))
        connection.commit()

    undo = HistoryUndo(fixture.config, connect=isolatedPostgres._connect)
    assert asyncio.run(undo.undo(joined["undo_ref"], actor_account_id=None)) == {
        "refused": DISC_ALREADY_APART if ended else DISC_ALBUM_GONE}


def test_live_the_stored_changes_of_joined_albums_are_compared_again_once_by_the_background_refresh(
        watcher_repair_inventory):
    """An album whose disc was joined before keeps the change that numbered the disc's songs after its own last one.
    The background refresh, which reads marked albums alone, compares it again without a scan, a match or a visit."""
    from music_app.services import musicbrainz_rules_refresh as rules
    from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository
    from music_app.services.musicbrainz_release_identity_postgres import _store_bonus_joins

    fixture = watcher_repair_inventory
    fixture.seed(*_entries(fixture, CUT[0], 4, folder="Solenium One"),
                 *_entries(fixture, CUT[1], 3, folder="Solenium Two"))
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        found = _albums(connection, *CUT)
        first, second = (found[title] for title in CUT)
        outcome, now = _match(connection, [first, second])
        _store_bonus_joins(connection, [outcome], [first["id"], second["id"]], now)
        connection.commit()
    drain(fixture.config, connect=isolatedPostgres._connect)
    corrections = MusicBrainzCorrectionsPostgresRepository(fixture.config, connect=_connect(fixture))
    corrections.refresh()

    def numbered_on(connection):
        return connection.execute(
            "select count(*) as count from library.local_album_musicbrainz_correction_rows where library_id = %s"
            " and album_key = %s and field = 'track_number'",
            (first["library_id"], first["album_key"])).fetchone()["count"]

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert numbered_on(connection) == 0
        # As stored before: the change, a signature of that comparison, and no run of the joined albums yet.
        connection.execute("""insert into library.local_album_musicbrainz_correction_rows
              (library_id, album_key, field, disc_number, track_number, current_value, proposed_value, kind, mode,
               local_track_id)
            values (%s, %s, 'track_number', 1, 1, '1', '5', 'disc_track_number', 'auto', %s)""",
            (first["library_id"], first["album_key"], second["track_ids"][0]))
        connection.execute("update library.local_album_musicbrainz_corrections set signature = 'before'"
                           " where library_id = %s and album_key = %s", (first["library_id"], first["album_key"]))
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute("delete from library.musicbrainz_correction_refresh_runs where reason = %s",
                           (rules.JOINED_DISCS_REASON,))
        assert numbered_on(connection) == 1
        connection.commit()

    assert corrections.refresh() == 1, "the joined album alone"

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert numbered_on(connection) == 0
        run = connection.execute("select total_albums, checked_albums, completed_at"
                                 " from library.musicbrainz_correction_refresh_runs"
                                 " where library_id = %s and reason = %s",
                                 (first["library_id"], rules.JOINED_DISCS_REASON)).fetchone()
        assert (run["total_albums"], run["checked_albums"]) == (1, 1) and run["completed_at"] is not None
    assert corrections.refresh() == 0, "once"
