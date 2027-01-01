"""What Discogs lacks, in Problematic Files: "Discogs: Missing the album" and "Discogs: Missing the edition"
(Delivery 4, 0537). An album has one of them at most.

They are read with an album's other labels (``musicbrainz_problem_labels``), from its stored edition check by key: every
release of the title was compared, for the album's present tags, and none is the album, or none fits its files. A
Discogs release found any way takes the label away, a page of one that somebody added to the album too, whether it fits or
not and whichever page speaks first, and so does the owner's "Not on Discogs", which later checks keep.
A newer scorer blanks nothing: an older one's answer, label and detail from the one row, stands until the album's own
recompare replaces it.
"""
from __future__ import annotations

from collections.abc import Mapping

from music_app.services.discogs_album_matches_postgres import discogs_release_id_sql
from music_app.services.discogs_suggestions import edition_songs, supported
from music_app.services.musicbrainz_enrichment_postgres import _active_library_cte
from music_app.services.postgres_connections import pooled_connection

LACKS_ALBUM_LABEL = "Discogs: Missing the album"
LACKS_EDITION_LABEL = "Discogs: Missing the edition"
MISSING = ("album", "edition")

# Primary-key reads of the album's rows; ``albums`` is the caller's local_albums alias. The owner's word that Discogs
# lacks the edition keeps both labels away: without the album Discogs has no edition of it either. Their word on the
# album says nothing of an edition a later check finds missing.
DISCOGS_LACKS_SQL = f"""
      select editions.discogs_lacks as missing, editions.state = 'partial' as proposed,
             editions.searched || jsonb_build_object('reasons', editions.reasons) as searched
      from library.local_album_discogs_editions editions
      where editions.library_id = albums.library_id and editions.album_key = albums.album_key
        and editions.discogs_lacks is not null and not editions.search_outdated
        and (editions.not_on_discogs is null
             or (editions.not_on_discogs = 'album' and editions.discogs_lacks = 'edition'))
        and {discogs_release_id_sql("albums")} is null
        and not exists (select 1 from library.web_release_pages pages
                        where pages.library_id = albums.library_id and pages.album_key = albums.album_key
                          and pages.site = 'discogs.com' and pages.rejected_at is null
                          and (pages.added_by is not null or pages.match_kind is not null or pages.proves_album))
"""

# Only the label shown is dismissed: not one an edit took back.
_KEEP_OFF_SQL = _active_library_cte() + """
    update library.local_album_discogs_editions editions
    set not_on_discogs = %(missing)s, not_on_discogs_at = now(), not_on_discogs_by_account_id = %(account_id)s
    from active_library
    where editions.library_id = active_library.library_id and editions.album_key = %(album_key)s
      and editions.discogs_lacks = %(missing)s and not editions.search_outdated
    returning 1;
"""


def lacks_detail(album_key: str, missing: str, searched: Mapping[str, object], *,
                 proposed: bool = False) -> dict[str, object]:
    """``missing``: "album" or "edition"; what Discogs was asked, how many editions were compared, the closest one with
    what differs (``tracks``: track by track), and for an album the releases seen. Each release has its page, and is
    there only when its songs support it (``shown_lacks``). ``proposed``: the closest edition holds part of the files, so
    it is proposed; nothing is matched to it."""
    closest = searched.get("closest")
    if closest and proposed and not closest.get("songs"):
        closest = {**closest, "songs": edition_songs(searched.get("reasons") or [])}
    return shown_lacks({
        "album_key": album_key, "missing": missing, "asked": list(searched.get("asked") or []),
        "compared": int(searched.get("compared") or 0), "closest": _with_page(closest) if closest else None,
        "proposed": proposed, "seen": [_with_page(seen) for seen in searched.get("seen") or []]})


def shown_lacks(detail: Mapping[str, object]) -> dict[str, object]:
    """``detail`` with the releases that may be suggested alone. A Problematic Files item stored before its songs had to
    support a release passes here whenever it is read, so nothing stored is computed again."""
    closest = detail.get("closest")
    shown = closest if closest and supported(closest.get("songs")) else None
    return {**detail, "closest": shown, "proposed": bool(detail.get("proposed") and shown),
            "seen": [seen for seen in detail.get("seen") or [] if supported(seen.get("songs"))]}


def _with_page(release: Mapping[str, object]) -> dict[str, object]:
    return {**release, "discogs_url": f"https://www.discogs.com/release/{int(release['id'])}"}


def keep_off_discogs(config: Mapping[str, object], album_key: str, *, missing: str,
                     actor_account_id: int | None) -> bool:
    """The owner says Discogs lacks the album, or this edition of it. False when its check does not say so."""
    with pooled_connection(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()) as connection:
        return connection.execute(_KEEP_OFF_SQL, {
            "album_key": album_key, "missing": missing, "account_id": actor_account_id}).fetchone() is not None
