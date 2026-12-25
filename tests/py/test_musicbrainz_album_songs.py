"""The songs one file of an album plays, from its plan: exact starts where kept or written, else a best guess."""
from music_app.services.musicbrainz_one_file import plan_songs


def _plan(lengths, *, seconds=600, **more):
    return {"path": "/fixture-library/Amberline/Amber Cedar/Amber Cedar.flac", "duration_seconds": seconds,
            "tracks": [{"disc_number": 1, "track_number": n, "title": f"Song {n}", "artist": "Amberline",
                        "length_ms": length} for n, length in enumerate(lengths, start=1)], **more}


def _starts(songs):
    return [(song["start"], song["best_guess"]) for song in songs]


def test_without_an_approval_or_a_sheet_the_starts_are_the_releases_lengths_added_up_as_a_best_guess():
    songs = plan_songs(_plan([200_000, 200_000, 200_000]))

    assert _starts(songs) == [(0, True), (15_000, True), (30_000, True)]
    assert songs[1] == {"path": "/fixture-library/Amberline/Amber Cedar/Amber Cedar.flac", "disc_number": 1,
                        "track_number": 2, "title": "Song 2", "artist": "Amberline", "length_ms": 200_000,
                        "start": 15_000, "best_guess": True}


def test_the_starts_an_approval_kept_are_exact_and_come_before_a_written_sheets():
    written = {"tracks": [{"start": 0}, {"start": 14_000, "best_guess": True}, {"start": 29_000}]}

    assert _starts(plan_songs(_plan([200_000] * 3, written=written,
                                    approved={"approved_starts": [0, 14_500, 29_500]}))) == [
        (0, False), (14_500, False), (29_500, False)]
    assert _starts(plan_songs(_plan([200_000] * 3, written=written, approved={"approved_starts": None}))) == [
        (0, False), (14_000, True), (29_000, False)], "the sheet the app wrote, with its own best guesses"


def test_lengths_that_do_not_fit_the_file_or_are_unknown_give_no_start_after_the_first_song():
    assert _starts(plan_songs(_plan([400_000, 400_000], seconds=300))) == [(0, True), (None, True)]
    assert _starts(plan_songs(_plan([200_000, 0, 200_000]))) == [(0, True), (None, True), (None, True)]
    assert plan_songs(_plan([])) == []
