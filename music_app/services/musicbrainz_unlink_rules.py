"""What a stored unlink (library.local_album_release_unlinks) keeps an album from: every release until the user picks one
(0271), or, with ``only_this_release`` (0973), the one unlinked release alone."""
from __future__ import annotations

from typing import Any


def refused_sql(unlinks: str, found: str) -> str:
    """Whether ``found`` (a decision) is the release that ``unlinks`` refuses: its release group when it names no
    release. An unlink that names neither refuses nothing."""
    return f"""(case when {unlinks}.unlinked_release_mbid is not null
                 then {found}.release_mbid = {unlinks}.unlinked_release_mbid
                 else {found}.release_group_mbid = {unlinks}.unlinked_release_group_mbid end) is true"""


def refuses(unlink_row: Any, found: Any) -> bool:
    """``refused_sql`` for a look-up's outcome."""
    key = "release_mbid" if unlink_row.get("unlinked_release_mbid") else "release_group_mbid"
    refused = unlink_row.get(f"unlinked_{key}")
    return refused is not None and str(found.get(key) or "") == str(refused)


def _suggested_sql(unlinks: str) -> str:
    return f"""exists (select 1 from library.local_album_musicbrainz_release_suggestions refused
                   where refused.library_id = {unlinks}.library_id and refused.album_key = {unlinks}.album_key)"""


def suggestions_only_sql(unlinks: str) -> str:
    """Whether an unlink leaves its album with suggestions alone: always, or for one of a single release once a
    look-up found just that release and the album is at no other."""
    return f"""(case when {unlinks}.only_this_release then {_suggested_sql(unlinks)}
                 and not exists (select 1 from library.local_album_musicbrainz_releases decided
                   where decided.library_id = {unlinks}.library_id and decided.album_key = {unlinks}.album_key)
                 else true end)"""
