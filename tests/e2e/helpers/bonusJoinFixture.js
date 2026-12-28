// Two albums of one invented artist in generated fixture media, for the bonus-only join (migration 0484): "Glass
// Harbor" with three songs and "Glass Harbor Bonus Disc" with two, numbered on from 4. The join itself is the matcher's decision; a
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
export const BONUS_JOIN_BONUS = { title: 'Glass Harbor Bonus Disc', songs: ['Bonus Song 1', 'Bonus Song 2'], firstNumber: 4, files: ['04.mp3', '05.mp3'] };
// An album of eleven songs, with four songs numbered from 1 again that fill a disc of its edition; or a card
// "Bonus EP" of four, numbered from 1 too, which its edition lists after the eleven on one disc; or four songs
// numbered on from 12.
export const BONUS_JOIN_ELEVEN = { title: 'Quiet Engines', songs: Array.from({ length: 11 }, (_song, index) => `Engine Song ${index + 1}`) };
export const BONUS_JOIN_DISC = { title: 'Quiet Engines Bonus Disc', songs: ['Spare Song 1', 'Spare Song 2', 'Spare Song 3', 'Spare Song 4'] };
export const BONUS_JOIN_EP = { title: 'Bonus EP', songs: ['Idle Song 1', 'Idle Song 2', 'Idle Song 3', 'Idle Song 4'] };
// An extra disc with a name of its own that says nothing of a bonus. Its songs last over 30 s, so each is scrobbled.
// One song of the album has no artist tag.
export const BONUS_JOIN_UNTAGGED = { title: 'Glass Harbor', songs: ['Harbor Song 1', 'Harbor Song 2', 'Harbor Song 3'], noArtist: [2] };
export const BONUS_JOIN_NAMED = { title: 'Night Ferry Tapes', songs: ['Ferry Song 1', 'Ferry Song 2'], long: true };
export const BONUS_JOIN_CONTINUED = { title: 'Quiet Engines Extras', songs: ['Late Song 1', 'Late Song 2', 'Late Song 3', 'Late Song 4'], firstNumber: 12 };

const GENERATE = `
import json, shutil, sys
from pathlib import Path
from mutagen.mp3 import MP3
from mutagen.id3 import ID3, TALB, TPE1, TPE2, TIT2, TRCK, TDRC
from PIL import Image
root = Path(sys.argv[1]).resolve(strict=True)
owner = root / sys.argv[2]
if owner.exists():
    raise RuntimeError("Owned bonus join fixture already exists")
source = next(root.rglob("*.mp3"), None)
long_source = next((path for path in sorted((root / "Album Haven Last.fm Fixture" / "Signed Scrobble Journey").glob("*.mp3"))
                    if MP3(path).info.length > 31), None)
if source is None or (long_source is None and any(album[4] for album in json.loads(sys.argv[3]))):
    raise RuntimeError("The bonus join fixture requires one generated MP3 source")
owner.mkdir()
for album, songs, first, color, long, no_artist in json.loads(sys.argv[3]):
    folder = owner / album
    folder.mkdir()
    for number, title in enumerate(songs, start=first):
        destination = folder / f"{number:02d}.mp3"
        shutil.copyfile(long_source if long else source, destination)
        tags = ID3(destination)
        tags.clear()
        for frame in [TALB(encoding=3,text=[album]),TPE1(encoding=3,text=[sys.argv[2]]),TPE2(encoding=3,text=[sys.argv[2]]),
                      TIT2(encoding=3,text=[title]),TRCK(encoding=3,text=[str(number)]),TDRC(encoding=3,text=["2026"])]:
            if number not in no_artist or not isinstance(frame, (TPE1, TPE2)):
                tags.add(frame)
        tags.save(destination)
    Image.new("RGB",(1600,1600),color).save(folder/"cover.png")
print(json.dumps({"owner": str(owner)}))
`;

export async function createBonusJoinFixture(artist, { main = BONUS_JOIN_MAIN, bonus = BONUS_JOIN_BONUS } = {}) {
  if (!OWNER_NAME.test(artist)) throw new Error('Invalid fixture ownership name');
  const mediaRoot = resolveWritableFixtureMediaRoot();
  const albums = [[main, 'teal'], [bonus, 'navy']].map(([album, color]) => (
    [album.title, album.songs, album.firstNumber || 1, color, Boolean(album.long), album.noArtist || []]));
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
// stored as the matcher stores them: on a disc of their own (editionDisc), else after the main album's songs on
// disc 1. Files numbered from 1 again are a bonus disc of the album, disc 2; files numbered on are loose songs.
// With discTitles the join's edition is stored too, as a MusicBrainz release whose discs have these titles.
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
    edition_disc = int(sys.argv[7]) if sys.argv[7] else None
    bonus_disc = 2 if min(song["track_number"] for song in bonus_songs) == 1 else None
    in_order = sorted(bonus_songs, key=lambda song: song["track_number"])
    places = [{"track_id": song["id"], "disc": edition_disc or 1,
               "position": place if edition_disc else len(main_songs) + place}
              for place, song in enumerate(in_order, start=1)]
    release, disc_titles = str(uuid.uuid4()), json.loads(sys.argv[8])
    if disc_titles:
        group = str(uuid.uuid4())
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, %s, now())", (group, sys.argv[3]))
        connection.execute("""
            insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit, media, refreshed_at)
            values (%s, %s, %s, '[]', %s::jsonb, now())
        """, (release, group, sys.argv[3], json.dumps([{"position": place, "title": title, "tracks": []}
                                                      for place, title in enumerate(disc_titles, start=1)])))
    connection.execute("""
        insert into library.album_bonus_joins (library_id, bonus_album_key, state, reason, main_album_key,
          release_mbid, bonus_track_ids, bonus_signature, main_signature, bonus_places, bonus_disc)
        values (%s, %s, 'joined', null, %s, %s, %s, %s, %s, %s::jsonb, %s)
    """, (main["library_id"], bonus["album_key"], main["album_key"], release,
          [song["id"] for song in bonus_songs], songs_signature(bonus_songs), songs_signature(main_songs),
          json.dumps(places), bonus_disc))
    connection.commit()
print(json.dumps({"mainAlbumKey": main["album_key"], "bonusAlbumKey": bonus["album_key"]}))
`;

export async function recordBonusJoin(fixture, { editionDisc = null, discTitles = [] } = {}) {
  resolveIsolatedE2ESetupConnection(String(process.env.ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL || '').trim());
  const owned = path.resolve(fixture.owner);
  if (path.dirname(owned) !== path.resolve(fixture.mediaRoot) || !OWNER_NAME.test(path.basename(owned))) {
    throw new Error('A bonus join is recorded only for test-owned media');
  }
  const { stdout } = await execFileAsync(resolvePlaywrightPython(process.env), ['-c', RECORD, REPOSITORY_ROOT, owned,
    fixture.main.title, fixture.bonus.title, String(fixture.main.songs.length), String(fixture.bonus.songs.length),
    editionDisc ? String(editionDisc) : '', JSON.stringify(discTitles)],
  { encoding: 'utf8', windowsHide: true });
  return JSON.parse(stdout);
}
