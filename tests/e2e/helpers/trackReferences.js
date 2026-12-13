import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { createRequire } from 'node:module';
import { resolveIsolatedE2ESetupConnection } from './isolatedPostgresConnection.js';

const require = createRequire(import.meta.url);
const { resolvePlaywrightPython } = require('../../../scripts/playwright-python.cjs');
const execFileAsync = promisify(execFile);

// Pages, payloads and requests name track files only by opaque reference. Tests that must assert
// which fixture file a reference names read the server's own mapping from the isolated E2E
// database (never from the page). A fixture file of the library's inventory that no page has
// named yet is named here exactly as the server names it on first use.
const LOOKUP = `
import json, os, sys
import psycopg
references = json.loads(sys.argv[1])
paths = json.loads(sys.argv[2])
with psycopg.connect(os.environ["ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL"]) as connection:
    if paths:
        connection.execute(
            "insert into library.track_references (library_id, private_path)"
            " select t.library_id, f.private_path from library.local_track_files f"
            " join library.local_tracks t on t.id = f.track_id where f.private_path = any(%s)"
            " on conflict (library_id, private_path) do nothing", (paths,))
    rows = connection.execute(
        "select reference, private_path from library.track_references"
        " where reference = any(%s) or private_path = any(%s)", (references, paths)).fetchall()
print(json.dumps([[reference, path] for reference, path in rows]))
`;

async function lookup(references, paths) {
  resolveIsolatedE2ESetupConnection(String(process.env.ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL || '').trim());
  const { stdout } = await execFileAsync(
    resolvePlaywrightPython(process.env),
    ['-c', LOOKUP, JSON.stringify(references), JSON.stringify(paths)],
    { encoding: 'utf8', windowsHide: true },
  );
  return JSON.parse(stdout);
}

// `Map<path, reference>` for those of [trackPaths] that are track files of the fixture library.
export async function trackReferencesForPaths(trackPaths) {
  const paths = [...new Set(Array.from(trackPaths || [], value => String(value || '').trim()).filter(Boolean))];
  if (!paths.length) return new Map();
  return new Map((await lookup([], paths)).map(([reference, path]) => [path, reference]));
}

// The reference of [trackPath], or '' when it is not a track file of the fixture library.
export async function trackReferenceForPath(trackPath) {
  return (await trackReferencesForPaths([trackPath])).get(String(trackPath || '').trim()) || '';
}

// `Map<reference, path>` for the known ones of [references].
export async function trackPathsForReferences(references) {
  const values = [...new Set(Array.from(references || [], value => String(value || '').trim()).filter(Boolean))];
  if (!values.length) return new Map();
  return new Map(await lookup(values, []));
}

const REFERENCE_VALUE = /^([A-Za-z0-9_-]{22})((?:::.*)?)$/su;

function collectReferences(value, found) {
  if (typeof value === 'string') {
    const match = value.match(REFERENCE_VALUE);
    if (match) found.add(match[1]);
  } else if (Array.isArray(value)) {
    value.forEach(item => collectReferences(item, found));
  } else if (value && typeof value === 'object') {
    Object.entries(value).forEach(([key, item]) => { collectReferences(key, found); collectReferences(item, found); });
  }
  return found;
}

function replaceReferences(value, paths) {
  const named = (text) => {
    const match = text.match(REFERENCE_VALUE);
    return match && paths.has(match[1]) ? `${paths.get(match[1])}${match[2]}` : text;
  };
  if (typeof value === 'string') return named(value);
  if (Array.isArray(value)) return value.map(item => replaceReferences(item, paths));
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.entries(value).map(([key, item]) => [named(key), replaceReferences(item, paths)]));
  }
  return value;
}

// A copy of [value] (a payload, a row, a list of DOM-read values) with every track reference in
// it, whole or before a `::` suffix, as a value or a key, replaced by the fixture file it names.
export async function withTrackPaths(value) {
  const references = collectReferences(value, new Set());
  return references.size ? replaceReferences(value, await trackPathsForReferences(references)) : value;
}

// `Map<reference, file name>` for the known ones of [references]. Without the isolated setup
// database (configs that never read file names) every name is unknown.
export async function trackFileNames(references) {
  if (!String(process.env.ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL || '').trim()) return new Map();
  const paths = await trackPathsForReferences(references);
  return new Map([...paths].map(([reference, path]) => [reference, path.split(/[\\/]/u).pop()]));
}

// The fixture file [reference] names, or '' for an empty or unknown reference.
export async function trackPathForReference(reference) {
  return (await trackPathsForReferences([reference])).get(String(reference || '').trim()) || '';
}
