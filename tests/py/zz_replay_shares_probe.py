"""Measurement of a throwaway branch: what a save costs beside the full synthetic library, by what it does.

Run by test_zz_replay_shares.py in each tree, on a fresh copy of the library."""
import json, os, time
from collections import defaultdict

import psycopg

from tests.e2e.support import isolatedPostgres

TREE, ROUND = os.environ["ZZ_TREE"], int(os.environ["ZZ_ROUND"])
SETUP, RUNTIME, OUT = os.environ["ZZ_SETUP_URL"], os.environ["ZZ_RUNTIME_URL"], os.environ["ZZ_OUT"]
CHOICES = (
    """insert into library.local_album_release_unlinks (library_id, album_key, unlinked_at)
       values (%(library_id)s, %(album_key)s, now())""",
    """insert into app.album_ratings (account_id, library_id, album_key, rating, provenance)
       select owner_account_id, id, %(album_key)s, 8, 'user' from library.libraries where id = %(library_id)s""",
    """update library.local_albums set metadata = metadata || jsonb_build_object('cover_selection_origin', 'user',
         'cover_selection_provenance', 'explicit', 'remote_cover_url', 'https://covers.example/front.jpg')
       where id = %(id)s""",
)


def test_split_saves(monkeypatch):
    from music_app.services.album_separation_drain import drain
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
    from tests.py.test_album_bonus_join_apply_live import _record
    out = open(OUT, "a", encoding="utf-8")
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": RUNTIME}
    adapter = PostgresScanCacheAdapter(config)
    isolatedPostgres.settle_maintenance(SETUP)
    with isolatedPostgres._connect(SETUP) as db:
        db.execute("delete from library.local_relation_dirty_albums")
        db.execute("delete from library.album_separation_due")
        root = db.execute("select metadata ->> 'root_id' as id from library.library_roots order by id limit 1").fetchone()["id"]
        albums = [dict(row) for row in db.execute("""select albums.id, albums.library_id, albums.album_key, albums.artist_id, array_agg(tracks.id order by tracks.id) as track_ids,
              (select array_agg(files.private_path order by files.private_path) from library.local_track_files files where files.track_id = any(array_agg(tracks.id))) as paths
            from library.local_albums albums join library.local_tracks tracks on tracks.album_id = albums.id
            where albums.id in (select id from library.local_albums order by id limit 1500) group by albums.id having count(*) between 4 and 20 order by albums.id""").fetchall()]
        artist = next(row["artist_id"] for row in albums if sum(other["artist_id"] == row["artist_id"] for other in albums) >= 2)
        main, bonus = [row for row in albums if row["artist_id"] == artist][:2]
        plain = [row for row in albums if row["artist_id"] != artist]
        assert len(plain) >= 42, len(plain)
        ordinary, renamed, split, chosen = plain[0], plain[1:13], plain[13:25], plain[25:38]
        for album in chosen:
            for statement in CHOICES:
                db.execute(statement, album)
        _record(db, main["library_id"], main, bonus)
    drain(config, connect=isolatedPostgres._connect)
    sent, execute, counts = [], psycopg.Cursor.execute, defaultdict(set)
    monkeypatch.setattr(psycopg.Cursor, "execute", lambda self, *args, **kwargs: (sent.append(1), execute(self, *args, **kwargs))[1])

    server = psycopg.connect(os.environ["ZZ_SUPER_URL"], autocommit=True)

    def save(label, changed, keep=True):
        measured = keep and label.startswith("the same with")
        if measured:
            server.execute("select pg_stat_statements_reset()")
        sent.clear()
        began = time.perf_counter()
        adapter.persist_targeted_inventory_mutation(root_id=root, active_file_entries=changed)
        ms = (time.perf_counter() - began) * 1000
        if keep:
            out.write("JSON " + json.dumps({"tree": TREE, "round": ROUND, "label": label, "ms": ms, "statements": {}, "python": {}}) + "\n")
            counts[label].add(len(sent))
        if measured:
            out.write("STAT " + json.dumps(server.execute(
                "select query, toplevel, calls::float8, total_plan_time, total_exec_time, rows::float8, (shared_blks_hit + shared_blks_read)::float8"
                " from pg_stat_statements where dbid = (select oid from pg_database where datname = current_database())"
                " and query not like '%pg_stat_statements%'").fetchall()) + "\n")

    # The first retirements of this process, each on an album without choices: every statement's own time as the app
    # waits for it, so what a new connection adds (its catalog, its triggers' plans) is in it.
    from music_app.services import scan_cache_persistence
    retiring, timed = [], []

    def wrap(retire):
        def retired(*args, **kwargs):
            retiring.append(1)
            began = time.perf_counter()
            try:
                return retire(*args, **kwargs)
            finally:
                timed.append(["the whole retirement", (time.perf_counter() - began) * 1000])
                retiring.clear()
        return retired

    plain_execute = psycopg.Cursor.execute

    def timing(self, query, *args, **kwargs):
        began = time.perf_counter()
        try:
            return plain_execute(self, query, *args, **kwargs)
        finally:
            if retiring:
                timed.append([" ".join(str(query).split()), (time.perf_counter() - began) * 1000])

    with monkeypatch.context() as patched:
        patched.setattr(scan_cache_persistence, "retire_vacated_local_albums", wrap(scan_cache_persistence.retire_vacated_local_albums))
        patched.setattr(psycopg.Cursor, "execute", timing)
        for turn, album in enumerate(plain[38:42], start=1):
            timed.clear()
            server.execute("select pg_stat_statements_reset()")
            entries = adapter.load_file_entries(set(album["paths"]))
            save("first", {path: {**entry, "album": f"{entry.get('album')}{(' Harbour', ' Lantern')[place % 2]}"}
                           for place, (path, entry) in enumerate(sorted(entries.items()))}, keep=False)
            inside = server.execute("select query, total_plan_time, total_exec_time from pg_stat_statements where not toplevel"
                                    " and query ~ 'retired_album_rows|separate_releases' order by 2 + 3 desc limit 6").fetchall()
            out.write("FIRST " + json.dumps([turn, timed, inside]) + "\n")

    for n in range(36):
        for label, album in (("ordinary save", ordinary), ("ordinary save, album with a joined disc", main)):
            path = album["paths"][n % len(album["paths"])]
            entry = dict(adapter.load_file_entries({path})[path])
            entry["title" if n % 2 else "size"] = f"{entry.get('title')} {n}" if n % 2 else int(entry.get("size") or 0) + 1
            save(label, {path: entry}, keep=n > 5)
    for n in range(12):
        for label, album, titles in (("all songs get another album title", renamed[n], (" Harbour",)),
                                     ("songs split over two albums", split[n], (" Harbour", " Lantern")),
                                     ("the same with a cover, a rating and an unlink", chosen[n], (" Harbour", " Lantern"))):
            entries = adapter.load_file_entries(set(album["paths"]))
            save(label, {path: {**entry, "album": f"{entry.get('album')}{titles[place % len(titles)]}"}
                         for place, (path, entry) in enumerate(sorted(entries.items()))}, keep=n > 1)
    if ROUND == 1:
        # One more such save, its plans logged.
        for setting in ("log_min_duration = 1", "log_analyze = on", "log_buffers = on", "log_nested_statements = on"):
            server.execute(f"alter system set auto_explain.{setting}")
        server.execute("select pg_reload_conf()")
        time.sleep(1)
        entries = adapter.load_file_entries(set(chosen[12]["paths"]))
        save("explained", {path: {**entry, "album": f"{entry.get('album')}{(' Harbour', ' Lantern')[place % 2]}"}
                           for place, (path, entry) in enumerate(sorted(entries.items()))}, keep=False)
        server.execute("alter system reset all")
        server.execute("select pg_reload_conf()")
        time.sleep(1)
    out.write(f"{TREE} round {ROUND}: statements a save " + "; ".join(f"{label}: {sorted(found)}" for label, found in counts.items()) + "\n")
