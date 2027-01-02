"""Tag exceptions in Data Correction, on real isolated PostgreSQL. An exception covers only the
value it was made for: the user's tag against that MusicBrainz value. A confirmed edit leaves
Data Correction; a correction removed from the Edits Queue stays a suggestion that never applies.
Each test owns a freshly migrated database; nothing calls MusicBrainz."""
from __future__ import annotations

from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService
from tests.e2e.support import isolatedPostgres
from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository
from tests.py.test_musicbrainz_corrections_postgres import (
    _corrections, _credit, _decide, _medium, _rows, _store_release, decide_album)
from tests.py.test_musicbrainz_release_identity_postgres import GROUP, NOW, RELEASE, _seed


def _sql(url, statement, params=()):
    with isolatedPostgres._connect(url) as connection:
        cursor = connection.execute(statement, params)
        rows = cursor.fetchall() if cursor.description else []
        connection.commit()
        return rows


def _except(url, *, origin, field, track_key, user_value, musicbrainz_value):
    _sql(url, "insert into library.local_album_tag_exceptions (library_id, album_key, field, local_track_id,"
              " user_value, musicbrainz_value, release_mbid, origin, created_at)"
              " select albums.library_id, albums.album_key, %s, tracks.id, %s, %s, %s, %s, %s"
              " from library.local_albums albums join library.local_tracks tracks on tracks.album_id = albums.id"
              " where tracks.track_key = %s",
         (field, user_value, musicbrainz_value, RELEASE, origin, NOW, track_key))


def _library_id(url):
    return _sql(url, "select library_id from library.local_albums where album_key = 'rel-cedar'")[0]["library_id"]


def _shown(url, track_key):
    row = _sql(url, "select corrected_title, corrected_artist from library.local_tracks where track_key = %s",
               (track_key,))[0]
    return row["corrected_title"], row["corrected_artist"]


def _needed(repository):
    return {row["album_key"]: row["review_count"] for row in repository.list_summaries()["items"]}


def test_a_confirmed_edit_leaves_data_correction_until_its_exception_is_removed(monkeypatch):
    url, repository, _ids = _corrections(monkeypatch)
    repository.refresh(observed_at=NOW)
    _except(url, origin="confirmed_edit", field="artist", track_key="rel-cedar-2",
            user_value="Amberline", musicbrainz_value="Amberline & Guest Singer")

    assert repository.refresh(observed_at=NOW) == 1, "the new exception marks its album"
    assert [row[3] for row in _rows(repository, "rel-cedar")] == ["case"]
    assert _shown(url, "rel-cedar-2") == (None, None)
    assert "rel-cedar" not in _needed(repository)

    _sql(url, "delete from library.local_album_tag_exceptions")
    assert repository.refresh(observed_at=NOW) == 1, "removing it in Rules marks the album again"
    assert _rows(repository, "rel-cedar")[1][-1] == "pending"


def test_an_album_title_typed_and_kept_waits_in_the_queue_and_its_approval_removes_the_exception(monkeypatch):
    url, repository, _ids = _corrections(monkeypatch)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    _sql(url, "update library.local_albums set title = 'amber cedar' where album_key = 'rel-cedar'")
    repository.refresh(observed_at=NOW)
    title = ("album", "amber cedar", "Amber Cedar", "case")
    assert (*title, "auto", "applied") in _rows(repository, "rel-cedar"), "capitals alone apply by themselves"

    _sql(url, "insert into library.local_album_tag_exceptions (library_id, album_key, field, local_track_id,"
              " user_value, musicbrainz_value, release_mbid, origin, created_at)"
              " select library_id, album_key, 'album', null, 'amber cedar', 'Amber Cedar', %s, 'confirmed_edit', %s"
              " from library.local_albums where album_key = 'rel-cedar'", (RELEASE, NOW))
    assert repository.refresh(observed_at=NOW) == 1, "the new exception marks its album"
    assert (*title, "review", "pending") in _rows(repository, "rel-cedar"), "suggested, and never applied by itself"
    listed = [row for album in service.edits_queue_page(section="review", kind="case", after=None, limit=50)["albums"]
              for row in album["rows"] if row["field"] == "album"]
    assert [row["by_hand"] for row in listed] == [True], "the waiting row says it was typed by hand"

    assert decide_album(service, "approve", "rel-cedar", "review") >= 1
    assert _sql(url, "select count(*) as n from library.local_album_tag_exceptions where field = 'album'")[0]["n"] == 0, \
        "the approval takes the place of the kept title"
    repository.refresh(observed_at=NOW)
    assert next(row for row in _rows(repository, "rel-cedar") if row[0] == "album")[-1] in ("approved", "applied")


def test_an_exception_for_another_musicbrainz_value_covers_nothing(monkeypatch):
    url, repository, _ids = _corrections(monkeypatch)
    _except(url, origin="confirmed_edit", field="artist", track_key="rel-cedar-2",
            user_value="Amberline", musicbrainz_value="Amberline & Another Singer")

    repository.refresh(observed_at=NOW)

    assert [row[3] for row in _rows(repository, "rel-cedar")] == ["case", "track_artist_joined"]


def test_a_removed_correction_is_a_suggestion_that_is_never_shown_queued_or_applied(monkeypatch):
    from music_app.services.musicbrainz_tag_exceptions import record_removed_correction

    url, repository, _ids = _corrections(monkeypatch)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    repository.refresh(observed_at=NOW)
    assert _shown(url, "rel-cedar-1") == ("Don’t Wander", None)

    # The Edits Queue's Remove, for the automatic case change of track 1.
    with isolatedPostgres._connect(url) as connection:
        assert record_removed_correction(
            connection, _library_id(url), "rel-cedar", field="title", disc_number=1, track_number=1,
            kept_value="don't wander", refused_value="Don’t Wander", actor_account_id=None, now=NOW)
        connection.commit()
    repository.refresh(observed_at=NOW)

    assert _rows(repository, "rel-cedar")[0] == ("title", "don't wander", "Don’t Wander", "case", "review", "kept")
    assert _shown(url, "rel-cedar-1") == (None, None), "the tag is shown again"
    assert _needed(repository)["rel-cedar"] == 2, "the album keeps Data Correction Needed"
    queued = {group["kind"] for section in ("applied", "review")
              for group in service.edits_queue(section=section)["kinds"]}
    assert "case" not in queued, "neither applied nor waiting in the Edits Queue"
    assert decide_album(service, "approve", "rel-cedar", "review") == 1, "only the waiting artist row"
    assert _shown(url, "rel-cedar-1") == (None, None)

    _sql(url, "delete from library.local_album_tag_exceptions")
    repository.refresh(observed_at=NOW)
    assert _rows(repository, "rel-cedar")[0][-2:] == ("auto", "applied"), "removed in Rules, it applies again"


def test_remove_keeps_a_release_group_year_and_records_nothing_for_an_album_without_a_match(monkeypatch):
    from music_app.services.musicbrainz_tag_exceptions import record_removed_correction

    url, _repository, _ids = _corrections(monkeypatch)

    def remove(album_key):
        with isolatedPostgres._connect(url) as connection:
            written = record_removed_correction(
                connection, _library_id(url), album_key, field="year", disc_number=0, track_number=0,
                kept_value="1993", refused_value="1991", actor_account_id=None, now=NOW)
            connection.commit()
        return written

    # rel-else is matched to a release group only: its original year has no release.
    assert remove("rel-else") and not remove("rel-none")
    assert [(row["album_key"], row["release_mbid"]) for row in _sql(
        url, "select album_key, release_mbid from library.local_album_tag_exceptions")] == [("rel-else", None)]


def test_the_writers_last_check_names_each_exception_and_follows_renumbering(monkeypatch):
    from music_app.services.musicbrainz_tag_exceptions import excepted_fields

    url, _repository, _ids = _corrections(monkeypatch)
    _except(url, origin="removed_correction", field="title", track_key="rel-cedar-2",
            user_value="Song 2", musicbrainz_value="Song Two")
    _sql(url, "update library.local_tracks set track_number = 6 where track_key = 'rel-cedar-2'")

    with isolatedPostgres._connect(url) as connection:
        assert excepted_fields(connection, _library_id(url), ["rel-cedar", "rel-harbor"]) == {
            "rel-cedar": {("title", 1, 6, "Song 2", "Song Two"): "removed_correction"}}


def test_disc_numbers_can_be_kept_per_album_or_per_track_and_0271s_field_rule_is_gone(monkeypatch):
    url, _repository, _ids = _corrections(monkeypatch)
    for track_key in ("rel-cedar-1", "rel-cedar-2"):
        _except(url, origin="removed_correction", field="disc_number", track_key=track_key,
                user_value="1", musicbrainz_value="2")
    _sql(url, "insert into library.local_album_tag_exceptions (library_id, album_key, field, user_value,"
              " musicbrainz_value, release_mbid, origin, created_at)"
              " select library_id, album_key, 'disc_total', '1', '2', %s, 'removed_correction', %s"
              " from library.local_albums where album_key = 'rel-cedar'", (RELEASE, NOW))
    checks = {row["conname"] for row in _sql(
        url, "select conname from pg_constraint"
             " where conrelid = 'library.local_album_tag_exceptions'::regclass and contype = 'c'")}
    assert checks == {"local_album_tag_exceptions_field_check", "local_album_tag_exceptions_origin_check",
                      "local_album_tag_exceptions_album_field_check", "local_album_tag_exceptions_track_field_check",
                      "local_album_tag_exceptions_user_value_check",
                      "local_album_tag_exceptions_musicbrainz_value_check"}


def test_an_untagged_track_beside_a_tagged_disc_keeps_its_exception_on_disc_0(monkeypatch):
    """The mixed-album rule (tracklist_sections.local_disc_number): a track with no disc tag is disc 0
    when another track of its album has one, else disc 1. Reading, recording and matching a kept
    change all address it the same way."""
    from music_app.services.musicbrainz_tag_exceptions import KEPT_SQL, excepted_fields, record_removed_correction

    url, _repository, _ids = _corrections(monkeypatch)
    library_id = _library_id(url)
    _sql(url, "update library.local_tracks set disc_number = null where track_key = 'rel-cedar-2'")

    def kept(disc_number):
        return _sql(url, f"select {KEPT_SQL} as kept from (values (%s::bigint, 'rel-cedar', 'title', %s, 2,"
                         " 'Song 2', 'Song Two')) as correction(library_id, album_key, field, disc_number,"
                         " track_number, current_value, proposed_value)", (library_id, disc_number))[0]["kept"]

    with isolatedPostgres._connect(url) as connection:
        assert not record_removed_correction(
            connection, library_id, "rel-cedar", field="title", disc_number=1, track_number=2,
            kept_value="Song 2", refused_value="Song Two", actor_account_id=None, now=NOW), "no disc 1 track 2"
        assert record_removed_correction(
            connection, library_id, "rel-cedar", field="title", disc_number=0, track_number=2,
            kept_value="Song 2", refused_value="Song Two", actor_account_id=None, now=NOW)
        connection.commit()
        assert excepted_fields(connection, library_id, ["rel-cedar"]) == {
            "rel-cedar": {("title", 0, 2, "Song 2", "Song Two"): "removed_correction"}}
    assert (kept(0), kept(1)) == (True, False)

    # With no disc tag anywhere on the album, the same track is disc 1 again.
    _sql(url, "update library.local_tracks set disc_number = 0 where track_key = 'rel-cedar-1'")
    with isolatedPostgres._connect(url) as connection:
        assert excepted_fields(connection, library_id, ["rel-cedar"]) == {
            "rel-cedar": {("title", 1, 2, "Song 2", "Song Two"): "removed_correction"}}
    assert (kept(0), kept(1)) == (False, True)


def test_a_removed_change_on_an_untagged_disc_beside_a_tagged_one_stays_kept_end_to_end(monkeypatch):
    """Refresh proposes the change on disc 0 (the mixed-album rule); the Edits Queue's Remove keeps
    it there, and the next refresh still finds it kept and shows the tag."""
    from music_app.services.musicbrainz_tag_exceptions import record_removed_correction

    url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(url) as connection:
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, 'Amber Cedar', %s)", (GROUP, NOW))
        connection.execute("update library.local_tracks set disc_number = 1 where track_key = 'rel-cedar-1'")
        connection.execute("update library.local_tracks set disc_number = null, track_number = 1,"
                           " title = 'score one' where track_key = 'rel-cedar-2'")
        first = connection.execute("select title from library.local_tracks where track_key = 'rel-cedar-1'").fetchone()
        album = connection.execute("select title from library.local_albums where album_key = 'rel-cedar'").fetchone()
        _store_release(connection, RELEASE, album["title"], _credit("Amberline"),
                       [_medium(1, (first["title"], "Amberline")), _medium(2, ("Score One", "Amberline"))])
        _decide(connection, "rel-cedar")
    repository = MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": url}, connect=lambda _url: isolatedPostgres._connect(url))
    repository.refresh(observed_at=NOW)
    assert _shown(url, "rel-cedar-2") == ("Score One", None)
    # The untagged track also takes its paired disc's number: a change of its own, from the first refresh.
    disc_change = [(row["kind"], row["current_value"], row["proposed_value"], row["state"])
                   for row in repository.album_rows(album_key="rel-cedar") if row["field"] == "disc_number"]
    assert disc_change == [("disc_split", "", "2", "applied")]

    with isolatedPostgres._connect(url) as connection:
        assert record_removed_correction(
            connection, _library_id(url), "rel-cedar", field="title", disc_number=0, track_number=1,
            kept_value="score one", refused_value="Score One", actor_account_id=None, now=NOW)
        connection.commit()
    repository.refresh(observed_at=NOW)

    # The removed title stays kept; the track, paired with the release's second disc, still takes that
    # disc's number automatically (a flat album of a multi-disc release).
    assert [(row["field"], row["disc_number"], row["track_number"], row["state"], row["proposed_value"])
            for row in repository.album_rows(album_key="rel-cedar")] == [
        ("disc_number", 0, 1, "applied", "2"), ("title", 0, 1, "kept", "Score One")]
    assert _shown(url, "rel-cedar-2") == (None, None), "the tag is shown again"
