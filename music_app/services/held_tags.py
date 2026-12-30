"""What a tag save's files held before it, so that a save that fails gives each file back exactly that.

The library's entry is no copy of a file: a title can come from the file's name, an album artist from the artist,
"3/12" is kept as 3 and only the first of two genres is kept. So each file's own tags are read once before the save's
record is written. The record keeps them too: a start after a stop puts back the same values as the save itself.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
import os
from pathlib import Path
from typing import NamedTuple

from music_app.services.edit_tag_timings import file_write_step
from music_app.services.file_write_access import clear_read_only_flag
from music_app.services.metadata import (
    EASY_TAG_NAMES, TagVerificationError, editable_tag_value, open_tag_file, open_written_tags,
    requested_disc_number,
)
from music_app.services.opened_tags import OpenedTagsOfOneSave, stamp_before_opening


class HeldTags(NamedTuple):
    """One file's tags by their names in the file, and the values its save writes by field."""
    tags: dict[str, list[str]]
    written: dict[str, str]


def _values(audio, name: str) -> list[str]:
    """Every value of a tag; none for a tag that is missing or blank."""
    return [text for text in map(str, audio.get(name, [])) if text.strip()]


def _assign(audio, name: str, values: list[str]) -> None:
    if values:
        audio[name] = values
        return
    try:
        del audio[name]
    except KeyError:
        pass


def read_file_tags(
    path: str, repairs: Mapping[str, str], opened: OpenedTagsOfOneSave, found: os.stat_result | None = None,
) -> HeldTags:
    """The file's own values of the tags the repairs write. One open, which ``opened`` keeps for the write
    unless `stamp_before_opening` finds that a later write could go unnoticed (``found`` as there)."""
    with file_write_step("open_tags"):
        stamp = stamp_before_opening(path, found)
        audio = open_tag_file(Path(path), easy=True)
    opened.keep(path, audio, stamp)
    names = {EASY_TAG_NAMES[field] for field in repairs if field in EASY_TAG_NAMES}
    # A file mutagen does not know has no tags to put back: its write refuses it.
    return HeldTags({} if audio is None else {name: _values(audio, name) for name in sorted(names)}, dict(repairs))


def recorded_tags(held: object) -> dict[str, list[str]] | None:
    """The tags as the save's record keeps them; None when there are none, or when it cannot keep them (Postgres takes
    no NUL and no half character): then only the running save can put the file back exactly."""
    if not isinstance(held, HeldTags) or not held.tags:
        return None
    text = "".join(value for values in held.tags.values() for value in values)
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return None if "\x00" in text else held.tags


def editable_values(tags: Mapping[str, list[str]], fields: Iterable[str]) -> dict[str, str]:
    """Held tags as `read_editable_tag_values` reads them from the file."""
    return {field: editable_tag_value(tags, field) for field in fields if EASY_TAG_NAMES.get(field) in tags}


def put_back_held_tags(path: Path, held: HeldTags) -> None:
    """Give the file its own tags back. A tag that no longer has the value the save wrote was changed by someone else
    since, and stays; a tag the file did not have is removed again."""
    with file_write_step("open_tags"):
        audio = open_tag_file(path, easy=True)
    if audio is None:
        raise RuntimeError(f"Could not open tags for {path}")
    restored: dict[str, list[str]] = {}
    for name, before in held.tags.items():
        current = _values(audio, name)
        if current == before:
            continue
        expected = _written_value(name, held)
        # As this kind of file keeps it: ID3 stores the year 200 as "0200".
        _assign(audio, name, [expected] if expected else [])
        if _values(audio, name) != current:
            _assign(audio, name, current)
            continue
        _assign(audio, name, before)
        restored[name] = before
    if not restored:
        return
    try:
        with file_write_step("save"):
            clear_read_only_flag(path)
            audio.save()
    except Exception as exc:
        raise RuntimeError(f"Could not save tags for {path}: {exc}") from exc
    try:
        with file_write_step("read_back", file_unchanged=False):
            def wrong_tags(audio) -> list[str]:
                return [name for name, before in restored.items() if _values(audio, name) != before]

            verified = open_written_tags(path, lambda audio: not wrong_tags(audio))
            if verified is None:
                raise RuntimeError("the file is no longer one with tags")
            wrong = wrong_tags(verified)
    except Exception as exc:
        raise RuntimeError(f"Could not reopen tags for {path}: {exc}") from exc
    if wrong:
        raise TagVerificationError(f"Tags were not put back for {path}: {', '.join(wrong)}")


def _written_value(name: str, held: HeldTags) -> str:
    if name == "discnumber":
        return requested_disc_number(next(iter(held.tags[name]), ""), held.written)
    return next(str(value or "").strip() for field, value in held.written.items() if EASY_TAG_NAMES.get(field) == name)
