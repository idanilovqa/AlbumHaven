// Two albums of one invented artist in generated fixture media, for the bonus-only join (migration 0484): "Glass
// Harbor" with three songs and "Glass Harbor Bonus Disc" with two. The join itself is the matcher's decision; a
// case stores one for the scanned albums (recordBonusJoin), as the matcher writes it, and the app's own pass
// applies it. Everything is owned by the artist name and removed with its folder.
import { execFile } from 'node:child_process';
import fs from 'node:fs/promises';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { resolveWritableFixtureMediaRoot } from './fixtureMediaRoot.js';
import { resolveIsolatedE2ESetupConnection } from './isolatedPostgresConnection.js';

const require = createRequire(import.meta.url);
const { resolvePlaywrightPython } = require('../../../scripts/playwright-python.cjs');
const execFileAsync = promisify(execFile);
const REPOSITORY_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..', '..');
const OWNER_NAME = /^E2E Bonus Join [a-z0-9]+$/u;

export const BONUS_JOIN_MAIN = { title: 'Glass Harbor', songs: ['Harbor Song 1', 'Harbor Song 2', 'Harbor Song 3'] };
export const BONUS_JOIN_BONUS = { title: 'Glass Harbor Bonus Disc', songs: ['Bonus Song 1', 'Bonus Song 2'], files: ['01.mp3', '02.mp3'] };
// An album of eleven songs, with either four songs that fill a bonus disc of its edition, or a card of four more
// tagged "Bonus EP", which its edition lists after the eleven.
export const BONUS_JOIN_ELEVEN = { title: 'Quiet Engines', songs: Array.from({ length: 11 }, (_song, index) => `Engine Song ${index + 1}`) };
export const BONUS_JOIN_DISC = { title: 'Quiet Engines Bonus Disc', songs: ['Spare Song 1', 'Spare Song 2', 'Spare Song 3', 'Spare Song 4'] };
export const BONUS_JOIN_EP = { title: 'Bonus EP', songs: ['Idle Song 1', 'Idle Song 2', 'Idle Song 3', 'Idle Song 4'] };

const GENERATE = `
import json, shutil, sys
from pathlib import Path
from mutagen.id3 import ID3, TALB, TPE1, TPE2, TIT2, TRCK, TDRC
from PIL import Image
root = Path(sys.argv[1]).resolve(strict=True)
owner = root / sys.argv[2]
if owner.exists():
    raise RuntimeError("Owned bonus join fixture already exists")
source = next(root.rglob("*.mp3"), None)
if source is None:
    raise RuntimeError("The bonus join fixture requires one generated MP3 source")
owner.mkdir()
for album, songs, color in json.loads(sys.argv[3]):
    folder = owner / album
    folder.mkdir()
    for number, title in enumerate(songs, start=1):
        destination = folder / f"{number:02d}.mp3"
        shutil.copyfile(source, destination)
        tags = ID3(destination)
        tags.clear()
        for frame in [TALB(encoding=3,text=[album]),TPE1(encoding=3,text=[sys.argv[2]]),TPE2(encoding=3,text=[sys.argv[2]]),
                      TIT2(encoding=3,text=[title]),TRCK(encoding=3,text=[str(number)]),TDRC(encoding=3,text=["2026"])]:
            tags.add(frame)
        tags.save(destination)
    Image.new("RGB",(1600,1600),color).save(folder/"cover.png")
print(json.dumps({"owner": str(owner)}))
`;

export async function createBonusJoinFixture(artist, { main = BONUS_JOIN_MAIN, bonus = BONUS_JOIN_BONUS } = {}) {
  if (!OWNER_NAME.test(artist)) throw new Error('Invalid fixture ownership name');
  const mediaRoot = resolveWritableFixtureMediaRoot();
  const albums = [[main.title, main.songs, 'teal'], [bonus.title, bonus.songs, 'navy']];
  const { stdout } = await execFileAsync(resolvePlaywrightPython(process.env),
    ['-c', GENERATE, mediaRoot, artist, JSON.stringify(albums)], { encoding: 'utf8', windowsHide: true });
  return { ...JSON.parse(stdout), artist, mediaRoot, main, bonus };
}

export async function removeBonusJoinFixture(fixture) {
  const resolved = path.resolve(fixture.owner);
  if (path.dirname(resolved) !== path.resolve(fixture.mediaRoot) || !OWNER_NAME.test(path.basename(resolved))) {
    throw new Error('Unsafe fixture removal');
  }
  await fs.rm(resolved, { recursive: true });
}

// Stores the join of the fixture's two scanned albums as the matcher's result write stores one: the bonus album's
// songs, both sides' song signatures (the app's own songs_signature) and the main album's key. The write queues
// both albums for the separation pass, which the next scan starts. The songs' places on the join's edition are
// stored as the matcher stores them: on its bonus disc (bonusDisc), else after the main album's songs on disc 1.
const RECORD = `
import json, os, sys, uuid
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import psycopg
from psycopg.rows import dict_row
from music_app.services.album_bonus_joins import songs_signature
owner = Path(sys.argv[2]).resolve(strict=True)
if not owner.name.startswith("E2E Bonus Join "):
    raise RuntimeError("A bonus join is recorded only for test-owned media")
def album(connection, title):
    rows = connection.execute("""
        select distinct albums.library_id, albums.id, albums.album_key from library.local_albums albums
        join library.local_tracks tracks on tracks.album_id = albums.id
        join library.local_track_files files on files.track_id = tracks.id
        where starts_with(files.private_path, %s) and albums.title = %s
    """, (str(owner / title) + os.sep, title)).fetchall()
    if len(rows) != 1:
        raise RuntimeError(f"Expected one scanned fixture album named {title}, found {len(rows)}")
    songs = connection.execute(
        "select id, title, disc_number, track_number, duration_seconds from library.local_tracks"
        " where album_id = %s order by id", (rows[0]["id"],)).fetchall()
    return rows[0], songs
with psycopg.connect(os.environ["ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL"], row_factory=dict_row) as connection:
    main, main_songs = album(connection, sys.argv[3])
    bonus, bonus_songs = album(connection, sys.argv[4])
    if len(main_songs) != int(sys.argv[5]) or len(bonus_songs) != int(sys.argv[6]):
        raise RuntimeError("The scanned fixture albums do not hold their own songs")
    bonus_disc = int(sys.argv[7]) if sys.argv[7] else None
    in_order = sorted(bonus_songs, key=lambda song: song["track_number"])
    places = [{"track_id": song["id"], "disc": bonus_disc or 1,
               "position": place if bonus_disc else len(main_songs) + place}
              for place, song in enumerate(in_order, start=1)]
    connection.execute("""
        insert into library.album_bonus_joins (library_id, bonus_album_key, state, reason, main_album_key,
          release_mbid, bonus_track_ids, bonus_signature, main_signature, bonus_places, bonus_disc)
        values (%s, %s, 'joined', null, %s, %s, %s, %s, %s, %s::jsonb, %s)
    """, (main["library_id"], bonus["album_key"], main["album_key"], str(uuid.uuid4()),
          [song["id"] for song in bonus_songs], songs_signature(bonus_songs), songs_signature(main_songs),
          json.dumps(places), bonus_disc))
    connection.commit()
print(json.dumps({"mainAlbumKey": main["album_key"], "bonusAlbumKey": bonus["album_key"]}))
`;

export async function recordBonusJoin(fixture, { bonusDisc = null } = {}) {
  resolveIsolatedE2ESetupConnection(String(process.env.ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL || '').trim());
  const owned = path.resolve(fixture.owner);
  if (path.dirname(owned) !== path.resolve(fixture.mediaRoot) || !OWNER_NAME.test(path.basename(owned))) {
    throw new Error('A bonus join is recorded only for test-owned media');
  }
  const { stdout } = await execFileAsync(resolvePlaywrightPython(process.env), ['-c', RECORD, REPOSITORY_ROOT, owned,
    fixture.main.title, fixture.bonus.title, String(fixture.main.songs.length), String(fixture.bonus.songs.length),
    bonusDisc ? String(bonusDisc) : ''],
  { encoding: 'utf8', windowsHide: true });
  return JSON.parse(stdout);
}
