"""Postgres rows of the foobar2000 import: the chosen source, what foobar2000 holds, and each song's plays.

Every function runs on the caller's connection and leaves the commit to it."""
from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from music_app.services.foobar_track_numbers import plays_and_taste, track_numbers_sql

# The evidence of a record by names whose song is missing by its file already.
MISSING_BY_FILE = "missing_by_file"
_RECORD_COLUMNS = ("record_key", "fingerprint", "play_count", "first_played", "last_played", "rating", "loved")


def load_source(connection: Any, account_id: int, *, lock: bool = False) -> dict[str, Any] | None:
    return connection.execute(
        f"select * from integration.foobar_sources where account_id = %s {'for update' if lock else ''}",
        (account_id,)).fetchone()


def replace_source(connection: Any, account_id: int, library_id: int, zone: str, **fields: object) -> None:
    """Chooses a source's files. Everything read from an earlier source goes with it."""
    delete_source(connection, account_id)
    connection.execute(
        f"""insert into integration.foobar_sources (account_id, library_id, zone, {", ".join(fields)})
            values (%s, %s, %s, {", ".join(["%s"] * len(fields))})""", (account_id, library_id, zone, *fields.values()))


def save_source(connection: Any, account_id: int, **fields: object) -> None:
    assignments = ", ".join(f"{name} = %s" for name in fields)
    values = [json.dumps(value) if isinstance(value, (dict, list)) else value for value in fields.values()]
    connection.execute(
        f"update integration.foobar_sources set {assignments}, updated_at = now() where account_id = %s",
        (*values, account_id))


def delete_source(connection: Any, account_id: int) -> None:
    connection.execute("delete from integration.foobar_sources where account_id = %s", (account_id,))


def count_records(connection: Any, account_id: int) -> int:
    return connection.execute(
        "select count(*) as records from integration.foobar_records where account_id = %s",
        (account_id,)).fetchone()["records"]


def delete_records(connection: Any, account_id: int, limit: int) -> int:
    """Removes up to `limit` of the account's records with their play times, and says how many: a removal that
    works through them in parts can say how far it is."""
    return connection.execute(
        """delete from integration.foobar_records
           where id in (select id from integration.foobar_records where account_id = %s limit %s)""",
        (account_id, limit)).rowcount


def record_fingerprints(connection: Any, account_id: int) -> dict[str, tuple[int, str]]:
    """Every record's id and fingerprint, so a run that read the whole source saves only what changed in it
    (one account's rows, read by its key)."""
    return {row["record_key"]: (row["id"], row["fingerprint"]) for row in connection.execute(
        "select id, record_key, fingerprint from integration.foobar_records where account_id = %s", (account_id,))}


def save_records(connection: Any, account_id: int, records: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Stores new and changed records and says each one's id. A record whose files changed is matched again."""
    if not records:
        return {}
    columns = [[record[name] for record in records] for name in _RECORD_COLUMNS]
    rows = connection.execute(
        """insert into integration.foobar_records as stored
             (account_id, record_key, fingerprint, play_count, first_played, last_played, rating, loved, files, tags)
           select %s, record_key, fingerprint, play_count, first_played, last_played, rating, loved,
                  files::jsonb, tags::jsonb
           from unnest(%s::text[], %s::text[], %s::int[], %s::bigint[], %s::bigint[], %s::smallint[], %s::boolean[],
                       %s::text[], %s::text[])
             as read(record_key, fingerprint, play_count, first_played, last_played, rating, loved, files, tags)
           on conflict (account_id, md5(record_key)) do update set
             fingerprint = excluded.fingerprint, play_count = excluded.play_count,
             first_played = excluded.first_played, last_played = excluded.last_played, rating = excluded.rating,
             loved = excluded.loved, files = excluded.files, tags = excluded.tags, changed_at = now(),
             evidence = case when stored.files = excluded.files and stored.tags = excluded.tags
                             then stored.evidence end,
             track_id = case when stored.files = excluded.files and stored.tags = excluded.tags
                             then stored.track_id end
           returning id, record_key""",
        (account_id, *columns, [json.dumps(record["files"]) for record in records],
         [json.dumps(record["tags"]) for record in records])).fetchall()
    return {row["record_key"]: row["id"] for row in rows}


def missing_songs(connection: Any, account_id: int, limit: int) -> list[dict[str, Any]]:
    """The songs with plays or stars that have no library song, the most played first (one account's rows)."""
    return connection.execute(
        """select tags, files, play_count, rating from integration.foobar_records
           where account_id = %s and track_id is null and evidence not in ('ambiguous', %s)
           order by play_count desc, id limit %s""", (account_id, MISSING_BY_FILE, limit)).fetchall()


def every_record(connection: Any, account_id: int) -> list[dict[str, Any]]:
    """The account's records, for a read that joins two files' songs (one account's rows, read by its key)."""
    return connection.execute(
        """select id, record_key, play_count, first_played, last_played, rating, loved, files, tags
           from integration.foobar_records where account_id = %s order by id""", (account_id,)).fetchall()


def join_records(connection: Any, account_id: int, joined: Mapping[int, int]) -> None:
    """Moves the plays of records to the record of the same song that took their place, and removes them."""
    if not joined:
        return
    old, new = list(joined), list(joined.values())
    connection.execute(
        """insert into integration.foobar_plays (record_id, stored_at, account_id, played_at)
           select pairs.new, plays.stored_at, plays.account_id, plays.played_at
           from unnest(%s::bigint[], %s::bigint[]) as pairs(old, new)
           join integration.foobar_plays plays on plays.record_id = pairs.old
           on conflict (record_id, stored_at) do nothing""", (old, new))
    connection.execute(
        "delete from integration.foobar_records where account_id = %s and id = any(%s)", (account_id, old))


def save_plays(connection: Any, account_id: int, plays: Sequence[tuple[int, int, int]], *, correct: bool = True) -> None:
    """Stores exact play times as (record id, stored second, corrected second). A time already stored keeps what
    was decided about it; only its correction can change, and only with `correct`."""
    if not plays:
        return
    record_ids, stored, played = zip(*plays)
    held = """do update set played_at = excluded.played_at
             where integration.foobar_plays.played_at <> excluded.played_at""" if correct else "do nothing"
    connection.execute(
        f"""insert into integration.foobar_plays (record_id, stored_at, account_id, played_at)
           select record_id, stored_at, %s, played_at
           from unnest(%s::bigint[], %s::bigint[], %s::bigint[]) as read(record_id, stored_at, played_at)
           on conflict (record_id, stored_at) {held}""",
        (account_id, list(record_ids), list(stored), list(played)))


def unmatched_records(connection: Any, account_id: int) -> list[dict[str, Any]]:
    return connection.execute(
        """select id, files, tags from integration.foobar_records
           where account_id = %s and evidence is null order by id""", (account_id,)).fetchall()


def write_record_matches(connection: Any, matches: Iterable[tuple[int, int | None, str]]) -> None:
    ids, track_ids, evidence = zip(*matches) if matches else ((), (), ())
    connection.execute(
        """update integration.foobar_records records set track_id = sent.track_id, evidence = sent.evidence
           from unnest(%s::bigint[], %s::bigint[], %s::text[]) as sent(id, track_id, evidence)
           where records.id = sent.id""", (list(ids), list(track_ids), list(evidence)))


def tracks_by_path(connection: Any, library_id: int, paths: Sequence[str]) -> dict[str, int]:
    """The library songs of these file paths, each read by the paths' own index. Joined, as `= any` of thousands of
    paths leaves that index and takes minutes."""
    return {row["private_path"]: row["track_id"] for row in connection.execute(
        """select files.private_path, files.track_id
           from unnest(%s::text[]) as sought(path)
           join library.local_track_files files on files.private_path = sought.path
           join library.local_tracks tracks on tracks.id = files.track_id
           where tracks.library_id = %s""", (list(paths), library_id))}


def every_track_path(connection: Any, library_id: int) -> list[tuple[str, int]]:
    """Every file of the library, for a first import whose paths are written another way than the library's."""
    return [(row["private_path"], row["track_id"]) for row in connection.execute(
        """select files.private_path, files.track_id
           from library.local_tracks tracks
           join library.local_track_files files on files.track_id = tracks.id
           where tracks.library_id = %s""", (library_id,))]


def matched_paths(connection: Any, account_id: int) -> list[tuple[str, str]]:
    """Some files as foobar2000 and as the library write them: of the songs matched last by a path that differs."""
    return [(row["theirs"], row["ours"]) for row in connection.execute(
        """select file ->> 0 as theirs, own.private_path as ours
           from (select files, track_id from integration.foobar_records
                 where account_id = %s and evidence = 'path' order by id desc limit 200) records
           cross join lateral jsonb_array_elements(records.files) as file
           join library.local_track_files own on own.track_id = records.track_id
           where lower(regexp_replace(file ->> 0, '^.*[/\\\\]', '')) = lower(regexp_replace(own.private_path, '^.*[/\\\\]', ''))
        """, (account_id,))]


def matched_track_ids(connection: Any, account_id: int, record_ids: Sequence[int] | None = None) -> list[int]:
    """The songs foobar2000 has records of: all of them, or those of some records."""
    only = "" if record_ids is None else "and id = any(%s)"
    return [row["track_id"] for row in connection.execute(
        f"""select distinct track_id from integration.foobar_records
            where account_id = %s and track_id is not null {only}""",
        (account_id,) if record_ids is None else (account_id, list(record_ids)))]


def artists_of_tracks(connection: Any, track_ids: Sequence[int]) -> list[int]:
    return [row["artist_id"] for row in connection.execute(
        """select distinct coalesce(tracks.artist_id, albums.artist_id) as artist_id
           from library.local_tracks tracks
           left join library.local_albums albums on albums.id = tracks.album_id
           where tracks.id = any(%s) and coalesce(tracks.artist_id, albums.artist_id) is not null""",
        (list(track_ids),))]


def records_of_tracks(connection: Any, account_id: int, track_ids: Sequence[int]) -> list[dict[str, Any]]:
    return connection.execute(
        """select id, track_id, record_key, record_key like 'names:%%' as named, play_count, first_played, last_played
           from integration.foobar_records where track_id = any(%s) and account_id = %s""",
        (list(track_ids), account_id)).fetchall()


def plays_of_records(connection: Any, record_ids: Sequence[int]) -> list[dict[str, Any]]:
    return connection.execute(
        """select record_id, stored_at, played_at, written_back, lastfm_played_at, lastfm_name_id
           from integration.foobar_plays where record_id = any(%s) order by record_id, stored_at""",
        (list(record_ids),)).fetchall()


def lastfm_plays_of_tracks(connection: Any, account_id: int, track_ids: Sequence[int]) -> list[dict[str, Any]]:
    return connection.execute(
        """select played_at, name_id, track_id from integration.lastfm_plays
           where track_id = any(%s) and account_id = %s""", (list(track_ids), account_id)).fetchall()


def unplaced_lastfm_plays(connection: Any, account_id: int, artist_keys: Sequence[str]) -> list[dict[str, Any]]:
    """Plays Last.fm could not place on one song, of these artists: a foobar2000 play can be the same play."""
    return connection.execute(
        """select plays.played_at, plays.name_id, names.artist, names.title
           from integration.lastfm_play_names names
           join integration.lastfm_plays plays on plays.name_id = names.id
           where names.account_id = %s and names.artist_key = any(%s)
             and plays.track_id is null and plays.evidence = 'ambiguous'""",
        (account_id, list(artist_keys))).fetchall()


def settle_lastfm_plays(connection: Any, account_id: int, track_ids: Sequence[int] | None) -> list[str]:
    """Gives a play Last.fm could not place on one song the song of the foobar2000 play it is the same as
    (evidence 'foobar'; owner, 2026-12-24), for the plays of these songs' records, or of every record at the
    import. A pair matched by a looser time settles nothing. Says the artists whose plays changed."""
    return [row["artist_key"] for row in connection.execute(
        f"""with settled as (
              update integration.lastfm_plays plays
              set track_id = records.track_id, evidence = 'foobar'
              from integration.foobar_records records
              join integration.foobar_plays seen on seen.record_id = records.id
              where records.account_id = %s and records.track_id is not null
                {"" if track_ids is None else "and records.track_id = any(%s)"}
                and seen.lastfm_name_id is not null and not seen.uncertain and not seen.written_back
                and plays.account_id = records.account_id and plays.played_at = seen.lastfm_played_at
                and plays.name_id = seen.lastfm_name_id
                and plays.track_id is null and plays.evidence = 'ambiguous'
              returning plays.name_id)
            select distinct names.artist_key
            from settled join integration.lastfm_play_names names on names.id = settled.name_id""",
        (account_id,) if track_ids is None else (account_id, list(track_ids)))]


def unsettle_lastfm_plays(connection: Any, account_id: int) -> list[str]:
    """Hands the plays a foobar2000 play settled back to the Last.fm matcher, when the import is removed. Says
    their artists, whose plays are then matched again."""
    return [row["artist_key"] for row in connection.execute(
        """with returned as (
             update integration.lastfm_plays set track_id = null, evidence = null
             where account_id = %s and evidence = 'foobar'
             returning name_id)
           select distinct names.artist_key
           from returned join integration.lastfm_play_names names on names.id = returned.name_id""",
        (account_id,))]


def listens_of_tracks(connection: Any, account_id: int, track_ids: Sequence[int]) -> list[dict[str, Any]]:
    """Album Haven's own listens of these songs that count as plays."""
    return connection.execute(
        """select id, track_id, extract(epoch from played_at)::bigint as played_at
           from integration.listen_history
           where track_id = any(%s) and account_id = %s and scrobble_status = 'scrobbled'""",
        (list(track_ids), account_id)).fetchall()


def lastfm_counted(connection: Any, account_id: int) -> tuple[Any, Any]:
    """Until when the account's Last.fm history is counted in its songs' plays, and when every play of it was last
    matched; None each without that."""
    row = connection.execute(
        "select plays_counted_at, matched_at from integration.lastfm_import_state where account_id = %s",
        (account_id,)).fetchone()
    return (row["plays_counted_at"], row["matched_at"]) if row else (None, None)


def tracks_of_artists_heard_since(connection: Any, account_id: int, since: int) -> list[int]:
    """The foobar2000 songs of the artists Last.fm heard after that second: the artists whose plays a Last.fm
    update matches again (read by the account's newest plays)."""
    return [row["track_id"] for row in connection.execute(
        """select distinct records.track_id
           from integration.lastfm_plays plays
           join integration.lastfm_play_names names on names.id = plays.name_id
           join integration.lastfm_artist_links links
             on links.account_id = plays.account_id and links.artist_key = names.artist_key
           join library.local_tracks tracks on tracks.artist_id = links.artist_id
           join integration.foobar_records records
             on records.track_id = tracks.id and records.account_id = plays.account_id
           where plays.account_id = %s and plays.played_at > %s""", (account_id, since))]


def track_plays(connection: Any, account_id: int, track_ids: Sequence[int]) -> dict[int, tuple[int, ...]]:
    """What these songs' rows hold now, in the order `replace_track_plays` takes them."""
    return {row["track_id"]: (row["foobar_plays"], row["undated"], row["only_foobar"], row["shared"],
                              row["uncertain"]) for row in connection.execute(
        """select track_id, foobar_plays, undated, only_foobar, shared, uncertain
           from integration.foobar_track_plays where account_id = %s and track_id = any(%s)""",
        (account_id, list(track_ids)))}


def write_pairs(connection: Any, pairs: Iterable[tuple[int, int, int | None, int | None, int | None, bool]]) -> None:
    """Sets what each exact play is the same as: (record id, stored second, Last.fm second, Last.fm name id,
    listen id, uncertain)."""
    columns = [list(column) for column in zip(*pairs)] or [[], [], [], [], [], []]
    connection.execute(
        """update integration.foobar_plays plays
           set lastfm_played_at = sent.lastfm_played_at, lastfm_name_id = sent.lastfm_name_id,
               listen_id = case when plays.written_back then plays.listen_id else sent.listen_id end,
               uncertain = sent.uncertain
           from unnest(%s::bigint[], %s::bigint[], %s::bigint[], %s::bigint[], %s::bigint[], %s::boolean[])
             as sent(record_id, stored_at, lastfm_played_at, lastfm_name_id, listen_id, uncertain)
           where plays.record_id = sent.record_id and plays.stored_at = sent.stored_at
             and (plays.lastfm_played_at, plays.lastfm_name_id, plays.listen_id, plays.uncertain)
               is distinct from (sent.lastfm_played_at, sent.lastfm_name_id,
                                 case when plays.written_back then plays.listen_id else sent.listen_id end,
                                 sent.uncertain)""", columns)


def replace_track_plays(connection: Any, account_id: int, track_ids: Sequence[int] | None,
                        rows: Iterable[tuple[int, int, int, int, int, int]]) -> None:
    """Stores songs' foobar2000 plays in place of what those songs had (or, without `track_ids`, every song's):
    (track id, foobar plays, undated, only foobar, shared, uncertain)."""
    if track_ids is None:
        connection.execute("delete from integration.foobar_track_plays where account_id = %s", (account_id,))
    else:
        connection.execute(
            "delete from integration.foobar_track_plays where account_id = %s and track_id = any(%s)",
            (account_id, list(track_ids)))
    columns = [list(column) for column in zip(*rows)] or [[], [], [], [], [], []]
    connection.execute(
        """insert into integration.foobar_track_plays
             (account_id, track_id, foobar_plays, undated, only_foobar, shared, uncertain)
           select %s, * from unnest(%s::bigint[], %s::int[], %s::int[], %s::int[], %s::int[], %s::int[])
           on conflict (account_id, track_id) do nothing""", (account_id, *columns))


def read_track_numbers(connection: Any, account_id: int, library_id: int, track_refs: Sequence[str],
                       ) -> tuple[dict[str, dict[str, object]], dict[str, dict[str, object]]]:
    """These songs' foobar2000 plays, and where foobar2000's rating or love says something else than the song
    shows here, each by file path (one read by the songs' keys; the value the track queries carry)."""
    plays: dict[str, dict[str, object]] = {}
    taste: dict[str, dict[str, object]] = {}
    for row in connection.execute(
            f"""select files.private_path, {track_numbers_sql("tracks.id", "%s::bigint", "files.private_path")} as numbers
                from library.local_track_files files
                join library.local_tracks tracks on tracks.id = files.track_id and tracks.library_id = %s
                where files.private_path = any(%s)""",
            (account_id, library_id, list(track_refs))):
        counted, differs = plays_and_taste(row["numbers"])
        if counted:
            plays[row["private_path"]] = counted
        if differs:
            taste[row["private_path"]] = differs
    return plays, taste


def summary(connection: Any, account_id: int, record_ids: Sequence[int] | None = None) -> dict[str, int]:
    """What the source holds and how it was matched, for the preview: of everything on the first read, of the
    changed records after that. A song that could be several of the library's is in the library."""
    only = (account_id,) if record_ids is None else (account_id, list(record_ids))
    records = connection.execute(
        f"""select count(*) filter (where track_id is null and not missing_by_file or first_of_song) as songs,
                   count(*) filter (where first_of_song or ambiguous) as matched,
                   count(*) filter (where rating is not null) as rated
            from (select track_id, rating, track_id is null and evidence is not distinct from 'ambiguous' as ambiguous,
                         track_id is null and evidence is not distinct from '{MISSING_BY_FILE}' as missing_by_file,
                         track_id is not null and not exists (
                    select 1 from integration.foobar_records earlier
                    where earlier.track_id = records.track_id and earlier.account_id = records.account_id
                      and earlier.id < records.id) as first_of_song
                  from integration.foobar_records records
                  where account_id = %s {"" if record_ids is None else "and id = any(%s)"}) counted""", only).fetchone()
    plays = connection.execute(
        f"""select count(*) filter (where played_at <> stored_at) as corrected
            from integration.foobar_plays
            where account_id = %s and not written_back
              {"" if record_ids is None else "and record_id = any(%s)"}""", only).fetchone()
    return {**records, **plays}
