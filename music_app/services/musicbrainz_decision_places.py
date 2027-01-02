"""What an album's stored decisions say to its next comparison: pure helpers, nothing read or written here.

A decision names its change by field, place and values. A song's decision also keeps the track it was made for (0931),
copied from the change it decides (``name_songs``), so it follows that track to a new disc or track number. An Undo speaks for its place: while the tag holds the value the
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
    """The one track at the change's place that holds the very value it is made on; None with none or several."""
    holders = [int(track["track_id"]) for track in placed.get((int(change["disc_number"]), int(change["track_number"])), ())
               if str(track.get(change["field"]) or "") == change["current_value"]]
    return holders[0] if len(holders) == 1 else None


def name_songs(rows: Iterable[dict[str, object]], tracks: Iterable[Mapping[str, object]]) -> None:
    """Give each compared row of a song's title or artist its track (``song_track_id``), for a decision to keep."""
    tracks = list(tracks)
    placed = _by_place(tracks, _places(tracks))
    for row in rows:
        if row["field"] in SONG_FIELDS:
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
        if decision["field"] in SONG_FIELDS and named is None:
            named = _song_at(decision, placed)
        target = places.get(int(named), place) if decision["field"] in SONG_FIELDS and named is not None else place
        # A track that lost its number has no place to follow it to.
        target = target if target[1] else place
        if target != place or named != decision.get("local_track_id"):
            moved.append({**{field: decision[field] for field in (
                "album_key", "field", "disc_number", "track_number", "current_value", "proposed_value")},
                "to_disc": target[0], "to_track": target[1], "track_id": named})
        now.append({**decision, "disc_number": target[0], "track_number": target[1], "local_track_id": named})
    return now, moved


def _disc_folder(change: Mapping[str, object]) -> tuple[object, str] | None:
    """The folder a change moves and the disc folder it goes to ("CD2"), whatever its album folder is called."""
    _album, slash, disc = str(change["proposed_value"]).rpartition("/")
    return (change["current_value"], disc) if change["field"] == "folder" and slash else None


def follow_disc_folders(decisions: Iterable[Mapping[str, object]], rows: Iterable[Mapping[str, object]],
                        ) -> tuple[list[Mapping[str, object]], list[dict[str, object]]]:
    """An album's decisions on its disc folders as its ``rows`` name these now, and those that changed, as ``followed``
    gives them (``to_proposed``): the album folder's name follows the album's title, and the answer stays."""
    decisions = list(decisions)
    made = {change_of(decision) for decision in decisions}
    named = {place: row["proposed_value"] for row in rows
             if row["kind"] == "album_folder" and (place := _disc_folder(row)) and change_of(row) not in made}
    now, moved = [], []
    for decision in decisions:
        name = named.get(_disc_folder(decision))
        if name is None:
            now.append(decision)
            continue
        moved.append(renamed_folder(decision, name))
        now.append({**decision, "proposed_value": name})
    return now, moved


def renamed_folder(change: Mapping[str, object], name: object) -> dict[str, object]:
    """A disc folder's change whose proposed folder is called ``name`` now, for its stored decision to follow."""
    return {**{field: change[field] for field in (
        "album_key", "field", "disc_number", "track_number", "current_value", "proposed_value")},
        "to_disc": change["disc_number"], "to_track": change["track_number"], "track_id": None, "to_proposed": name}


def wait_after_undo(rows: Iterable[dict[str, object]], decisions: Iterable[Mapping[str, object]]) -> None:
    """Each compared row that proposes another value where the user undid one waits for approval (``after_undo``). The
    undone change itself stays as it was, so its Redo makes it automatic again."""
    refused = {change_of(decision) for decision in decisions if decision["decision"] in _REFUSED}
    places = {change[:4] for change in refused}
    for row in rows:
        change = change_of(row)
        if change[:4] in places and change not in refused:
            row.update(mode="review", after_undo=True)
