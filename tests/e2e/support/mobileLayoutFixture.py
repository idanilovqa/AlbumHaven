"""Generated test library. All UI tests run the real authenticated application."""
from __future__ import annotations

from pathlib import Path
from datetime import datetime, timedelta, timezone
import shutil

from isolatedLibraryApp import generate_playback_start_fixture_audio

ALBUMS = (
    ("Northlight", "After the Rain", 2026, (56, 121, 128)),
    ("Northlight", "Night Atlas", 2024, (97, 80, 140)),
    # Long enough that a phone card cuts it at two lines (D2 U2).
    ("Northlight", "Fuyu no Minato ni Tomoru, Chiisana Mado", 2022, (190, 122, 83)),
    ("Northlight", "The Quiet Hours", 2020, (95, 135, 107)),
    ("Northlight & Mira Vale", "Between Two Skies", 2025, (169, 98, 118)),
    ("Northlight & Mira Vale", "Blue Frequency", 2023, (70, 111, 172)),
    ("Mira Vale", "First Light", 2021, (192, 145, 65)),
    ("Echo Harbor", "Another Shore", 2025, (95, 119, 154)),
)

# D2 row 20: a Japanese track title with a featured artist; its Latin form comes from the stored
# MusicBrainz pseudo-release that seed_mobile_d2_musicbrainz adds.
D2_LATIN_ALBUM, D2_LATIN_TRACK = "Blue Frequency", 2
D2_LATIN_TITLE, D2_LATIN_FORM, D2_FEATURED_ARTIST = "夜明けの歌", "Yoake no Uta", "Aster Lane feat. Mira Vale"
# D2 row 37: an album whose stored MusicBrainz credit names two library artists.
D2_CREDIT_ALBUM, D2_CREDIT_ARTISTS = "Between Two Skies", ("Northlight", "Mira Vale")

# One New Arrivals album lets the source filter leave every other artist out of the tree.
SOURCE_BY_ALBUM = {"Another Shore": "new_arrivals"}


EXTENDED_ARTISTS = ("Mira Vale", "Juniper Coast", "The Lumen Trio", "Aster Lane", "Orion Field")
LONG_ALBUM = "Sixteen Horizons"
LONG_TRACKS = ("First Horizon", "Daybreak", "Coastline", "Driftwood", "Open Sky", "Tidal Light",
               "Crossing", "Distant Voices", "Paper Moon", "Afterglow", "Quiet Motion", "Northbound",
               "Blue Hour", "Last Ferry",
               # Long enough to ellipsize on a phone (track-table pinch E2E).
               "Constellations Over the Long Harbor Road at the Edge of Evening", "Homeward")
VIRTUALIZED_ARTIST_COUNT = 205
LAST_VIRTUALIZED_ARTIST = (
    "ZZ Drawer Fixture Artist 205 With An Intentionally Long Name That Must Stay Contained"
)


def virtualized_artist_name(index: int) -> str:
    if index == VIRTUALIZED_ARTIST_COUNT:
        return LAST_VIRTUALIZED_ARTIST
    return f"ZZ Drawer Fixture Artist {index:03d}"


def add_virtualized_artist_tree_media(
    root: Path,
    inventory: dict[str, dict[str, object]],
    *,
    metadata_schema_version: int,
) -> None:
    from PIL import Image

    source_track: Path | None = None
    source_cover: Path | None = None
    for index in range(1, VIRTUALIZED_ARTIST_COUNT + 1):
        artist = virtualized_artist_name(index)
        album = f"Drawer Fixture Album {index:03d}"
        path = (root / artist / album / "01 - Drawer Fixture Signal.mp3").resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        if source_track is None:
            source_track = generate_playback_start_fixture_audio(
                root,
                path,
                duration_seconds=1,
                frequency_hz=330,
            ).resolve()
        else:
            shutil.copy2(source_track, path)
        # Each drawer album has its art, so the tree fixture adds no "Missing cover art" rows to
        # Problematic Files: its list stays the base fixture's few real defects, as on main.
        cover = path.parent / "cover.jpg"
        if source_cover is None:
            Image.new("RGB", (480, 480), (54, 62, 70)).save(cover, quality=90)
            source_cover = cover
        else:
            shutil.copy2(source_cover, cover)
        stat = path.stat()
        inventory[str(path)] = {
            "path": str(path),
            "mtime": stat.st_mtime,
            "size": stat.st_size,
            "artist": artist,
            "album_artist": artist,
            "album": album,
            "title": "Drawer Fixture Signal",
            "year": 2000 + index % 25,
            "track_number": 1,
            "disc_number": 1,
            "disc_number_raw": "1",
            "duration_seconds": 1,
            "duration_display": "0:01",
            "cover_path": str(cover.resolve()),
            "library_root_id": "isolated-e2e-root",
            "library_root_category": "main_library",
            "metadata_schema_version": metadata_schema_version,
            "release_date": None,
            "compilation_tag": None,
        }


def mobile_layout_albums(extended: bool = False):
    if not extended:
        return ALBUMS
    extra = [("Northlight", LONG_ALBUM, 2026, (112, 147, 154))]
    for artist_index, artist in enumerate(EXTENDED_ARTISTS):
        color = (70 + artist_index * 22, 135 - artist_index * 9, 115 + artist_index * 14)
        extra.append((f"Northlight & {artist}", f"Shared Horizons {artist_index + 1}", 2025, color))
        extra.extend((artist, f"Collected Skies {index:02d}", 2000 + index, color) for index in range(1, 6))
    return (*ALBUMS, *extra)


def prepare_mobile_layout_media(root: Path, *, extended: bool = False) -> dict[str, dict[str, object]]:
    from PIL import Image, ImageDraw
    from music_app.services.metadata import FILE_METADATA_SCHEMA_VERSION, file_metadata_schema_is_current

    inventory = {}
    for album_index, (artist, album, year, color) in enumerate(mobile_layout_albums(extended)):
        folder = (root / "Families" / "Northlight family" / artist / album
                  if extended and album_index >= len(ALBUMS) else root / artist / album)
        folder.mkdir(parents=True, exist_ok=True)
        cover = folder / "cover.jpg"
        image = Image.new("RGB", (480, 480), tuple(channel // 5 for channel in color))
        draw = ImageDraw.Draw(image)
        for ring in range(9, 0, -1):
            radius = ring * 23
            fill = tuple(min(255, int(channel * (0.35 + (10 - ring) * 0.085))) for channel in color)
            draw.ellipse((240-radius, 215-radius, 240+radius, 215+radius), fill=fill)
        draw.polygon([(0, 370), (480, 90 + (album_index % 8) * 16), (480, 480), (0, 480)], fill=tuple(channel // 3 for channel in color))
        draw.text((28, 420), album.upper(), fill=(239, 242, 243))
        draw.text((28, 446), artist.upper(), fill=(182, 190, 195))
        image.save(cover, quality=90)
        if extended:
            # Keep both generated source choices immutable. cover-original.jpg is a
            # byte copy of cover.jpg; Cover Lookup shows both files.
            image.save(folder / "cover-original.jpg", quality=90)
            image.transpose(Image.Transpose.FLIP_LEFT_RIGHT).save(folder / "cover-alternate.jpg", quality=90)
        titles = LONG_TRACKS if album == LONG_ALBUM else ("Open Water", "Small Hours", "Coming Home")
        for track_index, title in enumerate(titles, start=1):
            duration = 180 if album_index < len(ALBUMS) and track_index == 1 else 12
            path = generate_playback_start_fixture_audio(root, folder / f"{track_index:02d} - {title}.mp3", duration_seconds=duration, frequency_hz=220 + album_index * 25 + track_index * 20).resolve()
            stat = path.stat()
            d2_latin = album == D2_LATIN_ALBUM and track_index == D2_LATIN_TRACK
            inventory[str(path)] = {
                "path": str(path), "mtime": stat.st_mtime, "size": stat.st_size,
                "artist": D2_FEATURED_ARTIST if d2_latin else artist, "album_artist": artist, "album": album,
                "title": D2_LATIN_TITLE if d2_latin else title,
                "year": year, "track_number": track_index, "disc_number": 1, "disc_number_raw": "1",
                "duration_seconds": duration, "duration_display": f"{duration // 60}:{duration % 60:02d}",
                "cover_path": str(cover.resolve()), "library_root_id": "isolated-e2e-root",
                "library_root_category": SOURCE_BY_ALBUM.get(album, "main_library"),
                "metadata_schema_version": FILE_METADATA_SCHEMA_VERSION,
                # A current entry has every key the reader writes; without these the app reads the
                # generated files again, finds no tags and detaches every track from its album.
                "release_date": None, "compilation_tag": None,
            }
    if extended:
        # Real metadata defects on generated, non-loop albums exercise the normal
        # problematic-files projection without adding routes or touching user media.
        for item in inventory.values():
            if item['artist'] == 'Aster Lane' and item['album'] == 'Collected Skies 02':
                item['track_number'] = None
            elif item['artist'] == 'Orion Field' and item['album'] == 'Collected Skies 03':
                item['year'] = None
            elif item['album'] in {'Collected Skies 01', 'Collected Skies 04', 'Collected Skies 05'}:
                # A Problematic Files list taller than a phone screen.
                item['track_number'] = None
        add_virtualized_artist_tree_media(
            root,
            inventory,
            metadata_schema_version=FILE_METADATA_SCHEMA_VERSION,
        )
    # The generated MP3s carry no tags: an entry the app would read again empties the gallery.
    stale = [path for path, item in inventory.items() if not file_metadata_schema_is_current(item)]
    if stale:
        raise RuntimeError(f"Mobile layout inventory entries are not current and would be read again: {stale[:3]}")
    return inventory


def link_mobile_artist_family(database_url: str) -> None:
    from artistFamilyLinks import link_artist_families
    # Northlight, whom it played with, and the albums they made together.
    link_artist_families(database_url, [[artist for artist, *_ in mobile_layout_albums(True) if artist != "Echo Harbor"]])


def seed_mobile_recent_history(database_url: str) -> None:
    import psycopg
    with psycopg.connect(database_url) as connection:
        owner = connection.execute("select id from app.accounts where username_normalized='rendref'").fetchone()[0]
        rows = connection.execute("""select min(t.id), t.library_id, a.album_key
            from library.local_tracks t join library.local_albums a on a.id=t.album_id
            group by t.library_id, a.album_key order by a.album_key limit 8""").fetchall()
        now = datetime.now(timezone.utc)
        for index, (track_id, library_id, album_key) in enumerate(rows):
            connection.execute("""insert into integration.listen_history
                (account_id, library_id, track_id, played_at, listen_source, source_family, source_entry_id)
                values (%s,%s,%s,%s,'local','mobile-layout-fixture',%s)""",
                (owner, library_id, track_id, now - timedelta(minutes=index * 13), f"fixture-{index}"))


# Opt-in generated previews only. The production application never reads this list.
DEMO_LOOP_WINDOWS = (
    ('opening-motif', 'After the Rain', 'Open Water', 'Opening motif', 2.0, 10.0),
    ('rhythm-study', 'After the Rain', 'Open Water', 'Rhythm study', 18.0, 30.0),
    ('transition', 'After the Rain', 'Open Water', 'Transition', 42.0, 51.0),
    ('bridge-study', 'After the Rain', 'Open Water', 'Bridge study', 64.0, 76.0),
    ('night-pulse', 'Night Atlas', 'Open Water', 'Night pulse', 4.0, 16.0),
    ('night-coda', 'Night Atlas', 'Open Water', 'Night coda', 24.0, 32.0),
    ('first-light', LONG_ALBUM, 'First Horizon', 'First light', 0.5, 5.0),
    ('horizon-phrase', LONG_ALBUM, 'First Horizon', 'Horizon phrase', 5.0, 10.5),
)


def seed_mobile_demo_loops(database_url: str, inventory: dict, data_dir: Path) -> None:
    """Add playable clips through the scoped repository without resetting saved loops.

    Call only after isolated/demo ownership validation and normal inventory seeding.
    Existing IDs, titles, order, removals and user-created clips are not rewritten.
    Regenerate missing disposable media after hosting restarts, never real media.
    """
    import psycopg
    from psycopg.rows import dict_row
    from music_app.services.loops import create_loop_file, loops_dir
    from music_app.services.saved_loops_postgres import SavedLoopsPostgresAdapter

    with psycopg.connect(database_url, row_factory=dict_row) as connection:
        scope = connection.execute("""select o.account_id, l.id as library_id
            from app.bootstrap_owners o join library.libraries l
            on l.owner_account_id=o.account_id
            where o.owner_key='local-bootstrap-owner'
            and l.name='Local Library' and l.library_kind='local'""").fetchone()
        if scope is None:
            raise RuntimeError('Generated loop preview requires its existing owner and library.')
        keys = [f'mobile-demo-loop-{item[0]}' for item in DEMO_LOOP_WINDOWS]
        saved = {row['loop_key']: row for row in connection.execute("""select loop_key,
            source_private_path, loop_private_path, start_seconds, end_seconds, metadata
            from app.saved_loops where account_id=%s and library_id=%s and loop_key=any(%s)""",
            (scope['account_id'], scope['library_id'], keys)).fetchall()}
    config = {'ALBUM_HAVEN_APP_DATABASE_URL': database_url, 'DATA_DIR': data_dir}
    adapter = SavedLoopsPostgresAdapter(config)
    directory = loops_dir(config, **scope)
    for suffix, album, title, name, start, end in DEMO_LOOP_WINDOWS:
        key = f'mobile-demo-loop-{suffix}'
        source = next((item for item in inventory.values()
                       if item['artist'] == 'Northlight' and item['album'] == album and item['title'] == title), None)
        if source is None:
            raise RuntimeError('Generated loop source is missing from the prepared preview inventory.')
        existing = saved.get(key)
        if existing and (existing.get('metadata') or {}).get('removed') in (True, 'true'):
            continue
        path = directory / f'{key}.mp3'
        source_path = Path(source['path']).resolve()
        if existing:
            # Do not overwrite a relocated artifact or a source outside this generated inventory.
            if existing['loop_private_path'] != str(path) or existing['source_private_path'] != str(source_path):
                continue
            start, end = float(existing['start_seconds']), float(existing['end_seconds'])
        if not 0 <= start < end <= float(source['duration_seconds']):
            raise RuntimeError('Generated loop range no longer fits its prepared source.')
        if not path.exists():
            create_loop_file(config, source_path, start, end, key, **scope)
        if not existing:
            adapter.add_scoped_loop(**scope, item={
                'id': key, 'name': name, 'artist': source['artist'], 'album': album,
                'title': title, 'source_path': str(source_path), 'path': str(path),
                'start_seconds': start, 'end_seconds': end, 'duration_seconds': end - start,
                'created_at': '2026-09-27T00:00:00+00:00',
            })


def seed_mobile_demo_ratings(database_url: str) -> None:
    """Rate generated albums once; preserve saved ratings, including cleared ones."""
    import psycopg
    with psycopg.connect(database_url) as connection:
        for index, (artist, album, _year, _color) in enumerate(mobile_layout_albums(True)):
            if index % 3 == 2:
                continue
            connection.execute("""insert into app.album_ratings
                (account_id, library_id, album_key, rating, provenance, metadata)
                select o.account_id, a.library_id, a.album_key, %s, 'e2e_fixture',
                    '{"source":"mobile-generated-preview"}'::jsonb
                from app.bootstrap_owners o join library.libraries l on l.owner_account_id=o.account_id
                join library.local_albums a on a.library_id=l.id
                join library.local_artists ar on ar.id=a.artist_id
                where o.owner_key='local-bootstrap-owner' and l.name='Local Library'
                    and l.library_kind='local' and ar.name=%s and a.title=%s
                on conflict (account_id, library_id, album_key) do nothing""",
                (5 + index % 6, artist, album))


def seed_mobile_d2_musicbrainz(database_url: str) -> None:
    """Stored MusicBrainz answers for two generated albums, as the album release lane leaves them:
    D2_CREDIT_ALBUM's release credits both its library artists, each matched to its MusicBrainz
    artist; D2_LATIN_ALBUM's release links a Latin pseudo-release. Synthetic ids; idempotent."""
    import json
    import uuid
    import psycopg

    namespace = uuid.UUID("5d1e4c0a-0000-4000-8000-0000000000d2")
    mbid = lambda name: str(uuid.uuid5(namespace, name))
    with psycopg.connect(database_url) as connection:
        library_id = connection.execute(
            "select l.id from app.bootstrap_owners o join library.libraries l on l.owner_account_id = o.account_id"
            " where o.owner_key = 'local-bootstrap-owner' and l.name = 'Local Library' and l.library_kind = 'local'"
        ).fetchone()[0]
        group = mbid("group")
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, 'Fixture', now()) on conflict (mbid) do nothing", (group,))
        credit = []
        for index, name in enumerate(D2_CREDIT_ARTISTS):
            connection.execute("insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at)"
                               " values (%s, %s, now()) on conflict (mbid) do nothing", (mbid(name), name))
            connection.execute(
                "insert into library.local_artist_musicbrainz_matches (library_id, local_artist_id, artist_mbid, state,"
                " decision_source, confidence, evidence_summary)"
                " select library_id, id, %s, 'matched', 'automatic', 1, 'fixture' from library.local_artists"
                " where library_id = %s and name = %s"
                " and not exists (select 1 from library.local_artist_musicbrainz_matches m"
                "  where m.library_id = local_artists.library_id and m.local_artist_id = local_artists.id)",
                (mbid(name), library_id, name))
            credit.append({"artist_mbid": mbid(name), "name": name, "artist_name": name,
                           "join_phrase": " & " if index < len(D2_CREDIT_ARTISTS) - 1 else ""})
        for album, artist_credit in ((D2_CREDIT_ALBUM, credit), (D2_LATIN_ALBUM, [])):
            release = mbid(album)
            connection.execute(
                "insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit, refreshed_at)"
                " values (%s, %s, %s, %s::jsonb, now()) on conflict (mbid) do nothing",
                (release, group, album, json.dumps(artist_credit)))
            connection.execute(
                "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
                " release_mbid, match_quality, matcher_version, observed_at)"
                " select library_id, album_key, 'release', %s, %s, 'order_exact', 2, now() from library.local_albums"
                " where library_id = %s and title = %s on conflict (library_id, album_key) do nothing",
                (group, release, library_id, album))
        media = [{"position": 1, "tracks": [{"position": D2_LATIN_TRACK, "title": D2_LATIN_FORM}]}]
        connection.execute(
            "insert into integration.musicbrainz_release_transliterations (release_mbid, transliteration_mbid, media,"
            " checked_at) values (%s, %s, %s::jsonb, now()) on conflict (release_mbid) do nothing",
            (mbid(D2_LATIN_ALBUM), mbid("latin"), json.dumps(media)))


def restore_mobile_demo_covers(inventory: dict, selections: dict[str, str]) -> None:
    """Restore selected generated artwork by its saved content hash after a restart."""
    import hashlib
    import shutil
    for cover_path, revision in selections.items():
        entries = [entry for entry in inventory.values() if entry.get('cover_path') == cover_path]
        if not entries:
            raise ValueError('Saved demo cover is outside the generated inventory.')
        cover = Path(cover_path)
        candidates = [cover, cover.with_name('cover-alternate.jpg')]
        match = next((candidate for candidate in candidates if candidate.is_file()
                      and hashlib.sha256(candidate.read_bytes()).hexdigest() == revision), None)
        if match is None:
            raise ValueError('Saved artwork cannot be regenerated; refusing to replace the selected cover.')
        if match != cover:
            shutil.copyfile(match, cover)
        for entry in entries:
            entry.update(cover_revision=revision, cover_selection_origin='user')
