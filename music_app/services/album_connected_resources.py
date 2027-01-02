"""An album's connected resources: every source it is connected to, MusicBrainz and Discogs first, then its web pages, and
which of them its tags are corrected from (migration 0521).

The tag source is what the stored comparison of the album used (``local_album_musicbrainz_corrections``): the app's own
order decides it until the library owner chooses another, which then outranks that order and later finds. Only a source
with a track list can be one. All reads and writes are by the album's key.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from music_app.services.album_asked_names import compared
from music_app.services.album_page_fit import page_fit
from music_app.services.discogs_album_matches_postgres import discogs_release_id_sql
from music_app.services.discogs_metadata import duration_ms
from music_app.services.music_sites import page_badge
from music_app.services.musicbrainz_one_file import release_tracks
from music_app.services.musicbrainz_release_identity_postgres import COMPARED_TRACK_SQL
from music_app.services.postgres_connections import pooled_connection

MUSICBRAINZ, DISCOGS, WEB = "musicbrainz", "discogs", "web"
# How a resource came to the album, as its row says it.
BY_APP, BY_CLAUDE, BY_YOU, PASTED, NOT_READ = "found by the app", "found by Claude", "added by you", "pasted by you", "found by Claude, not read"
PAGE_LIMIT = 20
NO_TRACK_LIST = "This resource has no track list, so tags cannot be taken from it."
_PAGES = f"""
    select pages.url, pages.site, pages.title, pages.added_by, pages.origin, pages.decided_by, pages.match_note,
           jsonb_array_length(pages.tracks) > 0 as has_tracks, pages.file_pairs is not null and pages.file_count = files.count as paired,
           pages.proves_album and pages.file_count = files.count as proves
    from library.web_release_pages pages
    where pages.library_id = albums.library_id and pages.album_key = albums.album_key and pages.rejected_at is null
      and (pages.added_by is not null or pages.chosen_at is not null or pages.origin = 'unread_link'
           or pages.proves_album and pages.file_count = files.count)
    order by pages.chosen_at is null, pages.added_at desc nulls last, pages.origin is not distinct from 'unread_link', pages.id
    limit {PAGE_LIMIT}
"""
_ALBUM = f"""
    from library.local_albums albums
    left join library.local_album_musicbrainz_releases decision
      on decision.library_id = albums.library_id and decision.album_key = albums.album_key
     and decision.state in ('release', 'release_group')
    left join integration.musicbrainz_releases releases on releases.mbid = decision.release_mbid
    left join integration.musicbrainz_release_groups groups on groups.mbid = decision.release_group_mbid
    left join integration.discogs_releases discogs on discogs.id = {discogs_release_id_sql("albums")}
    cross join lateral (select count(*) as count from library.local_tracks tracks
                        where tracks.library_id = albums.library_id and tracks.album_id = albums.id and {COMPARED_TRACK_SQL}) files
    where albums.library_id = %(library_id)s and albums.album_key = %(album_key)s
"""
_LIST_SQL = f"""
    select decision.state, decision.decision_source, decision.release_mbid::text as release_mbid,
           decision.release_group_mbid::text as release_group_mbid, coalesce(releases.title, groups.title) as musicbrainz_title,
           discogs.id as discogs_release_id, discogs.title as discogs_title,
           stored.source as tag_source, stored.release_mbid::text as tag_release_mbid, stored.discogs_release_id as tag_discogs_release_id,
           stored.web_page_url as tag_page_url, own.source as own_source, own.reference as own_reference,
           (select coalesce(jsonb_agg(to_jsonb(page)), '[]'::jsonb) from ({_PAGES}) page) as pages
    {_ALBUM.replace("    where albums.library_id", '''    left join library.local_album_musicbrainz_corrections stored
      on stored.library_id = albums.library_id and stored.album_key = albums.album_key
    left join library.album_tag_sources own on own.library_id = albums.library_id and own.album_key = albums.album_key
    where albums.library_id''')}
"""
# One source's track list, to hold against the files before it is chosen.
_SOURCE_SQL = f"""
    select albums.id as album_id, decision.release_mbid::text as release_mbid, releases.title as musicbrainz_title, releases.media,
           discogs.id as discogs_release_id, discogs.title as discogs_title, discogs.tracks as discogs_tracks,
           page.url, page.title, page.artist, page.tracks, page.file_pairs is not null and page.file_count = files.count as paired
    {_ALBUM.replace("    where albums.library_id", '''    left join library.web_release_pages page
      on page.library_id = albums.library_id and page.album_key = albums.album_key and page.url = %(page_url)s and page.rejected_at is null
    where albums.library_id''')}
"""
_CHOOSE_SQL = """
    insert into library.album_tag_sources (library_id, album_key, source, reference, chosen_by_account_id, chosen_at)
    values (%(library_id)s, %(album_key)s, %(source)s, %(reference)s, %(account_id)s, %(now)s)
    on conflict (library_id, album_key) do update
    set source = excluded.source, reference = excluded.reference, chosen_by_account_id = excluded.chosen_by_account_id,
        chosen_at = excluded.chosen_at
"""
_AUDIT_SQL = """
    insert into app.security_audit_events (
      actor_account_id, target_account_id, event_category, outcome, reason_code, request_ref, occurred_at, metadata)
    values (%(account_id)s, %(account_id)s, 'library_metadata_match', 'success', 'album_tag_source_chosen', %(request_ref)s, %(now)s,
            jsonb_build_object('album_key', %(album_key)s::text, 'source', %(source)s::text, 'reference', %(reference)s::text))
"""


def resources_of(row: Mapping[str, object]) -> list[dict[str, object]]:
    """``_LIST_SQL``'s row as the panel lists it: ``[{source, reference, url, site, icon, title, how, removable, tag_source,
    tag_source_by, has_tracks}]``. ``tag_source`` marks at most one; ``tag_source_by`` says whether the library owner chose it."""
    def marked(source: str, reference: object) -> dict[str, object]:
        is_source = row.get("tag_source") == source and str(reference) == str(
            row.get({MUSICBRAINZ: "tag_release_mbid", DISCOGS: "tag_discogs_release_id", WEB: "tag_page_url"}[source]))
        own = is_source and row.get("own_source") == source and str(row.get("own_reference")) == str(reference)
        return {"source": source, "reference": str(reference), "tag_source": is_source, "tag_source_by": ("you" if own else "app") if is_source else None}

    found: list[dict[str, object]] = []
    if row.get("state"):
        release = row.get("release_mbid")
        url = f"https://musicbrainz.org/release/{release}" if release else f"https://musicbrainz.org/release-group/{row['release_group_mbid']}"
        # A release group alone has no track list: it is named by its own id, which is no release's.
        found.append({**marked(MUSICBRAINZ, release or row["release_group_mbid"]), "url": url, **page_badge("musicbrainz.org"),
                      "title": row.get("musicbrainz_title") or "MusicBrainz", "has_tracks": bool(release), "removable": False,
                      "how": BY_YOU if row.get("decision_source") == "manual" else BY_APP})
    pages = list(row.get("pages") or [])
    discogs_url = f"https://www.discogs.com/release/{row['discogs_release_id']}" if row.get("discogs_release_id") else None
    if discogs_url and all(page["url"] != discogs_url for page in pages):
        found.append({**marked(DISCOGS, row["discogs_release_id"]), "url": discogs_url, **page_badge("discogs.com"),
                      "title": row.get("discogs_title") or "Discogs", "has_tracks": True, "removable": False, "how": BY_APP})
    for page in pages:
        added, unread = page.get("added_by"), page.get("origin") == "unread_link"
        how = PASTED if added == "pasted" else BY_YOU if added else NOT_READ if unread else BY_APP if page.get("origin") or page.get("decided_by") == "app" else BY_CLAUDE
        found.append({**marked(WEB, page["url"]), "url": page["url"], **page_badge(str(page["site"])), "title": page.get("title") or page["url"],
                      "has_tracks": bool(page.get("paired")), "removable": bool(added) or unread, "how": how,
                      "note": page.get("match_note") if added and not page.get("proves") else None})
    return found


class ConnectedResources:
    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] = pooled_connection) -> None:
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        if not self._database_url:
            raise RuntimeError("Database configuration is required for connected resources.")
        self._connect = connect

    def list(self, *, library_id: int, album_key: str) -> list[dict[str, object]]:
        with self._connect(self._database_url) as connection:
            row = connection.execute(_LIST_SQL, {"library_id": library_id, "album_key": album_key}).fetchone()
        return resources_of(row) if row else []

    def source(self, *, library_id: int, album_key: str, source: str, reference: str, album: Mapping[str, object]) -> dict[str, object] | None:
        """The resource as a tag source for ``album`` (title, artist, and the ``tracks`` of one copy): ``{source, reference,
        album_id, can, reason, fit}``. ``fit`` is ``page_fit``'s, None where nothing fits; ``can`` is False for one without a
        track list, with ``reason``. None when the album has no such resource."""
        with self._connect(self._database_url) as connection:
            row = connection.execute(_SOURCE_SQL, {"library_id": library_id, "album_key": album_key,
                                                   "page_url": reference if source == WEB else None}).fetchone()
        if row is None:
            return None
        if source == MUSICBRAINZ and row["release_mbid"] == reference:
            title, artist = row["musicbrainz_title"], None
            tracks = [{"disc": track["disc_number"], "title": track["title"], "length": track["length_ms"] or None} for track in release_tracks(row["media"])]
        elif source == DISCOGS and str(row["discogs_release_id"]) == reference:
            title, artist = row["discogs_title"], None
            tracks = [{"disc": 1, "title": str(track.get("title") or ""), "length": track_milliseconds(track.get("length"))} for track in row["discogs_tracks"] or []]
        elif source == WEB and row["url"] == reference:
            title, artist, tracks = row["title"], row["artist"], row["tracks"] if row["paired"] else []
        else:
            return None
        answer = {"source": source, "reference": reference, "album_id": row["album_id"]}
        if not tracks:
            return {**answer, "can": False, "reason": NO_TRACK_LIST, "fit": None}
        judged = compared(album, **{{MUSICBRAINZ: "release_mbid", DISCOGS: "discogs_release_id", WEB: "url"}[source]: reference})
        return {**answer, "can": True, "reason": None, "fit": page_fit(judged, tracks, title, artist)}

    def choose(self, *, library_id: int, album_key: str, source: str, reference: str, account_id: int, now: datetime, request_ref: str) -> None:
        """The library owner's own choice of the source the album's tags are corrected from. 0521's trigger marks the album to
        be compared again."""
        with self._connect(self._database_url) as connection, connection.transaction():
            params = {"library_id": library_id, "album_key": album_key, "source": source, "reference": reference, "account_id": account_id,
                      "now": now, "request_ref": request_ref}
            connection.execute(_CHOOSE_SQL, params)
            connection.execute(_AUDIT_SQL, params)


def track_milliseconds(length: object) -> int | None:
    """A stored track's length: Discogs writes "3:20", a web page's is in milliseconds already."""
    return duration_ms(length) if isinstance(length, str) else int(length) if length else None


__all__ = ["BY_APP", "BY_CLAUDE", "BY_YOU", "ConnectedResources", "DISCOGS", "MUSICBRAINZ", "NOT_READ", "NO_TRACK_LIST", "PASTED", "WEB",
           "resources_of", "track_milliseconds"]
