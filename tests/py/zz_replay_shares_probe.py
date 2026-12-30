"""Measurement of a throwaway branch: the gallery rows a save or a join rewrites for one artist.

Run by test_zz_replay_shares.py in each tree, on a fresh copy of the library."""
import cProfile, functools, io, json, os, pstats, time
from collections import defaultdict

import psycopg

from tests.e2e.support import isolatedPostgres

TREE, ROUND = os.environ["ZZ_TREE"], int(os.environ["ZZ_ROUND"])
SETUP, RUNTIME, OUT = os.environ["ZZ_SETUP_URL"], os.environ["ZZ_RUNTIME_URL"], os.environ["ZZ_OUT"]
ARGUMENTS = "bigint,text,bigint,bigint,text,text,jsonb,text[],jsonb"
COUNTING = f"""
    alter function library.patch_gallery_membership({ARGUMENTS}) rename to zz_patch_gallery_membership;
    create table library.zz_counts (id bigserial, scope text, named bigint, old bigint, new bigint, gone bigint, added bigint,
      payload_differs bigint, only_other_columns_differ bigint, artists bigint, differing_artists bigint, fields text);
    grant all on library.zz_counts to public;
    grant all on sequence library.zz_counts_id_seq to public;
    create function library.patch_gallery_membership(library_ bigint, scope_ text, expected_ bigint, generation_ bigint,
      builder_ text, revision_ text, state_ jsonb, keys_ text[], rows_ jsonb) returns boolean language plpgsql
      security definer set search_path = pg_catalog as $$
    begin
      insert into library.zz_counts (scope, named, old, new, gone, added, payload_differs, only_other_columns_differ, artists,
        differing_artists, fields)
      with fresh as materialized (
        select item->>'artist_id' as a, item->>'album_key' as k, item->'payload' as p,
          jsonb_build_array(item->'artist_sort', item->'artist_display', item->'album_year', item->'album_sort') as o
        from jsonb_array_elements(rows_) item
      ), held as materialized (
        select artist_id as a, album_key as k, payload as p,
          jsonb_build_array(to_jsonb(artist_sort), artist_display, album_year, album_sort) as o
        from library.gallery_membership_entries
        where library_id = library_ and scope_key = scope_ and album_key = any(keys_)
      ), pairs as materialized (
        select coalesce(fresh.a, held.a) as a, fresh.a is null as gone, held.a is null as added,
          fresh.p is distinct from held.p as differs, fresh.o is distinct from held.o as others, fresh.p as np, held.p as op
        from fresh full join held on held.a = fresh.a and held.k = fresh.k
      )
      select scope_, cardinality(keys_), (select count(*) from held), (select count(*) from fresh),
        count(*) filter (where gone), count(*) filter (where added),
        count(*) filter (where differs and not gone and not added),
        count(*) filter (where others and not differs), count(distinct a), count(distinct a) filter (where differs or others),
        (select string_agg(field || ' ' || n, ', ' order by field) from (
           select field, count(*) as n from pairs, lateral jsonb_object_keys(np || op) field
           where not gone and not added and np -> field is distinct from op -> field group by field) f)
      from pairs;
      return library.zz_patch_gallery_membership(library_, scope_, expected_, generation_, builder_, revision_, state_, keys_, rows_);
    end $$;
    grant execute on function library.patch_gallery_membership({ARGUMENTS}) to public;
"""


def test_rows_of_a_patch(monkeypatch):
    from music_app.services import gallery_projection_postgres, library_browse_postgres, scoped_relation_projection
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
    out = open(OUT, "a", encoding="utf-8")
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": RUNTIME, "ALBUM_HAVEN_ALBUM_SEPARATION_PASS_ENABLED": "0"}
    adapter = PostgresScanCacheAdapter(config)
    isolatedPostgres.settle_maintenance(SETUP)
    # What a save or the pass queues for later is not part of it.
    monkeypatch.setattr(gallery_projection_postgres, "queue_journaled_relation_drain", lambda *_a, **_k: None, raising=False)
    if TREE == "head":
        from music_app.services import musicbrainz_corrections_postgres

        monkeypatch.setattr(musicbrainz_corrections_postgres, "request_correction_refresh", lambda *_a, **_k: None, raising=False)
    with isolatedPostgres._connect(SETUP) as db:
        db.execute("delete from library.local_relation_dirty_albums")
        if TREE == "head":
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
    if ROUND == 1:
        server.execute(COUNTING)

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
            server.execute("truncate library.zz_counts")
        profile = cProfile.Profile()
        if ROUND == 2:
            profile.enable()
        began = time.perf_counter()
        work()
        ms = (time.perf_counter() - began) * 1000
        profile.disable()
        if ROUND == 1:
            out.write(f"{TREE}: {label}\n")
            for row in server.execute("select left(scope, 8), named, old, new, gone, added, payload_differs, only_other_columns_differ,"
                                      " artists, differing_artists, fields from library.zz_counts order by id").fetchall():
                out.write("   view {} albums named {}: rows held {}, sent {}; gone {}, added {}, payload differs {}, only other columns {};"
                          " artists {}, of them differing {}; fields: {}\n".format(*row))
        elif ROUND == 2:
            text = io.StringIO()
            pstats.Stats(profile, stream=text).sort_stats("tottime").print_stats(22)
            out.write(f"PROFILE {TREE}: {label}, {ms:.0f} ms\n" + "\n".join(line[:170] for line in text.getvalue().splitlines() if line.strip()) + "\n")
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
        if TREE == "head":
            from music_app.services.album_separation_drain import drain
            from tests.py.test_album_bonus_join_apply_live import _record

            main, bonus = rows[:2]
            with isolatedPostgres._connect(SETUP) as db:
                db.execute("delete from library.album_separation_due")
                _record(db, main["library_id"], main, bonus)
                db.execute("select library.queue_album_separation(array_agg(%s::bigint), array_agg(id)) from unnest(%s::bigint[]) id",
                           (main["library_id"], [main["id"], bonus["id"]]))
            measured(f"{name}: a joined disc", lambda: drain(config, connect=isolatedPostgres._connect))
    out.write(f"{TREE} round {ROUND} done\n")
