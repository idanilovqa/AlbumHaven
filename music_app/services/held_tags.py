"""What a tag save's files held before it, so that a save that fails gives each file back exactly that.

The library's entry is no copy of a file: a title can come from the file's name, an album artist from the artist,
"3/12" is kept as 3 and only the first of two genres is kept. So each file's own tags are read once before the save's
record is written. The record keeps them too: a start after a stop puts back the same values as the save itself.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

from music_app.services.edit_tag_timings import file_write_step
from music_app.services.file_write_access import clear_read_only_flag
from music_app.services.metadata import (
    EASY_TAG_NAMES, TagVerificationError, editable_tag_value, open_tag_file, requested_disc_number,
)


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


def read_held_tags(jobs: Iterable[tuple[str, object, Mapping[str, str]]], workers: int) -> dict[str, HeldTags]:
    """The edited tags of each (path, entry, repairs) job's file: one open per file, on the save's own workers. A file
    that cannot be read now is left out: its write reports it, and a put-back goes by the library's entry."""
    def read(job) -> HeldTags | None:
        path, _entry, repairs = job
        try:
            audio = open_tag_file(Path(path), easy=True)
            if audio is None:
                return None
            names = {EASY_TAG_NAMES[field] for field in repairs if field in EASY_TAG_NAMES}
            return HeldTags({name: _values(audio, name) for name in sorted(names)}, dict(repairs))
        except Exception:
            return None

    jobs = list(jobs)
    if not jobs:
        return {}
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(jobs)))) as pool:
        return {job[0]: held for job, held in zip(jobs, pool.map(read, jobs)) if held is not None}


def recorded_tags(held: HeldTags | None) -> dict[str, list[str]] | None:
    """The tags as the save's record keeps them; None when it cannot (Postgres takes no NUL and no half character)."""
    if held is None or not held.tags:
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
            verified = open_tag_file(path, easy=True)
            if verified is None:
                raise RuntimeError("the file is no longer one with tags")
            wrong = [name for name, before in restored.items() if _values(verified, name) != before]
    except Exception as exc:
        raise RuntimeError(f"Could not reopen tags for {path}: {exc}") from exc
    if wrong:
        raise TagVerificationError(f"Tags were not put back for {path}: {', '.join(wrong)}")


def _written_value(name: str, held: HeldTags) -> str:
    if name == "discnumber":
        return requested_disc_number(next(iter(held.tags[name]), ""), held.written)
    return next(str(value or "").strip() for field, value in held.written.items() if EASY_TAG_NAMES.get(field) == name)
