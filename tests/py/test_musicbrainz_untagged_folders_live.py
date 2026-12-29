"""Folders of songs without artist and album tags on real isolated PostgreSQL (0952): the folder's job matches it, its
songs become that release's album, and an Undo makes them loose tracks again. Names and MusicBrainz invented."""
from __future__ import annotations

import threading
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone

import pytest

from music_app.services.musicbrainz_untagged_folders import NOTHING, UntaggedFolderProcessor
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_musicbrainz_untagged_folders import HARBOUR, MusicBrainz, _mbid, _songs

AMBERLINE = {"artist": "Amberline", "album_artist": "Amberline", "album": "Harbour"}
NO_TAGS = {"artist": "Unknown Artist", "album_artist": "Unknown Artist", "album": "", "year": None}


class Library:
    """The fixture's files, stored as a scan stores them, and the folders' lane over an in-memory MusicBrainz."""

    def __init__(self, fixture):
        self.fixture, self.entries, self.scanning = fixture, [], False
        self.musicbrainz = MusicBrainz()
        self.now = datetime.now(timezone.utc)

    def add(self, folder, titles, seconds=200, name="{place:02d} - {title}.flac", step=1, **tags):
        """``step`` 10 numbers the songs 1, 11, 21: too few of a row for their folder to be an album by its name."""
        for place, title in enumerate(titles):
            number = 1 + step * place
            entry = self.fixture.entry(f"{folder}/" + name.format(place=number, title=title))
            entry.update({**NO_TAGS, "duration_seconds": seconds + 7 * place, "track_number": number,
                          "disc_number": None, **tags})
            if tags:
                entry["title"] = title
            self.entries.append(entry)

    def scan(self):
        self.fixture.seed(*(dict(entry) for entry in self.entries))

    def run(self, sql, params=()):
        with isolatedPostgres._connect(self.fixture.setup_url) as connection:
            cursor = connection.execute(sql, params)
            rows = cursor.fetchall() if cursor.description else []
            connection.commit()
        return rows

    def jobs(self):
        from music_app.services.musicbrainz_untagged_folders_postgres import UntaggedFolderJobs

        return UntaggedFolderJobs(self.fixture.config, connect=isolatedPostgres._connect,
                                  scan_running=lambda _config: self.scanning)

    def match(self, *, limit=40):
        """Every folder job that is due; how many ran. One that queues itself without end fails."""
        lane = UntaggedFolderProcessor(jobs=self.jobs(), client=self.musicbrainz.client(), now=lambda: self.now)
        for done in range(limit):
            self.now = max(self.now, datetime.now(timezone.utc)) + timedelta(milliseconds=1)
            if not lane.process_next(worker_id="folders")["processed"]:
                return done
        raise AssertionError("the folders are asked about again and again")

    def ask_again(self):
        """The folders' next comparison, as 30 days later."""
        self.run("update library.untagged_folder_matches set observed_at = observed_at - interval '31 days'")
        self.run("select library.ask_untagged_folder(id, 'asked', 0) from library.untagged_folder_matches")
        self.match()

    def move(self, old, new):
        """The folder renamed, as a publication takes over the rows of moved files."""
        from music_app.services.moved_track_files import repoint_track_files

        moves = []
        for entry in self.entries:
            path = entry["path"].replace("\\", "/")
            if f"/{old}/" in path:
                moved = self.fixture.entry(path.split("/Music/", 1)[1].replace(old, new, 1))["path"]
                moves.append({"old_path": entry["path"], "new_path": moved})
                entry["path"] = moved
        with isolatedPostgres._connect(self.fixture.setup_url) as connection:
            assert repoint_track_files(connection, moves) == len(moves) > 0

    def grouped(self):
        """{file name under its folder: (album, album artist)}, None for a loose track."""
        return {"/".join(row["private_path"].replace("\\", "/").split("/")[-2:]):
                (row["album"], row["artist"]) if row["album"] else None for row in self.run(
            "select files.private_path, albums.title as album, artists.name as artist"
            " from library.local_track_files files join library.local_tracks tracks on tracks.id = files.track_id"
            " left join library.local_albums albums on albums.id = tracks.album_id"
            " left join library.local_artists artists on artists.id = albums.artist_id"
            " where files.scan_cache_stale is false")}

    def albums_of(self, folder):
        return {album for path, album in self.grouped().items() if path.startswith(f"{folder}/")}

    def folder(self):
        (row,) = self.run("select state, reason, decision, applies from library.untagged_folder_matches")
        return row["state"], row["reason"], row["decision"], row["applies"]

    def changes(self, *fields):
        return self.run("select track_id, field, current_value, proposed_value, state, decision from"
                        " library.local_track_musicbrainz_corrections where field = any(%s) order by track_id, field",
                        (list(fields),))

    def decide(self, decision, from_state, connect=isolatedPostgres._connect):
        """As the Edits Queue does with one song's artist row."""
        from music_app.services.musicbrainz_loose_track_edits_postgres import LooseTrackEdits

        row = self.changes("artist")[0]
        decided = LooseTrackEdits(self.fixture.config, connect=connect).decide(
            decision=decision, from_states=(from_state,), actor_account_id=None, now=self.now, picked=[
                {key: row[key] for key in ("track_id", "field", "current_value", "proposed_value")}])
        assert decided, f"no {from_state} change was decided"
        return decided


@pytest.fixture
def library(watcher_repair_inventory):  # noqa: F811
    held = Library(watcher_repair_inventory)
    held.musicbrainz.add("Harbour", "Amberline", _songs(HARBOUR))
    return held


def test_live_a_folder_that_is_a_whole_release_becomes_its_album_and_no_other_folder_does(library):
    library.add("New/Harbour rip", HARBOUR, step=10)
    library.add("New/Private tapes", ("Oak", "Elm", "Ash"), seconds=71, step=10)
    library.add("Tagged", HARBOUR[:2], artist="Slow Lantern", album_artist="Slow Lantern", album="Evening Post")
    library.scan()
    before = library.grouped()
    assert library.albums_of("Harbour rip") == {None}
    assert library.jobs().compared_counts() == (0, 2)

    library.match()
    assert library.jobs().compared_counts() == (2, 0)

    assert library.albums_of("Harbour rip") == {("Harbour", "Amberline")}
    others = {path: album for path, album in before.items() if not path.startswith("Harbour rip")}
    assert {path: library.grouped()[path] for path in others} == others
    assert {(row["field"], row["current_value"], row["proposed_value"], row["state"])
            for row in library.changes("artist", "album")} == {
        ("artist", "", "Amberline", "certain"), ("album", "", "Harbour", "certain")}
    assert [row["proposed_value"] for row in library.changes("title")] == list(HARBOUR)
    assert library.run("select distinct flat_title, flat_artist <> '' as named from"
                       " library.local_track_musicbrainz_corrections") == [{"flat_title": "Harbour", "named": True}], (
        "its songs stand together under their album in the queue's flat order")
    titles = library.run("select tracks.title from library.local_tracks tracks join library.local_albums albums"
                         " on albums.id = tracks.album_id where albums.title = 'Harbour' order by tracks.track_number")
    assert [row["title"] for row in titles] == list(HARBOUR), "shown by their songs' names, not by the files'"

    library.scan()  # A full rescan keeps it.
    assert library.albums_of("Harbour rip") == {("Harbour", "Amberline")}
    asked = len(library.musicbrainz.asked)
    library.match()
    assert len(library.musicbrainz.asked) == asked, "nothing changed, so MusicBrainz is not asked again"


def _places(library):
    return [(row["disc_number"], row["track_number"], row["title"]) for row in library.run(
        "select tracks.disc_number, tracks.track_number, tracks.title from library.local_tracks tracks"
        " where tracks.album_id is not null order by tracks.disc_number, tracks.track_number")]


def test_live_songs_without_a_number_stand_in_their_releases_order(library):
    library.add("New/Harbour rip", HARBOUR, name="{title}.flac", track_number=None)
    library.scan()
    library.match()
    placed = [(None, place, title) for place, title in enumerate(HARBOUR, start=1)]
    assert _places(library) == placed
    library.scan()
    assert _places(library) == placed, "a scan keeps it"
    library.entries[0]["track_number"] = 9
    library.scan()
    assert _places(library)[-1] == (None, 9, HARBOUR[0]), "a number of its own comes first"


def test_live_undo_of_one_song_takes_the_whole_folder_apart_and_redo_puts_it_back(library):
    library.add("New/Harbour rip", HARBOUR, step=10)
    library.scan()
    library.match()

    assert library.decide("undone", "applied") == 2 * len(HARBOUR), "the album and artist of every song"
    library.match()
    assert library.albums_of("Harbour rip") == {None}
    assert library.folder() == ("certain", "whole_release", "undone", False)
    library.scan()
    library.match()
    assert library.albums_of("Harbour rip") == {None}, "and it stays undone"

    library.run("update library.local_track_musicbrainz_corrections set decision = 'approved' where field = 'artist'")
    library.match()
    assert library.albums_of("Harbour rip") == {("Harbour", "Amberline")}


def test_live_an_uncertain_folder_stays_loose_until_it_is_approved(library):
    library.add("New/Harbour rip", HARBOUR[:-1], step=10)
    library.scan()
    library.match()

    assert library.folder() == ("review", "songs_missing", None, False)
    assert library.albums_of("Harbour rip") == {None}
    assert {row["state"] for row in library.changes("artist", "album", "title")} == {"review"}

    assert library.decide("approved", "pending") == 2 * (len(HARBOUR) - 1)
    library.match()
    assert library.albums_of("Harbour rip") == {("Harbour", "Amberline")}


def test_live_an_untagged_song_beside_tagged_ones_stays_as_it_is(library):
    library.add("New/Harbour rip", HARBOUR[:-1], step=10)
    library.add("New/Harbour rip", ("Glass Orchard",), seconds=228, name="41 - {title}.flac", **AMBERLINE)
    library.scan()
    before = library.grouped()
    library.match()
    assert library.folder()[:2] == ("none", "tagged_neighbours")
    assert library.grouped() == before and not library.musicbrainz.asked and not library.changes("artist", "album")


def _copy_labels(library):
    labels = {"/".join(row["private_path"].replace("\\", "/").split("/")[-2:]): row["label"] for row in library.run(
        "select private_path,"
        " nullif(metadata #>> '{scan_cache,file_entry,local_album_membership_problem}', '') as label"
        " from library.local_track_files where scan_cache_stale is false")}
    return {path: (album, labels[path]) for path, album in library.grouped().items()}


def test_live_a_folder_the_library_holds_tagged_is_grouped_as_a_tagged_copy_of_it_is(library):
    """The same two folders with tags in both say what the app makes of two copies; an untagged one ends so too."""
    held = {**AMBERLINE, "year": 1998}
    library.add("Amberline/Harbour", HARBOUR, **held)
    library.add("New/Harbour rip", HARBOUR, **held, step=10)
    library.scan()
    both_tagged = _copy_labels(library)
    assert set(library.grouped().values()) >= {("Harbour", "Amberline")}

    for entry in library.entries[len(HARBOUR):]:
        entry.update(NO_TAGS)
    library.scan()
    assert library.albums_of("Harbour rip") == {None}
    library.run("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                " values (%s, 'Harbour', now())", (_mbid(501),))
    library.run("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, media, refreshed_at)"
                " values (%s, %s, 'Harbour', '[]', now())", (_mbid(1), _mbid(501)))
    library.run("insert into library.local_album_musicbrainz_releases (library_id, album_key, state,"
                " release_group_mbid, release_mbid, matcher_version, observed_at, match_quality)"
                " select library_id, album_key, 'release', %s, %s, 18, now(), 'order_exact' from library.local_albums"
                " where title = 'Harbour'", (_mbid(501), _mbid(1)))
    library.match()

    assert _copy_labels(library) == both_tagged
    (row,) = library.run("select release_year from library.untagged_folder_matches")
    assert row["release_year"] == 1998, "the held album's year, so both copies are one album"


def test_live_after_an_undo_another_release_found_only_waits_for_approval(library):
    library.add("New/Harbour rip", HARBOUR, step=10)
    library.scan()
    library.match()
    library.decide("undone", "applied")
    library.match()

    library.musicbrainz.releases.clear()
    library.musicbrainz.add("Harbour Nights", "Amberline", _songs(HARBOUR), number=7)
    library.ask_again()
    state, _reason, decision, applies = library.folder()
    assert (state, decision, applies) == ("review", "undone", False)
    library.ask_again()
    assert library.folder()[0] == "review" and not library.folder()[3], "and no later comparison applies it"
    assert library.albums_of("Harbour rip") == {None}

    library.decide("approved", "pending")
    library.match()
    assert library.folder()[2:] == ("approved", True)
    assert library.albums_of("Harbour rip") == {("Harbour Nights", "Amberline")}


def test_live_an_approved_folder_keeps_its_release_when_another_one_is_found(library):
    library.add("New/Harbour rip", HARBOUR[:-1], step=10)
    library.scan()
    library.match()
    library.decide("approved", "pending")
    library.match()
    assert library.albums_of("Harbour rip") == {("Harbour", "Amberline")}

    library.musicbrainz.releases.clear()
    library.musicbrainz.add("Harbour Nights", "Amberline", _songs(HARBOUR[:-1]), number=7)
    library.ask_again()
    (row,) = library.run("select release_mbid::text, decision, applies from library.untagged_folder_matches")
    assert (row["release_mbid"], row["decision"], row["applies"]) == (_mbid(1), "approved", True)
    assert library.albums_of("Harbour rip") == {("Harbour", "Amberline")}


@pytest.mark.parametrize("old_folder_first", (True, False))
def test_live_a_renamed_folder_keeps_its_undo(library, old_folder_first):
    library.add("New/Harbour rip", HARBOUR, step=10)
    library.scan()
    library.match()
    library.decide("undone", "applied")
    library.match()

    library.move("Harbour rip", "Harbour rip (old rip)")
    library.run("update ops.metadata_enrichment_jobs jobs set priority = case when (folders.folder like '%%(old rip)')"
                " = %s then 0 else 1 end from library.untagged_folder_matches folders"
                " where folders.id = jobs.untagged_folder_id and jobs.state = 'queued'", (old_folder_first,))
    library.match()

    (row,) = library.run("select folder, decision, applies from library.untagged_folder_matches")
    assert row["folder"].endswith("(old rip)") and (row["decision"], row["applies"]) == ("undone", False)
    assert library.albums_of("Harbour rip (old rip)") == {None}
    assert {change["decision"] for change in library.changes("artist", "album")} == {"undone"}


def test_live_a_renamed_folder_keeps_its_approval(library):
    library.add("New/Harbour rip", HARBOUR[:-1], step=10)
    library.scan()
    library.match()
    library.decide("approved", "pending")
    library.match()

    library.move("Harbour rip", "Harbour rip (old rip)")
    library.match()

    (row,) = library.run("select decision, applies from library.untagged_folder_matches")
    assert (row["decision"], row["applies"]) == ("approved", True)
    assert library.albums_of("Harbour rip (old rip)") == {("Harbour", "Amberline")}


def test_live_a_decision_made_while_the_folder_is_compared_is_kept(library):
    library.add("New/Harbour rip", HARBOUR, step=10)
    library.scan()
    library.match()
    folder_id = library.run("select id from library.untagged_folder_matches")[0]["id"]
    jobs = library.jobs()
    folder = jobs.load(folder_id)
    library.decide("undone", "applied")

    jobs.store(folder, {**NOTHING, "reason": "no_release"}, observed_at=library.now)

    assert library.folder() == ("certain", "whole_release", "undone", False)


@pytest.mark.parametrize("work", ["store", "forget"])
def test_live_a_decision_that_meets_the_folders_background_work_ends_and_is_kept(library, work):
    """Made while the background work is about to store: both take the folder first, so that work waits for the decision,
    and then finds the folder decided on."""
    library.add("New/Harbour rip", HARBOUR, step=10)
    library.scan()
    library.match()
    folder_id = library.run("select id from library.untagged_folder_matches")[0]["id"]
    jobs = library.jobs()
    folder = jobs.load(folder_id)
    ended = []

    def background():
        try:
            if work == "store":
                jobs.store(folder, {**NOTHING, "reason": "no_release"}, observed_at=library.now)
            else:
                jobs.forget(folder)
            ended.append("done")
        except Exception as error:  # noqa: BLE001 - the case says what the background's work failed with
            ended.append(type(error).__name__)

    click = isolatedPostgres._connect(library.fixture.setup_url)
    try:
        click.execute("select 1")  # so that the decision's transaction is this one, not ended yet
        assert library.decide("undone", "applied", connect=lambda _url: nullcontext(click)) == 2 * len(HARBOUR)
        thread = threading.Thread(target=background)
        thread.start()
        thread.join(1.0)
        assert thread.is_alive(), "the background waits for the decision"
        click.commit()
        thread.join(30)
    finally:
        click.close()
    assert ended == ["done"]
    assert library.folder() == ("certain", "whole_release", "undone", False)
    assert {row["decision"] for row in library.changes("album", "artist")} == {"undone"}


def test_live_a_songs_own_answer_that_comes_after_its_folders_changes_nothing(library):
    from music_app.services.musicbrainz_loose_tracks_postgres import LooseTrackJobs

    library.add("New/Harbour rip", HARBOUR, step=10)
    library.scan()
    library.match()
    library.decide("undone", "applied")
    song = library.changes("album")[0]
    stored = ("select to_jsonb(matches) as match, (select jsonb_agg(to_jsonb(changes) order by changes.field) from"
              " library.local_track_musicbrainz_corrections changes where changes.track_id = matches.track_id) as changes"
              " from library.local_track_musicbrainz_matches matches where matches.track_id = %s")
    [before] = library.run(stored, (song["track_id"],))

    LooseTrackJobs(library.fixture.config, connect=isolatedPostgres._connect).store(
        {"library_id": before["match"]["library_id"], "track_id": song["track_id"], "title": "", "artist": "",
         "album": "", "year": "", "duration_seconds": 200}, {"state": "certain"},
        [{"field": "album", "state": "certain", "current_value": "", "proposed_value": "Quay Songs"}],
        reason="matched", observed_at=library.now)

    assert library.run(stored, (song["track_id"],)) == [before]
    assert library.folder() == ("certain", "whole_release", "undone", False)


def test_live_a_decision_that_meets_the_end_of_a_files_write_ends(library):
    """An album taken out of a file again: the write tells the file, which marks its folder, before the change."""
    from music_app.services.musicbrainz_loose_track_edits_postgres import LooseTrackEdits

    library.add("New/Harbour rip", HARBOUR, step=10)
    library.scan()
    library.match()
    change = library.changes("album")[0]
    [file] = library.run("update library.local_track_files set metadata = jsonb_set(metadata,"
                         " '{scan_cache,file_entry,kept_loose_album}', '\"Harbour\"') where track_id = %s"
                         " returning id, (select library_id from library.local_tracks where id = track_id)",
                         (change["track_id"],))
    ended = []

    def write():
        try:
            LooseTrackEdits(library.fixture.config, connect=isolatedPostgres._connect).written({
                "library_id": file["library_id"], "track_id": change["track_id"], "file_id": file["id"],
                "changes": [{**change, "put_back": True}]}, now=library.now)
            ended.append("done")
        except Exception as error:  # noqa: BLE001 - the case says what the write failed with
            ended.append(type(error).__name__)

    click = isolatedPostgres._connect(library.fixture.setup_url)
    try:
        click.execute("select 1 from library.untagged_folder_matches for update")  # as a decision begins
        thread = threading.Thread(target=write)
        thread.start()
        thread.join(1.0)
        assert thread.is_alive(), "the write waits for the decision"
        assert library.decide("undone", "applied", connect=lambda _url: nullcontext(click)) == 2 * len(HARBOUR)
        click.commit()
        thread.join(30)
    finally:
        click.close()
    assert ended == ["done"]


def _undo_all(library):
    """One page of Undo for everything the queue lists."""
    from music_app.services.loose_track_states import listed_keys
    from music_app.services.musicbrainz_loose_track_edits_postgres import decide_next_tracks

    [row] = library.run("select distinct library_id from library.local_track_musicbrainz_corrections")
    with isolatedPostgres._connect(library.fixture.setup_url) as connection:
        return decide_next_tracks(connection, {
            **row, "after": 0, "limit": 100, "sections": ["applied"], "loose_left": [], "loose_keys": listed_keys(),
            "kinds": None, "from_states": ["applied"], "rests": None, "decision": "undone", "account_id": None,
            "started_at": library.now, "now": library.now})["decided"]


@pytest.mark.parametrize("undo, fields", [(lambda library: library.decide("undone", "applied"), 2), (_undo_all, 3)],
                         ids=["one song", "everything listed"])
def test_live_a_decision_that_meets_a_songs_removal_waits_for_it_and_decides_the_others(library, undo, fields):
    """The removal has marked the folder and then drops the song's changes: a decision that held them already, waiting
    for the folder, would end one of the two."""
    library.add("New/Harbour rip", HARBOUR, step=10)
    library.scan()
    library.match()
    removed = library.changes("artist")[-1]["track_id"]
    ended = []

    def click():
        try:
            ended.append(undo(library))
        except Exception as error:  # noqa: BLE001 - the case says what the click failed with
            ended.append(type(error).__name__)

    removal = isolatedPostgres._connect(library.fixture.setup_url)
    try:
        removal.execute("delete from library.local_track_files where track_id = %s", (removed,))
        thread = threading.Thread(target=click)
        thread.start()
        thread.join(1.0)
        assert thread.is_alive(), "the decision waits for the removal"
        removal.execute("delete from library.local_tracks where id = %s", (removed,))
        removal.commit()
        thread.join(30)
    finally:
        removal.close()
    assert ended == [fields * (len(HARBOUR) - 1)]
    assert {row["decision"] for row in library.changes("album", "artist")} == {"undone"}
    assert library.folder()[2] == "undone"


def _undo_picked(library):
    """Undo of the artist of every song, selected."""
    from music_app.services.musicbrainz_loose_track_edits_postgres import LooseTrackEdits

    return LooseTrackEdits(library.fixture.config, connect=isolatedPostgres._connect).decide(
        decision="undone", from_states=("applied",), actor_account_id=None, now=library.now, picked=[
            {key: row[key] for key in ("track_id", "field", "current_value", "proposed_value")}
            for row in library.changes("artist")])


@pytest.mark.parametrize("undo, fields", [(_undo_picked, 2), (_undo_all, 3)], ids=["selected", "everything listed"])
@pytest.mark.parametrize("last_first", [False, True], ids=["in order", "the other way"])
def test_live_a_decision_on_several_folders_that_meets_a_scan_of_them_ends(library, undo, fields, last_first):
    """A scan marks the folders in the order it writes their files. The decision holds neither while it waits."""
    quay = ("Paper Coat", "Late Mill", "Amber Room", "Winter Post")
    library.musicbrainz.add("Quay Songs", "Slow Lantern", _songs(quay))
    library.add("New/Harbour rip", HARBOUR, step=10)
    library.add("New/Quay rip", quay, step=10)
    library.scan()
    library.match()
    folders = library.run("select folders.id, min(files.id) as file_id from library.untagged_folder_matches folders"
                          " join library.local_track_musicbrainz_matches matches on matches.untagged_folder_id = folders.id"
                          " join library.local_track_files files on files.track_id = matches.track_id"
                          " where folders.state = 'certain' group by folders.id order by folders.id")
    assert len(folders) == 2
    ended = []

    def click():
        try:
            ended.append(undo(library))
        except Exception as error:  # noqa: BLE001 - the case says what the click failed with
            ended.append(type(error).__name__)

    first, second = reversed(folders) if last_first else folders
    write = ("update library.local_track_files set metadata = jsonb_set(metadata, '{scan_cache,file_entry,genre}',"
             " '\"Folk\"') where id = %s")
    scan = isolatedPostgres._connect(library.fixture.setup_url)
    try:
        scan.execute(write, (first["file_id"],))
        thread = threading.Thread(target=click)
        thread.start()
        thread.join(1.0)
        assert thread.is_alive(), "the decision waits for the scan"
        scan.execute(write, (second["file_id"],))
        scan.commit()
        thread.join(30)
    finally:
        scan.close()
    assert ended == [fields * (len(HARBOUR) + len(quay))]
    assert {row["decision"] for row in library.run("select decision from library.untagged_folder_matches")} == {"undone"}


def test_live_folders_of_one_box_are_each_its_discs_once_all_were_asked(library):
    works = (("1 Quiet Opera", ("Prelude in Grey", "Ferry Chorus")), ("2 Winter Opera", ("Snow Aria", "Lamp Finale")))
    library.musicbrainz.add("Collected Works", "Ada North", *(_songs(songs) for _name, songs in works))
    for name, songs in works:
        library.add(f"New/Collected Works/{name}", songs, step=10)
    library.scan()
    library.match()
    assert {album for name, _songs_of in works for album in library.albums_of(name)} == {
        ("Collected Works", "Ada North")}
    assert {(disc, title) for disc, _number, title in _places(library)} == {
        (disc, title) for disc, (_name, songs) in enumerate(works, start=1) for title in songs}


def test_live_nothing_is_regrouped_while_a_scan_runs(library):
    library.add("New/Harbour rip", HARBOUR, step=10)
    library.scan()
    library.scanning = True
    library.match()
    assert library.folder()[3] is True and library.albums_of("Harbour rip") == {None}

    library.scanning, library.now = False, library.now + timedelta(minutes=2)
    library.match()
    assert library.albums_of("Harbour rip") == {("Harbour", "Amberline")}


def test_live_songs_that_get_other_tags_leave_the_folders_release(library):
    library.add("New/Harbour rip", HARBOUR, step=10)
    library.scan()
    library.match()
    for entry in library.entries:
        entry.update(artist="Slow Lantern", album_artist="Slow Lantern", album="Evening Post")
    library.scan()
    library.match()
    assert library.albums_of("Harbour rip") == {("Evening Post", "Slow Lantern")}
    assert not library.run("select 1 from library.untagged_folder_matches")
    assert not library.changes("artist", "album", "title")
