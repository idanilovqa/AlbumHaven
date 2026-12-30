"""The YouTube step, with invented replies: what counts as the album, and what a limit or a failure leaves behind."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from music_app.services.album_youtube import YouTubeLook, YouTubePause, ask_youtube
from tests.py.test_album_research_check import ALBUM, SECONDS, TITLES, _clock

NOW = datetime(2026, 12, 22, 20, 0, tzinfo=timezone.utc)
VERSE = "Amberline - Amber Cedar (1993)"


class Api:
    """One search that finds the playlist ``P`` and the video ``V``."""

    def __init__(self, *, title=VERSE, description="", tracks=None, video=None, count=None, fails=None):
        self.title, self.description, self.video, self.fails, self.asked = title, description, video, fails, []
        self.tracks = tracks if tracks is not None else list(zip(TITLES, SECONDS))
        self.count = len(self.tracks) if count is None else count

    def __call__(self, kind, params):
        self.asked.append((kind, params))
        if self.fails and kind == self.fails[0]:
            return self.fails[1:]
        return 200, {"items": getattr(self, f"_{kind}")(params), **({"nextPageToken": "2"} if kind == "playlistItems" and len(self.tracks) > 50 and "pageToken" not in params else {})}

    def _search(self, _params):
        return [{"id": {"kind": "youtube#playlist", "playlistId": "P"}}, {"id": {"kind": "youtube#video", "videoId": "V"}}, {"id": {"kind": "youtube#channel"}}]

    def _playlists(self, _params):
        return [{"id": "P", "snippet": {"title": self.title, "description": self.description}, "contentDetails": {"itemCount": self.count}}]

    def _playlistItems(self, params):
        start = 50 if "pageToken" in params else 0
        return [{"snippet": {"title": title, "resourceId": {"videoId": f"t{n}"}}} for n, (title, _length) in list(enumerate(self.tracks))[start:start + 50]]

    def _videos(self, params):
        ids = params["id"].split(",")
        if ids == ["V"]:
            return [{"id": "V", "snippet": {"title": self.video[0], "description": self.video[1]}, "contentDetails": {"duration": self.video[2]}}] if self.video else []
        return [{"id": number, "contentDetails": {"duration": f"PT{length // 60}M{length % 60}S"}} for number in ids
                if (length := self.tracks[int(number[1:])][1]) is not None]


def _look(api, album=ALBUM):
    return YouTubeLook(api, now=lambda: NOW).look(album).proven


def _others(**changes):
    return [(changes.get(title, title), length) for title, length in zip(TITLES, SECONDS)]


def test_a_playlist_that_presents_itself_as_the_album_with_its_tracks_is_the_album_and_only_the_link_is_kept():
    api = Api(tracks=[(title, length + 9 * (n == 2)) for n, (title, length) in enumerate(zip(TITLES, SECONDS))])
    page = _look(api)

    assert (page["url"], page["proves_album"], page["file_count"]) == ("https://www.youtube.com/playlist?list=P", True, 5)
    assert page["match_note"] == "A YouTube playlist presents this album: 5 tracks in the same order, each length within 9 seconds."
    assert (page["tracks"], page["title"], page["artist"], page["year"]) == ([], None, None, None)
    assert [kind for kind, _params in api.asked] == ["search", "playlists", "playlistItems", "videos"]


@pytest.mark.parametrize("title, description, counts", [
    (VERSE, "", True), ("Amber Cedar", "Full album by Amberline, released in 1993.", True), ("AMBERLINE &amp; Amber Cedar 1993", "", True),
    ("Amberline - Amber Cedar", "", False), ("Amberline (1993)", "", False), ("Amber Cedar (1993)", "", False), ("My evening songs", "", False),
    ("Amberline - Amber Cedar (1993) mix", "", False), ("Best of Amberline: Amber Cedar 1993", "", False), ("Amberline compilation - Amber Cedar 1993", "", False),
    ("Моё избранное: Amberline - Amber Cedar 1993", "", False)])
def test_only_its_own_title_or_description_makes_it_the_album(title, description, counts):
    assert (_look(Api(title=title, description=description)) is not None) is counts


def test_an_album_called_a_collection_or_a_year_is_found_by_that_name():
    album = {**ALBUM, "title": "The Amber Collection"}
    assert _look(Api(title="Amberline - The Amber Collection (1993)"), album) and not _look(Api(title="Amberline - The Amber Collection mix (1993)"), album)
    assert _look(Api(title="Little Mix - Amber Cedar (1993)"), {**ALBUM, "artist": "Little Mix"})
    # The album's own name is not the year it must give.
    album = {**ALBUM, "title": "1999"}
    assert _look(Api(title="Amberline - 1999 (2001)"), album) and not _look(Api(title="Amberline - 1999"), album)


@pytest.mark.parametrize("tracks, counts", [
    ([(title, length + 15) for title, length in zip(TITLES, SECONDS)], True), ([(title, length - 16 * (n == 4)) for n, (title, length) in enumerate(zip(TITLES, SECONDS))], False),
    (list(zip(TITLES[::-1], SECONDS[::-1])), False), (list(zip(TITLES[:4], SECONDS)), False), ([*zip(TITLES, SECONDS), ("More", 60)], False),
    (_others(**{"Harbor Lights": "Amberline - Harbor Lights (Official Audio)"}), True), (_others(**{"Harbor Lights": "Harbor Lights (Live)"}), False),
    (_others(**{"Harbor Lights": "Harbor Lights cover by Someone"}), False), (_others(**{"Harbor Lights": "Another"}), False),
    ([(f"Amberline - {n:02} {title}", length) for n, (title, length) in enumerate(zip(TITLES, SECONDS), 1)], True),
    ([(title, None if n == 1 else length) for n, (title, length) in enumerate(zip(TITLES, SECONDS))], False)])
def test_every_title_in_its_place_and_every_length_close_or_nothing(tracks, counts):
    assert (_look(Api(tracks=tracks)) is not None) is counts


def _description(first="0:00", titles=TITLES):
    starts = [first, *(_clock(sum(SECONDS[:n])) for n in range(1, len(titles)))]
    return "Amberline, 1993\n" + "\n".join(f"{start} {n}. {title}" for n, (start, title) in enumerate(zip(starts, titles), 1))


@pytest.mark.parametrize("video, counts", [
    (("Amberline - Amber Cedar (Full Album)", _description(), f"PT{sum(SECONDS) // 60}M{sum(SECONDS) % 60}S"), True),
    (("Amberline - Amber Cedar (Full Album)", _description(), "PT1H"), False), (("Amberline - Amber Cedar (Full Album)", _description("0:30"), "PT18M7S"), False),
    (("Amberline - Amber Cedar (Full Album)", _description(titles=TITLES[:4]), "PT18M7S"), False),
    (("Amberline - Amber Cedar (Full Album)", "1993, no times", "PT18M7S"), False), (("Amberline mix: Amber Cedar", _description(), "PT18M7S"), False)])
def test_one_video_counts_by_the_times_in_its_description(video, counts):
    page = _look(Api(count=1, video=video))
    assert (page is not None) is counts and (not counts or page["url"] == "https://www.youtube.com/watch?v=V")


def test_a_long_playlist_is_read_to_its_end_in_few_requests():
    titles = [f"Song {chr(65 + n // 26)}{chr(65 + n % 26)}ndra" for n in range(60)]
    album = {**ALBUM, "tracks": [{"title": title, "duration_seconds": 100 + n} for n, title in enumerate(titles)]}
    api = Api(tracks=[(title, 100 + n) for n, title in enumerate(titles)])
    assert _look(api, album) and [kind for kind, _params in api.asked] == ["search", "playlists", "playlistItems", "playlistItems", "videos", "videos"]


def test_a_page_the_owner_refused_and_an_album_without_lengths_or_with_one_track_are_left_alone():
    assert _look(Api(), {**ALBUM, "rejected": ["https://www.youtube.com/playlist?list=P"]}) is None
    for album in ({**ALBUM, "tracks": ALBUM["tracks"][:1]}, {**ALBUM, "tracks": [{**track, "duration_seconds": None} for track in ALBUM["tracks"]]}, {**ALBUM, "artist": ""}):
        api = Api()
        assert _look(api, album) is None and not api.asked


def _error(status, reason):
    return status, {"error": {"code": status, "errors": [{"reason": reason}]}}


@pytest.mark.parametrize("reply, until, whose", [
    (_error(403, "quotaExceeded"), datetime(2026, 12, 23, 8, 5, tzinfo=timezone.utc), "any"),  # Midnight in California.
    (_error(403, "rateLimitExceeded"), NOW + timedelta(hours=1), "any"), (_error(403, "userRateLimitExceeded"), NOW + timedelta(hours=1), "any"),
    ((0, None), NOW + timedelta(hours=1), "any"), ((503, None), NOW + timedelta(hours=1), "any"), ((200, None), NOW + timedelta(hours=1), "any"),
    ((401, None), NOW + timedelta(days=1), "any"), (_error(400, "keyInvalid"), NOW + timedelta(days=1), "search"), ((403, None), NOW + timedelta(days=1), "search")])
@pytest.mark.parametrize("kind", ["search", "playlistItems"])
def test_a_limit_or_an_outage_is_no_answer_about_the_album(reply, until, whose, kind):
    if whose not in ("any", kind):  # The search was served with the key: this one playlist is private.
        assert _look(Api(fails=(kind, *reply))) is None
        return
    with pytest.raises(YouTubePause) as pause:
        _look(Api(fails=(kind, *reply)))
    assert pause.value.until == until


def test_a_playlist_taken_down_meanwhile_is_not_the_album():
    assert _look(Api(fails=("playlistItems", 404, None))) is None


@pytest.mark.parametrize("status, body, answer", [(200, b'{"items": []}', (200, {"items": []})), (403, b"<html>", (403, None)), (302, b"", (302, None)), (None, b"", (0, None))])
def test_a_request_carries_its_key_in_a_header_to_the_api_alone(status, body, answer):
    sent = []

    class Connection:
        def __init__(self, host, timeout):
            sent.append(host)

        def request(self, method, target, headers):
            sent.append((method, target, headers["X-Goog-Api-Key"]))
            if status is None:
                raise TimeoutError

        def getresponse(self):
            return SimpleNamespace(status=status, read=lambda _limit: body)

        def close(self):
            sent.append("closed")

    assert ask_youtube("k", connect=Connection)("search", {"q": "Må & Ødet"}) == answer
    assert sent == ["www.googleapis.com", ("GET", "/youtube/v3/search?q=M%C3%A5+%26+%C3%98det", "k"), "closed"]


def test_the_one_search_asks_with_the_corrected_names_and_the_files_own_still_count():
    api = Api()
    page = _look(api, {**ALBUM, "corrected_title": "Quite Another Name"})

    assert page["proves_album"] and [params["q"] for kind, params in api.asked if kind == "search"] == [f"{ALBUM['artist']} Quite Another Name"]


def test_an_album_whose_title_is_a_folders_path_is_not_searched_for_by_its_artist_alone():
    api = Api()
    assert YouTubeLook(api, now=lambda: NOW).look({**ALBUM, "title": r"D:\Music\Amberline\Amber Cedar"}).proven is None
    assert api.asked == []
