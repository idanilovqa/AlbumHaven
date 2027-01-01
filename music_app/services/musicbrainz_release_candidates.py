"""The releases a look-up compared for an album it could not decide, kept for the user to pick from.

The matcher notes each release group it meets for an album while it decides (``note``); an album left without a match
then names the best ``CANDIDATE_LIMIT`` of those whose songs support them (``attach``, release_suggestion_rule),
stored with its verdict. A release titled like the album whose songs were never read, or differ, is no candidate.
Nothing here asks MusicBrainz and nothing here decides: a candidate is only ever proposed.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping

from music_app.services.musicbrainz_evidence import TITLE_RANK, year_of
from music_app.services.release_suggestion_rule import agreeing_songs, songs_support

CANDIDATE_LIMIT = 5
# An album not looked up to the end, or a stray copy of another album, names none.
_NOT_COMPARED = frozenset({"budget_exhausted", "duplicate"})


def credit_text(credits: Iterable[Mapping[str, object]]) -> str | None:
    """An artist credit as one line: its join phrases where the answer has them, else commas."""
    parts = [part for part in credits or () if part.get("name") or part.get("artist_name")]
    text = "".join(f"{part.get('name') or part.get('artist_name')}"
                   f"{(part.get('join_phrase') or ', ') if index < len(parts) - 1 else ''}"
                   for index, part in enumerate(parts))
    return text or None


def noted(mirror: object, album: Mapping[str, object], group_id: object) -> bool:
    return group_id in (getattr(mirror, "leads", None) or {}).get(album.get("id"), ())


def note(mirror: object, album: Mapping[str, object], group: Mapping[str, object] | None, agreement: str | None, *,
         artist: str | None = None, year: int | None = None, tracks: list[dict[str, object]] | None = None,
         track_count: int | None = None) -> None:
    """One release group met for ``album``, titled like it as ``agreement`` says; ``tracks`` are those of its release
    that was compared. A group met again keeps what is known of it. Cheap: titles are compared by ``attach`` alone."""
    leads = getattr(mirror, "leads", None)
    group_id = (group or {}).get("id")
    if leads is None or agreement not in TITLE_RANK or not group_id \
            or not (group.get("title") or noted(mirror, album, group_id)):
        return
    lead = leads.setdefault(album.get("id"), {}).setdefault(group_id, {
        "release_group": {"id": group_id, "title": group.get("title"), "first_release_date": None},
        "title_agreement": agreement, "artist_name": None, "year": None, "track_count": None, "compared": []})
    lead["title_agreement"] = min(lead["title_agreement"], agreement, key=TITLE_RANK.__getitem__)
    lead["release_group"]["first_release_date"] = lead["release_group"]["first_release_date"] \
        or group.get("first_release_date")
    lead["artist_name"] = lead["artist_name"] or artist
    lead["year"] = lead["year"] or year_of(group.get("first_release_date")) or year
    lead["track_count"] = lead["track_count"] or track_count
    if tracks:
        lead["compared"].append(tracks)


def _candidate(album: Mapping[str, object], lead: Mapping[str, object],
               artist_name: str | None) -> dict[str, object] | None:
    """``lead`` as it is stored, with its closest compared release; None where the songs of none support it."""
    closest = max(((agreeing_songs(album.get("tracks") or (), tracks)["agreeing"], len(tracks))
                   for tracks in lead["compared"]), key=lambda found: found[0], default=(0, 0))
    if not songs_support(closest[0], len(album.get("tracks") or ())):
        return None
    return {**{key: lead[key] for key in ("release_group", "title_agreement", "year")},
            "artist_name": lead["artist_name"] or artist_name, "tracks_agree": closest[0],
            "release_track_count": closest[1]}


def attach(mirror: object, albums: Iterable[Mapping[str, object]], results: Iterable[dict[str, object]],
           artist_name: str | None) -> None:
    """Each album left without a match gets its ``candidates``, best first: by the songs that agree, then the title,
    then the number of songs. Those its songs do not support are left out before the best are kept, so none takes a
    supported one's place. ``artist_name``: the artist whose own release groups were browsed."""
    by_id = {album.get("id"): album for album in albums}
    for result in results:
        album = by_id.get(result.get("local_album_id"))
        if album is None or result.get("state") != "unresolved" or result.get("diagnostic") in _NOT_COMPARED:
            continue
        count = len(album.get("tracks") or ())
        found = [candidate for lead in mirror.leads.get(album.get("id"), {}).values()
                 if (candidate := _candidate(album, lead, artist_name))]
        result["candidates"] = sorted(found, key=lambda item: (
            -item["tracks_agree"], TITLE_RANK[item["title_agreement"]],
            abs((item["release_track_count"] or 2 * count) - count), item["year"] or 9999,
            item["release_group"]["id"]))[:CANDIDATE_LIMIT]
        result["local_track_count"] = count
