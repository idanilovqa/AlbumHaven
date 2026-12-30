"""Copies what album research was answered to another database of the same library, so nothing is asked and paid for twice.

    python scripts/move_album_research.py export <new file>
    python scripts/move_album_research.py import <file>

Both work on the database of ALBUM_HAVEN_APP_DATABASE_URL. The file holds the answers about albums, artists and tags,
the web pages with their track lists and verdicts, the track lists read from a page's text, the facts, the genres found
for albums without one, what was searched and opened, which sites helped and what the calls cost, by album and artist
key; it names albums, so delete it once it is imported. Nothing in it is a tag correction: the other database compares
the pages with its own files by its own rules. Only what the library owner chose is imported as a choice. An album is imported only where the very same question would be asked again: one whose files, title or decision changed is left for
research to ask about; one that is not there is skipped. What the other database was answered itself stays. Every row is
written by its own key, so it can be run again; it says how far it is as it goes, and prints counts only.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from music_app.services.album_research_postgres import _FORGET_FACTS_SQL, _ITS_OWN, _FORGET_TOLD_SQL, _QUEUE_ARTIST_SQL, _RAISE_FLAGS_SQL, _SUBJECT, AlbumResearchPostgresRepository  # noqa: E402
from music_app.services.library_watch_recovery_postgres import _BOOTSTRAP_LIBRARY_SQL  # noqa: E402
from music_app.services.postgres_connections import pooled_connection  # noqa: E402

# 3 has the searches and the pages tried; 4 the albums that have only their owner's pages, and the chosen tag source;
# 5 the track lists read from a page's text, the genres asked about, the sites and the costs.
FORMAT = 5
_READ = (3, 4, 5)
_PROGRESS_EVERY = 200
_ANSWER_COLUMNS = """evidence_signature, second_opinion_due, asked_state, asked_release_mbid, asked_release_group_mbid, verdict,
    reason, check_note, sources, replacements, proposed_release_mbid, proposed_release_title, provider, model, answered_at,
    round, rounds, tried, searched, about, lacks_lengths, later_looked_at, evidence"""
_PAGE_COLUMNS = """url, site, title, artist, release_year, label, lineup, tracks, proves_album, observed_at, names_tracks, match_kind,
    difference, match_note, cuts, file_count, rejected_at, origin, lacks_lengths, from_search, titles_cleaned, file_pairs, decided_by, pairs_wait,
    artists_own, added_by, added_at, catalogue_number, chosen_at"""
_FACT_COLUMNS = """subject_kind, disc_number, track_number, field, value, role, url, site, page_title, read_at, confidence,
    provider, model, musicbrainz_has_at, basis, told_by_album_key, written"""
_STEP_COLUMNS = "asked_at, round, provider, query, links, url, opened"
_OWN = "library_id = %(library_id)s and album_key is not distinct from %(album_key)s and local_artist_id is not distinct from %(local_artist_id)s"
_SUBJECTS_SQL = """
    select distinct answers.subject_kind, answers.album_key, answers.local_artist_id, artists.artist_key
    from library.research_answers answers
    left join library.local_artists artists on artists.library_id = answers.library_id and artists.id = answers.local_artist_id
    where answers.library_id = %(library_id)s
    union
    -- An album nobody was asked about, with a page its owner added or a tag source its owner chose.
    select 'album', pages.album_key, null, null from library.web_release_pages pages
    where pages.library_id = %(library_id)s and (pages.added_by is not null or pages.chosen_at is not null)
    union
    select 'album', chosen.album_key, null, null from library.album_tag_sources chosen where chosen.library_id = %(library_id)s
    union
    -- Or with what was paid for outside an answer: a track list read from a page's text, a question about its genre.
    select 'album', copies.album_key, null, null from library.album_page_copies copies where copies.library_id = %(library_id)s
    union
    select 'album', gaps.album_key, null, null from library.genre_gaps gaps
    where gaps.library_id = %(library_id)s and gaps.asked_at is not null
    order by 1, 2, 4
"""
_STORED_SQL = f"""
    select (select coalesce(jsonb_agg(to_jsonb(answers) order by answers.id), '[]') from library.research_answers answers
            where {_OWN}) as answers,
           (select coalesce(jsonb_agg(to_jsonb(pages) || jsonb_build_object('file_pairs', (
                      -- A file is another row in each database: its key names it in both.
                      select jsonb_agg(pair || jsonb_build_object('track_key', tracks.track_key))
                      from jsonb_array_elements(pages.file_pairs) pair
                      join library.local_tracks tracks on tracks.id = (pair ->> 'local_track_id')::bigint)) order by pages.id), '[]')
            from library.web_release_pages pages
            where library_id = %(library_id)s and album_key = %(album_key)s) as pages,
           (select coalesce(jsonb_agg(to_jsonb(facts) order by facts.id), '[]') from library.web_facts facts
            -- What an album's answer told of its artist goes with the album.
            where {_OWN} and told_by_album_key is null
               or library_id = %(library_id)s and told_by_album_key = %(album_key)s) as facts,
           (select coalesce(jsonb_agg(to_jsonb(steps) order by steps.id), '[]') from library.research_steps steps
            where library_id = %(library_id)s and album_key = %(album_key)s) as steps,
           exists (select 1 from library.musicbrainz_contribution_flags
                   where {_OWN} and source = 'automatic' and reason = 'missing_from_musicbrainz') as missing,
           (select jsonb_build_object('source', chosen.source, 'reference', chosen.reference, 'chosen_at', chosen.chosen_at)
            from library.album_tag_sources chosen
            where chosen.library_id = %(library_id)s and chosen.album_key = %(album_key)s) as tag_source,
           (select coalesce(jsonb_agg(jsonb_build_object('url', copies.url, 'page_hash', copies.page_hash, 'answer', copies.answer,
                                                         'model', copies.model, 'asked_at', copies.asked_at) order by copies.url), '[]')
            from library.album_page_copies copies
            where copies.library_id = %(library_id)s and copies.album_key = %(album_key)s) as copies,
           (select jsonb_build_object('lacks', gaps.lacks, 'asked_at', gaps.asked_at) from library.genre_gaps gaps
            where gaps.library_id = %(library_id)s and gaps.album_key = %(album_key)s and gaps.asked_at is not null) as genre_asked
"""
# What each site was seen to do. How many albums a site confirmed is counted again from the pages as they are imported.
_SITES_SQL = """
    select host, link_count, first_seen_at, last_seen_at, searched_in_vain, refused_count, refused_at
    from integration.music_sites order by host
"""
_INSERT_SITES_SQL = """
    insert into integration.music_sites as sites (host, link_count, first_seen_at, last_seen_at, searched_in_vain, refused_count, refused_at)
    select host, link_count, first_seen_at, last_seen_at, searched_in_vain, refused_count, refused_at
    from jsonb_to_recordset(%(rows)s::jsonb) as moved(host text, link_count integer, first_seen_at timestamptz, last_seen_at timestamptz,
                                                      searched_in_vain integer, refused_count integer, refused_at timestamptz)
    -- The larger count of the two: importing the same file again adds nothing.
    on conflict (host) do update set link_count = greatest(sites.link_count, excluded.link_count),
      first_seen_at = least(sites.first_seen_at, excluded.first_seen_at), last_seen_at = greatest(sites.last_seen_at, excluded.last_seen_at),
      searched_in_vain = greatest(sites.searched_in_vain, excluded.searched_in_vain),
      refused_count = greatest(sites.refused_count, excluded.refused_count), refused_at = coalesce(sites.refused_at, excluded.refused_at)
"""
# What the calls cost, for the record: by provider, month, task and model. It is not added to the other database's own
# ledger, whose caps count what that database itself asked.
_COSTS_SQL = """
    select provider, to_char(month, 'YYYY-MM') as month, task, model, count(*) as calls, sum(cost_usd)::text as cost_usd
    from ops.research_calls where state = 'settled' group by 1, 2, 3, 4 order by 1, 2, 3, 4
"""
_INSERT_COPIES_SQL = """
    insert into library.album_page_copies (library_id, album_key, url, page_hash, answer, model, asked_at)
    select %(library_id)s, %(album_key)s, url, page_hash, answer, model, asked_at
    from jsonb_to_recordset(%(rows)s::jsonb) as moved(url text, page_hash text, answer jsonb, model text, asked_at timestamptz)
    on conflict do nothing
"""
# Asked once, in whichever database: the earlier asking stands.
_INSERT_GENRE_ASKED_SQL = """
    insert into library.genre_gaps as gaps (library_id, album_key, lacks, asked_at)
    values (%(library_id)s, %(album_key)s, %(lacks)s::text[], %(asked_at)s)
    on conflict (library_id, album_key) do update set asked_at = coalesce(gaps.asked_at, excluded.asked_at)
"""
# It was paid for there: here it is no album nobody asked about, whether its answer still fits or not (0526).
_ASKED_SQL = """
    with tracks as (
      insert into library.research_asked_tracks as asked (track_id, album_asked_at)
      select tracks.id, %(asked_at)s from library.local_albums albums join library.local_tracks tracks on tracks.album_id = albums.id
      where albums.library_id = %(library_id)s and albums.album_key = %(album_key)s
      on conflict (track_id) do update set album_asked_at = coalesce(asked.album_asked_at, excluded.album_asked_at)
    )
    insert into library.album_research_states as states (library_id, album_key, state) values (%(library_id)s, %(album_key)s, 'changed')
    on conflict (library_id, album_key) do update set state = 'changed' where states.state = 'waiting'
"""
_TAGS_SQL = """
    select tag_normalized as tag, tag_class as class, genre_name as genre, reason, source_url as url, provider, model,
           answered_at
    from integration.tag_research_answers order by tag_normalized
"""
_KNOWN_TAGS_SQL = """
    select classes.tag_normalized from integration.musicbrainz_tag_classes classes
    where classes.tag_normalized = any(%(tags)s::text[])
      and not exists (select 1 from integration.tag_research_answers answers where answers.tag_normalized = classes.tag_normalized)
"""


def _insert(table: str, columns: str, *own: str) -> str:
    """``rows`` as the other database had them, under this one's own ids."""
    return f"""insert into library.{table} ({', '.join(own)}, {columns})
        select {', '.join(f'%({name})s' for name in own)}, {columns}
        from jsonb_populate_recordset(null::library.{table}, %(rows)s::jsonb) on conflict do nothing"""


_INSERT_ANSWER = _insert("research_answers", _ANSWER_COLUMNS, "library_id", "subject_kind", "album_key", "local_artist_id")
_INSERT_PAGES = _insert("web_release_pages", _PAGE_COLUMNS, "library_id", "album_key")
# A page already here is refused too, unless this library's owner chose it.
_REFUSE_PAGES_SQL = """
    update library.web_release_pages pages set rejected_at = refused.rejected_at
    from jsonb_to_recordset(%(rows)s::jsonb) as refused(url text, rejected_at timestamptz)
    where pages.library_id = %(library_id)s and pages.album_key = %(album_key)s and pages.url = refused.url
      and pages.rejected_at is null and pages.chosen_at is null
"""
# Those of a question already here came with an earlier import.
_INSERT_STEPS = f"""
    insert into library.research_steps (library_id, album_key, {_STEP_COLUMNS})
    select %(library_id)s, %(album_key)s, {_STEP_COLUMNS} from jsonb_populate_recordset(null::library.research_steps, %(rows)s::jsonb) moved
    where not exists (select 1 from library.research_steps steps where steps.library_id = %(library_id)s
                      and steps.album_key = %(album_key)s and steps.asked_at = moved.asked_at)
    order by moved.id
"""
_INSERT_FACTS = _insert("web_facts", _FACT_COLUMNS, "library_id", "album_key", "local_artist_id")
# The choice this library's owner already made here stays; who chose it in the other database is nobody here.
_INSERT_TAG_SOURCE_SQL = """
    insert into library.album_tag_sources (library_id, album_key, source, reference, chosen_at)
    values (%(library_id)s, %(album_key)s, %(source)s, %(reference)s, %(chosen_at)s) on conflict do nothing
"""


def _library_id(connection) -> int:
    row = connection.execute(_BOOTSTRAP_LIBRARY_SQL + "select library_id from bootstrap_library").fetchone()
    if row is None:
        raise SystemExit("This database has no local library.")
    return row["library_id"]


def _plain(row) -> dict[str, object]:
    return {name: value.isoformat() if isinstance(value, datetime) else value for name, value in dict(row).items()}


def _progress(done: int, total: int | None, say) -> None:
    if done % _PROGRESS_EVERY == 0 or done == total:
        say(f"{done} of {total}" if total else str(done))


def _to_stderr(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def export_research(connection, write, progress=_to_stderr) -> Counter:
    counts: Counter = Counter()
    with connection.transaction():
        connection.execute("set transaction isolation level repeatable read, read only")
        library_id = _library_id(connection)
        subjects = connection.execute(_SUBJECTS_SQL, {"library_id": library_id}).fetchall()
        write({"album_research": FORMAT, "subjects": len(subjects)})
        for done, subject in enumerate(subjects, 1):
            stored = connection.execute(_STORED_SQL, {**subject, "library_id": library_id}).fetchone()
            write({"kind": subject["subject_kind"], "key": subject["album_key"] or subject["artist_key"], **stored})
            counts[f"{subject['subject_kind']}s"] += 1
            counts.update({name: len(stored[name]) for name in ("answers", "pages", "facts", "steps", "copies")})
            counts["genre questions"] += bool(stored["genre_asked"])
            _progress(done, len(subjects), progress)
        sites = [_plain(row) for row in connection.execute(_SITES_SQL).fetchall()]
        write({"kind": "sites", "sites": sites})
        costs = [dict(row) for row in connection.execute(_COSTS_SQL).fetchall()]
        write({"kind": "costs", "costs": costs})
        counts.update({"sites": len(sites), "paid calls": sum(int(row["calls"]) for row in costs)})
        tags = [{**row, "answered_at": row["answered_at"].isoformat()} for row in connection.execute(_TAGS_SQL).fetchall()]
        write({"kind": "tags", "answers": tags})
        counts["tags"] = len(tags)
    return counts


def import_research(repository: AlbumResearchPostgresRepository, connection, lines, progress=_to_stderr) -> Counter:
    lines = iter(lines)
    head = json.loads(next(lines, "null"))
    if not isinstance(head, dict) or head.get("album_research") not in _READ:
        raise SystemExit("This is not a file this program exported.")
    library_id = _library_id(connection)
    counts: Counter = Counter()
    done = 0
    for line in lines:
        stored = json.loads(line)
        if stored["kind"] == "sites":
            connection.execute(_INSERT_SITES_SQL, {"rows": json.dumps(stored["sites"])})
            connection.commit()
            counts["sites"] += len(stored["sites"])
            continue
        if stored["kind"] == "costs":
            # For the record alone: this database's ledger counts what it asked itself.
            counts["paid calls in the other database"] += sum(int(row["calls"]) for row in stored["costs"])
            continue
        if stored["kind"] != "tags":
            done += 1
            _progress(done, head.get("subjects"), progress)
        for row in (*stored.get("answers", ()), *stored.get("pages", ())):
            row.update({name: row.get(name) or False for name in ("lacks_lengths", "from_search", "titles_cleaned", "pairs_wait", "artists_own")})  # Exported before 0509, 0510, 0512 or 0513.
        if stored["kind"] == "tags":
            counts["tags imported"] += _import_tags(repository, connection, stored["answers"])
        else:
            counts[f"{stored['kind']}s {_import_subject(repository, connection, library_id, stored)}"] += 1
        connection.commit()  # One album at a time: an import that stops keeps what it did.
    return counts


def _import_subject(repository, connection, library_id: int, stored: dict[str, object]) -> str:
    kind, key = stored["kind"], stored["key"]
    own = {"library_id": library_id, "subject_kind": kind, "album_key": key if kind == "album" else None, "local_artist_id": None}
    if kind == "artist":
        row = connection.execute("select id from library.local_artists where library_id = %(library_id)s and artist_key = %(key)s",
                                 {"library_id": library_id, "key": key}).fetchone()
        own["local_artist_id"] = row["id"] if row else None
        present = repository.queued_artist(library_id, row["id"]) if row else None
    else:
        present = repository.album(library_id, key)
    if present is None:
        return "not there"
    if kind == "album":
        _import_owners_part(connection, own, stored)
        _import_paid_part(connection, own, stored, present)
        connection.commit()
        present = repository.album(library_id, key)
    if refused := [page for page in stored["pages"] if page["rejected_at"]]:
        # What the library owner refused is part of the question, and holds whatever else is imported.
        params = {**own, "rows": json.dumps(refused)}
        connection.execute(_INSERT_PAGES, params)
        connection.execute(_REFUSE_PAGES_SQL, params)
        connection.execute("select library.requeue_album_research(%(library_id)s, %(album_key)s)", own)
        connection.commit()
        present = repository.album(library_id, key)
    if not present["priority"]:
        return "with nothing left to ask"
    answer = next((item for item in stored["answers"] if item["evidence_signature"] == present["signature"]), None)
    if answer is None:
        return "changed"
    subject = _SUBJECT[kind]
    with connection.transaction():
        if connection.execute(f"select 1 from library.research_answers where {subject} and evidence_signature = %(signature)s",
                              {**own, "signature": present["signature"]}).fetchone():
            return "already answered"
        connection.execute(f"update library.research_answers set is_current = false where {subject} and is_current", own)
        connection.execute(_INSERT_ANSWER, {**own, "rows": json.dumps([answer])})
        if kind == "album":
            connection.execute(_INSERT_STEPS, {**own, "rows": json.dumps(stored["steps"])})
        # The pages and facts are those of the latest answer.
        if answer["is_current"]:
            connection.execute(_FORGET_FACTS_SQL.format(subject=_ITS_OWN[kind]), own)
            told = [fact for fact in stored["facts"] if fact.get("told_by_album_key")]
            connection.execute(_INSERT_FACTS, {**own, "rows": json.dumps([fact for fact in stored["facts"] if fact not in told])})
            if kind == "album":
                connection.execute(_FORGET_TOLD_SQL, own)
                if told and present["artist_id"]:
                    of_artist = {**own, "album_key": None, "local_artist_id": present["artist_id"], "rows": json.dumps(told)}
                    connection.execute(_INSERT_FACTS, of_artist)
                    connection.execute(_QUEUE_ARTIST_SQL, of_artist)
                connection.execute("delete from library.web_release_pages where library_id = %(library_id)s"
                                   " and album_key = %(album_key)s and rejected_at is null and added_by is null", own)
                connection.execute(_INSERT_PAGES, {**own, "rows": json.dumps(_with_own_files(connection, own, stored["pages"]))})
            if stored["missing"]:
                connection.execute(_RAISE_FLAGS_SQL, {**own, "raised": ["missing_from_musicbrainz"]})
    return "imported"


def _import_owners_part(connection, own: dict[str, object], stored: dict[str, object]) -> None:
    """What the library owner did for the album stays whatever was asked or answered since: the pages they added with the facts
    they pasted, and the source they chose for its tags."""
    pages = [page for page in stored["pages"] if (page.get("added_by") or page.get("chosen_at")) and not page["rejected_at"]]
    if pages:
        connection.execute(_INSERT_PAGES, {**own, "rows": json.dumps(_with_own_files(connection, own, pages))})
    if facts := [fact for fact in stored["facts"] if fact.get("provider") == "owner"]:
        connection.execute(_INSERT_FACTS, {**own, "rows": json.dumps(facts)})
    if stored.get("tag_source"):
        connection.execute(_INSERT_TAG_SOURCE_SQL, {**own, **stored["tag_source"]})


def _import_paid_part(connection, own: dict[str, object], stored: dict[str, object], present: dict[str, object]) -> None:
    """What was paid for beside an answer holds for the album whatever is asked of it since: the track lists read from the text
    of its pages, by page, and that it or its genre was asked about, with the genres that were found."""
    if asked_at := max((answer["answered_at"] for answer in stored["answers"] if answer["provider"] != "app"), default=None):
        connection.execute(_ASKED_SQL, {**own, "asked_at": asked_at})
    if stored.get("copies"):
        connection.execute(_INSERT_COPIES_SQL, {**own, "rows": json.dumps(stored["copies"])})
    if asked := stored.get("genre_asked"):
        genres = [fact for fact in stored["facts"] if fact["field"] == "genre"]
        connection.execute(_INSERT_FACTS, {**own, "rows": json.dumps([fact for fact in genres if not fact.get("told_by_album_key")])})
        if (told := [fact for fact in genres if fact.get("told_by_album_key")]) and present["artist_id"]:
            connection.execute(_INSERT_FACTS, {**own, "album_key": None, "local_artist_id": present["artist_id"], "rows": json.dumps(told)})
        connection.execute(_INSERT_GENRE_ASKED_SQL, {**own, **asked})


def _with_own_files(connection, own: dict[str, object], pages: list[dict[str, object]]) -> list[dict[str, object]]:
    """The pages with the files their pairs name as this database has them; a page whose files are not all here says nothing
    about them."""
    keys = sorted({pair["track_key"] for page in pages for pair in page.get("file_pairs") or []})
    ids = {row["track_key"]: row["id"] for row in connection.execute(
        "select tracks.id, tracks.track_key from library.local_tracks tracks join library.local_albums albums on albums.id = tracks.album_id"
        " where albums.library_id = %(library_id)s and albums.album_key = %(album_key)s and tracks.track_key = any(%(keys)s::text[])",
        {**own, "keys": keys}).fetchall()} if keys else {}
    moved = []
    for page in pages:
        pairs = page.get("file_pairs") if page.get("decided_by") else None
        if pairs is None or any(pair["track_key"] not in ids for pair in pairs):
            moved.append({**page, "file_pairs": None, "decided_by": None})
        else:
            moved.append({**page, "file_pairs": [{"local_track_id": ids[pair["track_key"]], **{name: pair[name] for name in ("disc", "number", "artist")}}
                                                 for pair in pairs]})
    return moved


def _import_tags(repository, connection, answers: list[dict[str, object]]) -> int:
    known = {row["tag_normalized"] for row in connection.execute(
        _KNOWN_TAGS_SQL, {"tags": [answer["tag"] for answer in answers]}).fetchall()}
    together: dict[tuple[str, str, str], list[dict[str, object]]] = {}
    for answer in answers:
        if answer["tag"] in known:
            together.setdefault((answer["provider"], answer["model"], answer["answered_at"]), []).append(answer)
    for (provider, model, answered_at), tags in together.items():
        repository.save_tags(None, tags, provider=provider, model=model, now=datetime.fromisoformat(answered_at))
    return len(known)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=("export", "import"))
    parser.add_argument("file", type=Path)
    arguments = parser.parse_args()
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": os.environ.get("ALBUM_HAVEN_APP_DATABASE_URL", "")}
    repository = AlbumResearchPostgresRepository(config)
    with pooled_connection(config["ALBUM_HAVEN_APP_DATABASE_URL"], workload="background") as connection:
        # Never over an earlier export.
        with arguments.file.open("x" if arguments.action == "export" else "r", encoding="utf-8") as file:
            counts = export_research(connection, lambda row: file.write(json.dumps(row) + "\n")) \
                if arguments.action == "export" else import_research(repository, connection, file)
    for name, count in counts.items():
        print(f"{name}: {count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
