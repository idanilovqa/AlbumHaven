import { randomUUID } from 'node:crypto';
import { execFile } from 'node:child_process';
import { existsSync } from 'node:fs';
import fs from 'node:fs/promises';
import { createRequire } from 'node:module';
import path from 'node:path';
import { promisify } from 'node:util';
import { fileURLToPath } from 'node:url';

import { resolveWritableFixtureMediaRoot } from './fixtureMediaRoot.js';
import { resolveIsolatedE2ESetupConnection } from './isolatedPostgresConnection.js';

const require = createRequire(import.meta.url);
const { resolvePlaywrightPython } = require('../../../scripts/playwright-python.cjs');
const execFileAsync = promisify(execFile);
const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..', '..');

// A two-song album whose title tags lack the capitals its release has: each song's title is one automatic change.
export const WRITE_UNDO_SONGS = [
  { tagged: 'amber field', released: 'Amber Field' },
  { tagged: 'quiet water', released: 'Quiet Water' },
];
export const WRITE_UNDO_YEAR = '2012';

// Each song a file of its own: a 3 s tone, tagged with its title in lower case.
const GENERATE = String.raw`
import json, subprocess, sys
from pathlib import Path
from music_app.services.ffmpeg_runtime import resolve_ffmpeg_executable

folder, artist, album, year = Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
songs, cover_pixels = json.loads(sys.argv[5]), int(sys.argv[6])
folder.mkdir(parents=True)
if cover_pixels:
    from PIL import Image
    Image.new("RGB", (cover_pixels, cover_pixels), "teal").save(folder / "cover.jpg")
files = []
for number, song in enumerate(songs, start=1):
    audio = folder / f"{number:02d} - {song['released']}.mp3"
    subprocess.run([resolve_ffmpeg_executable(), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"sine=frequency={330 + 110 * number}:sample_rate=44100:duration=3", "-c:a", "libmp3lame",
                    "-metadata", f"artist={artist}", "-metadata", f"album_artist={artist}", "-metadata", f"album={album}",
                    "-metadata", f"title={song['tagged']}", "-metadata", f"track={number}", "-metadata", f"date={year}",
                    str(audio)], check=True, capture_output=True, timeout=120)
    files.append(str(audio))
print(json.dumps({"files": files}))
`;

// After a scan indexed it: the album matched to its release, and its Edits Queue rows compared, as after a matching
// run.
const MATCH = String.raw`
import json, sys, time
import psycopg
from psycopg.rows import dict_row
from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository

database_url, audio, artist, album, group, release = sys.argv[1:7]
songs, held = json.loads(sys.argv[7]), int(sys.argv[8])  # artist: the one the release credits
connect = lambda url: psycopg.connect(url, row_factory=dict_row)
with connect(database_url) as connection:
    found = connection.execute(
        "select albums.id, albums.album_key from library.local_track_files files"
        " join library.local_tracks tracks on tracks.id = files.track_id"
        " join library.local_albums albums on albums.id = tracks.album_id where files.private_path = %s",
        (audio,)).fetchone()
    credit = [{"name": artist, "artist_name": artist, "join_phrase": ""}]
    media = [{"position": 1, "tracks": [{"position": number, "title": song["released"], "artist_credit": credit,
                                        "length": 3000} for number, song in enumerate(songs, start=1)]}]
    connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, primary_type, refreshed_at)"
                       " values (%s, %s, 'Album', now())", (group, album))
    connection.execute("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit,"
                       " media, refreshed_at) values (%s, %s, %s, %s, %s, now())",
                       (release, group, album, json.dumps(credit), json.dumps(media)))
    # The app runs with its workers on: its matcher may have stored its own decision for the new album already, and
    # would decide the album again under an older matcher version. The fixture's decision replaces it, pinned, and
    # the flags it raised go with it, as when a release is chosen in the app. A run at work ends first.
    deadline = time.monotonic() + 60
    while connection.execute(
            "select 1 from ops.metadata_enrichment_jobs jobs join library.local_albums albums"
            " on albums.library_id = jobs.library_id and albums.artist_id = jobs.local_artist_id"
            " where albums.id = %s and jobs.state = 'leased' limit 1", (found["id"],)).fetchone():
        connection.commit()
        if time.monotonic() > deadline:
            raise RuntimeError("the matcher is still at work on the fixture's artist after 60 s")
        time.sleep(0.25)
    connection.execute("delete from library.musicbrainz_contribution_flags flags using library.local_albums albums"
                       " where albums.id = %s and flags.library_id = albums.library_id"
                       " and flags.album_key = albums.album_key and flags.target_kind = 'album'"
                       " and flags.source = 'automatic'", (found["id"],))
    connection.execute("delete from library.local_album_musicbrainz_releases decided using library.local_albums albums"
                       " where albums.id = %s and decided.library_id = albums.library_id"
                       " and decided.album_key = albums.album_key", (found["id"],))
    connection.execute(
        "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
        " release_mbid, matcher_version, observed_at, match_quality, signals, track_pairing, unpaired_release_positions)"
        " select library_id, album_key, 'release', %s, %s, 999, now(), 'order_exact', array['durations'], %s, %s"
        " from library.local_albums where id = %s", (group, release, json.dumps(
            [{"disc_number": 1, "track_number": number, "release_disc": 1, "release_position": number,
              "length_delta_s": 0, "joined": False} for number in range(1, held + 1)] if held < len(songs) else []),
            json.dumps([{"release_disc": 1, "release_position": number} for number in range(held + 1, len(songs) + 1)]),
            found["id"]))
MusicBrainzCorrectionsPostgresRepository(
    {"ALBUM_HAVEN_APP_DATABASE_URL": database_url}, connect=connect).refresh(album_ids=[found["id"]])
print(json.dumps({"albumKey": found["album_key"]}))
`;

// Each file's title tag, as the file holds it.
const READ_TITLES = String.raw`
import json, sys
from mutagen.id3 import ID3

print(json.dumps({"titles": [str(ID3(path)["TIT2"].text[0]) for path in json.loads(sys.argv[1])]}))
`;

async function runPython(script, args) {
  const { stdout } = await execFileAsync(resolvePlaywrightPython(process.env), ['-c', script, ...args],
    { cwd: repoRoot, encoding: 'utf8', windowsHide: true, maxBuffer: 1024 * 1024 });
  return JSON.parse(stdout.trim().split(/\r?\n/).at(-1));
}

// Made while the app is stopped, before the scan that indexes it. Another case names its own folder and album title
// (`title` goes before the album's own token); `coverPixels` puts a square picture of that size beside the songs.
export async function createWriteUndoFixture({
  caseFolder = 'edits-queue-write-clear-undo', title = 'Lantern Quay', coverPixels = 0,
} = {}) {
  const token = randomUUID().replaceAll('-', '').slice(0, 8);
  const artist = `Marlow Kite E2E ${token}`;
  const album = `${title} ${token}`;
  // This case's own copy (test-data-matrix.json).
  const owned = path.join(resolveWritableFixtureMediaRoot(), 'cases', caseFolder);
  const { files } = await runPython(GENERATE, [path.join(owned, artist, album), artist, album, WRITE_UNDO_YEAR,
    JSON.stringify(WRITE_UNDO_SONGS), String(coverPixels)]);
  return { owned, artist, album, files, token };
}

// Matches the scanned album to its release; each song's title change is then applied in the Edits Queue. A `missing`
// song is on the release after the album's own, so Problematic Files lists the album for it. With `releasedArtist` the
// release credits another artist for the album and every song: that name applies to them all. `crossed`: each song is
// matched to the place where the release has the other one's title.
export async function matchWriteUndoFixture(fixture, { missing = null, releasedArtist = fixture.artist, crossed = false } = {}) {
  const databaseUrl = String(process.env.DATABASE_MIGRATOR_URL || '').trim();
  resolveIsolatedE2ESetupConnection(databaseUrl);
  const group = `00000000-0000-4000-8000-${fixture.token.padStart(12, '0')}`;
  const release = `00000000-0000-4000-9000-${fixture.token.padStart(12, '0')}`;
  const songs = crossed ? WRITE_UNDO_SONGS.toReversed() : WRITE_UNDO_SONGS;
  const { albumKey } = await runPython(MATCH, [databaseUrl, fixture.files[0], releasedArtist, fixture.album, group,
    release, JSON.stringify(missing ? [...songs, { released: missing }] : songs),
    String(WRITE_UNDO_SONGS.length)]);
  return albumKey;
}

export async function readWriteUndoTitles(fixture) {
  return (await runPython(READ_TITLES, [JSON.stringify(fixture.files)])).titles;
}

export async function removeWriteUndoFixture(fixture) {
  if (existsSync(fixture.owned)) await fs.rm(fixture.owned, { recursive: true });
}
