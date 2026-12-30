"""What Album Details says below the tracks, on real isolated PostgreSQL: stored with the release read (0725), queued once
for the albums read before, and read for one album from every source by its keys."""
from __future__ import annotations

import json
from datetime import timedelta

import pytest

from music_app.services.album_details_facts import album_facts
from music_app.services.library_browse_postgres import _album_musicbrainz_detail
from music_app.services.track_identity_postgres import release_read_state_sql
from tests.py.musicbrainz_songs_mirror import mbid, release, release_id
from tests.py.test_postgres_migrations import MIGRATIONS_DIR
from tests.py.test_track_identity_postgres import NOW, Library, library, song  # noqa: F401

MIGRATION = "0725_store_musicbrainz_release_facts.sql"


def credited(number: int) -> dict[str, object]:
    entity = release(number, [song(1, "Glass Harbour"), song(2, "Paper Boats")])
    entity["label-info"] = [{"label": {"id": mbid("9", 1), "name": "Tidewater Records"}, "catalog-number": "TWR 021"}]
    entity["relations"] = [{"target-type": "artist", "type": "producer", "attributes": [],
                            "artist": {"id": mbid("9", 2), "name": "Lena Frost"}}]
    entity["media"][0]["tracks"][1]["recording"].setdefault("relations", []).append(
        {"target-type": "artist", "type": "instrument", "attributes": ["cello", "guest"],
         "artist": {"id": mbid("9", 3), "name": "Yusuf Arden"}})
    return entity


def matched(library: Library, key: str, number: int) -> None:
    library.album(key, ["Glass Harbour", "Paper Boats"])
    library.decide(key, number)
    library.query("update library.local_album_musicbrainz_releases set track_pairing = %s where album_key = %s", json.dumps([
        {"joined": False, "disc_number": 1, "track_number": track, "release_disc": 1, "release_position": track,
         "length_delta_s": 0} for track in (1, 2)]), key)
    library.mirror.add("release", credited(number))


def facts(library: Library, key: str) -> dict[str, list[dict[str, str]]]:
    """As the app's own role reads them: its grants are part of the test."""
    album_id = library.query("select id from library.local_albums where album_key = %s", key)[0]["id"]
    with library.repository._connect(library.runtime_url) as connection:
        return album_facts(_album_musicbrainz_detail(connection, album_id).get("facts") or {})


def migrate(library: Library) -> None:
    with library.connect() as connection:
        connection.execute((MIGRATIONS_DIR / MIGRATION).read_text(encoding="utf-8"))


def test_one_request_for_an_album_brings_its_songs_and_its_facts(library):  # noqa: F811
    matched(library, "harbour", 1)
    assert facts(library, "harbour") == {}, "nothing is known before the release is read"
    library.settle()
    assert library.mirror.requests == [f"release/{release_id(1)}"]
    shown = facts(library, "harbour")
    assert shown["guests"] == [{"name": "Yusuf Arden", "roles": "cello", "on": "track 2"}]
    assert {"label": "Produced by", "names": ["Lena Frost"]} in shown["credits"]
    assert shown["release"] == [{"label": "Label", "names": ["Tidewater Records"]}], "a catalogue number is its edition's"
    library.query("update library.local_album_musicbrainz_releases set certainty_tier = 'cautious', uncertain_evidence = '{titles}'"
                  " where album_key = 'harbour'")
    assert facts(library, "harbour") == {}, "a release that is less than certain states nothing about the album"


def read_state(library: Library, key: str) -> str:
    return library.query(f"select {release_read_state_sql('decision')} as state from library.local_album_musicbrainz_releases"
                         " decision where album_key = %s", key)[0]["state"]


def test_an_album_says_whether_musicbrainz_was_asked_for_its_release(library):  # noqa: F811
    matched(library, "harbour", 1)
    library.album("gone", ["Elsewhere"])
    library.decide("gone", 2)
    assert [read_state(library, key) for key in ("harbour", "gone")] == ["not_asked"] * 2

    def attempts():
        for _attempt in range(7):
            library.settle()
            library.now += timedelta(days=8)

    library.settle()
    assert read_state(library, "harbour") == "asked"
    assert read_state(library, "gone") == "failed", "MusicBrainz named the release itself: its mirror may be behind"
    attempts()
    assert read_state(library, "gone") == "asked", "MusicBrainz does not have it: asked, and nothing to show"
    library.album("silent", ["Nowhere"])
    library.decide("silent", 3)
    library.mirror.down = True
    attempts()
    assert [read_state(library, key) for key in ("harbour", "gone")] == ["asked"] * 2
    assert read_state(library, "silent") == "failed", "also after the last attempt"
    assert library.query("select release_mbid::text as mbid from integration.musicbrainz_release_performer_reads") == [
        {"mbid": release_id(1)}], "the lineup of the album came with the same request"
    library.decide("silent", 4)
    assert read_state(library, "silent") == "not_asked", "another release was never asked for"


@pytest.mark.parametrize("before", ["finished", "running", "none"])
def test_albums_read_before_are_read_once_more_with_visible_progress(library, before):  # noqa: F811
    for number, key in enumerate(("harbour", "boats"), start=1):
        matched(library, key, number)
    library.album("loose", ["Elsewhere"])
    library.settle()
    # 0560's own pass: finished, still running, or never counted, for a library created after the migrations ran.
    library.query("delete from library.track_identity_backfill")
    if before != "none":
        library.query("insert into library.track_identity_backfill (library_id, total, checked, completed_at)"
                      " values (%s, 40, 30, %s)", library.library_id, NOW if before == "finished" else None)
    library.query("delete from integration.musicbrainz_release_facts where release_mbid = %s", release_id(1))
    library.mirror.requests.clear()
    migrate(library)
    progress = library.repository.backfill_progress()
    checked, total = (30, 41) if before == "running" else (0, 1)
    assert progress == {"track_identity_backfill_in_progress": True, "track_identity_backfill_checked": checked,
                        "track_identity_backfill_total": total}, "only the album whose release lacks its facts"
    library.now = library.query("select now() + interval '1 minute' as later")[0]["later"]
    library.settle()
    assert library.mirror.requests == [f"release/{release_id(1)}"], "one request for that album"
    assert not library.repository.backfill_progress()["track_identity_backfill_in_progress"]
    assert facts(library, "harbour")["release"] == [{"label": "Label", "names": ["Tidewater Records"]}]
    # Nothing is left to do: running it again queues nothing.
    migrate(library)
    assert not library.repository.backfill_progress()["track_identity_backfill_in_progress"]


@pytest.mark.parametrize("refused", [False, True])
def test_discogs_and_a_web_page_speak_where_musicbrainz_does_not(library, refused):  # noqa: F811
    library.album("harbour", ["Glass Harbour", "Paper Boats"])
    library.query("insert into integration.discogs_releases (id, title, tracks, labels, extraartists, country, released, formats,"
                  " refreshed_at) values (77, 'Glass Harbour', %s, %s, '[]', 'Germany', '2004-03-12', %s, %s)",
                  json.dumps([{"position": "1", "title": "Glass Harbour"}, {"position": "2", "title": "Paper Boats"}]),
                  json.dumps([{"id": 5, "name": "Quiet Label", "catno": "QL-1"}]), json.dumps([{"name": "CD", "qty": "1"}]), NOW)
    library.query("insert into library.local_album_discogs_editions (library_id, album_key, state, discogs_release_id, score, fit,"
                  " searched_signature, scorer_version, observed_at) values (%s, 'harbour', 'matched', 77, 100, 'exact', 's', 1, %s)",
                  library.library_id, NOW)
    page = "https://pages.example/harbour"
    for field, value, role, confidence in (("person", "Ada Birk", "vocals", "high"), ("note", "A harbour bell rings.", None, "low")):
        library.query("insert into library.web_facts (library_id, subject_kind, album_key, field, value, role, url, site, read_at,"
                      " confidence, provider, model) values (%s, 'release', 'harbour', %s, %s, %s, %s, 'pages.example', %s, %s, 'app', 'app')",
                      library.library_id, field, value, role, page, NOW, confidence)
    if refused:
        library.query("insert into library.web_release_pages (library_id, album_key, url, site, observed_at, rejected_at)"
                      " values (%s, 'harbour', %s, 'pages.example', %s, %s)", library.library_id, page, NOW, NOW)
    shown = facts(library, "harbour")
    assert shown.pop("release") == [{"label": "Released", "names": ["12 March 2004"]}, {"text": "© 2004 Quiet Label"}]
    assert shown == ({} if refused else {
        "lineup": [{"name": "Ada Birk", "roles": "vocals", "on": ""}],
        "did_you_know": [{"text": "A harbour bell rings.", "provider": "web", "url": page, "name": "pages.example"}]})


def test_a_known_bands_unmarked_outsider_is_a_guest(library):  # noqa: F811
    matched(library, "harbour", 1)
    entity = credited(1)
    players = [(4, "Tomas Vale", "guitar", (0, 1)), (5, "Petr Sand", "drums", (0, 1)), (6, "Clara Voss", "violin", (0,))]
    for number, name, instrument, tracks in players:
        for track in tracks:
            entity["media"][0]["tracks"][track]["recording"].setdefault("relations", []).append(
                {"target-type": "artist", "type": "instrument", "attributes": [instrument],
                 "artist": {"id": mbid("9", number), "name": name}})
    library.mirror.add("release", entity)
    for number, name in ((4, "Tomas Vale"), (5, "Petr Sand")):
        library.query("insert into integration.musicbrainz_family_artists (mbid, name) values (%s, %s)", mbid("9", number), name)
        library.query("insert into library.album_member_presence (library_id, album_key, artist_mbid, state, source)"
                      " values (%s, 'harbour', %s, 'on', 'musicbrainz_credits')", library.library_id, mbid("9", number))
    library.settle()
    shown = facts(library, "harbour")
    assert shown["lineup"] == [{"name": "Tomas Vale", "roles": "guitar", "on": ""}, {"name": "Petr Sand", "roles": "drums", "on": ""}]
    assert shown["guests"] == [{"name": "Clara Voss", "roles": "violin", "on": "track 1"},
                               {"name": "Yusuf Arden", "roles": "cello", "on": "track 2"}]
