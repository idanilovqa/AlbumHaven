"""What an album's stored decisions say to its next comparison: pure helpers, nothing read or written here.

A decision names its change by field, place and values. A song's decision also keeps the track it was made for (0931),
copied from the change it decides (``name_songs``), so it follows that track to a new disc or track number. An Undo speaks for its place: while the tag holds the value the
user kept, another value proposed there waits for approval, and is not shown before it."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from music_app.services.musicbrainz_correction_kinds import RESEARCH_RELEASE_FIELD, RESEARCH_RELEASE_KIND
from music_app.services.tracklist_sections import local_disc_number, untagged_disc

# A song's own tags whose value names it beside its place; a number is the place itself.
SONG_FIELDS = ("title", "artist")
# What belongs to the recording at a place, whose value in the file no compared track holds: its place alone names it.
_RECORDING_FIELDS = ("recording_id", "work_id", "composer", "lyricist")
_FOLLOWING = (*SONG_FIELDS, *_RECORDING_FIELDS)
_REFUSED = ("undone", "skipped")


def change_of(decision: Mapping[str, object]) -> tuple[object, ...]:
    return (decision["field"], int(decision["disc_number"]), int(decision["track_number"]),
            decision["current_value"], decision["proposed_value"])


def _places(tracks: list[Mapping[str, object]]) -> dict[int, tuple[int, int]]:
    """Each track's disc and number, as the comparison counts them."""
    untagged = untagged_disc([track.get("disc_number") for track in tracks])
    return {int(track["track_id"]): (local_disc_number(track.get("disc_number"), untagged),
                                     int(track.get("track_number") or 0))
            for track in tracks if track.get("track_id")}


def _by_place(tracks: list[Mapping[str, object]],
              places: Mapping[int, tuple[int, int]]) -> dict[tuple[int, int], list[Mapping[str, object]]]:
    placed: dict[tuple[int, int], list[Mapping[str, object]]] = {}
    for track in tracks:
        if track.get("track_id"):
            placed.setdefault(places[int(track["track_id"])], []).append(track)
    return placed


def _song_at(change: Mapping[str, object],
             placed: Mapping[tuple[int, int], list[Mapping[str, object]]]) -> int | None:
    """The one track at the change's place that holds the very value it is made on (for a recording's own fields the one
    track there); None with none or several."""
    holders = [int(track["track_id"]) for track in placed.get((int(change["disc_number"]), int(change["track_number"])), ())
               if change["field"] in _RECORDING_FIELDS or str(track.get(change["field"]) or "") == change["current_value"]]
    return holders[0] if len(holders) == 1 else None


def name_songs(rows: Iterable[dict[str, object]], tracks: Iterable[Mapping[str, object]]) -> None:
    """Give each compared row of a song's title, artist or recording its track (``song_track_id``), for a decision to keep."""
    tracks = list(tracks)
    placed = _by_place(tracks, _places(tracks))
    for row in rows:
        if row["field"] in _FOLLOWING:
            row["song_track_id"] = _song_at(row, placed)


def followed(decisions: Iterable[Mapping[str, object]],
             tracks: Iterable[Mapping[str, object]]) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """An album's decisions where its ``tracks`` are now, and those that changed: each as it was stored, with
    ``to_disc``, ``to_track`` and ``track_id``. A song's decision that names no track is given the one track at its
    place that holds the very value it was made on; with none or several it stays as it is."""
    tracks = list(tracks)
    places = _places(tracks)
    placed = _by_place(tracks, places)
    now, moved = [], []
    for decision in decisions:
        place = (int(decision["disc_number"]), int(decision["track_number"]))
        named = decision.get("local_track_id")
        if decision["field"] in _FOLLOWING and named is None:
            named = _song_at(decision, placed)
        target = places.get(int(named), place) if decision["field"] in _FOLLOWING and named is not None else place
        # A track that lost its number has no place to follow it to.
        target = target if target[1] else place
        if target != place or named != decision.get("local_track_id"):
            moved.append({**{field: decision[field] for field in (
                "album_key", "field", "disc_number", "track_number", "current_value", "proposed_value")},
                "to_disc": target[0], "to_track": target[1], "track_id": named})
        now.append({**decision, "disc_number": target[0], "track_number": target[1], "local_track_id": named})
    return now, moved


def followed_release(rows: Iterable[Mapping[str, object]],
                     decisions: Iterable[Mapping[str, object]]) -> list[dict[str, object]]:
    """The decisions about the very release research proposes (``rows``) that were made beside another current one, each
    as ``followed`` gives a changed one, with ``to_current``: a decision is about the release proposed."""
    proposed = next((row for row in rows if row["kind"] == RESEARCH_RELEASE_KIND), None)
    return [{**{field: decision[field] for field in (
                "album_key", "field", "disc_number", "track_number", "current_value", "proposed_value")},
             "to_disc": decision["disc_number"], "to_track": decision["track_number"],
             "track_id": decision.get("local_track_id"), "to_current": proposed["current_value"]}
            for decision in decisions if proposed and decision["field"] == RESEARCH_RELEASE_FIELD
            and decision["proposed_value"] == proposed["proposed_value"]
            and decision["current_value"] != proposed["current_value"]]


def wait_after_undo(rows: Iterable[dict[str, object]], decisions: Iterable[Mapping[str, object]]) -> None:
    """Each compared row that proposes another value where the user undid one waits for approval (``after_undo``). The
    undone change itself stays as it was, so its Redo makes it automatic again."""
    refused = {change_of(decision) for decision in decisions if decision["decision"] in _REFUSED}
    places = {change[:4] for change in refused}
    for row in rows:
        change = change_of(row)
        if change[:4] in places and change not in refused:
            row.update(mode="review", after_undo=True)
