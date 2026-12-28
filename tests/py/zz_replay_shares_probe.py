"""Measurement of a throwaway branch: where a journal replay batch of 250 albums spends its time, by statement.

Run by test_zz_replay_shares.py in each tree, on a fresh copy of the full synthetic library, after the statement the
cold-start target's second test seeds with (30,000 owner exceptions, no new statistics)."""
import json, logging, os, sys, time, traceback
from collections import defaultdict
import psycopg
from psycopg.rows import dict_row
from tests.e2e.support import isolatedPostgres

TREE, ROUND, LAST = os.environ["ZZ_TREE"], int(os.environ["ZZ_ROUND"]), os.environ["ZZ_LAST"] == "1"
SETUP, RUNTIME = os.environ["ZZ_SETUP_URL"], os.environ["ZZ_RUNTIME_URL"]
OUT, SHAPE, ONLY_DIGEST = os.environ["ZZ_OUT"], os.environ["ZZ_SHAPE"], os.environ["ZZ_ONLY_DIGEST"] == "1"
spent, calls, explained, mode = defaultdict(float), defaultdict(int), {}, {"on": False, "explain": False}


def where():
    frame = sys._getframe(2)
    while frame and "music_app" not in frame.f_code.co_filename.replace("\\", "/"):
        frame = frame.f_back
    return f"{os.path.basename(frame.f_code.co_filename)}:{frame.f_lineno} {frame.f_code.co_name}" if frame else "?"


def walk(node, out, depth=0):
    ms = node["Actual Total Time"] * node["Actual Loops"]
    if ms > 15:
        name = node.get("Relation Name") or node.get("CTE Name") or node.get("Index Name") or ""
        label = node.get("Subplan Name") or ""
        out.append(f"{'  ' * depth}{node['Node Type']} {name} [{label}] {ms:.0f} ms rows {node['Actual Rows']} x {node['Actual Loops']} buffers {node.get('Shared Hit Blocks', 0) + node.get('Shared Read Blocks', 0)}")
    for child in node.get("Plans", []):
        walk(child, out, depth + 1)


class Timed(psycopg.Cursor):
    def execute(self, query, params=None, **options):
        if not mode["on"]:
            return super().execute(query, params, **options)
        name = where()
        text = query if isinstance(query, str) else str(query)
        if mode["explain"] and name not in explained and text.lstrip()[:6].lower() in ("select", "with d", "with p", "insert", "update", "delete", "with f", "with m", "with c") or (
                mode["explain"] and name not in explained and text.lstrip()[:5].lower() == "with "):
            explained[name] = None
            with psycopg.Connection.cursor(self.connection, row_factory=dict_row) as side:
                mode["on"] = False
                try:
                    side.execute("savepoint zz")
                    plan = side.execute("explain (analyze, buffers, format json) " + text, params).fetchone()["QUERY PLAN"][0]
                    side.execute("rollback to savepoint zz")
                    if plan["Execution Time"] + plan["Planning Time"] > 25:
                        lines = [f"planning {plan['Planning Time']:.0f} execution {plan['Execution Time']:.0f}"]
                        lines += [f"trigger {t['Trigger Name']} {t['Time']:.0f} ms x {t['Calls']}" for t in plan.get("Triggers", []) if t["Time"] > 5]
                        walk(plan["Plan"], lines)
                        explained[name] = lines
                except psycopg.Error as error:
                    side.execute("rollback to savepoint zz")
                    explained[name] = [type(error).__name__]
                finally:
                    mode["on"] = True
        started = time.perf_counter()
        try:
            return super().execute(query, params, **options)
        finally:
            spent[name] += time.perf_counter() - started
            calls[name] += 1


def connect(url):
    return psycopg.connect(url, row_factory=dict_row, cursor_factory=Timed)


def digests(db):
    """One hash of the rows of each library table and one of each column's values, without the columns that hold a time."""
    found = {}
    for row in db.execute("""select columns.table_name as name, coalesce(array_agg(columns.column_name::text) filter (
            where columns.data_type like 'timestamp%%'), '{}') as times
        from information_schema.columns columns join information_schema.tables tables using (table_schema, table_name)
        where table_schema = 'library' and tables.table_type = 'BASE TABLE' group by 1 order by 1""").fetchall():
        found[row["name"]] = db.execute(f"""select count(*) || ' ' || coalesce(md5(string_agg(hash, '' order by hash)), '') as digest
            from (select md5((to_jsonb(rows) - %s::text[])::text) as hash from library."{row['name']}" rows) hashed""", (row["times"],)).fetchone()["digest"]
        found[row["name"] + ".*"] = {part["key"]: part["digest"] for part in db.execute(f"""select key, count(*) || ' ' || md5(string_agg(md5(value::text), '' order by md5(value::text))) as digest
            from library."{row['name']}" rows cross join lateral jsonb_each(to_jsonb(rows) - %s::text[]) held group by key""", (row["times"],)).fetchall()}
    return found


def links_and_classes(db):
    return db.execute("""select (select md5(string_agg(id || ' ' || coalesce(metadata ->> 'incomplete_copy_of', ''), ',' order by id)) from library.local_albums) as links,
        (select count(*) from library.local_albums where metadata ? 'incomplete_copy_of') as linked,
        (select md5(string_agg(concat_ws(' ', library_root_id, folder_key, file_count, album_count, copy_file_count, is_copy_container), ',' order by library_root_id, folder_key))
         from library.local_folder_copy_classes) as classes""").fetchone()


def one_save(keep, statistics, part):
    """The real write, timed whole: one saved song through the watcher's save."""
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
    adapter = PostgresScanCacheAdapter({"ALBUM_HAVEN_APP_DATABASE_URL": RUNTIME})
    with isolatedPostgres._connect(SETUP) as db:
        db.execute("delete from library.local_relation_dirty_albums")
        if TREE == "cured": db.execute("delete from library.copy_link_marks"); db.execute("delete from library.copy_link_before")
        db.commit()
        library = db.execute("select metadata #>> '{scan_cache,library_root_identity}' as identity from library.libraries order by id limit 1").fetchone()
        root = db.execute("select metadata ->> 'root_id' as id from library.library_roots order by id limit 1").fetchone()["id"]
        paths = [row["path"] for row in db.execute("""select min(files.private_path) as path from library.local_track_files files join library.local_tracks tracks on tracks.id = files.track_id
            where tracks.album_id is not null and files.scan_cache_stale is false group by tracks.album_id order by tracks.album_id limit 60 offset %s""", (part * 60,)).fetchall()]
    entries = adapter.load_file_entries(set(paths))
    for n, path in enumerate(sorted(entries)):
        entry = dict(entries[path])
        what = "title changed" if n % 2 else "nothing a copy is found by changed"
        entry["title" if n % 2 else "size"] = f"{entry.get('title')} again" if n % 2 else int(entry.get("size") or 0) + 1
        began = time.perf_counter()
        adapter.persist_targeted_inventory_mutation(root_id=root, active_file_entries={path: entry})
        if n > 9: keep(f"one saved song, {what}, {statistics}", time.perf_counter() - began)
    return adapter, library


def saves(keep, say):
    """One saved song, a rescan that finds nothing changed, and a first scan."""
    adapter, library = one_save(keep, "new statistics", 1)
    files, last_scan = adapter.load_snapshot_strict(library["identity"])[:2]
    for number in range(3):
        began = time.perf_counter()
        adapter.save_snapshot(files, library["identity"], last_scan)
        # The first writes what the loaded library lacks.
        keep("a rescan without changes" if number else "the first rescan", time.perf_counter() - began)
    say(f"rescans of {len(files)} files, last {time.perf_counter() - began:.1f} s")
    with isolatedPostgres._connect(SETUP) as db:
        for what, statement in (("one song's title", "update library.local_tracks set title = title || ' x' where id = (select min(id) from library.local_tracks)"),
                                ("every song seen again, unchanged", "update library.local_tracks set last_seen_at = now()"),
                                ("every file seen again, unchanged", "update library.local_track_files set last_seen_at = now()")):
            with db.transaction(force_rollback=True):
                plan = db.execute("explain (analyze, format json) " + statement).fetchone()["QUERY PLAN"][0]
            say(f"triggers of {what}: " + ", ".join(f"{t['Trigger Name']} {t['Time']:.2f} ms" for t in sorted(plan.get("Triggers", []), key=lambda t: -t["Time"])[:12]))
    try:
        # A first scan of the first 40,000 files into an emptied library.
        with isolatedPostgres._connect(SETUP) as db:
            db.execute("truncate library.local_albums, library.local_tracks, library.local_track_files, library.local_artists cascade")
            db.execute("delete from library.local_relation_dirty_albums")
            if TREE == "cured": db.execute("delete from library.copy_link_marks"); db.execute("delete from library.copy_link_before")
        part = {path: files[path] for path in sorted(files)[:40000]}
        began = time.perf_counter()
        adapter.save_snapshot(part, library["identity"], last_scan)
        keep("a first scan of 40,000 files", time.perf_counter() - began)
        if TREE != "main":
            from music_app.services.copy_folder_links import refresh_all_copy_folders_and_links
            marks = "select count(*) as n from library.copy_link_marks"
            with isolatedPostgres._connect(SETUP) as db:
                albums = db.execute("select count(*) as n from library.local_albums").fetchone()["n"]
                left = db.execute(marks).fetchone()["n"] if TREE == "cured" else None
                if TREE == "cured": say(f"earlier values a first scan leaves: {db.execute('select count(*) as n from library.copy_link_before').fetchone()['n']}")
                began = time.perf_counter()
                refresh_all_copy_folders_and_links(db, db.execute("select id from library.libraries order by id limit 1").fetchone()["id"])
                keep("the one-time pass after it", time.perf_counter() - began)
                say(f"after a first scan of {albums} albums: {left} marks, after the one-time pass {db.execute(marks).fetchone()['n'] if TREE == 'cured' else None}")
    except Exception:
        say("the first scan FAILED\n" + traceback.format_exc()[-1800:])


def test_shares(monkeypatch):
    from music_app.services import scoped_relation_projection as scoped
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": RUNTIME, "SHARED_LIBRARY_BROWSE_ONLY": True}
    out = open(OUT, "a", encoding="utf-8")
    say = lambda text: (print(text, flush=True), out.write(text + "\n"), out.flush())
    held, failed, extra = [], [], defaultdict(float)

    class Keep(logging.Handler):
        def emit(self, record):
            if "journal replay batch" in record.getMessage(): held.append(record.getMessage().split("batch=")[1])
    scoped_log = logging.getLogger(scoped.__name__); scoped_log.addHandler(Keep()); scoped_log.setLevel(logging.INFO)

    def round_(label, albums=None, **how):
        label = f"{SHAPE}: {label}"
        # A part that fails is reported and the others still run.
        try:
            replay(label, albums, **how)
        except Exception:
            mode.update(on=False, explain=False)
            failed.append(label)
            say(f"\n## {TREE} round {ROUND} {label} FAILED\n" + traceback.format_exc()[-1800:])

    def replay(label, albums, *, explain=False, quiet=False, songs=False):
        if songs:
            # Every song of these albums gets another length: what a copy is found by has changed.
            with isolatedPostgres._connect(SETUP) as db:
                db.execute("delete from library.local_relation_dirty_albums")
                db.execute("update library.local_tracks set duration_seconds = coalesce(duration_seconds, 0) + 1 where album_id = any(%s)", (albums,))
        elif albums is not None:
            with isolatedPostgres._connect(SETUP) as db:
                db.execute("delete from library.local_relation_dirty_albums")
                # The app's own marker, as its triggers call it.
                db.execute("""select count(library.mark_relation_album_dirty(library_id, id, null)::text) from library.local_albums
                    where id = any(%s)""", (albums,))
        spent.clear(); calls.clear(); held.clear(); extra.clear(); mode.update(on=True, explain=explain)
        started = time.perf_counter()
        result = scoped.ensure_pending_relation_projection_ready(config, connect=connect)
        total = time.perf_counter() - started; mode.update(on=False, explain=False)
        batches = result["replayed"]["batches"]
        out.write("JSON " + json.dumps({"tree": TREE, "round": ROUND, "label": label, "batches": batches, "ms": total / batches * 1000, "sql": sum(spent.values()) / batches * 1000,
            "held": held[:], "python": {n: v / batches * 1000 for n, v in extra.items()}, "statements": {n: [v / batches * 1000, calls[n] / batches] for n, v in spent.items()}}) + "\n")
        if quiet:
            return
        say(f"\n## {TREE} round {ROUND} {label}: {batches} batches, {total / batches * 1000:.0f} ms a batch, in statements {sum(spent.values()) / batches * 1000:.0f}")
        say("   " + " | ".join(held))
        for name, seconds in sorted(spent.items(), key=lambda item: -item[1])[:14]:
            say(f"{seconds / batches * 1000:8.1f} ms {calls[name] / batches:6.1f} calls  {name}")

    def plans(label, albums):
        explained.clear()
        round_(label, albums, explain=True, songs="songs" in label)
        for name, lines in explained.items():
            if lines: say(f"\n### {TREE} {label} {name}\n" + "\n".join(lines[:90]))

    if hasattr(scoped, "separation_tracks_select"):
        from music_app.services import album_separation_postgres as separation
        store = separation.store_album_separation_parts

        def timed_store(*args, **kwargs):
            started = time.perf_counter()
            try: return store(*args, **kwargs)
            finally: extra["store_album_separation_parts"] += time.perf_counter() - started
        monkeypatch.setattr(separation, "store_album_separation_parts", timed_store)

    with isolatedPostgres._connect(SETUP) as db:
        # seedLooseTracksBuildScale (tests/e2e/helpers/postgresProjectionFixture.js).
        db.execute("""insert into library.exception_overrides (library_id, track_id, track_key, override_payload)
            select t.library_id, t.id, t.track_key, '{"exception_type": "Interview"}'::jsonb from library.local_tracks t
            where not exists (select 1 from library.exception_overrides o where o.library_id = t.library_id and o.track_key = t.track_key)
            order by t.id limit 30000""")
        queued = [row["album_id"] for row in db.execute("select album_id from library.local_relation_dirty_albums where album_id > 0 order by album_id").fetchall()]
        shape = db.execute("""select count(*) as albums, count(distinct artist_id) as artists, (select count(*) from library.local_tracks) as tracks,
            (select max(n) from (select count(*) as n from library.local_albums group by artist_id) a) as largest_artist,
            (select count(*) from (select 1 from library.local_albums group by library.duplicate_identity_text(title) having count(*) > 1) s) as shared_titles,
            (select count(distinct library.duplicate_identity_text(title)) from library.local_tracks) as song_titles from library.local_albums""").fetchone()
        near = db.execute("select count(*) as n from library.local_albums where artist_id in (select artist_id from library.local_albums where id = any(%s))", (queued[:250],)).fetchone()["n"]
    if ROUND == 1: say(f"library {dict(shape)}; {len(queued)} albums queued; the first 250 have artists with {near} albums")
    round_("queued by 30,000 exceptions, statistics from before")
    if ROUND == 1 and TREE != "main" and SHAPE == "one shape":
        with isolatedPostgres._connect(SETUP) as db:
            out.write("DIGEST " + json.dumps(digests(db)) + "\n")
    if ONLY_DIGEST:
        return
    kept = lambda label, seconds: (out.write("JSON " + json.dumps({"tree": TREE, "round": ROUND, "label": label, "ms": seconds * 1000, "statements": {}, "python": {}}) + "\n"), out.flush())
    for statistics in ("statistics from before", "new statistics"):
        if statistics == "new statistics": isolatedPostgres.settle_maintenance(SETUP)
        round_(f"250 albums, {statistics}", queued)
        round_(f"250 albums, songs changed, {statistics}", queued[:1000], songs=True)
        if statistics == "statistics from before":
            if SHAPE == "one shape": one_save(kept, statistics, 0)
            continue
        for size, many in ((25, 10), (2, 20)):
            for n in range(many): round_(f"{size} albums, {statistics}", queued[n * 40:n * 40 + size], quiet=True)
            for n in range(many): round_(f"{size} albums, songs changed, {statistics}", queued[n * 40:n * 40 + size], quiet=True, songs=True)
        if LAST:
            plans(f"explain, {statistics}", queued[250:500])
            plans(f"explain, songs changed, {statistics}", queued[250:500])
    if TREE != "main" and ROUND == 1:
        # What the replays left against links and classes worked out from nothing.
        from music_app.services.copy_folder_links import refresh_all_copy_folders_and_links
        with isolatedPostgres._connect(SETUP) as db:
            replayed = links_and_classes(db)
            refresh_all_copy_folders_and_links(db, db.execute("select id from library.libraries order by id limit 1").fetchone()["id"])
            fresh = links_and_classes(db)
        say(f"after the replays {TREE} {SHAPE}: {replayed['linked']} linked albums; as worked out from nothing: links {replayed['links'] == fresh['links']}, folder classes {replayed['classes'] == fresh['classes']} ({fresh['linked']} linked)")
    if SHAPE == "one shape":
        saves(kept, say)
    assert not failed, failed


def test_join_saves(monkeypatch):
    from music_app.services.album_separation_drain import drain
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
    from tests.py.test_album_bonus_join_apply_live import _record
    out = open(OUT, "a", encoding="utf-8")
    say = lambda text: (print(text, flush=True), out.write(text + "\n"), out.flush())
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": RUNTIME}
    adapter = PostgresScanCacheAdapter(config)
    with isolatedPostgres._connect(SETUP) as db:
        db.execute("delete from library.local_relation_dirty_albums")
        db.execute("delete from library.album_separation_due")
        root = db.execute("select metadata ->> 'root_id' as id from library.library_roots order by id limit 1").fetchone()["id"]
        albums = [dict(row) for row in db.execute("""select albums.id, albums.library_id, albums.album_key, albums.artist_id, array_agg(tracks.id order by tracks.id) as track_ids,
              (select array_agg(files.private_path order by files.private_path) from library.local_track_files files where files.track_id = any(array_agg(tracks.id))) as paths
            from library.local_albums albums join library.local_tracks tracks on tracks.album_id = albums.id
            where albums.id in (select id from library.local_albums order by id limit 400) group by albums.id having count(*) >= 3 order by albums.id""").fetchall()]
        artist = next(row["artist_id"] for row in albums if sum(other["artist_id"] == row["artist_id"] for other in albums) >= 2)
        main, bonus = [row for row in albums if row["artist_id"] == artist][:2]
        ordinary = next(row for row in albums if row["artist_id"] != artist)
        # For the rename: an album without a join that has as many songs as the main album has of its own.
        plain = next((row for row in albums if row["artist_id"] != artist and row["id"] != ordinary["id"]
                      and len(row["track_ids"]) == len(main["track_ids"])), None) or next(
            row for row in albums if row["artist_id"] != artist and row["id"] != ordinary["id"])
        _record(db, main["library_id"], main, bonus)
    drain(config, connect=isolatedPostgres._connect)
    joined = "select applied_at is not null as applied, main_album_key from library.album_bonus_joins where bonus_album_key = %s"
    with isolatedPostgres._connect(SETUP) as db:
        assert db.execute(joined, (bonus["album_key"],)).fetchone()["applied"], "the join was not applied"
    sent, execute = [], psycopg.Cursor.execute
    def told(query):
        try:
            text = query if isinstance(query, str) else query.decode() if isinstance(query, bytes) else query.as_string(None)
        except Exception:
            text = repr(query)
        return " ".join(text.split())[:150]
    monkeypatch.setattr(psycopg.Cursor, "execute", lambda self, *args, **kwargs: (sent.append(told(args[0])), execute(self, *args, **kwargs))[1])

    def save(label, changed, keep=True):
        sent.clear()
        began = time.perf_counter()
        adapter.persist_targeted_inventory_mutation(root_id=root, active_file_entries=changed)
        ms = (time.perf_counter() - began) * 1000
        if keep:
            out.write("JSON " + json.dumps({"tree": TREE, "round": ROUND, "label": label, "ms": ms, "statements": {}, "python": {}}) + "\n")
            counts[label].append(len(sent))

    counts = defaultdict(list)
    for n in range(26):
        for label, album in (("a save on an album without a join", ordinary), ("a save on an album with a joined disc", main)):
            path = album["paths"][n % len(album["paths"])]
            entry = dict(adapter.load_file_entries({path})[path])
            entry["title" if n % 2 else "size"] = f"{entry.get('title')} {n}" if n % 2 else int(entry.get("size") or 0) + 1
            save(label, {path: entry}, keep=n > 5)
    from collections import Counter
    renames = {}
    for label, album in (("an album without a join gets another title", plain), ("the album with a joined disc gets another title", main)):
        entries = adapter.load_file_entries(set(album["paths"]))
        save(label, {path: {**entry, "album": f"{entry.get('album')} Harbour"} for path, entry in entries.items()})
        renames[label] = Counter(sent)
    with_join, without = renames["the album with a joined disc gets another title"], renames["an album without a join gets another title"]
    say(f"{TREE} round {ROUND}: the renamed albums have {len(plain['track_ids'])} songs (no join) and {len(main['track_ids'])} + {len(bonus['track_ids'])} joined")
    for text in sorted(set(with_join) | set(without)):
        if with_join[text] != without[text]:
            say(f"{TREE} round {ROUND}: with a join {with_join[text]}x, without {without[text]}x: {text}")
    with isolatedPostgres._connect(SETUP) as db:
        stands = db.execute(joined, (bonus["album_key"],)).fetchone()
        homes = db.execute("select count(distinct album_id) as n from library.local_tracks where id = any(%s)", (main["track_ids"] + bonus["track_ids"],)).fetchone()["n"]
    say(f"{TREE} round {ROUND}: statements a save " + "; ".join(f"{label}: {sorted(set(found))}" for label, found in counts.items())
        + f"; after the new title the join stands: {stands['applied']}, the songs are on {homes} album(s)")


def older_read(sql):
    """The opening's statement as it read the matches before: the album's own alone, and the joined albums' per join."""
    from music_app.services.loose_album_scope import out_of_scope_decision_sql
    start, end = sql.index("read_decisions as materialized ("), sql.index("select * from read_decisions where own")
    older = sql[:start] + "album_decision as materialized (select decision.*, " + out_of_scope_decision_sql("decision", "album") + """ as out_of_scope
          from library.local_albums album
          join library.local_album_musicbrainz_releases decision
            on decision.library_id = album.library_id and decision.album_key = album.album_key
          where album.id = %(album_id)s""" + sql[end + len("select * from read_decisions where own"):]
    assert older.count("from read_decisions own") == 1
    return older.replace("from read_decisions own", "from library.local_album_musicbrainz_releases own")


def test_album_opening():
    """Opening an album without a joined disc: the whole read of the page, and its MusicBrainz statement before and
    after the joined albums' matches came into the album's own read, in turns on one connection."""
    import statistics
    from music_app.services import library_browse_postgres as browse
    out = open(OUT, "a", encoding="utf-8")
    say = lambda text: (print(text, flush=True), out.write(text + "\n"), out.flush())

    def keep(label, values):
        out.write("JSON " + json.dumps({"tree": TREE, "round": ROUND, "label": label, "ms": statistics.median(values), "statements": {}, "python": {}}) + "\n")

    with isolatedPostgres._connect(SETUP) as db:
        ids = [row["id"] for row in db.execute("select albums.id from library.local_albums albums join library.local_tracks tracks on tracks.album_id = albums.id"
                                               " group by albums.id having count(*) between 3 and 30 order by md5(albums.id::text) limit 200").fetchall()]
        # Half of them are matched, as most albums of a library are.
        db.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at) select distinct md5('opened ' || id)::uuid, 'Opened', now() from unnest(%s::bigint[]) id", (ids[::2],))
        db.execute("insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid, decision_source, matcher_version, observed_at)"
                   " select library_id, album_key, 'release_group', md5('opened ' || id)::uuid, 'automatic', 2, now() from library.local_albums where id = any(%s) on conflict do nothing", (ids[::2],))
        assert db.execute("select count(*) as n from library.album_bonus_joins").fetchone()["n"] == 0
    repository = browse.PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": RUNTIME})
    whole = []
    for turn in range(4):
        for album_id in ids:
            began = time.perf_counter()
            assert repository.build_album_detail_payload_by_id(album_id)
            if turn:
                whole.append((time.perf_counter() - began) * 1000)
    keep("opening an album without a joined disc, the whole read", whole)
    if "read_decisions" not in browse._ALBUM_DECISION_CTE:
        return
    sent = []

    class Recording:
        def execute(self, sql, params=None, **_options):
            sent.append(sql)
            return self

        def fetchall(self):
            return []

    browse._album_musicbrainz_detail(Recording(), 1)
    [after] = sent
    statements = {"before": older_read(after), "after": after}
    found, apart, buffers = {name: [] for name in statements}, [], {name: set() for name in statements}
    with psycopg.connect(RUNTIME, row_factory=dict_row) as connection:
        connection.execute("set local plan_cache_mode = force_generic_plan")
        for turn in range(12):
            for place, album_id in enumerate(ids):
                params, ms, rows = {"album_id": album_id, "credit_keys": []}, {}, {}
                for name in list(statements)[::1 if (turn + place) % 2 else -1]:
                    began = time.perf_counter()
                    rows[name] = connection.execute(statements[name], params, prepare=True).fetchall()
                    ms[name] = (time.perf_counter() - began) * 1000
                assert rows["before"] == rows["after"]
                if turn > 1:
                    apart.append(ms["after"] - ms["before"])
                    for name in statements:
                        found[name].append(ms[name])
        for name, sql in statements.items():
            for album_id in ids[:40]:
                plan = connection.execute("explain (analyze, buffers, format json) " + sql, {"album_id": album_id, "credit_keys": []}).fetchone()["QUERY PLAN"][0]["Plan"]
                buffers[name].add(plan["Shared Hit Blocks"] + plan["Shared Read Blocks"])
    for name in statements:
        keep(f"opening's MusicBrainz statement, {name}", found[name])
    say(f"round {ROUND}: the statement takes {statistics.median(apart):+.3f} ms (median of {len(apart)} pairs, middle half"
        f" {statistics.quantiles(apart, n=4)[0]:+.3f} to {statistics.quantiles(apart, n=4)[2]:+.3f}); before {statistics.median(found['before']):.3f} ms,"
        f" after {statistics.median(found['after']):.3f} ms; pages read before {sorted(buffers['before'])}, after {sorted(buffers['after'])}")


def test_join_trace(monkeypatch, caplog):
    """The saves of test_join_saves again, each with what became of the join: when it ends, and why."""
    from music_app.services import album_bonus_join_apply as apply
    from music_app.services.album_separation_drain import drain
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
    from tests.py.test_album_bonus_join_apply_live import _record
    out = open(OUT, "a", encoding="utf-8")
    say = lambda text: (print(text, flush=True), out.write(text + "\n"), out.flush())
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": RUNTIME}
    adapter = PostgresScanCacheAdapter(config)
    with isolatedPostgres._connect(SETUP) as db:
        db.execute("delete from library.local_relation_dirty_albums")
        db.execute("delete from library.album_separation_due")
        root = db.execute("select metadata ->> 'root_id' as id from library.library_roots order by id limit 1").fetchone()["id"]
        albums = [dict(row) for row in db.execute("""select albums.id, albums.library_id, albums.album_key, albums.artist_id, array_agg(tracks.id order by tracks.id) as track_ids,
              (select array_agg(files.private_path order by files.private_path) from library.local_track_files files where files.track_id = any(array_agg(tracks.id))) as paths
            from library.local_albums albums join library.local_tracks tracks on tracks.album_id = albums.id
            where albums.id in (select id from library.local_albums order by id limit 400) group by albums.id having count(*) >= 3 order by albums.id""").fetchall()]
        artist = next(row["artist_id"] for row in albums if sum(other["artist_id"] == row["artist_id"] for other in albums) >= 2)
        main, bonus = [row for row in albums if row["artist_id"] == artist][:2]
        _record(db, main["library_id"], main, bonus)
    drain(config, connect=isolatedPostgres._connect)
    names = {track: f"{side}{place}" for side, album in (("m", main), ("b", bonus)) for place, track in enumerate(album["track_ids"], 1)}
    decide = apply.bonus_join_steps

    def told(records):
        records = list(records)
        steps = decide(records)
        for record in records:
            say("    " + json.dumps({key: record.get(key) for key in ("applied", "main_exists", "main_own_live", "main_own_ids", "main_track_ids", "joined_row_id", "main_album_id", "renamed_to")}, default=str)[:900])
            say("    bonus songs " + json.dumps([[names.get(song["track_id"]), song["title"], song["disc_number"], song["track_number"], song["current_album_id"]] for song in record.get("bonus_songs") or []]))
        say(f"    steps {steps}")
        return steps

    monkeypatch.setattr(apply, "bonus_join_steps", told)

    def state(label):
        with isolatedPostgres._connect(SETUP) as db:
            held = db.execute("select applied_at is not null as applied, state, reason, main_album_key from library.album_bonus_joins where bonus_album_key = %s", (bonus["album_key"],)).fetchone()
            songs = db.execute("select tracks.id, tracks.title, tracks.disc_number, tracks.track_number, albums.album_key from library.local_tracks tracks join library.local_albums albums on albums.id = tracks.album_id where tracks.id = any(%s) order by tracks.id",
                               (main["track_ids"] + bonus["track_ids"],)).fetchall()
        homes = defaultdict(list)
        for song in songs:
            homes[song["album_key"]].append([names[song["id"]], song["title"], song["disc_number"], song["track_number"]])
        say(f"  {label}: {dict(held)}; " + "; ".join(f"{key}: {json.dumps(value)}" for key, value in homes.items())[:1800])
        for record in caplog.records:
            if record.levelname in ("WARNING", "ERROR"):
                say(f"    {record.levelname} {record.getMessage()[:300]} {str(record.exc_info[1])[:500] if record.exc_info else ''}")
        caplog.clear()

    state("joined")
    for n in range(26):
        path = main["paths"][n % len(main["paths"])]
        entry = dict(adapter.load_file_entries({path})[path])
        entry["title" if n % 2 else "size"] = f"{entry.get('title')} {n}" if n % 2 else int(entry.get("size") or 0) + 1
        say(f" save {n}: {'title' if n % 2 else 'size'}")
        adapter.persist_targeted_inventory_mutation(root_id=root, active_file_entries={path: entry})
        state(f"after save {n}")
    entries = adapter.load_file_entries(set(main["paths"]))
    say(" save with the new album title")
    adapter.persist_targeted_inventory_mutation(root_id=root, active_file_entries={path: {**entry, "album": f"{entry.get('album')} Harbour"} for path, entry in entries.items()})
    state("after the new title")
