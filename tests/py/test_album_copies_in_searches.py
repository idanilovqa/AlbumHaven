"""An album held in two copies is one track list in every search, and what is found reaches both copies' files."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from music_app.services.album_copies_wait import ASK_AGAIN_IN, CopiesOutOfDate
from music_app.services.album_one_copy import one_copy
from music_app.services.musicbrainz_album_discogs_lookup import AlbumDiscogsLookupProcessor, lookup_album
from music_app.services.musicbrainz_discogs_fallback import DiscogsFallbackProcessor
from music_app.services.musicbrainz_release_identity import MusicBrainzAlbumReleaseProcessor, _one_list
from tests.py.test_musicbrainz_album_discogs_lookup import TRACKS, _album, _discogs

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
SONGS = (("Copper Tide", 201), ("Willow Stair", 188), ("North Lantern Road", 254), ("Slow Ember", 58))


def _files(first_id, folder, copy, songs=SONGS, format="mp3"):
    return [{"id": first_id + number, "title": title, "track_number": number, "disc_number": 1, "duration_seconds": seconds,
             "folder": folder, "format": format, "copy": copy} for number, (title, seconds) in enumerate(songs, 1)]


def test_the_matcher_compares_the_stored_copy_folding_alone_would_miss():
    # One song six seconds shorter in the second copy: folded by its files alone, the album stays two lists.
    shorter = [(title, seconds - 6 * (title == "Slow Ember")) for title, seconds in SONGS]
    tracks = [*_files(10, "Harbour flac", 1), *_files(20, "Harbour mp3", 2, shorter)]
    held = _one_list({"id": 1, "title": "Harbour", "tracks": tracks})
    assert [track["id"] for track in held["tracks"]] == [11, 12, 13, 14]
    assert [(copy["id"], song["id"]) for copy, song in held["copies"]] == [(21, 11), (22, 12), (23, 13), (24, 14)]
    unmarked = [{**track, "copy": None} for track in tracks]
    assert len(_one_list({"id": 1, "title": "Harbour", "tracks": unmarked})["tracks"]) == 8


def test_a_stored_copy_with_a_song_of_its_own_may_be_another_edition_and_is_left_to_the_editions_rule():
    tracks = [*_files(10, "Harbour", 1), *_files(20, "Harbour 2009", 2, [*SONGS[:3], ("Glass Orchard", 300)])]
    assert len(_one_list({"id": 1, "title": "Harbour", "tracks": tracks})["tracks"]) == 8


def test_an_album_of_two_copies_is_found_on_discogs_and_both_copies_files_are_paired():
    songs = [(title, seconds) for title, seconds in TRACKS]
    album = {**_album(), "tracks": [*_files(10, "Kingdom flac", 1, songs), *_files(20, "Kingdom mp3", 2, songs)]}
    assert lookup_album(album, discogs=_discogs())["classification"] == "not_found", "twice the songs is no such release"
    found = lookup_album(one_copy(album, stored=True), discogs=_discogs())
    assert found["classification"] == "found"
    pairs = [(entry["local_track_id"], entry["release_position"], entry["position"]) for entry in found["album"]["track_pairing"]]
    count = len(TRACKS)
    assert pairs == [(first + number, number, str(number)) for first in (10, 20) for number in range(1, count + 1)]


class _Waiting:
    """A repository whose album's copies are still being told apart."""

    def __init__(self):
        self.finished = []

    def claim_due_job(self, **_options):
        return {"id": 3, "local_artist_id": 11, "attempt_count": 1}

    def _wait(self, **_options):
        raise CopiesOutOfDate

    load_albums = load_context = _wait

    def stale_releases(self, **_options):
        return []

    def finish(self, **options):
        self.finished.append(options)


@pytest.mark.parametrize("processor", (
    lambda repository: AlbumDiscogsLookupProcessor(repository=repository, discogs=None, now=lambda: NOW),
    lambda repository: DiscogsFallbackProcessor(repository=repository, discogs=None, musicbrainz=None, now=lambda: NOW),
    lambda repository: MusicBrainzAlbumReleaseProcessor(repository=repository, client=None, now=lambda: NOW),
))
def test_a_job_waits_for_the_copies_and_counts_no_attempt(processor):
    repository = _Waiting()
    result = processor(repository).process_next(worker_id="worker")
    assert result["state"] == "retry_wait" and ASK_AGAIN_IN <= timedelta(minutes=5)
    [finished] = repository.finished
    assert finished["retry_at"] == NOW + ASK_AGAIN_IN and finished["attempted"] is False
