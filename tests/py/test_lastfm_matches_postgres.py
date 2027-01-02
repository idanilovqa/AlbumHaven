"""The Last.fm matches lists and choices against real Postgres (migration 0738): the matching run keeps the lists, the
screens read them by page, and a choice outlasts every later run until it is taken back."""
from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from music_app.services import lastfm_history_import as history
from music_app.services import lastfm_history_store as store
from music_app.services import lastfm_matches as matches
from tests.py.test_lastfm_history_import_postgres import (  # noqa: F401 (live fixtures)
    _add_album, _add_files, _play, _run, _start, _track_plays, connect, library, runtime_url,
)


@pytest.fixture
def listener(library, monkeypatch):  # noqa: F811
    lengths = {}
    monkeypatch.setattr(history, "get_track_length", lambda _config, artist, title: lengths.get(title, 0))
    monkeypatch.setattr("music_app.services.lastfm_catalogue_store.take_request_slot", lambda _connection: 0.0)
    library.lengths = lengths
    return library


def _context(listener, payload):
    return SimpleNamespace(
        payload=payload, config=listener.config, checkpoint=lambda: None, progress=lambda **_fields: None,
        wait=lambda _seconds: False, logger=logging.getLogger(__name__))


def _import(listener) -> None:
    _start(listener)
    _run(listener)
    lengths = [options["payload"] for kind, options in listener.queued if kind == history.LENGTHS_JOB_KIND]
    for payload in lengths[-1:]:
        history.run_lengths_job(_context(listener, payload))


def _match(listener) -> None:
    """Runs the job a choice queued."""
    kind, options = listener.queued[-1]
    assert kind == matches.MATCH_JOB_KIND and options["payload"]["account_id"] == listener.account_id
    history.run_match_job(_context(listener, options["payload"]))


def _page(listener, section, **options):
    return matches.matches_page(listener.config, listener.account_id, listener.library_id, section, **options)


def _choose(listener, name_id, song_id, **options):
    return matches.choose(listener.config, listener.account_id, listener.library_id, name_id, song_id, **options)


def _sections(listener) -> dict[str, int]:
    return matches.summary(listener.config, listener.account_id)["sections"]


def test_the_lists_hold_what_the_run_left_open_and_the_albums_that_are_missing(listener):
    songs = _add_album(listener, "Quiet Harbour", "Harbour Songs", ["Evening Lanterns", "Salt Road", "Last Ferry"])
    listener.lengths["Evening Lantern Parade"] = 301
    listener.lastfm.plays = [
        _play(1, "Quiet Harbour", "Salt Road", "Harbour Songs"),
        _play(2, "Quiet Harbour", "Evening Lantern Parade"), _play(3, "Quiet Harbour", "Evening Lantern Parade"),
        _play(4, "Quiet Harbour", "Last Ferry", "Live at the Pier"), _play(5, "Nobody Here", "Tune", "Nowhere"),
    ]
    assert matches.summary(listener.config, listener.account_id)["available"] is False
    _import(listener)

    summary = matches.summary(listener.config, listener.account_id)
    assert (summary["available"], summary["plays"], summary["placed"], summary["missing_albums"]) == (True, 5, 2, 2)
    assert summary["sections"] == {"need": 1, "version": 1, "split": 0, "none": 1, "yours": 0}
    [need] = _page(listener, "need")["items"]
    assert (need["title"], need["plays"], need["length"], need["reason"], need["choice"]) == (
        "Evening Lantern Parade", 2, 301, "similar_title", None)
    found = matches.songs_for(listener.config, listener.account_id, listener.library_id, need["id"])
    assert [(song["id"], song["album"], song["labels"]) for song in found["songs"]] == [
        (songs[0], "Harbour Songs", ["different_length"])]
    [version] = _page(listener, "version")["items"]
    assert (version["album"], version["counted"]["id"], version["counted"]["labels"]) == (
        "Live at the Pier", songs[2], ["not_live"])
    albums = matches.missing_albums_page(listener.config, listener.account_id)
    assert {(row["album"], row["plays"], row["counted"]) for row in albums["items"]} == {
        ("Live at the Pier", 1, 1), ("Nowhere", 1, 0)}


def test_a_chosen_song_gets_the_plays_now_and_later_until_the_choice_is_taken_back(listener):
    songs = _add_album(listener, "Quiet Harbour", "Harbour Songs", ["Evening Lanterns", "Salt Road"])
    listener.lastfm.plays = [_play(2, "Quiet Harbour", "Evening Lantern Parade"), _play(1, "Quiet Harbour", "Salt Road")]
    _import(listener)
    [need] = _page(listener, "need")["items"]

    chosen = _choose(listener, need["id"], songs[0])
    assert chosen["item"]["choice"]["song"]["id"] == songs[0]
    assert (chosen["summary"]["sections"]["need"], chosen["summary"]["sections"]["yours"]) == (0, 1)
    _match(listener)
    assert _track_plays(listener) == {songs[0]: (1, 0), songs[1]: (1, 0)}

    # A later play of the name, a full match and an edit of the artist's songs keep it.
    listener.lastfm.plays.append(_play(3, "Quiet Harbour", "Evening Lantern Parade"))
    _run(listener)
    assert _track_plays(listener)[songs[0]] == (2, 0)
    history.request_history_import(listener.config, listener.account_id, listener.library_id, "listener", rematch=True)
    _run(listener)
    assert _track_plays(listener)[songs[0]] == (2, 0)
    assert [item["id"] for item in _page(listener, "yours")["items"]] == [need["id"]]

    assert _choose(listener, need["id"], None, undo=True)["item"]["choice"] is None
    _match(listener)
    assert _track_plays(listener) == {songs[1]: (1, 0)}
    assert _sections(listener) == {"need": 1, "version": 0, "split": 0, "none": 0, "yours": 0}


def test_a_song_that_is_not_the_one_counted_on_can_be_said_to_be_missing(listener):
    songs = _add_album(listener, "Quiet Harbour", "Harbour Songs", ["Last Ferry", "Salt Road"])
    listener.lastfm.plays = [_play(1, "Quiet Harbour", "Last Ferry", "Live at the Pier")]
    _import(listener)
    assert _track_plays(listener) == {songs[0]: (1, 0)}
    [version] = _page(listener, "version")["items"]
    assert _choose(listener, version["id"], None)["item"]["choice"] == {"song": None}
    _match(listener)
    assert _track_plays(listener) == {}
    # The version stays listed, so the choice can be taken back.
    _choose(listener, version["id"], None, undo=True)
    _match(listener)
    assert _track_plays(listener) == {songs[0]: (1, 0)}


def test_an_unrelated_song_is_refused_and_only_counted_by_a_search(listener):
    _add_album(listener, "Quiet Harbour", "Harbour Songs", ["Evening Lanterns", "Salt Road"])
    [unrelated] = _add_album(listener, "Other Band", "Elsewhere", ["Paper Moon"])
    [same_title] = _add_album(listener, "Cover Band", "Tribute", ["Evening Lantern Parade"])
    listener.lastfm.plays = [_play(1, "Quiet Harbour", "Evening Lantern Parade")]
    _import(listener)
    [need] = _page(listener, "need")["items"]

    def search(text):
        found = matches.songs_for(listener.config, listener.account_id, listener.library_id, need["id"], text)
        return [(song["id"], "another_artist" in song["labels"]) for song in found["songs"]], found["others"]

    assert search("moon band") == ([], 1)
    assert search("evening PARADE") == ([(same_title, True)], 0)
    # A sign that means something to the database is only a sign.
    assert search("100%_") == ([], 0)
    with pytest.raises(matches.MatchRefused):
        _choose(listener, need["id"], unrelated)
    assert _sections(listener)["yours"] == 0
    # Another artist's song that was searched for and chosen gets the play.
    _choose(listener, need["id"], same_title)
    _match(listener)
    assert _track_plays(listener) == {same_title: (1, 0)}


def test_a_version_moves_to_its_own_album_when_that_album_comes(listener):
    held = _add_album(listener, "Quiet Harbour", "Harbour Songs", ["Last Ferry", "Salt Road"])
    listener.lastfm.plays = [_play(1, "Quiet Harbour", "Last Ferry", "Live by the Pier")]
    _import(listener)
    assert (_sections(listener)["version"], _track_plays(listener)) == (1, {held[0]: (1, 0)})

    live = _add_album(listener, "Quiet Harbour", "Live by the Pier", ["Last Ferry", "Encore"])
    _run(listener)
    assert _track_plays(listener) == {live[0]: (1, 0)}
    assert _sections(listener)["version"] == 0
    assert matches.summary(listener.config, listener.account_id)["missing_albums"] == 0


def test_pages_follow_each_other_without_a_gap_and_a_filter_reads_all_of_them(listener, monkeypatch):
    monkeypatch.setattr(matches, "PAGE_ROWS", 3)
    listener.lastfm.plays = [_play(number * 10 + time, "Nobody Here", f"Tune {number}", f"Album {number}")
                             for number in range(1, 9) for time in range(1 + number % 3)]
    _import(listener)
    for read, name in ((lambda **options: _page(listener, "none", **options), "title"),
                       (lambda **options: matches.missing_albums_page(listener.config, listener.account_id, **options),
                        "album")):
        seen, after = [], ""
        while after is not None:
            page = read(after=after)
            assert page["total"] == 8 and len(page["items"]) <= 3
            seen += [(-row["plays"], row["id"], row[name]) for row in page["items"]]
            after = page["next"]
        assert len(seen) == 8 and seen == sorted(seen)
        assert [row[name] for row in read(q="NOBODY 7")["items"]] == [seen_name for _p, _i, seen_name in seen
                                                                      if seen_name.endswith("7")]


def test_another_account_reaches_nothing_of_these_lists(listener):
    songs = _add_album(listener, "Quiet Harbour", "Harbour Songs", ["Evening Lanterns"])
    listener.lastfm.plays = [_play(1, "Quiet Harbour", "Evening Lantern Parade")]
    _import(listener)
    [need] = _page(listener, "need")["items"]
    other = listener.account_id + 10_000_000
    assert matches.songs_for(listener.config, other, listener.library_id, need["id"]) is None
    assert matches.choose(listener.config, other, listener.library_id, need["id"], songs[0]) is None
    assert matches.summary(listener.config, other)["available"] is False


def test_a_file_without_an_album_answers_under_the_album_its_own_tag_names(listener):
    [held] = _add_album(listener, "Quiet Harbour", "Harbour Songs", ["Salt Road"])
    [loose] = _add_album(listener, "Quiet Harbour", "Temporary", ["Evening Lanterns"])
    [path] = _add_files(listener, [loose])
    with listener.owner_connect() as connection:
        connection.execute("update library.local_tracks set album_id = null where id = %s", (loose,))
        connection.execute("""update library.local_track_files
               set metadata = '{"scan_cache": {"file_entry": {"album": "Pier Sessions"}}}' where private_path = %s""",
                           (path,))
        connection.commit()
    with listener.connect() as connection:
        found = {song.id: song for song in store.read_songs(connection, listener.library_id)[0]}
    assert (found[loose].tag_album, found[held].tag_album) == ("Pier Sessions", "")


def test_a_name_counts_on_its_one_similar_song_once_last_fm_says_the_played_one_is_as_long(listener):
    [lanterns] = _add_album(listener, "Quiet Harbour", "Harbour Songs", ["Evening Lanterns"])
    # The song lasts 361 s.
    listener.lengths["Evening Lantern Parade"] = 362
    listener.lastfm.plays = [_play(2, "Quiet Harbour", "Evening Lantern Parade"),
                             _play(3, "Quiet Harbour", "Evening Lantern Parade")]
    _import(listener)
    assert _track_plays(listener) == {} and _sections(listener)["need"] == 1

    # The length arrived after the run; the next one places the plays, and later runs leave them there.
    for _again in range(2):
        _run(listener)
        assert _track_plays(listener) == {lanterns: (2, 0)}
        assert _sections(listener) == {"need": 0, "version": 0, "split": 0, "none": 0, "yours": 0}
