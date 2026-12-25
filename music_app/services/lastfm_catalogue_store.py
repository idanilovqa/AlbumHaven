"""Postgres rows of the Last.fm catalogue: artist pages, their albums and tracks, similar artists, tags, why each page
is kept fresh, which pages are a local artist's, and the shared request limit.

Every read and write is by key or by a small indexed range. Functions run on the caller's connection and leave the
commit to it."""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Sequence
from typing import Any

from music_app.services.lastfm_catalogue import ArtistTotals, PageItem
from music_app.services.lastfm_play_matching import album_key, artist_key, name_key, title_key

# Last.fm allows about five requests a second for one key; the crawler's pace is kept.
REQUEST_GAP_SECONDS = 0.25

# A shortened word in a genre's name keeps at least this many letters.
SHORTENED_LETTERS = 3


def take_request_slot(connection: Any) -> float:
    """Reserves the next moment a request may start, for every process sharing the key, and says how many seconds
    to wait for it (one keyed statement; the first request adds the row)."""
    row = connection.execute(
        """insert into integration.lastfm_request_limit as pace (only_row, next_request_at)
           values (true, clock_timestamp() + make_interval(secs => %s))
           on conflict (only_row) do update
             set next_request_at = greatest(pace.next_request_at, clock_timestamp()) + make_interval(secs => %s)
           returning extract(epoch from next_request_at - clock_timestamp()) - %s as wait""",
        (REQUEST_GAP_SECONDS, REQUEST_GAP_SECONDS, REQUEST_GAP_SECONDS)).fetchone()
    connection.commit()
    return max(0.0, float(row["wait"]))


def refresh_hold(connection: Any) -> dict[str, Any] | None:
    """The stored pause after Last.fm refused the key or asked for fewer requests, `waiting` until its time came."""
    return connection.execute(
        "select *, retry_at > now() as waiting from integration.lastfm_refresh_hold where only_row").fetchone()


def hold_refresh(connection: Any, kind: str, error_code: int | None, message: str, credentials_hash: str,
                 seconds: int, most_seconds: int) -> dict[str, Any]:
    """Stores the pause: `seconds`, doubled by each further answer of this kind for these credentials."""
    return connection.execute(
        """insert into integration.lastfm_refresh_hold as hold
             (only_row, kind, error_code, message, credentials_hash, retry_at)
           values (true, %(kind)s, %(code)s, %(message)s, %(hash)s, now() + make_interval(secs => %(seconds)s))
           on conflict (only_row) do update set
             kind = excluded.kind, error_code = excluded.error_code, message = excluded.message,
             credentials_hash = excluded.credentials_hash,
             answers = case when hold.kind = excluded.kind and hold.credentials_hash = excluded.credentials_hash
                            then hold.answers + 1 else 1 end,
             first_at = case when hold.kind = excluded.kind and hold.credentials_hash = excluded.credentials_hash
                             then hold.first_at else excluded.first_at end,
             retry_at = now() + make_interval(secs => least(%(most)s, %(seconds)s * power(2,
               case when hold.kind = excluded.kind and hold.credentials_hash = excluded.credentials_hash
                    then least(hold.answers, 16) else 0 end)))
           returning *""",
        {"kind": kind, "code": error_code, "message": message[:500], "hash": credentials_hash,
         "seconds": seconds, "most": most_seconds}).fetchone()


def release_hold(connection: Any) -> None:
    connection.execute("delete from integration.lastfm_refresh_hold where only_row")


def page_ids(connection: Any, names: Sequence[str]) -> dict[str, int]:
    """The pages of these exact names, added when new (two keyed statements)."""
    names = list(dict.fromkeys(name for name in names if name))
    if not names:
        return {}
    connection.execute(
        """insert into integration.lastfm_artist_pages (name, name_key)
           select name, name_key from unnest(%s::text[], %s::text[]) as sent(name, name_key)
           on conflict (md5(name)) do nothing""",
        (names, [artist_key(name) for name in names]))
    rows = connection.execute(
        "select id, name from integration.lastfm_artist_pages where md5(name) = any(%s)",
        ([_md5(name) for name in names],)).fetchall()
    return {row["name"]: row["id"] for row in rows}


def _md5(text: str) -> str:
    import hashlib

    return hashlib.md5(text.encode("utf-8")).hexdigest()


def load_page(connection: Any, page_id: int) -> dict[str, Any] | None:
    return connection.execute(
        "select * from integration.lastfm_artist_pages where id = %s", (page_id,)).fetchone()


def save_totals(connection: Any, page_id: int, totals: ArtistTotals | None) -> None:
    """The page's numbers as Last.fm has them now, higher or lower; None: Last.fm has no such page."""
    if totals is None:
        connection.execute(
            """update integration.lastfm_artist_pages
               set missing = true, fetched_at = now(), last_error = null where id = %s""", (page_id,))
        return
    connection.execute(
        """update integration.lastfm_artist_pages
           set plays = %s, listeners = %s, mbid = %s, missing = false, fetched_at = now(), last_error = null
           where id = %s""",
        (totals.plays, totals.listeners, totals.mbid, page_id))


def replace_items(connection: Any, page_id: int, kind: str, items: Sequence[PageItem]) -> None:
    """The page's albums or tracks as listed now: new counts replace old ones and items no longer listed go."""
    key_of = album_key if kind == "album" else title_key
    listed = {item.name: item for item in items}
    connection.execute(
        """insert into integration.lastfm_page_items (page_id, kind, name, name_key, plays, listeners, fetched_at)
           select %s, %s, name, name_key, plays, listeners, now()
           from unnest(%s::text[], %s::text[], %s::bigint[], %s::bigint[]) as sent(name, name_key, plays, listeners)
           on conflict (page_id, kind, md5(name)) do update
             set plays = excluded.plays, listeners = excluded.listeners, fetched_at = excluded.fetched_at""",
        (page_id, kind, list(listed), [key_of(name) for name in listed],
         [item.plays for item in listed.values()], [item.listeners for item in listed.values()]))
    connection.execute(
        """delete from integration.lastfm_page_items
           where page_id = %s and kind = %s and not (md5(name) = any(%s))""",
        (page_id, kind, [_md5(name) for name in listed]))


def replace_similar(connection: Any, page_id: int, similar: Sequence[tuple[int, float]]) -> None:
    """The page's similar pages, most alike first."""
    connection.execute("delete from integration.lastfm_similar_artists where page_id = %s", (page_id,))
    ranked = [(similar_id, score) for similar_id, score in dict(similar).items() if similar_id != page_id]
    connection.execute(
        """insert into integration.lastfm_similar_artists (page_id, similar_page_id, rank, score)
           select %s, similar_page_id, rank, score
           from unnest(%s::bigint[], %s::int[], %s::real[]) as sent(similar_page_id, rank, score)""",
        (page_id, [similar_id for similar_id, _score in ranked], list(range(1, len(ranked) + 1)),
         [score for _similar_id, score in ranked]))


def replace_tags(connection: Any, page_id: int, tags: Sequence[tuple[str, int]]) -> None:
    connection.execute("delete from integration.lastfm_artist_tags where page_id = %s", (page_id,))
    weights = dict(tags)
    connection.execute(
        """insert into integration.lastfm_artist_tags (page_id, tag, weight)
           select %s, tag, weight from unnest(%s::text[], %s::int[]) as sent(tag, weight)""",
        (page_id, list(weights), list(weights.values())))


def stale_pages(connection: Any, page_id_list: Sequence[int], seconds: int) -> list[dict[str, Any]]:
    """Those of the pages whose totals were never read or were read longer ago than this."""
    return connection.execute(
        """select id, name from integration.lastfm_artist_pages
           where id = any(%s) and (fetched_at is null or fetched_at < now() - make_interval(secs => %s))
           order by id""", (list(page_id_list), seconds)).fetchall()


def not_fully_read_since(connection: Any, page_id_list: Sequence[int], seconds: int) -> list[int]:
    """Those of the pages never read in full, or read longer ago than this."""
    return [row["id"] for row in connection.execute(
        """select id from integration.lastfm_artist_pages
           where id = any(%s) and (full_fetched_at is null or full_fetched_at < now() - make_interval(secs => %s))
           order by id""", (list(page_id_list), seconds)).fetchall()]


def finish_page(connection: Any, page_id: int, *, full: bool, error: str | None = None,
                retry_seconds: int | None = None) -> None:
    """Marks the page read (or failed) and sets when it is due again: after the shortest interval a reason asks
    for, or after `retry_seconds` when it failed; never when no reason asks for it."""
    if full and error is None:
        connection.execute(
            "update integration.lastfm_artist_pages set full_fetched_at = now() where id = %s", (page_id,))
    connection.execute(
        """update integration.lastfm_artist_pages page
           set last_error = %s,
               next_due_at = (select case when %s::int is not null then now() + make_interval(secs => %s::int)
                                          else coalesce(page.full_fetched_at, 'epoch'::timestamptz)
                                               + make_interval(secs => min(reason.interval_seconds)) end
                              from integration.lastfm_refresh_reasons reason where reason.page_id = page.id
                              having count(*) > 0)
           where page.id = %s""",
        (error, retry_seconds, retry_seconds, page_id))


def set_reason(connection: Any, reason: str, page_id_list: Sequence[int], similar_count: int, interval_seconds: int,
               *, replace: bool) -> None:
    """Gives these pages a reason to be kept fresh. With `replace`, pages that had it and are not listed lose it
    (they keep their stored data). Each touched page's due time follows its shortest interval."""
    listed = list(dict.fromkeys(page_id_list))
    touched = set(listed)
    if replace:
        touched.update(row["page_id"] for row in connection.execute(
            """delete from integration.lastfm_refresh_reasons
               where reason = %s and not (page_id = any(%s)) returning page_id""", (reason, listed)).fetchall())
    connection.execute(
        """insert into integration.lastfm_refresh_reasons (page_id, reason, similar_count, interval_seconds)
           select page_id, %s, %s, %s from unnest(%s::bigint[]) as sent(page_id)
           on conflict (page_id, reason) do update
             set similar_count = excluded.similar_count, interval_seconds = excluded.interval_seconds""",
        (reason, similar_count, interval_seconds, listed))
    connection.execute(
        """update integration.lastfm_artist_pages page
           set next_due_at = (select coalesce(page.full_fetched_at, 'epoch'::timestamptz)
                                     + make_interval(secs => min(reason.interval_seconds))
                              from integration.lastfm_refresh_reasons reason where reason.page_id = page.id
                              having count(*) > 0)
           where page.id = any(%s)""", (sorted(touched),))


def drop_reason(connection: Any, page_id: int, reason: str) -> None:
    connection.execute(
        "delete from integration.lastfm_refresh_reasons where page_id = %s and reason = %s", (page_id, reason))


def due_pages(connection: Any, limit: int) -> list[dict[str, Any]]:
    """Pages due now, never-read ones first (the newest of them first), each with the most similar artists and the
    shortest interval its reasons ask for."""
    return connection.execute(
        """select page.id, max(reason.similar_count) as similar_count, min(reason.interval_seconds) as interval_seconds
           from (select id, next_due_at from integration.lastfm_artist_pages
                 where next_due_at <= now() order by next_due_at, id desc limit %s) page
           join integration.lastfm_refresh_reasons reason on reason.page_id = page.id
           group by page.id, page.next_due_at order by page.next_due_at, page.id desc""", (limit,)).fetchall()


def page_reasons(connection: Any, page_id: int) -> dict[str, Any] | None:
    row = connection.execute(
        """select max(similar_count) as similar_count, min(interval_seconds) as interval_seconds, count(*) as reasons,
                  coalesce(bool_or(reason = 'played'), false) as played
           from integration.lastfm_refresh_reasons where page_id = %s""", (page_id,)).fetchone()
    return row if row["reasons"] else None


def list_read_at(connection: Any, reason: str) -> Any:
    row = connection.execute(
        "select read_at from integration.lastfm_refresh_lists where reason = %s", (reason,)).fetchone()
    return row["read_at"] if row else None


def mark_list_read(connection: Any, reason: str) -> None:
    connection.execute(
        """insert into integration.lastfm_refresh_lists (reason, read_at) values (%s, now())
           on conflict (reason) do update set read_at = excluded.read_at""", (reason,))


def unlinked_artists(connection: Any, limit: int) -> list[dict[str, Any]]:
    """Local artists with no page yet, the newest first (an indexed anti-join, a small batch)."""
    return connection.execute(
        """select artist.id, artist.name from library.local_artists artist
           where not exists (select 1 from integration.lastfm_artist_page_links link where link.artist_id = artist.id)
           order by artist.id desc limit %s""", (limit,)).fetchall()


def history_spellings(connection: Any, artist_ids: Sequence[int], part: float) -> list[tuple[int, str]]:
    """Other names Last.fm has these artists under, learned from imported histories: a name whose matched plays went
    to one local artist for at least `part` of them is that artist's page too (read by the artists' links)."""
    rows = connection.execute(
        """with keys as (
             select distinct link.account_id, link.artist_key from integration.lastfm_artist_links link
             where link.artist_id = any(%s)),
           placed as (
             select keys.account_id, keys.artist_key, names.artist, coalesce(track.artist_id, album.artist_id) as artist_id,
                    count(*) as plays
             from keys
             join integration.lastfm_play_names names
               on names.account_id = keys.account_id and names.artist_key = keys.artist_key
             join integration.lastfm_plays plays on plays.name_id = names.id and plays.track_id is not null
             join library.local_tracks track on track.id = plays.track_id
             left join library.local_albums album on album.id = track.album_id
             group by 1, 2, 3, 4)
           select artist_id, artist
           from (select *, sum(plays) over (partition by account_id, artist_key, artist_id) as own,
                        sum(plays) over (partition by account_id, artist_key) as every from placed) shares
           where artist_id = any(%s) and own >= every * %s
           group by artist_id, artist""",
        (list(artist_ids), list(artist_ids), part)).fetchall()
    return [(row["artist_id"], row["artist"]) for row in rows]


def link_pages(connection: Any, links: Sequence[tuple[int, int]]) -> None:
    connection.execute(
        """insert into integration.lastfm_artist_page_links (artist_id, page_id)
           select artist_id, page_id from unnest(%s::bigint[], %s::bigint[]) as sent(artist_id, page_id)
           on conflict do nothing""",
        ([artist_id for artist_id, _page_id in links], [page_id for _artist_id, page_id in links]))


def musicbrainz_names(connection: Any, page_id: int, limit: int) -> list[str]:
    """Other names MusicBrainz has for the artists this page belongs to: the artist's own name and its name in
    its own script first, then its aliases (search hints left out). Read by the page's links and the artists'
    matched ids."""
    rows = connection.execute(
        """select named.name from (
             select distinct on (named.name) named.name, named.rank
             from integration.lastfm_artist_page_links link
             join library.local_artist_musicbrainz_matches match
               on match.local_artist_id = link.artist_id and match.state = 'matched' and match.artist_mbid is not null
             cross join lateral (
               select artist.canonical_name as name, 0 as rank
               from integration.musicbrainz_artists artist where artist.mbid = match.artist_mbid
               union all
               select artist.preferred_native_name, 1
               from integration.musicbrainz_artists artist where artist.mbid = match.artist_mbid
               union all
               select alias.alias_name, case when alias.is_primary_for_locale then 2 else 3 end
               from integration.musicbrainz_artist_aliases alias
               where alias.artist_mbid = match.artist_mbid and coalesce(alias.alias_kind, '') not ilike '%%hint%%'
             ) named
             where link.page_id = %s and named.name is not null
             order by named.name, named.rank) named
           order by named.rank, named.name limit %s""", (page_id, limit)).fetchall()
    return [row["name"] for row in rows]


def link_artists_of(connection: Any, page_id: int, mbid: str) -> None:
    """Ties the page to every local artist matched to the MusicBrainz artist Last.fm says the page is (one keyed
    statement). A page without a valid id ties to nothing."""
    import uuid

    try:
        uuid.UUID(mbid)
    except (ValueError, TypeError, AttributeError):
        return
    connection.execute(
        """insert into integration.lastfm_artist_page_links (artist_id, page_id)
           select artist.id, %s
           from library.local_artist_musicbrainz_matches match
           join library.local_artists artist on artist.id = match.local_artist_id
           where match.state = 'matched' and match.artist_mbid = %s::uuid
           on conflict do nothing""", (page_id, mbid))


def linked_artists(connection: Any, page_id: int) -> list[int]:
    return [row["artist_id"] for row in connection.execute(
        "select artist_id from integration.lastfm_artist_page_links where page_id = %s order by artist_id",
        (page_id,)).fetchall()]


def recently_heard_names(connection: Any, seconds: int, limit: int | None = None) -> list[str]:
    """Artist names of imported plays in the last `seconds`, the most played first (each account's plays are read
    by their time, a bounded range of the primary key)."""
    cut = "" if limit is None else "limit %s"
    rows = connection.execute(
        f"""select names.artist, count(*) as plays
            from integration.lastfm_import_state state
            join integration.lastfm_plays plays
              on plays.account_id = state.account_id
             and plays.played_at > extract(epoch from now())::bigint - %s
            join integration.lastfm_play_names names on names.id = plays.name_id
            group by names.artist order by plays desc, names.artist {cut}""",
        (seconds,) if limit is None else (seconds, limit)).fetchall()
    return [row["artist"] for row in rows]


def played_here_names(connection: Any, seconds: int, heard_seconds: int) -> list[str]:
    """Artists of songs played in Album Haven in the last `seconds` for at least `heard_seconds` (each library's
    listens are read by their time)."""
    rows = connection.execute(
        """select distinct artist.name
           from library.libraries library
           join integration.listen_history listen
             on listen.library_id = library.id and listen.played_at > now() - make_interval(secs => %s)
           join library.local_tracks track on track.id = listen.track_id
           left join library.local_albums album on album.id = track.album_id
           join library.local_artists artist on artist.id = coalesce(track.artist_id, album.artist_id)
           where coalesce(listen.measured_listened_seconds, %s) >= %s""",
        (seconds, heard_seconds, heard_seconds)).fetchall()
    return [row["name"] for row in rows]


def preferred_tags(connection: Any, reason: str, limit: int) -> list[str]:
    """The genres carrying the most weight among the pages kept for `reason`, each once: spellings that differ only
    in case, accents, spaces and punctuation ("hip-hop", "Hip Hop") or by a shortened word ("Prog Rock",
    "Progressive Rock") add up, and the heaviest one stands for them."""
    rows = connection.execute(
        """select tag.tag, sum(tag.weight) as weight from integration.lastfm_refresh_reasons reason
           join integration.lastfm_artist_tags tag on tag.page_id = reason.page_id
           where reason.reason = %s
           group by tag.tag order by weight desc, tag.tag""", (reason,)).fetchall()
    return join_spellings([(row["tag"], int(row["weight"])) for row in rows], limit)


def join_spellings(tags: Sequence[tuple[str, int]], limit: int) -> list[str]:
    """`tags` come heaviest first; the joined genres go out by their joined weight."""
    spelling: dict[str, str] = {}
    weights: Counter[str] = Counter()
    # The genres of several words by all of them but one, and that one's beginning: where a shortened word is found.
    by_rest: dict[tuple[tuple[str, ...], str, tuple[str, ...]], list[tuple[str, str]]] = defaultdict(list)
    for tag, weight in tags:
        words = tuple(name_key(tag).split())
        key = "".join(words)
        if not key:
            continue
        rests = [((words[:place], word[:SHORTENED_LETTERS], words[place + 1:]), word)
                 for place, word in enumerate(words)] if len(words) > 1 else []
        if key not in spelling:
            key = next((known for rest, word in rests for other, known in by_rest[rest]
                        if _is_shortened(word, other)), key)
        if key not in spelling:
            spelling[key] = tag
            for rest, word in rests:
                by_rest[rest].append((word, key))
        weights[key] += weight
    return [spelling[key] for key, _weight in weights.most_common(limit)]


def _is_shortened(word: str, other: str) -> bool:
    """Whether one word is the other's beginning and at most half of it: "prog" of "progressive", but not "black" of
    "blackened", which is another word."""
    short, long = sorted((word, other), key=len)
    return SHORTENED_LETTERS <= len(short) <= len(long) / 2 and long.startswith(short)


def announce_numbers(connection: Any, page_id: int) -> None:
    """Tells the open pages, once this transaction commits, that the albums of this page's artists have new
    numbers (the library's change events)."""
    connection.execute(
        """select library.note_change(album.library_id, null, 'lastfm_numbers', 'album_keys',
                                      array_agg(album.album_key))
           from integration.lastfm_artist_page_links link
           join library.local_albums album on album.artist_id = link.artist_id
           where link.page_id = %s group by album.library_id""", (page_id,))


def musicbrainz_owners(connection: Any, album_ids: Sequence[int]) -> dict[int, int]:
    """The local artist each of these albums belongs to on MusicBrainz's word, where the library files it under
    another one (read by the albums' keys). An album is listed only when all of this is stored: MusicBrainz's
    certain artist for the album (its title, songs and song count agreed), another certain artist for the name it is
    filed under, exactly one local artist matched to the album's one, and a name for it that holds the filed name
    whole ("Singer", "Singer and Friends")."""
    rows = connection.execute(
        """select album.id as album_id, filed.name as filed_name, owner.id as owner_id, owner.name as owner_name,
                  owner_artist.canonical_name
           from library.local_albums album
           join library.local_artists filed on filed.id = album.artist_id
           join library.local_album_artist_identities identity
             on identity.library_id = album.library_id and identity.album_key = album.album_key
           join library.local_artist_musicbrainz_matches filed_match
             on filed_match.library_id = album.library_id and filed_match.local_artist_id = album.artist_id
            and filed_match.state = 'matched' and filed_match.artist_mbid <> identity.artist_mbid
            and not (identity.artist_mbid = any(coalesce(filed_match.associated_artist_mbids, array[]::uuid[])))
           join integration.musicbrainz_artists owner_artist on owner_artist.mbid = identity.artist_mbid
           join library.local_artist_musicbrainz_matches owner_match
             on owner_match.artist_mbid = identity.artist_mbid and owner_match.state = 'matched'
            and owner_match.library_id = album.library_id
           join library.local_artists owner on owner.id = owner_match.local_artist_id
           where album.id = any(%s)""", (list(album_ids),)).fetchall()
    owners: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        owners[row["album_id"]].append(row)
    return {album_id: found[0]["owner_id"] for album_id, found in owners.items()
            if len(found) == 1 and any(holds_name(name, found[0]["filed_name"])
                                       for name in (found[0]["owner_name"], found[0]["canonical_name"]))}


def holds_name(longer: object, name: object) -> bool:
    """Whether `longer` is a fuller name with `name` in it, whole words only."""
    fuller, held = artist_key(longer), artist_key(name)
    return bool(held) and fuller != held and f" {held} " in f" {fuller} "
