"""Track identities, works and inferred links on real isolated PostgreSQL (Delivery 5, migration 0560).

The repository connects as the app's own role, so its grants are tested too. MusicBrainz is
``musicbrainz_songs_mirror``; nothing leaves the machine.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from music_app.services.empty_local_album_retirement import retire_vacated_local_albums
from music_app.services.musicbrainz_corrections_postgres import _SYNC_SQL, MusicBrainzCorrectionsPostgresRepository
from music_app.services.track_identity_postgres import TrackIdentityPostgresRepository
from music_app.services.track_identity_worker import TrackIdentityProcessor
from music_app.services.track_songs_postgres import SongPagesPostgresRepository, inferred_work_links, same_recording
from music_app.services.musicbrainz_recordings_client import lookup_recording
from tests.e2e.support import isolatedPostgres
from tests.py.musicbrainz_songs_mirror import (
    OTHER_BAND,
    WRITER,
    SongsMirror,
    credit,
    mbid,
    recording,
    recording_id,
    relation,
    release,
    release_id,
    work,
    work_id,
)
from tests.py.test_musicbrainz_artist_migration_postgres import _dedicated_database_urls_or_skip

NOW = datetime(2026, 12, 22, 12, tzinfo=timezone.utc)
GROUP = mbid("e", 1)


class Library:
    """One library with helpers to add albums and decide their releases."""

    def __init__(self, setup_url: str, runtime_url: str) -> None:
        self.setup_url, self.runtime_url = setup_url, runtime_url
        self.mirror = SongsMirror()
        self.repository = TrackIdentityPostgresRepository({"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url},
                                                          connect=isolatedPostgres._connect)
        self.now = NOW
        self.progress: list[dict[str, object]] = []
        self.processor = TrackIdentityProcessor(repository=self.repository, client=self.mirror.client,
                                                now=lambda: self.now, progress=self.progress.append)
        with self.connect() as connection:
            self.library_id = connection.execute(
                "select libraries.id from app.bootstrap_owners owners join library.libraries libraries"
                " on libraries.owner_account_id = owners.account_id").fetchone()["id"]
            self.artist_id = connection.execute(
                "insert into library.local_artists (library_id, artist_key, name, metadata)"
                " values (%s, 'amberline', 'Amberline', '{}'::jsonb) returning id", (self.library_id,)).fetchone()["id"]
            connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                               " values (%s, 'Glass Harbour', %s)", (GROUP, NOW))

    def connect(self):
        return isolatedPostgres._connect(self.setup_url)

    def query(self, sql, *params):
        with self.connect() as connection:
            cursor = connection.execute(sql, params)
            return cursor.fetchall() if cursor.description else []

    def album(self, key: str, titles, *, seconds=200) -> list[int]:
        with self.connect() as connection:
            album_id = connection.execute(
                "insert into library.local_albums (library_id, artist_id, album_key, title, release_year, metadata)"
                " values (%s, %s, %s, %s, 1993, '{}'::jsonb) returning id",
                (self.library_id, self.artist_id, key, key.title())).fetchone()["id"]
            return [connection.execute(
                "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
                " track_number, duration_seconds, metadata) values (%s, %s, %s, %s, %s, 1, %s, %s, '{}'::jsonb)"
                " returning id", (self.library_id, album_id, self.artist_id, f"{key}-{number}", title, number,
                                  seconds)).fetchone()["id"] for number, title in enumerate(titles, start=1)]

    def decide(self, key: str, number: int, *, state="release") -> None:
        self.query("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, refreshed_at)"
                   " values (%s, %s, 'Glass Harbour', %s) on conflict do nothing", release_id(number), GROUP, NOW)
        self.query(
            "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
            " release_mbid, matcher_version, observed_at, match_quality) values (%s, %s, %s, %s, %s, 12, %s, %s)"
            " on conflict (library_id, album_key) do update set state = excluded.state,"
            " release_mbid = excluded.release_mbid, match_quality = excluded.match_quality",
            self.library_id, key, state, GROUP, release_id(number) if state == "release" else None, NOW,
            "order_exact" if state == "release" else None)

    def correct(self, key: str, *changes: tuple[str, int, str, str]) -> None:
        """The album's changes waiting in the Edits Queue, as (field, track number, new value, kind); none undoes them.
        Delivery 2's own statement stores the values shown for them."""
        with self.connect() as connection:
            connection.execute("delete from library.local_album_musicbrainz_correction_rows where album_key = %s", (key,))
            for field, number, proposed, kind in changes:
                connection.execute(
                    "insert into library.local_album_musicbrainz_correction_rows (library_id, album_key, field,"
                    " disc_number, track_number, current_value, proposed_value, kind, mode)"
                    " values (%s, %s, %s, %s, %s, 'as tagged', %s, %s, 'review')",
                    (self.library_id, key, field, 1 if number else 0, number, proposed, kind))
            connection.execute(_SYNC_SQL, {"album_keys": [key]})

    def settle(self) -> list[dict[str, object]]:
        results = []
        while (result := self.processor.process_asked() or self.processor.process_next(worker_id="t"))["processed"]:
            results.append(result)
            assert len(results) < 50, results[-3:]
        return results

    def identities(self, key: str) -> list[dict[str, object]]:
        return self.query(
            "select identity.*, tracks.title from library.local_tracks tracks"
            " left join library.local_track_identities identity on identity.track_id = tracks.id"
            " join library.local_albums albums on albums.id = tracks.album_id where albums.album_key = %s"
            " order by tracks.track_number", key)

    def flags(self) -> list[str]:
        return [row["album_key"] for row in self.query(
            "select album_key from library.musicbrainz_contribution_flags"
            " where reason = 'musicbrainz_work_link_missing' order by album_key")]


@pytest.fixture
def library(monkeypatch):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
    return Library(setup_url, runtime_url)


def song(number, title, **extra):
    return recording(number, title, works=[work(number, title)], **extra)


def test_an_album_gets_its_recordings_and_keeps_them_through_retags_moves_and_a_lost_match(library):
    first, second = library.album("harbour", ["Glass Harbour", "Paper Boats"])
    library.mirror.add("release", release(1, [song(1, "Glass Harbour"), song(2, "Paper Boats")]))
    library.settle()
    assert {row["reason"] for row in library.identities("harbour")} == {"album_undecided"}

    library.decide("harbour", 1)
    library.settle()
    matched = [str(row["recording_mbid"]) for row in library.identities("harbour")]
    assert matched == [recording_id(1), recording_id(2)]
    assert library.mirror.requests == [f"release/{release_id(1)}"]
    # The release is stored with its tracks' ISRCs, here none, so it is not read again for them (0570).
    assert library.query("select isrcs from integration.musicbrainz_release_recordings") == [{"isrcs": []}] * 2

    # New tags, another path and a match undone say nothing about the file.
    library.query("update library.local_tracks set title = 'Wrong Name', track_key = 'moved' where id = %s", first)
    library.query("update library.local_tracks set track_number = 7 where id = %s", second)
    library.decide("harbour", 1, state="release_group")
    library.settle()
    assert [str(row["recording_mbid"]) for row in library.identities("harbour")] == matched

    # Another file at the same path is another recording.
    library.query("update library.local_tracks set duration_seconds = 90 where id = %s", first)
    library.settle()
    assert [row["state"] for row in library.identities("harbour")] == ["unresolved", "matched"]


def test_a_moved_track_takes_its_identity_to_its_new_album_without_a_lookup(library):
    first, _second = library.album("harbour", ["Glass Harbour", "Paper Boats"])
    library.decide("harbour", 1)
    library.mirror.add("release", release(1, [song(1, "Glass Harbour"), song(2, "Paper Boats")]))
    library.settle()
    library.album("loose", ["Elsewhere"])
    library.query("update library.local_tracks set album_id = (select id from library.local_albums"
                  " where album_key = 'loose'), track_number = 2 where id = %s", first)
    library.settle()
    assert [row["state"] for row in library.identities("loose")] == ["unresolved", "matched"]
    assert library.mirror.requests == [f"release/{release_id(1)}"]


def test_an_album_that_takes_over_an_emptied_one_is_worked_out_next(library):
    library.album("harbour", ["Glass Harbour", "Paper Boats"])
    library.album("harbour deluxe", ["Elsewhere"])
    library.settle()
    queue = "select album_id, due_at from library.track_identity_albums order by album_id"
    old, new = library.query(queue)
    assert (old["due_at"], new["due_at"]) == (None, None)
    with library.connect() as connection:
        connection.execute("update library.local_tracks set album_id = %s, track_number = track_number + 1"
                           " where album_id = %s", (new["album_id"], old["album_id"]))
        retire_vacated_local_albums(connection, [(old["album_id"], new["album_id"])])
    library.repository.fold_marks(now=library.now)
    assert library.query(queue) == [{"album_id": new["album_id"], "due_at": library.now}]


def test_an_outage_is_said_retried_later_and_replaces_nothing(library):
    library.album("harbour", ["Glass Harbour"])
    library.decide("harbour", 1)
    library.mirror.add("release", release(1, [song(1, "Glass Harbour")]))
    library.mirror.down = True
    results = library.settle()
    assert [(row["state"], row["classification"]) for row in results] == [("retry_wait", "provider_unavailable")]
    assert library.identities("harbour")[0]["reason"] == "provider_unavailable"
    library.mirror.down = False
    assert library.settle() == []
    library.now += timedelta(minutes=11)
    library.settle()
    assert str(library.identities("harbour")[0]["recording_mbid"]) == recording_id(1)


def test_a_change_made_during_a_lookup_is_worked_out_again(library):
    [track_id] = library.album("harbour", ["Glass Harbour"])
    library.decide("harbour", 1)
    library.repository.fold_marks(now=NOW)
    claim = library.repository.claim_album(now=NOW)
    library.query("update library.local_tracks set title = 'Paper Boats'")
    library.repository.fold_marks(now=NOW)
    # What was worked out for the track as it was is not stored over the change.
    library.repository.finish_album(claim, results={track_id: {"reason": "title_conflict", "evidence": []}},
                                    observed_at=NOW)
    assert library.identities("harbour")[0]["state"] is None
    assert library.repository.claim_album(now=NOW)["album_id"] == claim["album_id"]


def test_an_album_changed_during_the_first_pass_is_worked_out_before_the_rest_of_it(library):
    for key in ("one", "two", "three"):
        library.album(key, ["Glass Harbour"])
    library.query("delete from library.track_identity_marks")
    library.query("insert into library.track_identity_albums (album_id, library_id, due_at, in_backfill)"
                  " select id, library_id, %s, true from library.local_albums", NOW - timedelta(days=1))
    library.query("delete from library.track_identity_backfill")
    library.query("insert into library.track_identity_backfill (library_id, total) values (%s, 3)", library.library_id)
    library.query("update library.local_tracks set title = 'Paper Boats' where track_key = 'three-1'")
    library.repository.fold_marks(now=NOW)
    claim = library.repository.claim_album(now=NOW)
    assert library.query("select album_key from library.local_albums where id = %s", claim["album_id"]) == [
        {"album_key": "three"}]
    # It left the pass, which counts it as looked at and still ends.
    assert library.repository.backfill_progress()["track_identity_backfill_checked"] == 1
    library.repository.finish_album(claim, results={}, observed_at=NOW)
    library.settle()
    assert library.repository.backfill_progress()["track_identity_backfill_in_progress"] is False


def test_a_recording_named_by_a_track_list_keeps_what_its_own_answer_said(library):
    library.album("harbour", ["Glass Harbour"])
    library.decide("harbour", 1)
    library.mirror.add("release", release(1, [{**song(1, "Glass Harbour"), "disambiguation": "live"}]))
    library.settle()
    claim = {"album_id": library.query("select id from library.local_albums")[0]["id"], "library_id": library.library_id,
             "request_number": -1, "failure_count": 0}
    library.repository.finish_album(claim, results={}, observed_at=NOW, found=[{"recordings": [
        {"mbid": recording_id(1), "title": "Glass Harbour (Edit)", "length_ms": 1000, "works_read": False}]}])
    assert library.query("select title, disambiguation from integration.musicbrainz_recordings") == [
        {"title": "Glass Harbour", "disambiguation": "live"}]


def test_movements_show_their_symphony_and_credits_are_kept(library):
    symphony = work(10, "Symphony in Blue", languages=("zxx",), kind="Symphony")
    parts = [work(number, f"Symphony in Blue: {numeral}", languages=("zxx",), relations=[
        relation("parts", "work", symphony, direction="backward", key=number),
        relation("composer", "artist", {"id": WRITER, "name": "Ada North"}, direction="backward")])
        for number, numeral in ((1, "I"), (2, "II"))]
    library.album("harbour", ["Symphony in Blue: I", "Symphony in Blue: II", "Paper Boats"])
    library.decide("harbour", 1)
    library.mirror.add("release", release(1, [
        recording(1, "Symphony in Blue: I", works=[parts[0]]), recording(2, "Symphony in Blue: II", works=[parts[1]]),
        song(3, "Paper Boats")]))
    library.mirror.add("work", symphony)
    library.settle()
    assert [row["work_section"] for row in library.identities("harbour")] == ["Symphony in Blue"] * 2 + [None]
    assert [row["artist_name"] for row in library.query(
        "select artist_name from integration.musicbrainz_work_credits order by work_mbid")] == ["Ada North"] * 2


def test_an_english_name_arrives_with_the_works_details(library):
    german = work(1, "Der gläserne Hafen", languages=("deu",),
                  aliases=[{"name": "The Glass Harbour", "locale": "en", "primary": True}])
    library.album("harbour", ["Der gläserne Hafen", "Paper Boats"])
    library.decide("harbour", 1)
    library.mirror.add("release", release(1, [recording(1, "Der gläserne Hafen", works=[german]),
                                              song(2, "Paper Boats")]))
    library.mirror.add("work", german)
    library.settle()
    assert [row["translated_title"] for row in library.identities("harbour")] == ["The Glass Harbour", None]
    # An English song's work is not read until somebody asks.
    assert f"work/{work_id(2)}" not in library.mirror.requests


def test_a_missing_work_link_is_inferred_flagged_and_dropped_once_musicbrainz_has_it(library):
    library.album("studio", ["Glass Harbour"])
    library.album("concert", ["Glass Harbour (Live)"], seconds=260)
    library.decide("studio", 1)
    library.decide("concert", 2)
    library.mirror.add("release", release(1, [song(1, "Glass Harbour")]),
                       release(2, [recording(2, "Glass Harbour (live)", seconds=260)]))
    library.settle()
    rows = library.query("select recording_mbid::text, work_mbid::text, basis, evidence_recording_mbid::text,"
                         " evidence_count from library.inferred_recording_works")
    assert [tuple(row.values()) for row in rows] == [
        (recording_id(2), work_id(1), ["same_artist", "same_title"], recording_id(1), 1)]
    assert library.flags() == ["concert"]

    library.mirror.add("release", release(2, [song(2, "Glass Harbour (live)", seconds=260)]))
    library.now += timedelta(days=100)
    assert library.repository.request_stale(now=library.now) == 2
    library.settle()
    assert library.query("select 1 from library.inferred_recording_works") == [] and library.flags() == []


def test_two_works_of_one_title_infer_neither(library):
    for number, key in ((1, "studio"), (3, "second"), (2, "concert")):
        library.album(key, ["Glass Harbour"])
        library.decide(key, number)
    library.mirror.add("release", release(1, [song(1, "Glass Harbour")]), release(3, [song(3, "Glass Harbour")]),
                       release(2, [recording(2, "Glass Harbour")]))
    library.settle()
    assert library.query("select 1 from library.inferred_recording_works") == [] and library.flags() == []


def test_the_owners_recording_stays_until_the_owner_clears_it(library):
    (track_id,) = library.album("harbour", ["Glass Harbour"])
    library.decide("harbour", 1)
    library.mirror.add("release", release(1, [song(1, "Glass Harbour")]))
    library.mirror.add("recording", song(9, "Another Take"))
    library.settle()
    answer = lookup_recording(library.mirror.client, recording_id(9))
    assert library.repository.assign_recording(track_id=track_id, answer=answer, observed_at=NOW)
    library.query("update library.local_tracks set duration_seconds = 90")
    library.settle()
    stored = library.identities("harbour")[0]
    assert (str(stored["recording_mbid"]), stored["decision_source"]) == (recording_id(9), "manual")

    assert library.repository.clear_assignment(track_id=track_id, observed_at=NOW)
    library.query("update library.local_tracks set duration_seconds = 200")
    library.settle()
    assert str(library.identities("harbour")[0]["recording_mbid"]) == recording_id(1)
    assert not library.repository.assign_recording(track_id=999999, answer=answer, observed_at=NOW)


def test_a_merged_work_moves_its_recordings_to_the_new_one(library):
    library.album("harbour", ["Hafen"])
    library.decide("harbour", 1)
    library.mirror.add("release", release(1, [recording(1, "Hafen", works=[work(1, "Hafen", languages=("deu",))])]))
    library.mirror.entities[f"work/{work_id(1)}"] = work(2, "Hafen", languages=("deu",))
    library.settle()
    assert [str(row["work_mbid"]) for row in library.query(
        "select work_mbid from integration.musicbrainz_recording_works")] == [work_id(2)]
    assert [str(row["mbid"]) for row in library.query("select mbid from integration.musicbrainz_works")] == [work_id(2)]


def test_an_undecided_edition_reads_the_edition_holding_its_recordings(library):
    library.album("harbour", ["Glass Harbour", "Paper Boats"])
    library.decide("harbour", 1, state="release_group")
    one = release(1, [song(1, "Glass Harbour"), song(2, "Paper Boats")])
    two = release(2, [song(1, "Glass Harbour"), song(3, "Paper Boats")])
    library.mirror.group_releases[GROUP] = [one, two]
    library.mirror.add("release", one, two)
    library.settle()
    assert [row["reason"] for row in library.identities("harbour")] == [None, "edition_undecided"]
    assert library.query("select 1 from integration.musicbrainz_recording_works where recording_mbid = %s::uuid",
                         recording_id(1))


def test_the_first_pass_reports_its_progress_and_finishes(library):
    library.album("one", ["Glass Harbour"])
    library.album("two", ["Paper Boats"])
    # As the migration leaves a library that already has albums.
    library.query("delete from library.track_identity_marks")
    library.query("insert into library.track_identity_albums (album_id, library_id, due_at, in_backfill)"
                  " select id, library_id, %s, true from library.local_albums", NOW)
    library.query("delete from library.track_identity_backfill")
    library.query("insert into library.track_identity_backfill (library_id, total) values (%s, 2)", library.library_id)
    library.settle()
    # Told at the start, then after each album.
    assert [row["track_identity_backfill_checked"] for row in library.progress if
            row["track_identity_backfill_in_progress"]] == [0, 1, 2]
    assert library.progress[-1]["track_identity_backfill_in_progress"] is False
    assert library.repository.backfill_progress()["track_identity_backfill_in_progress"] is False


def pages(library):
    return SongPagesPostgresRepository({"ALBUM_HAVEN_APP_DATABASE_URL": library.runtime_url},
                                       connect=isolatedPostgres._connect)


def link_files(library, tmp_path):
    """A generated empty path for every track: the tag reader is faked, no media is needed."""
    root = library.query("insert into library.library_roots (library_id, root_kind, root_path)"
                         " values (%s, 'main', %s) returning id", library.library_id, str(tmp_path))[0]["id"]
    library.query("insert into library.local_track_files (track_id, library_root_id, private_path, metadata)"
                  " select id, %s, %s || track_key, '{}'::jsonb from library.local_tracks", root, f"{tmp_path}/")


def test_a_song_page_lists_every_version_oldest_first_with_its_kind(library):
    (studio,) = library.album("studio", ["Glass Harbour"])
    (concert,) = library.album("concert", ["Glass Harbour (Live)"], seconds=260)
    library.decide("studio", 1)
    library.decide("concert", 2)
    harbour = work(1, "Glass Harbour", relations=[
        relation("composer", "artist", {"id": WRITER, "name": "Ada North"}, direction="backward")])
    library.mirror.add("release", release(1, [recording(1, "Glass Harbour", works=[harbour])]),
                       release(2, [recording(2, "Glass Harbour", seconds=260, works=[harbour], attributes=["live"],
                                             begin="1990-05-01")]))
    library.settle()
    page = pages(library).read(studio)
    assert [(row["track_id"], row["kind"], row["date"], row["this_track"]) for row in page["versions"]] == [
        (concert, "live", "1990-05-01", False), (studio, "studio", "1993", True)]
    assert page["version_count"] == 2 and page["state"] == "matched"
    assert [(row["title"], row["credits"][0]["name"], row["inferred"]) for row in page["works"]] == [
        ("Glass Harbour", "Ada North", False)]
    assert pages(library).read(999999) is None


def test_a_song_page_says_what_plays_and_where_a_related_recording_is_from(library, tmp_path):
    (studio, _second) = library.album("studio", ["Glass Harbour", "Paper Boats"])
    (concert,) = library.album("concert", ["Glass Harbour (Live)"], seconds=260)
    link_files(library, tmp_path)
    library.query("delete from library.local_track_files where track_id = %s", concert)
    library.query("update library.local_albums set cover_path = 'studio/cover.jpg' where album_key = 'studio'")
    library.decide("studio", 1)
    library.decide("concert", 2)
    harbour = work(1, "Glass Harbour")
    related = [relation(kind, "recording", {
        "id": recording_id(number), "title": title, "artist-credit": credit(), "first-release-date": date, "video": video},
        direction="backward") for kind, number, title, date, video in (
            ("edit", 8, "Glass Harbour (edit)", "1999-03-01", False), ("music video", 9, "Glass Harbour", "1998", True))]
    library.mirror.add(
        "release", release(1, [recording(1, "Glass Harbour", works=[harbour], relations=related), song(3, "Paper Boats")]),
        # A stored release that holds the edit names it.
        release(2, [recording(2, "Glass Harbour", seconds=260, works=[harbour], attributes=["live"]),
                    song(8, "Glass Harbour (edit)")], title="Harbour Singles"))
    library.query("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, refreshed_at)"
                  " values (%s, %s, 'Harbour Singles', %s) on conflict (mbid) do update set title = excluded.title",
                  release_id(2), GROUP, NOW)
    library.settle()

    page = pages(library).read(studio)
    assert page["track"]["track_number"] == 1
    versions = {row["track_id"]: row for row in page["versions"]}
    assert versions[studio]["play"] == {"path": f"{tmp_path}/studio-1"}
    assert versions[studio]["cover_path"] == "studio/cover.jpg"
    assert versions[concert]["play"] is None, "nothing plays where the library holds no file"
    assert {row["mbid"]: (row["year"], row["video"], row["release_title"]) for row in page["recording_relations"]} == {
        recording_id(8): ("1999", False, "Harbour Singles"), recording_id(9): ("1998", True, None)}


def test_the_songs_of_an_album_in_one_file_get_their_recordings_once_its_cue_sheet_plays_them(library, tmp_path):
    (image,) = library.album("harbour", ["Glass Harbour"], seconds=400)
    link_files(library, tmp_path)
    library.decide("harbour", 1)
    library.query("update library.local_album_musicbrainz_releases"
                  " set signals = '{durations,whole_release_in_one_file}'")
    library.mirror.add("release", release(1, [song(1, "Glass Harbour"), song(2, "Paper Boats")]))
    library.settle()
    assert [(row["state"], row["reason"]) for row in library.identities("harbour")] == [("unresolved", "joined_track")]

    # Until a sheet names them, the file's songs are the release's tracks laid end to end, each with its own page.
    page = pages(library).read(image)
    assert [(held["song"], held["title"], held["start_seconds"]) for held in page["file_songs"]] == [
        (1, "Glass Harbour", 0.0), (2, "Paper Boats", 200.0)]
    second = pages(library).read(image, 2)
    assert (second["track"]["title"], second["track"]["start_seconds"], second["state"]) == ("Paper Boats", 200.0, "matched")
    assert second["recording"]["mbid"] == recording_id(2) and second["works"][0]["title"] == "Paper Boats"
    assert [(row["track_id"], row["song"], row["this_track"]) for row in second["versions"]] == [(image, 2, True)]
    assert pages(library).read(image, 3) is None
    assert pages(library).request_details(track_id=image, song=2, now=NOW)
    with library.connect() as connection:
        assert same_recording(connection, image, image, first_song=2, second_song=2) == "same"
        assert same_recording(connection, image, image, first_song=1, second_song=2) == "different"
        assert same_recording(connection, image, image, second_song=2) == "unknown", "the file itself is no one song"

    # The sheet beside the file, as the scan stores it: no tag of the file changes.
    with library.connect() as connection:
        songs = [connection.execute(
            "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
            " track_number, duration_seconds, evidence_source, metadata) select library_id, album_id, artist_id, %s, %s,"
            " 1, %s, 200, 'cue_program', '{}'::jsonb from library.local_tracks where id = %s returning id",
            (f"harbour-song-{number}", title, number, image)).fetchone()["id"]
            for number, title in enumerate(["Glass Harbour", "Paper Boats"], start=1)]
        program = connection.execute(
            "insert into library.cue_programs (library_id, library_root_id, source_kind, source_identity, source_bytes,"
            " revision_sha256, is_valid, is_active) select %s, library_root_id, 'external', 'harbour.cue', 'x'::bytea, %s,"
            " true, true from library.local_track_files returning id", (library.library_id, "a" * 64)).fetchone()["id"]
        media = connection.execute(
            "insert into library.cue_media_sources (library_id, library_root_id, private_path)"
            " select %s, library_root_id, private_path from library.local_track_files returning id",
            (library.library_id,)).fetchone()["id"]
        for ordinal, track_id in enumerate(songs):
            connection.execute(
                "insert into library.cue_track_segments (track_id, program_id, media_source_id, program_ordinal,"
                " start_frame, end_frame, source_revision_sha256) values (%s, %s, %s, %s, %s, %s, %s)",
                (track_id, program, media, ordinal, ordinal * 15000, (ordinal + 1) * 15000, "a" * 64))
    library.settle()
    found = {row["track_id"]: row for row in library.identities("harbour")}
    assert [str(found[track_id]["recording_mbid"]) for track_id in songs] == [recording_id(1), recording_id(2)]
    assert library.query("select 1 from library.local_track_file_songs") == [], "the sheet's songs are the tracks now"
    page = pages(library).read(songs[1])
    assert page["works"][0]["title"] == "Paper Boats"
    assert [row["track_id"] for row in page["versions"]] == [songs[1]]

    # A sheet undone plays no song any more: none is listed as a version.
    library.query("update library.cue_programs set is_active = false")
    assert pages(library).read(songs[1])["versions"] == []


def test_a_version_is_dated_by_musicbrainz_and_a_tag_year_is_only_shown_never_sorted_by(library):
    (concert,) = library.album("concert", ["Glass Harbour (Live)"])
    (studio,) = library.album("studio", ["Glass Harbour"])
    (loose,) = library.album("loose", ["Glass Harbour"])
    library.query("update library.local_albums set release_year = 1970 where album_key = 'loose'")
    # MusicBrainz's year is later than the tag's 1993, and still wins.
    library.query("update integration.musicbrainz_release_groups set first_release_date = '1998-03'")
    library.decide("concert", 1)
    library.decide("studio", 2)
    harbour = work(1, "Glass Harbour")
    library.mirror.add("release", release(1, [recording(1, "Glass Harbour", works=[harbour], attributes=["live"],
                                                        begin="1995")]),
                       release(2, [recording(2, "Glass Harbour", works=[harbour])]))
    library.mirror.add("recording", recording(3, "Glass Harbour", works=[harbour]))
    library.settle()
    assert library.repository.assign_recording(
        track_id=loose, answer=lookup_recording(library.mirror.client, recording_id(3)), observed_at=NOW)

    def dates():
        return [(row["track_id"], row["date"]) for row in pages(library).read(studio)["versions"]]

    assert dates() == [(concert, "1995"), (studio, "1998-03"), (loose, "1970")]
    # Without the group's date, the matched edition's own date still comes before the tag's year.
    library.query("update integration.musicbrainz_release_groups set first_release_date = null")
    library.query("update integration.musicbrainz_releases set release_date = '2001' where mbid = %s", release_id(2))
    assert dates() == [(concert, "1995"), (studio, "2001"), (loose, "1970")]


def test_a_version_is_never_dated_after_the_release_it_was_matched_on(library):
    (old,) = library.album("old", ["Glass Harbour"])
    (new,) = library.album("new", ["Glass Harbour"])
    library.decide("old", 1)
    library.decide("new", 2)
    harbour = work(1, "Glass Harbour")
    library.mirror.add("release", release(1, [recording(1, "Glass Harbour", works=[harbour])]),
                       release(2, [recording(2, "Glass Harbour", works=[harbour])]))
    library.settle()
    library.query("update integration.musicbrainz_releases set release_date = '1987-09' where mbid = %s", release_id(1))
    library.query("update integration.musicbrainz_releases set release_date = '1999' where mbid = %s", release_id(2))
    library.query("update integration.musicbrainz_recordings set first_release_date = '2015-11-27' where mbid = %s",
                  recording_id(1))
    # An earlier first date than the release's stays: the album is a later edition or a collection.
    library.query("update integration.musicbrainz_recordings set first_release_date = '1996' where mbid = %s",
                  recording_id(2))

    def dates():
        return [(row["track_id"], row["date"]) for row in pages(library).read(new)["versions"]]

    assert dates() == [(old, "1987-09"), (new, "1996")]
    # A recording named by hand need not be on the album's release, so its own date stands.
    library.query("update library.local_track_identities set decision_source = 'manual' where track_id = %s", old)
    assert dates() == [(new, "1996"), (old, "2015-11-27")]


def test_a_song_page_names_everything_as_corrected_from_the_queue_on_and_as_tagged_after_an_undo(library):
    (track,) = library.album("harbour", ["Glas Harbor"])
    library.decide("harbour", 1)
    library.mirror.add("release", release(1, [song(1, "Glass Harbour")]))
    library.settle()

    def shown():
        page = pages(library).read(track)
        version = page["versions"][0]
        assert (version["title"], version["artist"], version["album_title"]) == (
            page["track"]["title"], page["track"]["artist"], page["track"]["album_title"])
        return version["title"], version["artist"], version["album_title"], version["date"]

    assert shown() == ("Glas Harbor", "Amberline", "Harbour", "1993")
    library.correct("harbour", ("title", 1, "Glass Harbour", "track_title"), ("album", 0, "The Harbour", "album_title"),
                    ("artist", 1, "Amber Line", "track_artist_renamed"), ("year", 0, "1977", "original_year"))
    assert shown() == ("Glass Harbour", "Amber Line", "The Harbour", "1977")
    # A track without an artist of its own is the album artist's, as corrected.
    library.query("update library.local_tracks set artist_id = null")
    library.correct("harbour", ("album_artist", 0, "The Amberline", "album_artist_renamed"))
    assert shown() == ("Glas Harbor", "The Amberline", "Harbour", "1993")
    library.correct("harbour")
    assert shown() == ("Glas Harbor", "Amberline", "Harbour", "1993")


def test_sections_and_english_names_follow_a_correction_and_its_undo(library):
    symphony = work(10, "Symphony in Blue", languages=("zxx",), kind="Symphony")
    parts = [work(number, f"Symphony in Blue: {numeral}", languages=("zxx",), relations=[
        relation("parts", "work", symphony, direction="backward", key=number)]) for number, numeral in ((1, "I"), (2, "II"))]
    german = work(3, "Der gläserne Hafen", languages=("deu",),
                  aliases=[{"name": "The Glass Harbour", "locale": "en", "primary": True}])
    # The last file is 8 seconds off its recording: only its own title could say that it is that song.
    library.album("harbour", ["Symphony in Blue: I", "The Glass Harbour", "Symphony in Blue: II", "Wrong Name"])
    library.query("update library.local_tracks set duration_seconds = 208 where title = 'Wrong Name'")
    library.decide("harbour", 1)
    library.mirror.add("release", release(1, [
        recording(1, "Symphony in Blue: I", works=[parts[0]]), recording(2, "Der gläserne Hafen", works=[german]),
        recording(3, "Symphony in Blue: II", works=[parts[1]]), song(4, "Paper Boats")]))
    library.mirror.add("work", symphony, german)
    library.settle()

    def state():
        return [(row["work_section"], row["translated_title"], row["reason"]) for row in library.identities("harbour")]

    as_tagged = [(None, None, None), (None, None, None), (None, None, None), (None, None, "title_conflict")]
    assert state() == as_tagged
    library.correct("harbour", ("title", 2, "Der gläserne Hafen", "track_title"), ("title", 4, "Paper Boats", "track_title"),
                    ("track_number", 2, "3", "track_order"), ("track_number", 3, "2", "track_order"))
    asked = len(library.mirror.requests)
    library.settle()
    assert state() == [("Symphony in Blue", None, None), (None, "The Glass Harbour", None), ("Symphony in Blue", None, None),
                       (None, None, "title_conflict")]
    library.correct("harbour")
    library.settle()
    assert state() == as_tagged
    assert len(library.mirror.requests) == asked, "a correction is worked out from what is stored"


def test_a_corrected_title_proves_a_recording_unless_the_release_judged_gave_it(library):
    library.album("harbour", ["Wrong Name"], seconds=208)
    library.decide("harbour", 1)
    library.mirror.add("release", release(1, [song(1, "Glass Harbour")]))

    def corrected_by(source, release_mbid=None, discogs=None):
        library.query("insert into library.local_album_musicbrainz_corrections (library_id, album_key, signature,"
                      " release_mbid, correction_count, computed_at, source, discogs_release_id)"
                      " values (%s, 'harbour', 's', %s, 1, %s, %s, %s) on conflict (library_id, album_key) do update"
                      " set release_mbid = excluded.release_mbid, source = excluded.source,"
                      " discogs_release_id = excluded.discogs_release_id",
                      library.library_id, release_mbid, NOW, source, discogs)
        library.correct("harbour")
        library.settle()
        library.correct("harbour", ("title", 1, "Glass Harbour", "track_title"))
        library.settle()
        (row,) = library.identities("harbour")
        return row["reason"] or row["evidence"]

    assert corrected_by("musicbrainz", release_id(1)) == "title_conflict"
    assert corrected_by("discogs", discogs=77) == ["position", "corrected_title"]
    library.correct("harbour")
    library.settle()
    assert library.identities("harbour")[0]["reason"] == "title_conflict", "the proof ends with the correction"


def test_opening_a_page_asks_once_for_what_it_lacks_and_then_shows_it(library):
    (track_id,) = library.album("studio", ["Glass Harbour"])
    library.decide("studio", 1)
    library.mirror.add("release", release(1, [song(1, "Glass Harbour")]))
    library.mirror.add("work", work(1, "Glass Harbour", relations=[
        relation("performance", "recording", recording(7, "Glass Harbour", artist=credit(OTHER_BAND, "Copper Lane")),
                 direction="backward")]))
    library.mirror.releases_of[recording_id(1)] = [
        {"id": release_id(5), "title": "Best Of", "date": "2001", "country": "GB", "artist-credit": credit(),
         "release-group": {"id": mbid("e", 5), "primary-type": "Album", "secondary-types": ["Compilation"]}}]
    library.settle()
    assert pages(library).read(track_id)["details_pending"]
    assert pages(library).request_details(track_id=track_id, now=NOW)
    assert not pages(library).request_details(track_id=track_id, now=NOW)
    library.settle()
    page = pages(library).read(track_id)
    assert not page["details_pending"]
    assert [(row["title"], row["artist_credit"]) for row in page["covers"]] == [("Glass Harbour", "Copper Lane")]
    assert [(row["title"], row["type"], row["local"]) for row in page["releases"]] == [
        ("Best Of", "Album + Compilation", False)]


def test_inferred_links_are_handed_over_in_pages(library):
    library.album("studio", ["Glass Harbour", "Paper Boats"])
    library.album("concert", ["Glass Harbour", "Paper Boats"], seconds=260)
    library.decide("studio", 1)
    library.decide("concert", 2)
    library.mirror.add("release", release(1, [song(1, "Glass Harbour"), song(2, "Paper Boats")]), release(2, [
        recording(3, "Glass Harbour", seconds=260), recording(4, "Paper Boats", seconds=260)]))
    library.settle()
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": library.runtime_url}
    first = inferred_work_links(config, limit=1, connect=isolatedPostgres._connect)
    second = inferred_work_links(config, after=first["next"], limit=1, connect=isolatedPostgres._connect)
    assert [(row["recording_mbid"], row["work_mbid"], row["evidence_recording_mbid"], row["album_keys"])
            for row in first["items"] + second["items"]] == [
        (recording_id(3), work_id(1), recording_id(1), ["concert"]),
        (recording_id(4), work_id(2), recording_id(2), ["concert"])]
    assert second["next"] is None
    concert = library.identities("concert")[0]["track_id"]
    assert [(row["title"], row["inferred"]) for row in pages(library).read(concert)["works"]] == [
        ("Glass Harbour", True)]

    # A recording without a known artist calls nobody's version a cover.
    library.query("update integration.musicbrainz_recordings set artist_mbid = null where mbid = %s", recording_id(3))
    assert pages(library).read(concert)["covers"] == []

    # A recording that left the library is no contribution.
    library.query("delete from library.local_tracks where id = %s", concert)
    assert [row["recording_mbid"] for row in inferred_work_links(
        config, connect=isolatedPostgres._connect)["items"]] == [recording_id(4)]


def test_identity_tags_are_found_and_applied_by_themselves_and_an_undone_one_stays_undone(library, tmp_path):
    first, second = library.album("harbour", ["Glass Harbour", "Paper Boats"])
    link_files(library, tmp_path)
    read = []
    library.query("update library.local_track_files set private_path = private_path || '.flac'")
    tags = {"harbour-1.flac": {"composer": "First Writer"}, "harbour-2.flac": {"musicbrainz_recording_id": recording_id(2)}}
    library.processor = TrackIdentityProcessor(
        repository=library.repository, client=library.mirror.client, now=lambda: library.now,
        read_tags=lambda path, _fields: read.append(path.name) or tags[path.name])
    writer = relation("composer", "artist", {"id": WRITER, "name": "Ada North"}, direction="backward")
    library.decide("harbour", 1)
    library.mirror.add("release", release(1, [
        recording(1, "Glass Harbour", works=[work(1, "Glass Harbour", relations=[writer])]), song(2, "Paper Boats")]))
    library.query("update integration.musicbrainz_releases set title = 'Harbour', media = %s::jsonb", json.dumps([
        {"position": 1, "tracks": [{"position": number, "title": title, "artist_credit": [], "length": 200000}
                                   for number, title in enumerate(("Glass Harbour", "Paper Boats"), start=1)]}]))
    library.settle()
    assert set(read) == {"harbour-1.flac", "harbour-2.flac"}
    wanted = [(1, "recording_id", "", recording_id(1)), (1, "work_id", "", work_id(1)), (2, "work_id", "", work_id(2))]

    def proposed(table):
        return [tuple(row.values()) for row in library.query(
            f"select track_number, field, current_value, proposed_value from {table}"
            " where kind = 'track_identity' order by track_number, field")]

    assert proposed("library.local_album_musicbrainz_proposals") == wanted
    queue = MusicBrainzCorrectionsPostgresRepository({"ALBUM_HAVEN_APP_DATABASE_URL": library.setup_url},
                                                     connect=lambda _url: library.connect())
    queue.refresh(observed_at=NOW)
    assert proposed("library.local_album_musicbrainz_correction_rows") == wanted
    assert {row["mode"] for row in library.query("select mode from library.local_album_musicbrainz_correction_rows"
                                                 " where kind = 'track_identity'")} == {"auto"}

    # Undone, the second song's work id stays undone through every later pass.
    [work_row] = library.query("select library_id, album_key, field, disc_number, track_number, current_value, proposed_value"
                               " from library.local_album_musicbrainz_correction_rows"
                               " where kind = 'track_identity' and track_number = 2")
    assert queue.decide(decision="undone", from_states=("applied",), actor_account_id=None, observed_at=NOW,
                        rows=[work_row]) == 1
    library.query("insert into library.track_identity_marks (album_id) select album_id from library.local_tracks"
                  " where id = %s", second)
    library.settle()
    queue.refresh(observed_at=NOW)
    assert [row["decision"] for row in library.query(
        "select decision from library.local_album_musicbrainz_correction_decisions where field = 'work_id'")] == ["undone"]

    # What a save stores compares the files again; the written changes leave.
    tags["harbour-1.flac"].update(musicbrainz_recording_id=recording_id(1), musicbrainz_work_id=work_id(1))
    library.query("update library.local_tracks set metadata = metadata || %s::jsonb where id = %s",
                  json.dumps({"musicbrainz_recording_id": recording_id(1)}), first)
    library.settle()
    assert proposed("library.local_album_musicbrainz_proposals") == wanted[2:]

    # The owner names another recording: the album's proposals follow it.
    library.mirror.add("recording", song(9, "Another Take"))
    assert library.repository.assign_recording(
        track_id=first, answer=lookup_recording(library.mirror.client, recording_id(9)), observed_at=NOW)
    library.settle()
    assert (1, "recording_id", recording_id(1), recording_id(9)) in proposed(
        "library.local_album_musicbrainz_proposals")
    assert {(row["track_number"], row["chosen"]) for row in library.query(
        "select track_number, chosen from library.local_album_musicbrainz_proposals where kind = 'track_identity'")} == {
        (1, True), (2, False)}


@pytest.mark.parametrize("passed_before", [False, True])
def test_albums_worked_out_before_are_worked_out_once_more_when_the_tags_begin_to_apply(library, passed_before):
    """In a library whose first pass has ended, and in one made after it, which has no count yet."""
    library.query("delete from library.track_identity_backfill")
    if passed_before:
        library.query("insert into library.track_identity_backfill (library_id, total, checked, completed_at)"
                      " values (%s, 2, 2, %s)", library.library_id, NOW)
    library.album("harbour", ["Glass Harbour"])
    library.album("boats", ["Paper Boats"])
    library.decide("harbour", 1)
    library.mirror.add("release", release(1, [song(1, "Glass Harbour")]))
    library.settle()
    root = next(path for path in Path(__file__).resolve().parents if (path / "migrations").is_dir())
    [migration] = root.glob("migrations/postgres/0575_*.sql")
    queue = ("select albums.album_key from library.track_identity_albums queue join library.local_albums albums"
             " on albums.id = queue.album_id where queue.due_at is not null and queue.in_backfill")
    assert library.query(queue) == []

    with library.connect() as connection:
        connection.execute(migration.read_text(encoding="utf8"))
    assert [row["album_key"] for row in library.query(queue)] == ["harbour"], "only an album with a recording has tags"
    assert library.repository.backfill_progress() == {
        "track_identity_backfill_in_progress": True, "track_identity_backfill_checked": 0,
        "track_identity_backfill_total": 1}
    # The server that starts on the migrated database works the pass through and closes it.
    library.now = datetime.now(timezone.utc) + timedelta(minutes=1)
    library.processor = TrackIdentityProcessor(repository=library.repository, client=library.mirror.client,
                                               now=lambda: library.now)
    library.settle()
    assert library.query(queue) == []
    assert library.repository.backfill_progress()["track_identity_backfill_in_progress"] is False


def test_a_files_own_tags_name_its_recording_where_the_album_has_no_release(library, tmp_path):
    library.album("harbour", ["Glass Harbour", "Paper Boats"])
    link_files(library, tmp_path)
    tags = {"harbour-1": {"musicbrainz_recording_id": recording_id(1), "isrc": ""}}
    library.processor = TrackIdentityProcessor(
        repository=library.repository, client=library.mirror.client, now=lambda: library.now,
        read_tags=lambda path, _fields: tags.get(path.name, {}))
    library.mirror.add("recording", song(1, "Glass Harbour"))
    library.settle()
    first, second = library.identities("harbour")
    assert str(first["recording_mbid"]) == recording_id(1) and first["evidence"] == ["embedded_id", "title", "length"]
    assert second["reason"] == "album_undecided"
    assert library.mirror.requests == [f"recording/{recording_id(1)}"]


def test_another_artist_at_the_place_and_a_release_musicbrainz_does_not_know_yet_are_said(library):
    library.album("harbour", ["Track 01", "Paper Boats"])
    first = "update library.local_tracks set metadata = metadata || %s::jsonb where track_number = 1"
    library.query(first, '{"artist": "Paper Kites Club"}')
    library.decide("harbour", 1)
    results = library.settle()
    assert [(row["state"], row["classification"]) for row in results] == [("retry_wait", "catch_up_pending")]
    assert library.identities("harbour")[0]["reason"] == "mirror_catching_up"

    # The file names the artist the release credits at its other place.
    library.mirror.add("release", release(1, [
        song(1, "Glass Harbour"), song(2, "Paper Boats", artist=credit(OTHER_BAND, "Paper Kites Club"))]))
    library.now += timedelta(minutes=11)
    library.settle()
    assert library.identities("harbour")[0]["reason"] == "credit_conflict"
    assert str(library.identities("harbour")[1]["recording_mbid"]) == recording_id(2)

    # The file's artist tag is evidence, so a new one marks the album; another tag does not (0569).
    library.query("delete from library.track_identity_marks")
    library.query(first, '{"genre": "Folk"}')
    assert library.query("select 1 as marked from library.track_identity_marks") == []
    library.query(first, '{"artist": "Amberline"}')
    assert len(library.query("select 1 as marked from library.track_identity_marks")) == 1
    library.settle()
    found = library.identities("harbour")[0]
    assert str(found["recording_mbid"]) == recording_id(1) and found["evidence"] == ["position", "length", "artist"]


def test_a_removed_album_takes_its_waiting_marks_with_it_and_no_other_album_s(library):
    library.album("harbour", ["Glass Harbour"])
    library.album("boats", ["Paper Boats"])
    albums = {row["album_key"]: row["id"] for row in library.query("select id, album_key from library.local_albums")}
    library.query("delete from library.track_identity_marks")
    library.query("insert into library.track_identity_marks (album_id) values (%s), (%s), (%s)",
                  albums["harbour"], albums["harbour"], albums["boats"])

    library.query("delete from library.local_tracks where album_id = %s", albums["harbour"])
    library.query("delete from library.local_albums where id = %s", albums["harbour"])

    assert [row["album_id"] for row in library.query("select album_id from library.track_identity_marks")] == [
        albums["boats"]]


def test_sync_reads_a_doubted_release_again(library):
    library.album("harbour", ["Other Name"])
    library.decide("harbour", 1)
    library.mirror.add("release", release(1, [song(1, "Glass Harbour", seconds=260)]))
    library.settle()
    assert library.identities("harbour")[0]["reason"] in {"title_conflict", "length_conflict"}

    # MusicBrainz was corrected since. Nothing is due, and the stored copy of the release is still fresh.
    library.mirror.add("release", release(1, [song(1, "Other Name")]))
    assert library.settle() == []
    library.now += timedelta(days=2)
    assert library.repository.request_stale(now=library.now) == 1
    library.settle()
    assert str(library.identities("harbour")[0]["recording_mbid"]) == recording_id(1)


def test_sync_takes_up_an_album_that_failed_in_every_attempt(library):
    library.album("harbour", ["Glass Harbour"])
    library.repository.fold_marks(now=NOW)
    claim = library.repository.claim_album(now=NOW)
    library.repository.fail_album(claim, retry=False, observed_at=NOW)
    assert library.settle() == []
    assert library.repository.request_stale(now=library.now) == 1
    library.settle()
    assert library.identities("harbour")[0]["reason"] == "album_undecided"


def test_a_medley_keeps_every_work_and_stands_under_what_its_parts_share(library):
    symphony = work(10, "Symphony in Blue", languages=("zxx",), kind="Symphony")
    parts = [work(number, f"Symphony in Blue: {numeral}", languages=("zxx",), relations=[
        relation("parts", "work", symphony, direction="backward", key=number)])
        for number, numeral in ((1, "I"), (2, "II"), (3, "III"))]
    [_first, joined, songs] = library.album("harbour", ["Symphony in Blue: I", "Symphony in Blue: II and III", "Two Songs"])
    library.decide("harbour", 1)
    library.mirror.add("release", release(1, [
        recording(1, "Symphony in Blue: I", works=[parts[0]]),
        recording(2, "Symphony in Blue: II and III", works=parts[1:]),
        recording(3, "Two Songs", works=[work(20, "Glass Harbour"), work(21, "Paper Boats")], attributes=("medley",))]))
    library.mirror.add("work", symphony)
    library.settle()
    rows = library.identities("harbour")
    assert [row["state"] for row in rows] == ["matched"] * 3
    assert [row["work_section"] for row in rows] == ["Symphony in Blue", "Symphony in Blue", None]
    assert [len(pages(library).read(track_id)["works"]) for track_id in (joined, songs)] == [2, 2]


def test_an_album_claimed_by_a_worker_that_stopped_is_claimed_again_after_its_hold(library):
    library.album("harbour", ["Glass Harbour"])
    library.repository.fold_marks(now=NOW)
    claim = library.repository.claim_album(now=NOW)
    assert claim is not None and library.repository.claim_album(now=NOW + timedelta(minutes=5)) is None
    # The worker is gone; nothing was finished. A started server finds the album again.
    again = library.repository.claim_album(now=NOW + timedelta(minutes=11))
    assert again["album_id"] == claim["album_id"] and again["request_number"] == claim["request_number"]
    library.now = NOW + timedelta(minutes=22)
    library.settle()
    assert library.identities("harbour")[0]["reason"] == "album_undecided"


def test_another_librarys_tracks_are_neither_shown_nor_changed(library):
    [own] = library.album("harbour", ["Glass Harbour"])
    other = library.query("insert into library.libraries (owner_account_id, name, library_kind)"
                          " select owner_account_id, 'Other Library', 'local' from library.libraries where id = %s"
                          " returning id", library.library_id)[0]["id"]
    album = library.query("insert into library.local_albums (library_id, album_key, title, metadata)"
                          " values (%s, 'elsewhere', 'Elsewhere', '{}'::jsonb) returning id", other)[0]["id"]
    foreign = library.query(
        "insert into library.local_tracks (library_id, album_id, track_key, title, disc_number, track_number,"
        " duration_seconds, metadata) values (%s, %s, 'elsewhere-1', 'Glass Harbour', 1, 1, 200, '{}'::jsonb)"
        " returning id", other, album)[0]["id"]
    library.mirror.add("recording", song(1, "Glass Harbour"))
    answer = lookup_recording(library.mirror.client, recording_id(1))

    assert pages(library).read(own) is not None and pages(library).read(foreign) is None
    assert library.repository.has_track(own) and not library.repository.has_track(foreign)
    assert not library.repository.assign_recording(track_id=foreign, answer=answer, observed_at=NOW)
    assert library.query("select 1 as kept from library.local_track_identities where track_id = %s", foreign) == []
