"""MusicBrainz data corrections and the Edits Queue (Delivery 2, S4).

Problematic Files labels an album "Data Correction Needed" when its tags differ from the
release it certainly is. Trivial changes apply automatically and the Edits Queue lists them as
"Applied automatically", with Undo; the rest wait there for approval, and an approved row stays
there until it is written. Rows are decided one by one, as a selection, or all of a section at once
(Approve all never approves artist changes or albums under review whole: those are approved by
row). "Applied" is display only until Bulk Correction (which depends on PR 65) writes tags; nothing
here writes tags.
"""
from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timedelta, timezone

from music_app.services.musicbrainz_correction_kinds import drops_featured

DATA_CORRECTION_LABEL = "Data Correction Needed"
AUTO_SUBMIT_INTERVAL = timedelta(hours=1)
SECTIONS = frozenset({"applied", "review"})
# What each Edits Queue action records (None clears an approval) and the states it decides, by section.
ROW_ACTIONS = {
    "approve": ("approved", {"review": ("pending",)}),
    "unapprove": (None, {"review": ("approved",)}),
    "undo": ("undone", {"review": ("pending", "approved"), "applied": ("applied",)}),
}
_FIELD_LABELS = {"album": "Album title", "album_artist": "Album artist", "title": "title", "artist": "artist",
                 "disc_number": "disc number", "disc_total": "disc total", "track_number": "track number",
                 "year": "Year", "disc_subtitle": "disc name"}


def label_rows(rows: Iterable[Mapping[str, object]]) -> list[dict[str, object]]:
    """Each row with its label: "Album title", "Track 3 title", "Disc 2, track 1 artist"; a row of the
    track order names its song alone ("Low Tide"), whose numbers are in their own columns (owner T1)."""
    rows = [dict(row) for row in rows]
    several_discs = len({row["disc_number"] for row in rows if row.get("track_number")}) > 1
    for row in rows:
        if row.get("kind") == "track_order":
            row["label"] = str(row.get("track_title") or "")
        elif not row.get("track_number"):
            row["label"] = _FIELD_LABELS[row["field"]]
        else:
            place = f"Disc {row['disc_number']}, track" if several_discs else "Track"
            row["label"] = f"{place} {row['track_number']} {_FIELD_LABELS[row['field']]}"
    return rows


def next_auto_submit_at(settings: Mapping[str, object], now: datetime) -> datetime | None:
    """While "Auto submit bulks" is on, the queue is due every hour from when it was
    switched on."""
    changed_at = settings.get("changed_at")
    if not settings.get("auto_submit_bulks") or not isinstance(changed_at, datetime):
        return None
    hours = max(1, math.ceil((now - changed_at) / AUTO_SUBMIT_INTERVAL))
    return changed_at + hours * AUTO_SUBMIT_INTERVAL


class MusicBrainzCorrectionService:
    """Owner operations behind ``/api/musicbrainz/corrections``; routes own authorization."""

    def __init__(self, repository, *, now: Callable[[], datetime] | None = None) -> None:
        self._repository = repository
        self._now = now or (lambda: datetime.now(timezone.utc))

    def list_correction_summaries(self, *, album_keys=None, offset: int = 0,
                                  limit: int | None = None) -> dict[str, object]:
        """Stored counts for Problematic Files (no comparison): the listed albums' labels, or
        a page of the albums needing a correction, with the total."""
        return self._repository.list_summaries(album_keys=album_keys, offset=offset, limit=limit)

    def get_correction(self, *, album_key: str) -> dict[str, object] | None:
        """One album's stored rows with their kind, mode and state (album detail)."""
        rows = self._repository.album_rows(album_key=album_key)
        return {"album_key": album_key, "corrections": label_rows(rows)} if rows else None

    def edits_queue(self, *, section: str) -> dict[str, object]:
        """The "Applied automatically" history or the rows waiting for approval, by kind, and how many
        rows Write to files writes."""
        _section(section)
        kinds, write_count = self._repository.kinds(section=section)
        return {"section": section, "kinds": kinds, "write_count": write_count,
                "settings": self._settings_payload(self._repository.settings())}

    def edits_queue_page(self, *, section: str, kind: str, after: tuple[str, str] | None,
                         limit: int) -> list[dict[str, object]]:
        _section(section)
        albums = self._repository.kind_page(section=section, kind=kind, after=after, limit=limit)
        return [{**album, "rows": label_rows(album["rows"])} for album in albums]

    def decide_rows(self, *, action: str, section: str, rows: list[Mapping[str, object]] | None,
                    actor_account_id: int | None) -> int:
        """Approve, unapprove or undo the picked ``rows`` of one Edits Queue section, or with None every
        row of it; remembered. Only the albums of the decided rows are read and written."""
        _section(section)
        decision, states = ROW_ACTIONS[action]
        if section not in states:
            raise ValueError("This section has no such action.")
        if rows is not None:
            rows = self._with_featured_credits(rows, action=action, from_states=states[section])
        return self._repository.decide(
            decision=decision, from_states=states[section], rows=rows, section=section if rows is None else None,
            actor_account_id=actor_account_id, observed_at=self._now())

    def _with_featured_credits(self, rows: list[Mapping[str, object]], *, action: str,
                               from_states: tuple[str, ...]) -> list[Mapping[str, object]]:
        """A title dropping its "(feat. …)" is written with its track's credit naming them (owner, 2026-12-15:
        one change per row): approving the title approves a waiting credit row of its track with it, and
        clearing or undoing that credit clears or undoes the title too. Reads only the picked rows' albums."""
        def picks(row):
            if row.get("field") == "title" and action == "approve":
                return drops_featured(row.get("current_value"), row.get("proposed_value")), "artist"
            if row.get("field") == "artist" and action != "approve":
                return True, "title"
            return False, None
        wanted = {}
        for row in rows:
            needed, field = picks(row)
            if needed:
                wanted.setdefault(str(row["album_key"]), set()).add(
                    (field, int(row.get("disc_number") or 0), int(row.get("track_number") or 0)))
        added = []
        for album_key, places in wanted.items():
            for row in self._repository.album_rows(album_key=album_key):
                place = (row["field"], int(row.get("disc_number") or 0), int(row.get("track_number") or 0))
                if place in places and row.get("state") in from_states and (
                        row["field"] == "artist" or drops_featured(row.get("current_value"), row.get("proposed_value"))):
                    added.append({"album_key": album_key, **{key: row[key] for key in (
                        "field", "disc_number", "track_number", "current_value", "proposed_value")}})
        picked = {_change(row) for row in rows}
        return list(rows) + [row for row in added if _change(row) not in picked]

    def save_settings(self, *, auto_submit_bulks: bool, actor_account_id: int | None) -> dict[str, object]:
        return self._settings_payload(self._repository.save_settings(
            auto_submit_bulks=auto_submit_bulks, actor_account_id=actor_account_id, observed_at=self._now()))

    def submit_due_bulk_corrections(self) -> int:
        """The hourly "Auto submit bulks" run. A no-op until Bulk Correction exists.

        TODO(PR 65): when the setting is on and a run is due, write the applied changes through
        that PR's run_edit_tags_payload. next_auto_submit_at is always ahead of now, so being due
        needs a stored last run. Never write tags from here before then."""
        return 0

    def settings(self) -> dict[str, object]:
        return self._settings_payload(self._repository.settings())

    def _settings_payload(self, settings: Mapping[str, object]) -> dict[str, object]:
        return {"auto_submit_bulks": bool(settings.get("auto_submit_bulks")),
                "next_run_at": next_auto_submit_at(settings, self._now())}


def build_musicbrainz_correction_service(config: Mapping[str, object]) -> MusicBrainzCorrectionService:
    from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository

    return MusicBrainzCorrectionService(MusicBrainzCorrectionsPostgresRepository(config))


def _change(row: Mapping[str, object]) -> tuple[object, ...]:
    return (str(row["album_key"]), row["field"], int(row.get("disc_number") or 0), int(row.get("track_number") or 0),
            str(row.get("current_value") or ""), str(row.get("proposed_value") or ""))


def _section(section: str) -> None:
    if section not in SECTIONS:
        raise ValueError("Unknown Edits Queue section.")
