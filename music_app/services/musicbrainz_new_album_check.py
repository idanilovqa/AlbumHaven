"""Row 11 (owner-approved 2026-12-17): an Edit Tags save that renames a matched album to a title found in
neither the band's MusicBrainz nor its Discogs releases asks first ("Saving makes a new album").

The band's releases come first from what is stored for its matched albums (one keyed read, also the
suggestions); a title not found there is looked up once in the band's MusicBrainz release groups through
the shared client, with a short deadline. A mirror that is down or slow leaves the stored answer. Nothing
new is stored. A near spelling is never a new album: it gets only Edit Tags' typo hint.
"""
from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping
from functools import partial

from music_app.services.musicbrainz_client import MusicBrainzClient
from music_app.services.musicbrainz_correction_kinds import comparable, edit_distance, plain_letters
from music_app.services.musicbrainz_enrichment_postgres import _active_library_cte, _row_mapping
from music_app.services.musicbrainz_http import get_json
from music_app.services.postgres_connections import pooled_connection

MIRROR_DEADLINE_SECONDS = 2.0
_SUGGESTIONS = 3
_NEAR_EDITS = 2

Browse = Callable[[str, str], Mapping[str, object]]


def _key(value: object) -> str:
    return plain_letters(comparable(value)).casefold()


def _words(value: object) -> set[str]:
    return {word for word in re.split(r"\W+", comparable(value).casefold()) if word}


def _known(mine: str, theirs: object) -> bool:
    """The same title, or one a near spelling away (the typo hint's case, never this dialog)."""
    left, right = _key(mine), _key(theirs)
    return bool(left and right) and (left == right or edit_distance(left, right, limit=_NEAR_EDITS) <= _NEAR_EDITS)


def new_album_check(facts: Mapping[str, object], title: object, browse: Browse) -> dict[str, object]:
    """``facts``: the album's own read (album_title, artist_name, artist_mbid, matched, local_titles, known)."""
    wanted = str(title or "").strip()
    answer: dict[str, object] = {"new_album": False, "artist_name": facts.get("artist_name") or "", "title": wanted,
                                 "suggestions": [], "checked": "none"}
    # Only a rename of a matched album to a title the band has nowhere in the library makes an album.
    if (not wanted or not facts.get("matched") or _key(wanted) == _key(facts.get("album_title"))
            or any(_key(wanted) == _key(local) for local in facts.get("local_titles") or ())):
        return answer
    known = [item for item in facts.get("known") or () if isinstance(item, Mapping) and item.get("title")]
    answer["checked"] = "stored"
    if any(_known(wanted, item["title"]) for item in known):
        return answer
    if facts.get("artist_mbid"):
        found = browse(str(facts["artist_mbid"]), wanted)
        if found.get("classification") == "complete":
            answer["checked"] = "musicbrainz"
            if any(_known(wanted, other) for other in found.get("titles") or ()):
                return answer
    mine = _words(wanted)
    close = [item for item in known if mine & _words(item["title"])]
    close.sort(key=lambda item: (-len(mine & _words(item["title"])) / len(mine | _words(item["title"])),
                                 edit_distance(_key(wanted), _key(item["title"]), limit=64)))
    answer.update(new_album=True, suggestions=[dict(item) for item in close[:_SUGGESTIONS]])
    return answer


def mirror_browse(config: Mapping[str, object], *, deadline_seconds: float = MIRROR_DEADLINE_SECONDS) -> Browse:
    """One bounded browse of the band's release groups through the shared client: it stops at the title, at
    the deadline, or when the client's mirror is marked down."""
    def browse(artist_mbid: str, title: str) -> Mapping[str, object]:
        deadline = time.monotonic() + deadline_seconds
        client = MusicBrainzClient(
            base_url=str(config.get("MUSICBRAINZ_BASE_URL") or ""),
            user_agent=str(config.get("MUSICBRAINZ_USER_AGENT") or "Album Haven"),
            get_json=partial(get_json, cache_failures=False, timeout=deadline_seconds,
                             should_cancel=lambda: time.monotonic() >= deadline))
        return client.browse_release_group_titles(artist_mbid, wanted_titles=[title])
    return browse


# One keyed read: the album, its band, whether it has a MusicBrainz or Discogs match, the band's other local
# album titles, and the releases stored for the band's matched albums.
NEW_ALBUM_FACTS_SQL = _active_library_cte() + """
    select albums.title as album_title, artists.name as artist_name, matches.artist_mbid::text as artist_mbid,
           (exists (select 1 from library.local_album_musicbrainz_releases decision
                    where decision.library_id = albums.library_id and decision.album_key = albums.album_key
                      and decision.state in ('release', 'release_group'))
            or exists (select 1 from library.local_album_discogs_releases discogs
                       where discogs.library_id = albums.library_id and discogs.album_key = albums.album_key)) as matched,
           coalesce((select array_agg(distinct band.title) from library.local_albums band
                     where band.library_id = albums.library_id and band.artist_id = albums.artist_id
                       and band.title is not null), '{}') as local_titles,
           coalesce((select jsonb_agg(distinct jsonb_build_object('title', known.title, 'year', known.year,
                                                                  'source', known.source, 'id', known.id))
                     from (select groups.title, left(groups.first_release_date, 4) as year, 'musicbrainz' as source,
                                  groups.mbid::text as id
                           from library.local_albums band
                           join library.local_album_musicbrainz_releases decision
                             on decision.library_id = band.library_id and decision.album_key = band.album_key
                           join integration.musicbrainz_release_groups groups on groups.mbid = decision.release_group_mbid
                           where band.library_id = albums.library_id and band.artist_id = albums.artist_id
                           union
                           select releases.title, releases.release_year, 'discogs', releases.id::text
                           from library.local_albums band
                           join library.local_album_discogs_releases discogs
                             on discogs.library_id = band.library_id and discogs.album_key = band.album_key
                           join integration.discogs_releases releases on releases.id = discogs.discogs_release_id
                           where band.library_id = albums.library_id and band.artist_id = albums.artist_id) known),
                    '[]'::jsonb) as known
    from active_library
    join library.local_albums albums on albums.library_id = active_library.library_id
    join library.local_artists artists on artists.id = albums.artist_id
    left join library.local_artist_musicbrainz_matches matches
      on matches.library_id = albums.library_id and matches.local_artist_id = albums.artist_id
     and matches.state = 'matched'
    where albums.album_key = %(album_key)s;
"""


def load_new_album_facts(config: Mapping[str, object], album_key: str) -> dict[str, object] | None:
    """The owner's library: one pooled lease, one statement."""
    with pooled_connection(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")) as connection:
        row = connection.execute(NEW_ALBUM_FACTS_SQL, {"album_key": album_key}).fetchone()
    return _row_mapping(row) if row else None
