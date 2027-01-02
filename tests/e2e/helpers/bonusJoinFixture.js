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
// One album in two folders, each folder's files tagged with an album rating of its own (tagRating).
export const TWO_FOLDERS_EARLY = { title: 'Glass Harbor', folder: 'Glass Harbor early', songs: ['Harbor Song 1', 'Harbor Song 2', 'Harbor Song 3'], tagRating: 4 };
export const TWO_FOLDERS_LATE = { title: 'Glass Harbor', folder: 'Glass Harbor late', songs: ['Harbor Song 4', 'Harbor Song 5'], firstNumber: 4, tagRating: 9 };
export const BONUS_JOIN_CONTINUED = { title: 'Quiet Engines Extras', songs: ['Late Song 1', 'Late Song 2', 'Late Song 3', 'Late Song 4'], firstNumber: 12 };

// Two folders tagged as the parts of one album under a cut title, each a whole disc of one release: the release's
// title is longer, its discs have names, and one song of the second disc is misspelt in its tag. The folders' names
// say no disc: folders named after their disc are one album from the first scan, before any match.
export const WHOLE_DISC_ONE = { title: 'Copper Lanterns and the Quiet (CD 1)', folder: 'Copper Lanterns Early', songs: ['Dawn Song', 'Ferry Song', 'Noon Song'] };
export const WHOLE_DISC_TWO = { title: 'Copper Lanterns and the Quiet (CD 2)', folder: 'Copper Lanterns Late', songs: ['Dusk Song', 'Lamplight Sogn'] };
export const WHOLE_DISC_RELEASE = {
  title: 'Copper Lanterns and the Quiet Shore',
  discs: [{ title: 'Morning Shift', songs: WHOLE_DISC_ONE.songs }, { title: 'Night Shift', songs: ['Dusk Song', 'Lamplight Song'] }],
};
// Two folders, each a whole disc of one release: the first album is titled as the release, the second by a name of
// its own. The release names its first disc and gives the second no name.
export const OWN_NAME_ONE = { title: 'Salt Lantern Ledger', folder: 'Salt Lantern Studio', songs: ['Quay Song', 'Ledger Song', 'Tallow Song'] };
export const OWN_NAME_TWO = { title: 'An Evening at Tern Hall', folder: 'Tern Hall Evening', songs: ['Gull Song', 'Lamp Song'] };
export const OWN_NAME_RELEASE = {
  title: OWN_NAME_ONE.title,
  discs: [{ title: 'Studio Sides', songs: OWN_NAME_ONE.songs }, { title: '', songs: OWN_NAME_TWO.songs }],
};

const GENERATE = `
import json, shutil, sys
from pathlib import Path
from mutagen.mp3 import MP3
from mutagen.id3 import ID3, TALB, TPE1, TPE2, TIT2, TRCK, TDRC, TXXX
from PIL import Image
root = Path(sys.argv[1]).resolve(strict=True)
owner = root / sys.argv[2]
if owner.exists():
    raise RuntimeError("Owned bonus join fixture already exists")
source = next(root.rglob("*.mp3"), None)
long_source = next((path for path in sorted((root / "Album Haven Last.fm Fixture" / "Signed Scrobble Journey").glob("*.mp3"))
                    if MP3(path).info.length > 31), None)
if source is None or (long_source is None and any(album[5] for album in json.loads(sys.argv[3]))):
    raise RuntimeError("The bonus join fixture requires one generated MP3 source")
owner.mkdir()
for album, folder_name, songs, first, color, long, no_artist, rating in json.loads(sys.argv[3]):
    folder = owner / folder_name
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
        if rating:
            tags.add(TXXX(encoding=3, desc="Album Rating", text=[str(rating)]))
        tags.save(destination)
    Image.new("RGB",(1600,1600),color).save(folder/"cover.png")
print(json.dumps({"owner": str(owner)}))
`;

export async function createBonusJoinFixture(artist, { main = BONUS_JOIN_MAIN, bonus = BONUS_JOIN_BONUS } = {}) {
  if (!OWNER_NAME.test(artist)) throw new Error('Invalid fixture ownership name');
  const mediaRoot = resolveWritableFixtureMediaRoot();
  const albums = [[main, 'teal'], [bonus, 'navy']].map(([album, color]) => (
    [album.title, album.folder || album.title, album.songs, album.firstNumber || 1, color, Boolean(album.long), album.noArtist || [],
      album.tagRating || 0]));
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
const FIND_ALBUMS = `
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
    """, (str(owner) + os.sep, title)).fetchall()
    if len(rows) != 1:
        raise RuntimeError(f"Expected one scanned fixture album named {title}, found {len(rows)}")
    songs = connection.execute(
        "select id, title, disc_number, track_number, duration_seconds from library.local_tracks"
        " where album_id = %s order by id", (rows[0]["id"],)).fetchall()
    return rows[0], songs
def connect(*_url):
    return psycopg.connect(os.environ["ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL"], row_factory=dict_row)
`;
const RECORD = `${FIND_ALBUMS}
with connect() as connection:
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

// Stores the match of the fixture's two scanned albums to the two discs of one release (WHOLE_DISC_RELEASE), as the
// matcher stores it, with the joins the matcher's own rule decides for them.
const RECORD_WHOLE_DISCS = `${FIND_ALBUMS}
from datetime import datetime, timezone
from music_app.services.album_bonus_joins import add_bonus_joins
from music_app.services.musicbrainz_release_identity_postgres import _store_bonus_joins
listed = json.loads(sys.argv[5])
group, now = str(uuid.uuid4()), datetime.now(timezone.utc)
release = {"id": str(uuid.uuid4()), "title": listed["title"], "media": []}
credit = json.dumps([{"name": owner.name, "artist_name": owner.name, "join_phrase": ""}])
names = json.dumps([{"position": place, "name": disc["title"]} for place, disc in enumerate(listed["discs"], start=1)
                    if disc["title"]])
with connect() as connection:
    grouped, results, matches = [], [], []
    for place, title in enumerate(sys.argv[3:5], start=1):
        found, songs = album(connection, title)
        songs = sorted(songs, key=lambda song: song["track_number"])
        released = listed["discs"][place - 1]
        if len(songs) != len(released["songs"]):
            raise RuntimeError("The scanned fixture album does not hold its own songs")
        release["media"].append({"position": place, "title": released["title"] or None, "tracks": [
            {"position": number, "title": name, "length": int(1000 * song["duration_seconds"]),
             "artist_credit": json.loads(credit)}
            for number, (name, song) in enumerate(zip(released["songs"], songs), start=1)]})
        grouped.append({"id": found["id"], "title": title, "tracks": songs})
        results.append({"state": "release", "release_group_mbid": group, "release_mbid": release["id"], "disc_position": place})
        matches.append((found["library_id"], found["album_key"], group, release["id"], place, names, now, json.dumps([
            {"local_track_id": song["id"], "disc_number": 1, "track_number": song["track_number"],
             "release_disc": place, "release_position": song["track_number"], "length_delta_s": 0, "joined": False}
            for song in songs])))
    connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                       " values (%s, %s, %s)", (group, listed["title"], now))
    connection.execute("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit,"
                       " media, refreshed_at) values (%s, %s, %s, %s::jsonb, %s::jsonb, %s)",
                       (release["id"], group, listed["title"], credit, json.dumps(release["media"]), now))
    for match in matches:
        connection.execute("""
            insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,
              release_mbid, disc_position, disc_names, matcher_version, observed_at, match_quality, signals, track_pairing)
            values (%s, %s, 'release', %s, %s, %s, %s::jsonb, 999, %s, 'order_exact', array['durations'], %s::jsonb)
        """, match)
    outcome = {"classification": "complete", "albums": results, "releases": {release["id"]: release}}
    add_bonus_joins(grouped, outcome)
    _store_bonus_joins(connection, [outcome], [item["id"] for item in grouped], now)
    connection.commit()
print(json.dumps({"joins": [[join["state"], join["bonus_disc"]] for join in outcome["bonus_joins"]]}))
`;
// Compares the album that holds the first disc's songs with its match, as the app does after each match.
const CORRECT_ALBUM = `${FIND_ALBUMS}
from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository
with connect() as connection:
    found, songs = album(connection, sys.argv[3])
MusicBrainzCorrectionsPostgresRepository(
    {"ALBUM_HAVEN_APP_DATABASE_URL": os.environ["ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL"]}, connect=connect).refresh(
    album_ids=[found["id"]])
print(json.dumps({"songs": len(songs)}))
`;

async function runOnFixture(script, fixture, args) {
  resolveIsolatedE2ESetupConnection(String(process.env.ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL || '').trim());
  const owned = path.resolve(fixture.owner);
  if (path.dirname(owned) !== path.resolve(fixture.mediaRoot) || !OWNER_NAME.test(path.basename(owned))) {
    throw new Error('A bonus join is recorded only for test-owned media');
  }
  const { stdout } = await execFileAsync(resolvePlaywrightPython(process.env), ['-c', script, REPOSITORY_ROOT, owned, ...args],
    { encoding: 'utf8', windowsHide: true });
  return JSON.parse(stdout.trim().split(/\r?\n/u).at(-1));
}

export async function recordBonusJoin(fixture, { editionDisc = null, discTitles = [] } = {}) {
  return runOnFixture(RECORD, fixture, [fixture.main.title, fixture.bonus.title, String(fixture.main.songs.length),
    String(fixture.bonus.songs.length), editionDisc ? String(editionDisc) : '', JSON.stringify(discTitles)]);
}

export async function recordWholeDiscs(fixture, release = WHOLE_DISC_RELEASE) {
  return runOnFixture(RECORD_WHOLE_DISCS, fixture, [fixture.main.title, fixture.bonus.title, JSON.stringify(release)]);
}

export async function correctJoinedAlbum(fixture) {
  return runOnFixture(CORRECT_ALBUM, fixture, [fixture.main.title]);
}
