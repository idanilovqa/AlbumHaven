"""What an album's stored decisions say to its next comparison: pure helpers, nothing read or written here.

A decision names its change by field, place and values. A song's decision also keeps the track it was made for (0931),
so it follows that track to a new disc or track number. An Undo speaks for its place: while the tag holds the value the
user kept, another value proposed there waits for approval, and is not shown before it."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from music_app.services.tracklist_sections import local_disc_number, untagged_disc

# A song's own tags whose value names it beside its place; a number is the place itself.
SONG_FIELDS = ("title", "artist")
_REFUSED = ("undone", "skipped")


def change_of(decision: Mapping[str, object]) -> tuple[object, ...]:
    return (decision["field"], int(decision["disc_number"]), int(decision["track_number"]),
            decision["current_value"], decision["proposed_value"])


def followed(decisions: Iterable[Mapping[str, object]],
             tracks: Iterable[Mapping[str, object]]) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """An album's decisions where its ``tracks`` are now, and those that changed: each as it was stored, with
    ``to_disc``, ``to_track`` and ``track_id``. A song's decision that names no track is given the one track at its
    place that holds the very value it was made on; with none or several it stays as it is."""
    tracks = list(tracks)
    untagged = untagged_disc([track.get("disc_number") for track in tracks])
    places = {int(track["track_id"]): (local_disc_number(track.get("disc_number"), untagged),
                                       int(track.get("track_number") or 0))
              for track in tracks if track.get("track_id")}
    now, moved = [], []
    for decision in decisions:
        place = (int(decision["disc_number"]), int(decision["track_number"]))
        named = decision.get("local_track_id")
        if decision["field"] in SONG_FIELDS and named is None:
            holders = [int(track["track_id"]) for track in tracks
                       if track.get("track_id") and places[int(track["track_id"])] == place
                       and str(track.get(decision["field"]) or "") == decision["current_value"]]
            named = holders[0] if len(holders) == 1 else None
        target = places.get(int(named), place) if decision["field"] in SONG_FIELDS and named is not None else place
        # A track that lost its number has no place to follow it to.
        target = target if target[1] else place
        if target != place or named != decision.get("local_track_id"):
            moved.append({**{field: decision[field] for field in (
                "album_key", "field", "disc_number", "track_number", "current_value", "proposed_value")},
                "to_disc": target[0], "to_track": target[1], "track_id": named})
        now.append({**decision, "disc_number": target[0], "track_number": target[1], "local_track_id": named})
    return now, moved


def wait_after_undo(rows: Iterable[dict[str, object]], decisions: Iterable[Mapping[str, object]]) -> None:
    """Each compared row that proposes another value where the user undid one waits for approval (``after_undo``). The
    undone change itself stays as it was, so its Redo makes it automatic again."""
    refused = {change_of(decision) for decision in decisions if decision["decision"] in _REFUSED}
    places = {change[:4] for change in refused}
    for row in rows:
        change = change_of(row)
        if change[:4] in places and change not in refused:
            row.update(mode="review", after_undo=True)
