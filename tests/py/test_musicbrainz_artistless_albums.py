"""Albums with no local artist (a compilation, an "A / B" split): decided only on their tracks."""

from music_app.services.musicbrainz_release_identity import artistless_decisions

RELEASE = "11111111-1111-4111-8111-111111111111"
GROUP = "22222222-2222-4222-8222-222222222222"


def _credit(*names):
    return [{"name": name, "artist_mbid": f"3333333{index}-3333-4333-8333-333333333333",
             "artist_name": name, "join_phrase": " & " if index < len(names) - 1 else ""}
            for index, name in enumerate(names)]


def _outcome(*, signals, state="release", tracks=2, credit=("Various Artists",)):
    album = {"id": 7, "title": "Winter Lights", "tracks": [{"title": f"Song {n}"} for n in range(tracks)]}
    result = {"local_album_id": 7, "local_title": "Winter Lights", "local_year": None, "state": state,
              "release_group_mbid": GROUP, "release_mbid": RELEASE if state == "release" else None,
              "disc_position": None, "signals": sorted(signals), "diagnostic": None}
    return album, {"classification": "complete", "albums": [result],
                   "releases": {RELEASE: {"id": RELEASE, "artist_credit": _credit(*credit)}}}


def _decided(album_artist, album, outcome):
    return artistless_decisions({"local_name": album_artist, "albums": [album]}, outcome)["albums"][0]


def test_a_compilation_decided_on_its_track_list_keeps_its_release():
    album, outcome = _outcome(signals={"track_list", "track_count", "durations"})
    assert _decided("Various Artists", album, outcome)["release_mbid"] == RELEASE


def test_a_compilation_is_never_decided_by_its_title_without_its_track_list():
    album, outcome = _outcome(signals={"track_count", "year"}, state="release_group")
    decided = _decided("Various Artists", album, outcome)
    assert (decided["state"], decided["diagnostic"], decided["release_group_mbid"]) == ("unresolved", "title_only", None)


def test_one_song_never_decides_an_album_without_an_artist():
    album, outcome = _outcome(signals={"track_list", "track_count"}, tracks=1)
    assert _decided("Various Artists", album, outcome)["state"] == "unresolved"


def test_a_one_song_album_without_an_artist_decided_on_its_title_alone_gets_no_decision():
    # The shape a test fixture takes: one song, a title and a year, no track list to compare.
    album, outcome = _outcome(signals={"year", "track_count"}, state="release_group", tracks=1,
                              credit=("Example Fixture Artist",))
    decided = _decided("Example Fixture Artist", album, outcome)
    assert (decided["state"], decided["release_group_mbid"], decided["release_mbid"]) == ("unresolved", None, None)


def test_a_split_counts_only_for_a_release_credited_to_every_side():
    album, outcome = _outcome(signals={"track_list", "track_count"}, credit=("Ada North", "Ben South"))
    assert _decided("Ada North / Ben South", album, outcome)["release_mbid"] == RELEASE
    album, outcome = _outcome(signals={"track_list", "track_count"}, credit=("Ada North",))
    decided = _decided("Ada North / Ben South", album, outcome)
    assert (decided["state"], decided["diagnostic"]) == ("unresolved", "artist_differs")


def test_a_split_also_counts_for_the_duo_musicbrainz_credits_as_one_artist():
    album, outcome = _outcome(signals={"track_list", "track_count"}, credit=("Ada North & Ben South",))
    assert _decided("Ada North & Ben South", album, outcome)["release_mbid"] == RELEASE


def test_album_jobs_join_the_shared_queue_without_changing_artist_jobs_or_any_album():
    import re
    from pathlib import Path

    [migration] = Path(__file__).resolve().parents[2].glob("migrations/postgres/0403_*.sql")
    text = migration.read_text(encoding="utf-8")
    assert text.splitlines()[0] == "-- depends on: 0171_create_musicbrainz_artist_enrichment.sql"
    sql = " ".join(re.sub(r"--[^\n]*", "", text).casefold().split())
    # The artist jobs' active index stays as it is; album jobs get their own.
    assert "metadata_enrichment_jobs_active_idx" not in sql
    assert "on ops.metadata_enrichment_jobs (library_id, local_album_id, job_kind)" in sql
    # The backfill only inserts jobs: no album, artist or decision row changes.
    assert sql.count("insert into ") == 1 and "do nothing" in sql
    for statement in ("update ", "delete from", "drop table", "drop column"):
        assert statement not in sql
