import { execFile } from 'node:child_process';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { resolveIsolatedE2ESetupConnection } from './isolatedPostgresConnection.js';

const require = createRequire(import.meta.url);
const { resolvePlaywrightPython } = require('../../../scripts/playwright-python.cjs');
const execFileAsync = promisify(execFile);
const REPOSITORY_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..', '..');

// After a user-started rescan the app searches every album with missing or poor art whose last search did not
// recently find nothing (owner, 2026-11-29 and 2026-12-04), at Apple's 1.5 s pace. The shared functional library
// has about 60 such albums; a case that only proves its own albums' behavior records, through the app's own
// cover cache, that the others were just searched without a match, as a library that already had its automatic
// pass looks. The rescan's cover lookup then searches only the case's albums (owner, 2026-12-04: "just having 2 albums is
// enough to test the logic").
const REMEMBER = `
import json, os, sys, time
sys.path.insert(0, sys.argv[1])
from music_app.services.cover_provider_cache import CoverSearchCache
from music_app.services.cover_provider_matching import MIN_AUTHORITATIVE_COVER_EDGE
from music_app.services.cover_refresh_jobs import _job_query_key
from music_app.services.cover_refresh_planning import build_cover_refresh_jobs
from music_app.services.cover_refresh_policy import automatic_cover_repair_minimum_edge
from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

database_url = os.environ["ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL"]
keep_prefixes = [os.path.join(os.path.abspath(prefix), "") for prefix in json.loads(sys.argv[2])]
keep_albums = {(album["artist"], album["album"], str(album.get("year") or "")) for album in json.loads(sys.argv[3])}
repository = PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": database_url})
automatic_edge = automatic_cover_repair_minimum_edge()
entries, after = {}, (-1, 0)
while page := repository.albums_with_poor_art_page(minimum_edge=automatic_edge, after=after, limit=50):
    after = page[-1][0]
    for _position, _key, track_paths in page:
        if not track_paths or any(path.startswith(prefix) for path in track_paths for prefix in keep_prefixes):
            continue
        for job in build_cover_refresh_jobs(repository.build_track_file_entries_by_paths(track_paths)):
            identity = (str(job.get("artist") or ""), str(job.get("album") or ""), str(job.get("year") or ""))
            if not job.get("needs_cover_fetch") or identity in keep_albums:
                continue
            user_controls_cover = str(job.get("cover_selection_origin") or "").casefold() == "user"
            entries[_job_query_key(job)] = {
                "updated_at": time.time(), "missing": True,
                "minimum_cover_edge": MIN_AUTHORITATIVE_COVER_EDGE if user_controls_cover else automatic_edge,
                # Kept when the case switches the provider fixture's mode, which forgets every other answer.
                "e2e_rescan_scope": True,
            }
cache = CoverSearchCache(database_url)
previous = cache.get_many(entries)
for key, value in entries.items():
    cache.set(key, value)
cache.save()
print(json.dumps({"keys": sorted(entries), "previous": previous}))
`;

const RESTORE = `
import json, os, sys
import psycopg
from psycopg.types.json import Jsonb
state = json.loads(sys.stdin.read())
with psycopg.connect(os.environ["ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL"]) as connection:
    connection.execute("delete from library.cover_provider_cache_entries where cache_key = any(%s)",
                       ([key for key in state["keys"] if key not in state["previous"]],))
    for key, payload in state["previous"].items():
        connection.execute("update library.cover_provider_cache_entries set payload = %s where cache_key = %s",
                           (Jsonb(payload), key))
`;

function setupDatabaseUrl() {
  const databaseUrl = String(process.env.ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL || '').trim();
  resolveIsolatedE2ESetupConnection(databaseUrl);
  return databaseUrl;
}

/** Records a recent "nothing found" for every other album a rescan's cover lookup would search; returns its restore. */
export async function rememberRecentCoverMissesExcept({ trackPathPrefixes = [], albums = [] } = {}) {
  setupDatabaseUrl();
  const { stdout } = await execFileAsync(resolvePlaywrightPython(process.env), [
    '-c', REMEMBER, REPOSITORY_ROOT, JSON.stringify(trackPathPrefixes), JSON.stringify(albums),
  ], { encoding: 'utf8', windowsHide: true, maxBuffer: 16 * 1024 * 1024 });
  const state = JSON.parse(stdout);
  return async function restoreRecentCoverMisses() {
    setupDatabaseUrl();
    const child = execFileAsync(resolvePlaywrightPython(process.env), ['-c', RESTORE], {
      encoding: 'utf8', windowsHide: true,
    });
    child.child.stdin.end(JSON.stringify(state));
    await child;
  };
}
