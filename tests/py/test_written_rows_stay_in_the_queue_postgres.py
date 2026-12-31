"""A tag that Write to files wrote stays in the Edits Queue as "Written", for the days every finished change stays:
Undo write puts the file's old tag back alone, Undo the file's and the app's. Real tagged MP3 files, the real writer, a
throwaway database."""
from __future__ import annotations

import asyncio
from datetime import timedelta
from types import SimpleNamespace

import pytest

from music_app.routes.musicbrainz_corrections_writer_asgi import MusicBrainzCorrectionsWriter
from music_app.services import musicbrainz_corrections_postgres as corrections
from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService
from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository
from music_app.services.musicbrainz_history_undo import HistoryUndo
from music_app.services.musicbrainz_rules_refresh import CAPITALS_REASON
from tests.e2e.support import isolatedPostgres
from tests.py.edits_queue_presses import KEYS, PRESSES, row_says
from tests.py.test_edits_always_save_rows_postgres import (  # noqa: F401 (live fixture)
    ALBUM, ARTIST, TITLES, _file_title, _rows, edit_route)
from tests.py.test_edits_queue_writes_its_own_song_postgres import _publish
from tests.py.test_musicbrainz_corrections_postgres import BOX, _credit, _medium, _store_release, library_writes_tags
from tests.py.test_musicbrainz_release_identity_postgres import NOW
from tests.py.test_undone_field_follows_written_title_postgres import CORRECTED, _matched, _tags

SONG = f"{TITLES[0]}!"


def _retitle(path, title):
    from mutagen import id3

    tags = id3.ID3(path)
    tags.setall("TIT2", [id3.TIT2(encoding=3, text=[title])])
    tags.save(path)


@pytest.fixture
def written(edit_route, monkeypatch, request):  # noqa: F811
    """The album's title and its first song's title, written by one Write to files; the written title gives the album
    another key. The song's tag and corrected title are the test's own where it names them."""
    route = edit_route
    tag, title = getattr(request, "param", (TITLES[0], SONG))
    clock = SimpleNamespace(now=NOW)
    monkeypatch.setattr(corrections, "_utc_now", lambda: clock.now)
    song = next(path for path in route.entries if TITLES[0] in path)
    if tag != TITLES[0]:
        _retitle(song, tag)
    _publish(route, *route.entries)
    with isolatedPostgres._connect(route.setup_url) as connection:
        _store_release(connection, BOX, CORRECTED, _credit(ARTIST),
                       [_medium(1, *((title, ARTIST) for title in (title, *TITLES[1:])))])
    key = route.album["album_key"]
    _matched(route, key)
    repository = MusicBrainzCorrectionsPostgresRepository(route.config)
    repository.refresh(observed_at=NOW)
    writer = MusicBrainzCorrectionsWriter(route.app, now=lambda: clock.now)
    picked = [{**row, "album_key": key} for row in repository.album_write(album_key=key, picked=True)["rows"]
              if row["field"] in ("album", "title")]
    assert sorted(row["field"] for row in picked) == ["album", "title"]
    assert asyncio.run(writer._write_album(key, picked, None)) == 2
    assert (_file_title(song), _tags(route, "TALB")) == (title, {CORRECTED})
    service = MusicBrainzCorrectionService(repository, now=lambda: clock.now)

    def album_key():
        [row] = _rows(route.setup_url, """select distinct albums.album_key from library.local_tracks tracks
            join library.local_albums albums on albums.id = tracks.album_id""")
        return row["album_key"]

    def listed():
        """Every row of the queue by its field, with its section; each heading counts exactly its rows."""
        found = {}
        for section in ("applied", "review"):
            for kind in service.edits_queue(section=section)["kinds"]:
                albums = service.edits_queue_page(section=section, kind=kind["kind"], after=None, limit=50)["albums"]
                assert sum(len(album["rows"]) for album in albums) == kind["rows"], (section, kind)
                found |= {row["field"]: {**row, "section": section, "album_key": album["album_key"]}
                          for album in albums for row in album["rows"]}
        return found

    def undo(*rows, held=False):
        return asyncio.run(HistoryUndo(route.config, write_tags=writer.put_back_tags).undo(
            rows[0]["undo_ref"], actor_account_id=None, held=held, rows=[{key: row[key] for key in KEYS} for row in rows]))

    _matched(route, album_key())
    repository.refresh(observed_at=NOW)
    return SimpleNamespace(route=route, clock=clock, repository=repository, writer=writer, service=service, song=song,
                           album_key=album_key, listed=listed, undo=undo)


def _shown_title(case):
    """The song's title as the app shows it."""
    [row] = _rows(case.route.setup_url, """select coalesce(tracks.corrected_title, tracks.title) as title
        from library.local_tracks tracks join library.local_track_files files on files.track_id = tracks.id
        where files.private_path = %s""", (case.song,))
    return row["title"]


def _write_due(case):
    """What the hourly Write to files writes of the album."""
    asyncio.run(case.writer._write_album(case.album_key(), None, None))


def test_written_tags_are_listed_as_written_and_counted_for_seven_days_and_then_go(written):
    rows = written.listed()
    for field in ("album", "title"):
        assert (rows[field]["state"], rows[field]["section"]) == ("written", "applied")
        assert rows[field]["undo_ref"].startswith("tags:") and "old_file" not in rows[field]
    assert rows["title"]["mode"] == "auto", "the page keeps an undone automatic change listed, and no other"
    assert sum(row["rows"] for row in written.service.queue_filter_counts()["counts"]
               if row["state"] == "state_written") == 2
    assert written.service.write_count() == 0, "nothing is left to write"

    # The hour it leaves is stored from the database's own time.
    [leaving] = _rows(written.route.setup_url, """select min(leaves_at) as first, max(leaves_at) as last,
        min(leaves_at) - now() as first_in, max(leaves_at) - now() as last_in from library.replaced_file_changes""")
    assert timedelta(days=7) - timedelta(minutes=10) <= leaving["first_in"] <= leaving["last_in"] <= timedelta(days=7, hours=1)
    written.clock.now = leaving["first"] - timedelta(minutes=1)
    assert {"album", "title"} <= set(written.listed()), "listed until then"
    written.clock.now = leaving["last"]
    assert not {"album", "title"} & set(written.listed())
    written.repository.refresh(observed_at=written.clock.now)
    assert _rows(written.route.setup_url, "select 1 from library.replaced_file_changes") == []
    assert len(_rows(written.route.setup_url, "select 1 from library.musicbrainz_write_rows")) == 2, \
        "the write's own record stays for Log History"


def test_undo_write_puts_the_files_old_tag_back_and_the_app_keeps_the_new_title(written):
    assert written.undo(written.listed()["title"], held=True) == {"undone": True}

    assert (_file_title(written.song), _shown_title(written)) == (TITLES[0], SONG)
    assert _tags(written.route, "TALB") == {CORRECTED}, "the album's own written title stays"
    rows = written.listed()
    assert (rows["title"]["state"], rows["title"]["section"], rows["title"]["shown"]) == ("pending", "review", True)
    assert rows["album"]["state"] == "written"

    _write_due(written)
    assert _file_title(written.song) == TITLES[0], "it waits for approval: no hourly write takes it"

    row = {key: rows["title"][key] for key in KEYS}
    assert written.service.decide_rows(action="approve", section="review", rows=[row], actor_account_id=None) == 1
    _write_due(written)
    assert _file_title(written.song) == SONG, "approved again, it is written again"
    assert written.listed()["title"]["state"] == "written"


@pytest.mark.parametrize("written", [(TITLES[0].lower(), TITLES[0])], indirect=True, ids=["capitals alone"])
def test_a_change_of_capitals_whose_write_was_undone_is_written_only_once_approved(written):
    """Such a change applies and is written by itself. Undo write is the user's word against that: neither the next look
    up, the comparison of rules 24 nor a write of everything takes it as approved."""
    route, writer = written.route, written.writer
    route.app.state.config["ALBUM_HAVEN_MB_FILE_WRITES_ENABLED"] = True
    library_writes_tags(route.setup_url, True)  # what applied by itself is written too
    [library] = _rows(route.setup_url, "select owner_account_id from library.libraries")
    owner = library["owner_account_id"]
    row = written.listed()["title"]
    assert (row["kind"], row["mode"], row["state"]) == ("case", "auto", "written")
    assert written.undo(row, held=True) == {"undone": True}

    def waits(after):
        row = written.listed()["title"]
        assert (row["state"], row["section"], bool(row["held"]), row["shown"]) == ("pending", "review", True, True), after
        assert (_file_title(written.song), _shown_title(written)) == (TITLES[0].lower(), TITLES[0]), after
        due = written.repository.album_write(album_key=written.album_key())["rows"]
        assert "title" not in [row["field"] for row in due], after

    def write_to_files():
        writer.start_run(actor_account_id=owner, rows=None, total_rows=max(1, written.repository.rows_to_write()))
        asyncio.run(writer.write_requested())
        assert writer.progress()["running"] is False

    def hour_passes():
        written.clock.now += timedelta(hours=1, minutes=1)
        run = asyncio.run(writer.auto_submit_if_due())
        asyncio.run(writer.write_requested())
        return run

    waits("Undo write")

    with isolatedPostgres._connect(route.setup_url) as connection:
        connection.execute("update integration.musicbrainz_releases set refreshed_at = refreshed_at + interval '1 day'")
        connection.execute("update library.local_album_musicbrainz_releases set observed_at = observed_at + interval '1 day'")
    assert written.repository.refresh(observed_at=written.clock.now) == 1
    waits("the album is looked up again")

    with isolatedPostgres._connect(route.setup_url) as connection:
        # As stored under older rules, where such a change waited on some matches.
        connection.execute("update library.local_album_musicbrainz_correction_rows set mode = 'review' where field = 'title'")
        connection.execute("update library.local_album_musicbrainz_corrections set signature = 'older rules'")
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute("delete from library.musicbrainz_correction_refresh_runs where reason = %s", (CAPITALS_REASON,))
    assert written.repository.refresh(observed_at=written.clock.now) == 1
    assert written.listed()["title"]["mode"] == "auto", "the comparison of rules 24 ran"
    waits("the comparison of rules 24")

    write_to_files()
    waits("Write to files")
    written.service.save_queue_settings(auto_submit_bulks=True, actor_account_id=owner)
    assert asyncio.run(writer.auto_submit_if_due()) is None  # learns the next hour
    hour_passes()
    waits("Auto submit")

    row = {key: written.listed()["title"][key] for key in KEYS}
    assert written.service.decide_rows(action="approve", section="review", rows=[row], actor_account_id=owner) == 1
    assert hour_passes()["origin"] == "auto_submit"
    assert _file_title(written.song) == TITLES[0], "approved, the same hourly write takes it"
    assert written.listed()["title"]["state"] == "written"


def test_undo_takes_back_the_files_tag_and_the_apps_title(written):
    assert written.undo(written.listed()["title"]) == {"undone": True}

    assert (_file_title(written.song), _shown_title(written)) == (TITLES[0], TITLES[0])
    assert written.listed()["title"]["state"] == "undone"
    _write_due(written)
    assert _file_title(written.song) == TITLES[0]


@pytest.mark.parametrize("presses", ["automatic", "written_undone"])
def test_a_written_titles_row_is_read_after_each_press_as_the_page_shows_it_then(written, presses):
    library_writes_tags(written.route.setup_url, True)
    for step in PRESSES[presses]:
        row, press = written.listed()["title"], step["press"]
        if row["state"] == "written" and press:
            assert written.undo(row, held=press == "undo-write") == {"undone": True}
        elif press:
            assert written.service.decide_rows(action=press, section=row["section"], actor_account_id=None,
                                               rows=[{key: row[key] for key in KEYS}]) == 1
        now = written.listed()["title"]
        assert row_says(now, "track_title") == step["row"], press
        assert (now["track_title"] == _shown_title(written)) and bool(now["held"]) == (press == "undo-write"), press


def test_an_album_title_goes_back_with_its_albums_key_and_ends_the_write(written):
    ref = written.listed()["album"]["undo_ref"]
    assert written.undo(written.listed()["title"], held=True) == {"undone": True}
    assert HistoryUndo(written.route.config).assess(ref)["state"] != "undone", "its other row can still be undone"
    assert written.undo(written.listed()["album"]) == {"undone": True}

    assert (_tags(written.route, "TALB"), _file_title(written.song)) == ({ALBUM}, TITLES[0])
    rows = written.listed()
    assert (rows["album"]["state"], rows["title"]["state"]) == ("undone", "pending")
    assert HistoryUndo(written.route.config).assess(ref)["state"] == "undone"


def test_clear_applied_takes_the_written_rows_and_log_history_still_undoes_them_all(written):
    rows = written.listed()
    ref = rows["title"]["undo_ref"]
    # With them goes what else was applied: here the name the song's file was given.
    assert written.service.clear_applied(actor_account_id=None) == sum(row["section"] == "applied" for row in rows.values())
    assert not {"album", "title"} & set(written.listed())
    undone = asyncio.run(HistoryUndo(written.route.config, write_tags=written.writer.put_back_tags).undo(
        ref, actor_account_id=None))
    assert undone == {"undone": True}
    assert (_tags(written.route, "TALB"), _file_title(written.song)) == ({ALBUM}, TITLES[0])
    assert {written.listed()[field]["state"] for field in ("album", "title")} == {"undone"}
