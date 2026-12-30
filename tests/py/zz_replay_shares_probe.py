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
        assert len(plain) >= 40, len(plain)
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


def test_saves_beside_the_pass(monkeypatch):
    """An ordinary save alone, beside a pass that applies a join, and beside one with nothing to change."""
    import logging, re, threading

    from music_app.services import album_separation_drain, gallery_projection_postgres, musicbrainz_corrections_postgres
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
    from tests.py.test_album_bonus_join_apply_live import _record
    out = open(OUT, "a", encoding="utf-8")
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": RUNTIME, "ALBUM_HAVEN_ALBUM_SEPARATION_PASS_ENABLED": "0"}
    adapter = PostgresScanCacheAdapter(config)
    isolatedPostgres.settle_maintenance(SETUP)
    # What the pass queues for later is not part of it.
    monkeypatch.setattr(gallery_projection_postgres, "queue_journaled_relation_drain", lambda *_a, **_k: None)
    monkeypatch.setattr(musicbrainz_corrections_postgres, "request_correction_refresh", lambda *_a, **_k: None)
    held = []

    class Held(logging.Handler):
        def emit(self, record):
            text = record.getMessage()
            if found := re.search(r"changed=(\d+).*held_ms=(\d+)", text):
                held.append((int(found[1]), int(found[2])))

    logger = logging.getLogger("music_app.services.album_separation_drain")
    logger.addHandler(Held())
    logger.setLevel(logging.INFO)

    def result(label, ms):
        out.write("JSON " + json.dumps({"tree": TREE, "round": ROUND, "label": label, "ms": ms, "statements": {}, "python": {}}) + "\n")

    with isolatedPostgres._connect(SETUP) as db:
        db.execute("delete from library.local_relation_dirty_albums")
        db.execute("delete from library.album_separation_due")
        root = db.execute("select metadata ->> 'root_id' as id from library.library_roots order by id limit 1").fetchone()["id"]
        albums = [dict(row) for row in db.execute("""select albums.id, albums.library_id, albums.album_key, albums.artist_id, array_agg(tracks.id order by tracks.id) as track_ids,
              (select array_agg(files.private_path order by files.private_path) from library.local_track_files files where files.track_id = any(array_agg(tracks.id))) as paths
            from library.local_albums albums join library.local_tracks tracks on tracks.album_id = albums.id
            where albums.id in (select id from library.local_albums order by id limit 4000) group by albums.id having count(*) between 4 and 20 order by albums.id""").fetchall()]
    by_artist = defaultdict(list)
    for row in albums:
        by_artist[row["artist_id"]].append(row)
    pairs = [rows[:2] for rows in by_artist.values() if len(rows) >= 3][:21]
    assert len(pairs) >= 12, len(pairs)
    # Five more pairs for each turn of ten albums that all change.
    used = {row["id"] for pair in pairs for row in pair}
    more = [rows[place:place + 2] for rows in ([row for row in found if row["id"] not in used] for found in by_artist.values())
            for place in range(0, len(rows) - 1, 2)][:45]
    assert len(more) == 45, len(more)
    pairs_of_ten = [more[place:place + 5] for place in range(0, 45, 5)]
    taken = used | {row["id"] for pair in more for row in pair}
    others = [row for row in albums if row["id"] not in taken]
    ordinary, unchanged = others[0], [row["id"] for row in others[1:1501]]
    turn = [0]

    def save(label):
        turn[0] += 1
        n = turn[0]
        path = ordinary["paths"][n % len(ordinary["paths"])]
        entry = dict(adapter.load_file_entries({path})[path])
        entry["title" if n % 2 else "size"] = f"{entry.get('title')} {n}" if n % 2 else int(entry.get("size") or 0) + 1
        began = time.perf_counter()
        adapter.persist_targeted_inventory_mutation(root_id=root, active_file_entries={path: entry})
        if label:
            result(label, (time.perf_counter() - began) * 1000)

    def beside(label, prepare):
        with isolatedPostgres._connect(SETUP) as db:
            prepare(db)
        del held[:]
        failed = []

        def work():
            began = time.perf_counter()
            try:
                album_separation_drain.drain(config, connect=isolatedPostgres._connect)
            except Exception as error:
                failed.append(repr(error))
            took.append((time.perf_counter() - began) * 1000)

        took, worker = [], threading.Thread(target=work)
        worker.start()
        while worker.is_alive():
            save(label and f"save beside {label}")
        worker.join()
        assert not failed, failed
        if label:
            result(f"the whole {label}", took[0])
            for changed, ms in held:
                result(f"locks held by a batch that {'joins' if changed else 'changes nothing'}, {label}", ms)

    def mark(db, ids):
        db.execute("select library.queue_album_separation(array_agg(%s::bigint), array_agg(id)) from unnest(%s::bigint[]) id",
                   (albums[0]["library_id"], ids))

    for n in range(36):
        save("save alone" if n > 5 else None)
    for n, (main, bonus) in enumerate(pairs):
        def one_join(db):
            _record(db, main["library_id"], main, bonus)
            mark(db, [main["id"], bonus["id"]])
        beside("pass after a join" if n else None, one_join)
        result(f"longest hold, pair {n:2}", max((ms for _changed, ms in held), default=0))
    for n, five in enumerate(pairs_of_ten):

        def five_joins(db):
            for main, bonus in five:
                _record(db, main["library_id"], main, bonus)
            mark(db, [row["id"] for pair in five for row in pair])
        beside("pass over ten changing albums", five_joins)
        result(f"longest hold, ten albums, set {n}", max((ms for _changed, ms in held), default=0))
    for n in range(6):
        beside("pass with nothing to change" if n else None, lambda db: mark(db, unchanged))
    with isolatedPostgres._connect(SETUP) as db:
        applied = db.execute("select count(*) as n from library.album_bonus_joins where applied_at is not null").fetchone()["n"]
    out.write(f"{TREE} round {ROUND}: joins applied {applied} of {len(pairs) + len(more)}\n")
    assert applied >= len(pairs) + len(more), applied


def test_joins_alone(monkeypatch):
    """Single joins without a save beside them; the pair that is slow in turn 1 of the other test comes third here."""
    import logging, re, threading

    from music_app.services import album_separation_drain, gallery_projection_postgres, musicbrainz_corrections_postgres
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
    from tests.py.test_album_bonus_join_apply_live import _record
    out = open(OUT, "a", encoding="utf-8")
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": RUNTIME, "ALBUM_HAVEN_ALBUM_SEPARATION_PASS_ENABLED": "0"}
    adapter = PostgresScanCacheAdapter(config)
    isolatedPostgres.settle_maintenance(SETUP)
    # What the pass queues for later is not part of it.
    monkeypatch.setattr(gallery_projection_postgres, "queue_journaled_relation_drain", lambda *_a, **_k: None)
    monkeypatch.setattr(musicbrainz_corrections_postgres, "request_correction_refresh", lambda *_a, **_k: None)
    held = []

    class Held(logging.Handler):
        def emit(self, record):
            text = record.getMessage()
            if found := re.search(r"changed=(\d+).*held_ms=(\d+)", text):
                held.append((int(found[1]), int(found[2])))

    logger = logging.getLogger("music_app.services.album_separation_drain")
    logger.addHandler(Held())
    logger.setLevel(logging.INFO)

    def result(label, ms):
        out.write("JSON " + json.dumps({"tree": TREE, "round": ROUND, "label": label, "ms": ms, "statements": {}, "python": {}}) + "\n")

    with isolatedPostgres._connect(SETUP) as db:
        db.execute("delete from library.local_relation_dirty_albums")
        db.execute("delete from library.album_separation_due")
        root = db.execute("select metadata ->> 'root_id' as id from library.library_roots order by id limit 1").fetchone()["id"]
        albums = [dict(row) for row in db.execute("""select albums.id, albums.library_id, albums.album_key, albums.artist_id, array_agg(tracks.id order by tracks.id) as track_ids,
              (select array_agg(files.private_path order by files.private_path) from library.local_track_files files where files.track_id = any(array_agg(tracks.id))) as paths
            from library.local_albums albums join library.local_tracks tracks on tracks.album_id = albums.id
            where albums.id in (select id from library.local_albums order by id limit 4000) group by albums.id having count(*) between 4 and 20 order by albums.id""").fetchall()]
    by_artist = defaultdict(list)
    for row in albums:
        by_artist[row["artist_id"]].append(row)
    pairs = [rows[:2] for rows in by_artist.values() if len(rows) >= 3][:21]
    assert len(pairs) >= 12, len(pairs)
    # Five more pairs for each turn of ten albums that all change.
    used = {row["id"] for pair in pairs for row in pair}
    more = [rows[place:place + 2] for rows in ([row for row in found if row["id"] not in used] for found in by_artist.values())
            for place in range(0, len(rows) - 1, 2)][:45]
    assert len(more) == 45, len(more)
    pairs_of_ten = [more[place:place + 5] for place in range(0, 45, 5)]
    taken = used | {row["id"] for pair in more for row in pair}
    server = psycopg.connect(os.environ["ZZ_SUPER_URL"], autocommit=True)
    for turn, n in enumerate((2, 0, 1, 3, 4)):
        main, bonus = pairs[n]
        with isolatedPostgres._connect(SETUP) as db:
            _record(db, main["library_id"], main, bonus)
            db.execute("select library.queue_album_separation(array_agg(%s::bigint), array_agg(id)) from unnest(%s::bigint[]) id",
                       (main["library_id"], [main["id"], bonus["id"]]))
            size = db.execute("""select count(distinct albums.id) as albums, count(*) as songs from library.local_albums albums
                                 join library.local_tracks tracks on tracks.album_id = albums.id where albums.artist_id = %s""",
                              (main["artist_id"],)).fetchone()
        del held[:]
        server.execute("select pg_stat_statements_reset()")
        album_separation_drain.drain(config, connect=isolatedPostgres._connect)
        statements = server.execute(
            "select query, toplevel, calls::float8, total_plan_time, total_exec_time, rows::float8, (shared_blks_hit + shared_blks_read)::float8"
            " from pg_stat_statements where dbid = (select oid from pg_database where datname = current_database())"
            " and query not like '%pg_stat_statements%' order by total_plan_time + total_exec_time desc limit 24").fetchall()
        out.write("PAIR " + json.dumps({"round": ROUND, "turn": turn, "pair": n, "albums": size["albums"], "songs": size["songs"],
                                        "held": max((ms for _changed, ms in held), default=0), "statements": statements}) + "\n")
