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
// The albums the database holds are keyed from their rows; the albums the rescan adds (files other cases left in the
// shared library) from their files, read by the app's own tag reader. Both go through the app's own cover planner and
// query key, so each key is the one the rescan's cover pass looks up (FTC-ALBUM-DETAILS-023).
const REMEMBER = `
import json, os, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import psycopg
from music_app.services.cover_provider_cache import CoverSearchCache
from music_app.services.cover_provider_matching import MIN_AUTHORITATIVE_COVER_EDGE
from music_app.services.cover_refresh_jobs import _job_query_key
from music_app.services.cover_refresh_planning import build_cover_refresh_jobs
from music_app.services.cover_refresh_policy import automatic_cover_repair_minimum_edge
from music_app.services.library_audio_formats import LIBRARY_AUDIO_EXTENSIONS
from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
from music_app.services.metadata import read_metadata_for_file

database_url = os.environ["ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL"]
normalized = lambda value: os.path.normcase(os.path.normpath(os.path.abspath(value)))
keep_prefixes = [os.path.join(normalized(prefix), "") for prefix in json.loads(sys.argv[2])]
keep_albums = {(album["artist"], album["album"], str(album.get("year") or "")) for album in json.loads(sys.argv[3])}
kept = lambda path: any(normalized(path).startswith(prefix) for prefix in keep_prefixes)
repository = PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": database_url})
automatic_edge = automatic_cover_repair_minimum_edge()
entries, labels = {}, {}

def remember(job):
    identity = (str(job.get("artist") or ""), str(job.get("album") or ""), str(job.get("year") or ""))
    if identity in keep_albums:
        return
    user_controls_cover = str(job.get("cover_selection_origin") or "").casefold() == "user"
    key = _job_query_key(job)
    entries[key] = {
        "updated_at": time.time(), "missing": True,
        "minimum_cover_edge": MIN_AUTHORITATIVE_COVER_EDGE if user_controls_cover else automatic_edge,
        # Kept when the case switches the provider fixture's mode, which forgets every other answer.
        "e2e_rescan_scope": True,
    }
    labels[key] = " - ".join(part for part in identity if part)

after = (-1, 0)
while page := repository.albums_with_poor_art_page(minimum_edge=automatic_edge, after=after, limit=50):
    after = page[-1][0]
    for _position, _key, track_paths in page:
        if not track_paths or any(kept(path) for path in track_paths):
            continue
        for job in build_cover_refresh_jobs(repository.build_track_file_entries_by_paths(track_paths)):
            if job.get("needs_cover_fetch"):
                remember(job)

with psycopg.connect(database_url) as connection:
    roots = [row[0] for row in connection.execute(
        "select root_path from library.library_roots where is_active").fetchall()]
on_disk = {}
for root in roots:
    for folder, folders, files in os.walk(root):
        folders[:] = [name for name in folders if not name.startswith(".")]
        for name in files:
            if name.lower().endswith(LIBRARY_AUDIO_EXTENSIONS):
                file_path = os.path.join(folder, name)
                on_disk[normalized(file_path)] = file_path
indexed = {normalized(path) for path in repository.build_track_file_entries_by_paths(set(on_disk.values()))}
added = [path for key, path in on_disk.items() if key not in indexed and not kept(path)]
if added:
    # Whether one of them already has art is the rescan's to read; a miss for an album it never searches is unused.
    for job in build_cover_refresh_jobs({path: read_metadata_for_file(Path(path)) for path in added}):
        remember(job)

cache = CoverSearchCache(database_url)
previous = cache.get_many(entries)
for key, value in entries.items():
    cache.set(key, value)
cache.save()
print(json.dumps({"entries": entries, "labels": labels, "previous": previous}))
`;

// An app start seeds its own provider misses over these keys (P9-CI-033), so a restart is followed by this.
const REWRITE = `
import json, os, sys, time
sys.path.insert(0, sys.argv[1])
from music_app.services.cover_provider_cache import CoverSearchCache
entries = json.loads(sys.stdin.read())
cache = CoverSearchCache(os.environ["ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL"])
for key, value in entries.items():
    value["updated_at"] = time.time()
    cache.set(key, value)
cache.save()
print(json.dumps(entries))
`;

const READ = `
import json, os, sys
sys.path.insert(0, sys.argv[1])
from music_app.services.cover_provider_cache import CoverSearchCache
keys = json.loads(sys.stdin.read())
print(json.dumps(CoverSearchCache(os.environ["ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL"]).get_many(keys)))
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

async function runPython(script, input = null) {
  setupDatabaseUrl();
  const child = execFileAsync(resolvePlaywrightPython(process.env), ['-c', script, REPOSITORY_ROOT], {
    encoding: 'utf8', windowsHide: true, maxBuffer: 16 * 1024 * 1024,
  });
  child.child.stdin.end(input === null ? '' : JSON.stringify(input));
  return (await child).stdout;
}

/**
 * Records a recent "nothing found" for every other album a rescan's cover lookup would search. Call it with the
 * app running, and `reapply` after each restart: a start rewrites these misses as its own seed. Before `restore`,
 * `expectOnlyOwnedAlbumsSearched` fails naming any other album a cover pass searched since.
 */
export async function rememberRecentCoverMissesExcept({ trackPathPrefixes = [], albums = [] } = {}) {
  setupDatabaseUrl();
  const { stdout } = await execFileAsync(resolvePlaywrightPython(process.env), [
    '-c', REMEMBER, REPOSITORY_ROOT, JSON.stringify(trackPathPrefixes), JSON.stringify(albums),
  ], { encoding: 'utf8', windowsHide: true, maxBuffer: 16 * 1024 * 1024 });
  const { entries: written, labels, previous } = JSON.parse(stdout);
  let entries = written;
  return {
    async reapply() {
      entries = JSON.parse(await runPython(REWRITE, entries));
    },
    async expectOnlyOwnedAlbumsSearched() {
      const current = JSON.parse(await runPython(READ, Object.keys(entries)));
      const searched = Object.keys(entries)
        .filter((key) => current[key]?.updated_at !== entries[key].updated_at || current[key]?.e2e_rescan_scope !== true)
        .map((key) => labels[key] || key);
      if (searched.length) {
        throw new Error(`The cover pass searched ${searched.length} album(s) this case does not own: ${searched.join('; ')}`);
      }
    },
    async restore() {
      await runPython(RESTORE, { keys: Object.keys(entries), previous });
    },
  };
}
