"""Measurement of a throwaway branch: the gallery rows a save or a join rewrites for one artist.

Run by test_zz_replay_shares.py in each tree, on a fresh copy of the library."""
import cProfile, functools, io, json, os, pstats, time
from collections import defaultdict

import psycopg

from tests.e2e.support import isolatedPostgres

TREE, ROUND = os.environ["ZZ_TREE"], int(os.environ["ZZ_ROUND"])
SPLITS = os.path.exists("music_app/services/album_separation_drain.py")
SETUP, RUNTIME, OUT = os.environ["ZZ_SETUP_URL"], os.environ["ZZ_RUNTIME_URL"], os.environ["ZZ_OUT"]
ARGUMENTS = "bigint,text,bigint,bigint,text,text,jsonb,text[],jsonb"
VIEWS = """select (select jsonb_agg(to_jsonb(e) - 'library_id' - 'scope_key' order by e.scope_key, e.artist_id collate "C", e.album_key collate "C") from library.gallery_membership_entries e)::text,
  (select jsonb_agg(to_jsonb(a) - 'library_id' - 'scope_key' - 'tree_block' order by a.scope_key, a.artist_id collate "C") from library.gallery_membership_artists a)::text,
  (select jsonb_agg(jsonb_build_array(h.album_count, h.occurrence_count, h.artist_count) order by h.scope_key) from library.gallery_membership_headers h)::text"""


# ---- A check of a throwaway branch, never merged: the app puts a refused publication off, so a difference between the
# two patches (migration 9985) is noted here as well, where no savepoint hides it.
def _note_patches():
    import psycopg

    noted = {"patches": 0, "differences": []}
    make_error, execute = psycopg.errors.error_from_result, psycopg.Cursor.execute

    def error_from_result(*args, **kwargs):
        error = make_error(*args, **kwargs)
        if "ZZ the two patches differ" in str(error):
            noted["differences"].append(str(error)[:1500])
        return error

    def counted(self, query, *args, **kwargs):
        result = execute(self, query, *args, **kwargs)
        noted["patches"] += "patch_gallery_membership(" in str(query)
        return result

    psycopg.errors.error_from_result = error_from_result
    psycopg.Cursor.execute = counted
    return noted


_NOTED = _note_patches()


def test_rows_of_a_patch(monkeypatch):
    from music_app.services import gallery_projection_postgres, library_browse_postgres, scoped_relation_projection
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
    out = open(OUT, "a", encoding="utf-8")
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": RUNTIME, "ALBUM_HAVEN_ALBUM_SEPARATION_PASS_ENABLED": "0"}
    adapter = PostgresScanCacheAdapter(config)
    isolatedPostgres.settle_maintenance(SETUP)
    # What a save or the pass queues for later is not part of it.
    monkeypatch.setattr(gallery_projection_postgres, "queue_journaled_relation_drain", lambda *_a, **_k: None, raising=False)
    if SPLITS:
        from music_app.services import musicbrainz_corrections_postgres

        monkeypatch.setattr(musicbrainz_corrections_postgres, "request_correction_refresh", lambda *_a, **_k: None, raising=False)
    with isolatedPostgres._connect(SETUP) as db:
        db.execute("delete from library.local_relation_dirty_albums")
        if SPLITS:
            db.execute("delete from library.album_separation_due")
        root = db.execute("select metadata ->> 'root_id' as id from library.library_roots order by id limit 1").fetchone()["id"]
        albums = [dict(row) for row in db.execute("""select albums.id, albums.library_id, albums.album_key, albums.artist_id, array_agg(tracks.id order by tracks.id) as track_ids,
              (select array_agg(files.private_path order by files.private_path) from library.local_track_files files where files.track_id = any(array_agg(tracks.id))) as paths
            from library.local_albums albums join library.local_tracks tracks on tracks.album_id = albums.id
            where albums.id in (select id from library.local_albums order by id limit 4000) group by albums.id having count(*) between 4 and 20 order by albums.id""").fetchall()]
    by_artist = defaultdict(list)
    for row in albums:
        by_artist[row["artist_id"]].append(row)
    artists = [rows for rows in by_artist.values() if len(rows) >= 3][:21]
    server = psycopg.connect(os.environ["ZZ_SUPER_URL"], autocommit=True)
    if ROUND == 2 and TREE == "head":
        with psycopg.connect(SETUP, autocommit=True) as db:
            db.execute(open(os.environ["ZZ_CHECK"], encoding="utf-8").read())

    spent, depth = defaultdict(float), [0]
    sent = defaultdict(lambda: [0.0, 0])
    if ROUND > 2:
        def timed(owner, name):
            inner = getattr(owner, name, None)
            if inner is None:
                return

            @functools.wraps(inner)
            def around(*args, **kwargs):
                began = time.perf_counter()
                try:
                    return inner(*args, **kwargs)
                finally:
                    spent[name] += (time.perf_counter() - began) * 1000
            monkeypatch.setattr(owner, name, around)

        for name in ("_load_affected_component", "build_component_relation_views", "_patch_entry_contract", "_patch_family_links",
                     "_patch_search_rows", "_refresh_stray_duplicate_ownership", "publish_affected_relation_projection", "published_aliases"):
            timed(scoped_relation_projection, name)
        for name in ("_prepare_root_gallery_snapshot", "_missing_album_projection_payloads"):
            timed(library_browse_postgres, name)
        for name in ("membership_rows", "patch_gallery_membership_in_transaction"):
            timed(gallery_projection_postgres, name)
        for name in ("execute", "fetchall"):
            inner = getattr(psycopg.Cursor, name)

            def around(self, *args, _inner=inner, _name=name, **kwargs):
                began = time.perf_counter()
                try:
                    return _inner(self, *args, **kwargs)
                finally:
                    if _name == "execute" and args:
                        self_text = " ".join(str(args[0]).split())
                        place = self_text.find("patch_gallery_membership")
                        last[0] = self_text[:70] if place < 0 else "... patch_gallery_membership"
                    took = sent[f"{_name} {last[0]}"]
                    took[0] += (time.perf_counter() - began) * 1000
                    took[1] += 1
            monkeypatch.setattr(psycopg.Cursor, name, around)
    last = [""]

    def measured(label, work):
        spent.clear()
        sent.clear()
        if ROUND == 1:
            server.execute("select pg_stat_statements_reset()")
        profile = cProfile.Profile()
        began = time.perf_counter()
        work()
        ms = (time.perf_counter() - began) * 1000
        profile.disable()
        if ROUND == 1:
            out.write(f"{TREE}: {label}\n")
            for text, top, calls, plan, ran, count in server.execute("select query, toplevel, calls, total_plan_time, total_exec_time, rows from pg_stat_statements"
                    " where dbid = (select oid from pg_database where datname = current_database()) and not (toplevel and query ilike '%pg_stat_statements%')"
                    " order by total_plan_time + total_exec_time desc limit 24").fetchall():
                out.write(f"  {'sent  ' if top else 'inside'} calls {calls:5.0f}  plan {plan:7.1f}  run {ran:8.1f} ms  rows {count:8.0f}  {' '.join(text.split())[:150]}\n")
        elif ROUND == 2:
            out.write(f"{TREE}: {label}: done{', both patches gave the same view' if TREE == 'head' else ''}\n")
        else:
            out.write("JSON " + json.dumps({"tree": TREE, "round": ROUND, "label": label, "ms": ms, "statements": sent, "python": spent}) + "\n")

    def save(paths, change):
        entries = adapter.load_file_entries(set(paths))
        changed = {path: {**entry, **change(entry)} for path, entry in entries.items()}
        return lambda: adapter.persist_targeted_inventory_mutation(root_id=root, active_file_entries=changed)

    for name, rows in (("many connections", artists[2]), ("few connections", artists[1])):
        song = rows[2]
        for n in range(4):
            work = save(song["paths"][n:n + 1], lambda entry: {"title": f"{entry.get('title')} {n}"})
            measured(f"{name}: one song's title", work) if n else work()
        measured(f"{name}: an album's title", save(song["paths"], lambda entry: {"album": f"{entry.get('album')} Harbour"}))
        if len(rows) > 3:
            measured(f"{name}: an album's artist", save(rows[3]["paths"], lambda _entry: {
                "album_artist": "Quillon Vane", "artist": "Quillon Vane"}))
        if SPLITS:
            from music_app.services.album_separation_drain import drain
            from tests.py.test_album_bonus_join_apply_live import _record

            main, bonus = rows[:2]
            with isolatedPostgres._connect(SETUP) as db:
                db.execute("delete from library.album_separation_due")
                _record(db, main["library_id"], main, bonus)
                db.execute("select library.queue_album_separation(array_agg(%s::bigint), array_agg(id)) from unnest(%s::bigint[]) id",
                           (main["library_id"], [main["id"], bonus["id"]]))
            measured(f"{name}: a joined disc", lambda: drain(config, connect=isolatedPostgres._connect))
    if ROUND == 2:
        out.write(f"{TREE}: {_NOTED['patches']} statements patched the gallery, differences: {_NOTED['differences']}\n")
        # Every view as the patches left it, and as a full build of the same library makes it.
        config["ALBUM_HAVEN_APP_DATABASE_URL"] = RUNTIME
        patched = server.execute(VIEWS).fetchone()
        states = [row[0] for row in server.execute("select view_state from library.gallery_membership_headers order by scope_key").fetchall()]
        server.execute("delete from library.gallery_membership_headers")
        for state in states:
            gallery_projection_postgres.ensure_gallery_projection_ready(config, view_state=state)
        built = server.execute(VIEWS).fetchone()
        for part, left, right in zip(("rows", "artists", "counts"), patched, built):
            left, right = json.loads(left or "[]"), json.loads(right or "[]")
            others = [pair for pair in zip(left, right) if pair[0] != pair[1]][:2]
            out.write(f"FULL {TREE}: {part}: {len(left)} patched, {len(right)} built, {'equal' if left == right else 'NOT equal: ' + json.dumps(others)[:900]}\n")
    out.write(f"{TREE} round {ROUND} done\n")
