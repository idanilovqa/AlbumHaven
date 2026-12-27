"""Scratch, not for commit: one library, the same in every tree, left behind as its own database copy."""
import json, os, subprocess, time
from tests.py.test_album_details_stored_duplicates_postgres import _album_key
from tests.py.test_isolated_postgres_live import _finish_live_reconciliation, watcher_repair_inventory  # noqa: F401
from tests.py.live_route_scans import add_filler_tracks
from tests.e2e.support import isolatedPostgres as pg

U = "00000000-0000-4000-8000-%012d"

def test_seed(watcher_repair_inventory):
    f = watcher_repair_inventory; name = os.environ["TREE_NAME"]; t = time.perf_counter()
    step = lambda what: print("SEED", name, what, round(time.perf_counter() - t, 1), flush=True)
    firsts, entries = [], []
    for album in range(40):
        for n in range(1, 13):
            e = f.entry(f"Owner/Album {album:02d}/{n:02d}.flac", album=f"Album {album:02d}")
            e.update(track_number=n, title=f"Song {album:02d}-{n:02d}"); entries.append(e)
            if n == 1: firsts.append(e)
    f.seed(*entries); step("albums")
    add_filler_tracks(f, 8000); step("filler")
    keys = [_album_key(f, e) for e in firsts]
    with pg._connect(f.setup_url) as c:
        has = lambda table, column=None: bool(c.execute("select 1 from information_schema.columns where table_schema || '.' || table_name = %s and (%s::text is null or column_name = %s) limit 1", (table, column, column)).fetchone())
        if has("library.local_album_musicbrainz_releases"):
            c.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at) values (%s, 'Night Roads', now())", (U % 441,))
            c.execute("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, refreshed_at) values (%s, %s, 'Night Roads', now())", (U % 442, U % 441))
            c.execute("""insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid, release_mbid, match_quality, decision_source, matcher_version, observed_at)
                select library_id, album_key, 'release', %s, %s, 'order_exact', 'automatic', 9, now() from library.local_albums where album_key = any(%s)""", (U % 441, U % 442, keys))
            step("matches")
        if has("library.local_album_musicbrainz_releases", "track_recordings"):
            c.execute("insert into integration.musicbrainz_recording_covers select gen_random_uuid(), case when n % 5 = 0 then gen_random_uuid() end, now() from generate_series(1, 60000) n")
            c.execute("insert into integration.musicbrainz_work_originals (work_mbid, state, original_artist_credit) select cover_of_work_mbid, 'found', 'Ironvale' from integration.musicbrainz_recording_covers where cover_of_work_mbid is not null")
            c.execute("""update library.local_album_musicbrainz_releases set track_recordings = (select jsonb_agg(jsonb_build_object('disc_number', 1, 'track_number', n, 'recording_mbid', recording_mbid))
                from (select recording_mbid, row_number() over () n from integration.musicbrainz_recording_covers where cover_of_work_mbid is not null limit 12) picked)""")
            step("covers")
    _finish_live_reconciliation(f.config); step("reconciled")
    with pg._connect(f.setup_url) as c: c.execute("analyze")
    with open(os.environ["TREE_KEYS"], "w") as out: json.dump({"keys": keys, "music": f.roots[0]["path"]}, out)
    pg.quiesce_background_executors()
    from music_app.services.postgres_connections import close_pools
    close_pools()
    psql = ["C:/PostgreSQL/18/bin/psql.exe", "-X", "-w", "-h", "127.0.0.1", "-p", "56541", "-U", "postgres", "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-c"]
    db = f"album_haven_ci_tree{name}"; source = f.setup_url.rsplit("/", 1)[1]
    subprocess.run(psql + [f"drop database if exists {db}"], check=True)
    subprocess.run(psql + [f"select pg_terminate_backend(pid) from pg_stat_activity where datname = '{source}'"], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(psql + [f"create database {db} template {source} owner album_haven_migrator_gen"], check=True)
    subprocess.run(psql + [f"grant connect, temporary on database {db} to album_haven_app_gen"], check=True)
    step("copied")
