"""Who is credited on a stored Discogs release, one row per credit.

A release row (``integration.discogs_releases``) keeps what Discogs calls ``extraartists``: the release's own in its
``extraartists`` column, each track's inside its ``tracks`` entry. This reads both the same way, for a lineup rule
that asks which people play on an album. It reads the stored row only and asks Discogs nothing.
"""
from __future__ import annotations

import re
from collections.abc import Mapping

# "Vocals, Guitar [Lead, Rhythm]": a comma inside the brackets belongs to the role's own detail.
_ROLE_SEPARATOR = re.compile(r",(?![^\[]*\])")
# "A1 to A3": every track from the first to the last, in the release's own order.
_RANGE = re.compile(r"^(.+?)\s+to\s+(.+)$", re.IGNORECASE)


def release_credits(release: Mapping[str, object]) -> list[dict[str, object]]:
    """The release's credits, its own first, then each track's in track order: ``artist_id`` (Discogs'), ``name`` (the
    artist's main name), ``credited_as`` (the name as this release prints it), ``role`` as Discogs gives it, ``roles``
    (that text, one role each) and ``positions``: the tracks the credit is on, by Discogs' own position, None for the
    whole release. A range Discogs writes that the track list does not hold is kept as written."""
    tracks = [track for track in release.get("tracks") or [] if isinstance(track, Mapping)]
    order = [str(track.get("position") or "") for track in tracks]
    credits = [_credit(item, _positions(item.get("tracks"), order))
               for item in release.get("extraartists") or [] if isinstance(item, Mapping)]
    for track in tracks:
        credits += [_credit(item, [str(track.get("position") or "")])
                    for item in track.get("extraartists") or [] if isinstance(item, Mapping)]
    return [credit for credit in credits if credit["artist_id"] and credit["name"]]


def credit_roles(role: object) -> list[str]:
    """ "Vocals, Guitar [Lead]" is two roles: "Vocals" and "Guitar [Lead]"."""
    return [part.strip() for part in _ROLE_SEPARATOR.split(str(role or "")) if part.strip()]


def _credit(item: Mapping[str, object], positions: list[str] | None) -> dict[str, object]:
    name = str(item.get("name") or "").strip()
    role = str(item.get("role") or "").strip()
    return {"artist_id": int(item["id"]) if str(item.get("id") or "").isdigit() else None, "name": name,
            "credited_as": str(item.get("anv") or "").strip() or name, "role": role, "roles": credit_roles(role),
            "positions": positions}


def _positions(written: object, order: list[str]) -> list[str] | None:
    """Discogs' "A1, A3 to B2" as the positions it names; None when the credit is on the whole release."""
    named: list[str] = []
    for part in (part.strip() for part in str(written or "").split(",")):
        span = _RANGE.match(part)
        if span and span.group(1) in order and span.group(2) in order:
            first, last = sorted((order.index(span.group(1)), order.index(span.group(2))))
            named += order[first:last + 1]
        elif part:
            named.append(part)
    return list(dict.fromkeys(named)) or None
