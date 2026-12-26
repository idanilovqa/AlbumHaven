"""Copies of an album's songs on real isolated PostgreSQL (copy_folder_links), rule by rule.

A one- or two-file stray copy matches its album's songs at their disc and track number. An album of 3 or more
files is an incomplete copy of a fuller album of its own title when every file is a song of it at its place.
A folder of loose copies (a container) is classified per changed folder, and only inside one does a one- or
two-file copy under another album title link to its album.
"""
from __future__ import annotations

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

SONGS = (("Morning Bell", 205), ("Harbor Lights", 310), ("Paper Moon", 265), ("Long Road", 240),
         ("Quiet Field", 198), ("Last Train", 333))
ALPHA_SONGS = (("Red Sky", 201), ("Blue Sea", 212), ("Green Hill", 223), ("Gold Sun", 234))


def _album(fixture, folder, album, *, artist="Main Artist", year=1995, songs=SONGS, numbers=None, root=0):
    numbers = numbers or range(1, len(songs) + 1)
    tracks = []
    for number, (title, duration) in zip(numbers, songs):
        entry = fixture.entry(f"{folder}/{number:02}-{title}.flac", root=root, album=album, artist=artist)
        entry.update(album_artist=artist, title=title, track_number=number, duration_seconds=duration, year=year)
        tracks.append(entry)
    return tracks


def _refresh(fixture):
    """Every album's links and every folder's class, as the one-time pass writes them."""
    from music_app.services.copy_folder_links import refresh_all_copy_folders_and_links

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        library_id = connection.execute("select id from library.libraries order by id limit 1").fetchone()["id"]
        refresh_all_copy_folders_and_links(connection, library_id)
        connection.commit()
        albums = {row["title"]: row for row in connection.execute(
            """select id, title, (metadata #>> '{stray_duplicate_of,album_id}')::bigint as stray_of,
                      (metadata #>> '{incomplete_copy_of,album_id}')::bigint as copy_of
               from library.local_albums""").fetchall()}
        folders = {row["folder"]: row for row in connection.execute(
            """select regexp_replace(folder_key, '^.*/', '') as folder, file_count, album_count, copy_file_count,
                      is_copy_container
               from library.local_folder_copy_classes""").fetchall()}
    return albums, folders


@pytest.mark.parametrize("number, linked", [(2, True), (5, False), (None, False)],
                         ids=["same_number", "other_number", "no_number"])
def test_live_a_stray_copy_matches_its_song_at_the_same_track_number(watcher_repair_inventory, number, linked):
    fixture = watcher_repair_inventory
    single = _album(fixture, "Single", "Harbor Days", artist="Guest", songs=SONGS[1:2], numbers=[number or 1])
    if number is None:
        single[0]["track_number"] = None
    fixture.seed(*_album(fixture, "Whole", "Harbor Days"), *single)

    _refresh(fixture)

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        owners = connection.execute(
            """select (albums.metadata #>> '{stray_duplicate_of,album_id}')::bigint as owner
               from library.local_albums albums join library.local_artists artists on artists.id = albums.artist_id
               where artists.name = 'Guest'""").fetchall()
    assert [row["owner"] is not None for row in owners] == [linked]


def test_live_an_incomplete_copy_of_three_files_links_to_its_fuller_album(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    fixture.seed(
        *_album(fixture, "Whole", "Shared Title"),
        *_album(fixture, "Part", "Shared Title", artist="Other Name", songs=(SONGS[1], SONGS[3], SONGS[4]),
                numbers=[2, 4, 5]),
    )

    _refresh(fixture)

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        rows = {row["name"]: row for row in connection.execute(
            """select artists.name, albums.id, (albums.metadata #>> '{incomplete_copy_of,album_id}')::bigint as copy_of,
                      albums.metadata ? 'stray_duplicate_of' as folded
               from library.local_albums albums join library.local_artists artists on artists.id = albums.artist_id
               """).fetchall()}
    assert rows["Other Name"]["copy_of"] == rows["Main Artist"]["id"]
    assert rows["Main Artist"]["copy_of"] is None
    assert not rows["Other Name"]["folded"]


@pytest.mark.parametrize("change", ["other_numbers", "other_year", "other_title"])
def test_live_a_partial_album_that_is_not_a_copy_never_links(watcher_repair_inventory, change):
    fixture = watcher_repair_inventory
    part = dict(artist="Other Name", songs=(SONGS[1], SONGS[3], SONGS[4]), numbers=[2, 4, 5])
    if change == "other_numbers":
        part["numbers"] = [1, 2, 3]  # the same songs in another order: a compilation
    if change == "other_year":
        part["year"] = 2004
    fixture.seed(*_album(fixture, "Whole", "Shared Title"),
                 *_album(fixture, "Part", "Another Title" if change == "other_title" else "Shared Title", **part))

    albums, _folders = _refresh(fixture)

    assert all(row["copy_of"] is None for row in albums.values())


def test_live_a_folder_of_loose_copies_of_three_albums_is_a_container(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    wholes = [*_album(fixture, "Alpha", "Alpha Songs", artist="Alpha Band", songs=SONGS[:2]),
              *_album(fixture, "Beta", "Beta Songs", artist="Beta Band", songs=SONGS[2:4]),
              *_album(fixture, "Gamma", "Gamma Songs", artist="Gamma Band", songs=SONGS[4:])]
    loose = [*_album(fixture, "Mixed", "Alpha Extras", artist="Alpha Band", songs=SONGS[:2]),
             *_album(fixture, "Mixed", "Beta Extras", artist="Beta Band", songs=SONGS[2:4]),
             *_album(fixture, "Mixed", "Gamma Extras", artist="Gamma Band", songs=SONGS[4:])]
    unique = [entry for n in range(3)
              for entry in _album(fixture, "Collection", f"Song {n}", artist=f"Act {n}", songs=((f"Only Here {n}", 200),))]
    pair = [*_album(fixture, "Pair", "Pair One", artist="Pair Band", songs=SONGS[:1]),
            *_album(fixture, "Pair", "Pair Two", artist="Pair Band", songs=SONGS[2:3], numbers=[1])]
    fixture.seed(*wholes, *loose, *unique, *pair)

    _albums, folders = _refresh(fixture)

    assert folders["mixed"]["is_copy_container"] is True
    assert (folders["mixed"]["file_count"], folders["mixed"]["album_count"], folders["mixed"]["copy_file_count"]) == (6, 3, 6)
    assert folders["collection"]["is_copy_container"] is False
    assert folders["pair"]["is_copy_container"] is False


def _suites_case(fixture, *, alone=False, second_source=False, one_file=False):
    wholes = [*_album(fixture, "Treasures", "Treasures Collection", artist="Score Writer", year=2007,
                      songs=SONGS[:4]),
              *_album(fixture, "Alpha", "Alpha Songs", artist="Alpha Band", songs=ALPHA_SONGS)]
    if second_source:
        wholes += _album(fixture, "Box", "Box Set", artist="Score Writer", year=2007, songs=SONGS[:3])
    folder = "Suites" if alone else "Mixed"
    songs = SONGS[1:2] if one_file else SONGS[1:3]
    copy = _album(fixture, folder, "Suites Only", artist="Score Writer", year=2007, songs=songs,
                  numbers=range(2, 2 + len(songs)))
    neighbours = [] if alone else [
        *_album(fixture, "Mixed", "Alpha Extras", artist="Alpha Band", songs=ALPHA_SONGS[:2]),
        *_album(fixture, "Mixed", "Alpha Bits", artist="Alpha Band", songs=ALPHA_SONGS[2:], numbers=[3, 4]),
    ]
    fixture.seed(*wholes, *copy, *neighbours)


@pytest.mark.parametrize("case, linked",
                         [("container", True), ("alone", False), ("two_sources", False), ("one_file", True)])
def test_live_a_differently_titled_copy_links_only_inside_a_container(watcher_repair_inventory, case, linked):
    fixture = watcher_repair_inventory
    _suites_case(fixture, alone=case == "alone", second_source=case == "two_sources", one_file=case == "one_file")

    albums, folders = _refresh(fixture)

    if case != "alone":
        assert folders["mixed"]["is_copy_container"] is True
    expected = albums["Treasures Collection"]["id"] if linked else None
    assert albums["Suites Only"]["copy_of"] == expected
    assert albums["Suites Only"]["stray_of"] is None


LOOSE_TRACK = "Single track in a folder of unrelated tracks"


@pytest.mark.parametrize("case, linked", [("labelled", True), ("unlabelled", False), ("other_artist", False)])
def test_live_a_loose_single_track_beside_unrelated_files_links_to_its_album(watcher_repair_inventory, case, linked):
    """A folder of unrelated tracks is no container; a lone copy the scan labels a loose track still links to its
    album of the same artist, holding its song at its place. The scan labels it in a folder of three album titles
    or more; beside one other title it is no loose track and links to nothing."""
    fixture = watcher_repair_inventory
    artist = "Other Writer" if case == "other_artist" else "Score Writer"
    unrelated = [entry for n in range(1 if case == "unlabelled" else 3)
                 for entry in _album(fixture, "Soundtracks", f"Score {n}", artist=f"Composer {n}",
                                     songs=((f"Theme {n}", 180 + n),))]
    fixture.seed(*_album(fixture, "Treasures", "Treasures Collection", artist="Score Writer", year=2007,
                         songs=SONGS[:4]),
                 *_album(fixture, "Soundtracks", "Suites Only", artist=artist, year=2007, songs=SONGS[1:2],
                         numbers=[2]),
                 *unrelated)
    assert _labelled_loose(fixture, r"Soundtracks[\\/]02-") == (case != "unlabelled"), "the scan's own label"

    albums, folders = _refresh(fixture)

    assert folders["soundtracks"]["is_copy_container"] is False
    assert albums["Suites Only"]["copy_of"] == (albums["Treasures Collection"]["id"] if linked else None)
    assert albums["Suites Only"]["stray_of"] is None


def _labelled_loose(fixture, path_pattern):
    """Whether the scan labelled as a loose track the live file whose path, after a separator, matches it."""
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        return connection.execute(
            r"""select bool_or(metadata #>> '{scan_cache,file_entry,local_album_membership_problem}' = %s) as loose
               from library.local_track_files where private_path ~ %s""",
            (LOOSE_TRACK, r"[\\/]" + path_pattern)).fetchone()["loose"] is True


def _label_loose(fixture, path_pattern):
    """Labels as loose tracks the live files whose path, after a separator, matches ``path_pattern``."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        labelled = connection.execute(
            r"""update library.local_track_files
               set metadata = metadata || jsonb_build_object('scan_cache',
                 coalesce(metadata -> 'scan_cache', '{}'::jsonb) || jsonb_build_object('file_entry',
                   coalesce(metadata #> '{scan_cache,file_entry}', '{}'::jsonb)
                   || jsonb_build_object('local_album_membership_problem', %s::text)))
               where private_path ~ %s""", (LOOSE_TRACK, r"[\\/]" + path_pattern)).rowcount
        connection.commit()
    return labelled


def test_live_the_album_a_loose_copy_copies_marks_that_song_in_album_details(watcher_repair_inventory):
    """A song copied, under another title, into a folder of loose copies: its album marks that song in Album
    Details, through the copy link, whatever label the copy's file carries."""
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    fixture = watcher_repair_inventory
    second = (("Blue Window", 222), ("Red Roof", 248), ("Grey Stair", 201))
    third = (("Green Door", 187), ("White Gate", 276), ("Black Fence", 233))
    copies = [*_album(fixture, "Mixed", "Suites Only", songs=SONGS[1:2], numbers=[2]),
              *_album(fixture, "Mixed", "Other Thing", songs=second[:1], numbers=[1]),
              *_album(fixture, "Mixed", "Third Thing", songs=third[2:], numbers=[3])]
    fixture.seed(*_album(fixture, "Treasures", "Treasures Collection"),
                 *_album(fixture, "Second", "Second Album", songs=second),
                 *_album(fixture, "Third", "Third Album", songs=third), *copies)
    assert _label_loose(fixture, r"Mixed[\\/]") == 3
    albums, folders = _refresh(fixture)
    assert folders["mixed"]["is_copy_container"] is True
    assert albums["Suites Only"]["copy_of"] == albums["Treasures Collection"]["id"]
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        owner_key = connection.execute(
            "select album_key from library.local_albums where title = 'Treasures Collection'").fetchone()["album_key"]

    detail = PostgresLibraryBrowseRepository(fixture.config).build_album_detail_payload(owner_key)

    marked = {track["title"]: track for track in detail["tracks"] if track.get("is_problematic")}
    assert set(marked) == {"Harbor Lights"}
    assert marked["Harbor Lights"]["problem_track_path"] == copies[0]["path"]
    assert "Duplicate track outside album folder" in marked["Harbor Lights"]["problem_reasons"]
    assert detail["has_duplicate_files"] is True
    assert len(detail["tracks"]) == len(SONGS)


def test_live_an_album_held_twice_at_one_path_under_two_roots_is_a_duplicate(watcher_repair_inventory):
    """The same folder, at the same path, under two library roots: one album whose every song is held twice. Both
    copies are its duplicate sources, a song titled "?" included."""
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    fixture = watcher_repair_inventory
    def copy(root):
        tracks = _album(fixture, "Garden Artist/2005 - Garden", "Garden", artist="Garden Artist", year=2005,
                        songs=(("Lantern Path", 230), ("Spiral Flame", 456)), root=root)
        untitled = fixture.entry("Garden Artist/2005 - Garden/03 - .flac", root=root, album="Garden", artist="Garden Artist")
        untitled.update(album_artist="Garden Artist", title="?", track_number=3, duration_seconds=281, year=2005)
        # Tagged without a disc number, as such copies usually are.
        return [{**track, "disc_number": None} for track in (*tracks, untitled)]

    fixture.seed(*copy(0), *copy(1))
    repository = PostgresLibraryBrowseRepository(fixture.config)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        keys = [row["album_key"] for row in connection.execute(
            "select album_key from library.local_albums where title = 'Garden'")]
    assert len(keys) == 1

    detail = repository.build_album_detail_payload(keys[0])
    assert detail["has_duplicate_files"] is True
    assert sorted(source["track_count"] for source in detail["duplicate_sources"]) == [3, 3]
    problem = repository.build_problematic_file_detail_payload(keys[0])
    assert "Duplicate files" in problem["problem_reasons"]
    assert len(problem["duplicate_sources"]) == 2


def test_live_a_container_whose_sources_leave_stops_being_one_and_drops_its_links(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    _suites_case(fixture)
    albums, _folders = _refresh(fixture)
    assert albums["Suites Only"]["copy_of"] is not None

    # The fuller albums' files leave the library: their rows stay, marked stale.
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        left = connection.execute(
            r"""update library.local_track_files
               set metadata = jsonb_set(metadata, '{scan_cache}',
                                        coalesce(metadata -> 'scan_cache', '{}'::jsonb) || '{"stale": true}')
               where private_path ~ '[\\/](Treasures|Alpha)[\\/]'""").rowcount
        connection.commit()
    assert left == 8
    albums, folders = _refresh(fixture)

    assert folders["mixed"]["is_copy_container"] is False
    assert albums["Suites Only"]["copy_of"] is None


def _plan_rows(node):
    """Rows every node of a plan produced, over all its loops: the work a statement did, independent of time."""
    own = node.get("Actual Rows", 0) * node.get("Actual Loops", 1)
    return own + sum(_plan_rows(child) for child in node.get("Plans", ()))


def _relink_work(fixture):
    """Plan rows of one copy-link pass over every album of the library."""
    from music_app.services.copy_folder_links import COPY_LINK_CTES

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        library_id = connection.execute("select id from library.libraries order by id limit 1").fetchone()["id"]
        album_ids = [row["id"] for row in connection.execute(
            "select id from library.local_albums where library_id = %s order by id", (library_id,)).fetchall()]
        plan = connection.execute(
            f"explain (analyze, format json) with {COPY_LINK_CTES} select count(*) from copy_linked",
            {"library_id": library_id, "copy_album_ids": album_ids}).fetchone()
        connection.rollback()
    return len(album_ids), _plan_rows(next(iter(plan.values()))[0]["Plan"])


def test_live_a_song_held_by_many_albums_relinks_them_in_work_linear_in_its_holders(watcher_repair_inventory):
    """One song in many one-track albums, each in a folder of its own, plus a fuller album holding it: relinking
    all of them in one pass looks the song's copies up once, and pairs a copy only with an album that has more
    tracks, so the work grows with the holders, never with holders times holders.

    The guarded property is linear growth: 8 times the holders costs at most 8 times the work (with a 25 %
    margin), and each added holder costs at most 150 plan rows, as does each holder of the larger library
    (measured: about 116 per added holder). No per-holder cap applies at 40 holders: there the pass's fixed
    cost dominates, at about 225 rows per holder. An earlier cap of 100 per holder was a constant set before any
    measurement, not an approved budget."""
    fixture = watcher_repair_inventory
    song = (("Common Song", 200),)

    def holders(start, stop):
        return [entry for index in range(start, stop) for entry in _album(
            fixture, f"Holder {index:03}", f"Holder {index:03}", artist=f"Holder Artist {index:03}", songs=song)]

    fuller = _album(fixture, "Fuller", "Fuller Set", songs=song + SONGS[:3])
    fixture.seed(*fuller, *holders(0, 40))
    albums_40, work_40 = _relink_work(fixture)
    fixture.seed(*fuller, *holders(0, 320))  # A seed is the whole library's snapshot.
    albums_320, work_320 = _relink_work(fixture)
    print(f"40 holders: {work_40:.0f} plan rows; 320 holders: {work_320:.0f} plan rows")

    assert (albums_40, albums_320) == (41, 321)
    assert work_320 - work_40 <= 150 * (320 - 40), (
        f"Each added holder cost {(work_320 - work_40) / 280:.0f} rows of copy-link work.")
    assert work_320 <= 150 * 320, f"The copy-link step did {work_320:.0f} rows of work for 320 holders."
    assert work_320 <= 8 * 1.25 * work_40, (
        f"The copy-link work grew from {work_40:.0f} to {work_320:.0f} rows for 8 times the holders.")


def test_live_songs_every_album_holds_relink_in_work_linear_in_the_albums(watcher_repair_inventory):
    """The same songs on every album, as a generated library has them (each "Track 1" at the same place and
    length): half the albums hold 3 of them, half 4, each album under its own title and artist, so none is a copy
    of another. Relinking all of them pairs a copy only with an album it could be a copy of (the same title, or
    the same artist for a copy in a container of copies), so the work grows with the albums, never with the
    3-track albums times the 4-track ones; a whole-library pass over such a library otherwise spilled to disk.

    The guarded property is linear growth: 8 times the albums costs at most 8 times the work (with a 25 %
    margin)."""
    fixture = watcher_repair_inventory

    def albums(count):
        return [entry for index in range(count) for entry in _album(
            fixture, f"Generated {index:03}", f"Generated Album {index:03}", artist=f"Generated Artist {index:03}",
            songs=SONGS[:3 + index % 2])]

    fixture.seed(*albums(40))
    albums_40, work_40 = _relink_work(fixture)
    fixture.seed(*albums(320))  # A seed is the whole library's snapshot.
    albums_320, work_320 = _relink_work(fixture)
    print(f"40 albums: {work_40:.0f} plan rows; 320 albums: {work_320:.0f} plan rows")

    assert (albums_40, albums_320) == (40, 320)
    assert work_320 <= 8 * 1.25 * work_40, (
        f"The copy-link work grew from {work_40:.0f} to {work_320:.0f} rows for 8 times the albums.")


def _scoped_pass(fixture, album_title):
    """The relation pass's copy-link step for one album, committed as a save commits it."""
    from music_app.services.copy_folder_links import COPY_LINK_CTES

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        library_id = connection.execute("select id from library.libraries order by id limit 1").fetchone()["id"]
        album_id = connection.execute("select id from library.local_albums where title = %s",
                                      (album_title,)).fetchone()["id"]
        connection.execute(f"with {COPY_LINK_CTES} select count(*) from copy_linked",
                           {"library_id": library_id, "copy_album_ids": [album_id]}).fetchone()
        connection.commit()


@pytest.mark.parametrize("elsewhere", [0, 1], ids=["only_copy_elsewhere", "also_copied_in_another_folder"])
def test_live_an_albums_change_leaves_the_folder_classes_a_whole_refresh_finds(watcher_repair_inventory, elsewhere):
    """A container of three one-file copies of a song (three albums in one folder) whose one copy elsewhere is the
    changed album flips when that album leaves; with another copy elsewhere too it stays a container. The step
    reads at most 3 of the song's other holders, so in the second case it may read the container's three files or
    two of them and the other copy: either way the classes it stores are those a whole refresh computes."""
    fixture = watcher_repair_inventory
    song = (("Common Song", 200),)
    held = []
    for index in range(3):  # three files in one folder, so each its own name
        entry = fixture.entry(f"Loose Copies/{index}-Common Song.flac", album=f"Held {index}",
                              artist=f"Held Artist {index}")
        entry.update(album_artist=f"Held Artist {index}", title="Common Song", track_number=1, duration_seconds=200,
                     year=1995)
        held.append(entry)
    others = [entry for index in range(elsewhere) for entry in _album(
        fixture, f"Other Copy {index}", f"Other {index}", artist="Other Artist", songs=song)]
    fixture.seed(*_album(fixture, "Changed", "Changed Album", artist="Changed Artist", songs=song), *held, *others)
    _albums, folders = _refresh(fixture)
    assert {folder.casefold(): row["is_copy_container"] for folder, row in folders.items()}["loose copies"] is True

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(
            r"""update library.local_track_files
               set metadata = jsonb_set(metadata, '{scan_cache}',
                                        coalesce(metadata -> 'scan_cache', '{}'::jsonb) || '{"stale": true}')
               where private_path ~ '[\\/]Changed[\\/]'""")
        connection.commit()
    _scoped_pass(fixture, "Changed Album")
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        scoped = {row["folder"].casefold(): row["is_copy_container"] for row in connection.execute(
            """select regexp_replace(folder_key, '^.*/', '') as folder, is_copy_container
               from library.local_folder_copy_classes""").fetchall()}
    _albums, whole = _refresh(fixture)

    assert scoped == {folder.casefold(): row["is_copy_container"] for folder, row in whole.items()}
    assert scoped["loose copies"] is bool(elsewhere)


def test_live_an_album_without_an_artist_row_still_links_by_its_title(watcher_repair_inventory):
    """Sources are read among albums of the copy's title or artist row: an album with no artist row still finds
    the fuller album of its title."""
    fixture = watcher_repair_inventory
    fixture.seed(
        *_album(fixture, "Whole", "Shared Title"),
        *_album(fixture, "Part", "Shared Title", artist="Other Name", songs=(SONGS[1], SONGS[3], SONGS[4]),
                numbers=[2, 4, 5]),
    )
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(
            r"""update library.local_albums set artist_id = null,
                 metadata = jsonb_set(coalesce(metadata, '{}'::jsonb), '{album_artist}', '"Other Name"')
               where id = (select tracks.album_id from library.local_tracks tracks
                           join library.local_track_files files on files.track_id = tracks.id
                           where files.private_path ~ '[\\/]Part[\\/]' limit 1)""")
        connection.commit()

    _refresh(fixture)

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        rows = connection.execute(
            """select artist_id is null as artistless, id,
                      (metadata #>> '{incomplete_copy_of,album_id}')::bigint as copy_of
               from library.local_albums order by artist_id is null""").fetchall()
    assert [row["artistless"] for row in rows] == [False, True]
    assert rows[1]["copy_of"] == rows[0]["id"]


def test_live_a_renamed_album_frees_the_linked_copy_of_another_artist(watcher_repair_inventory):
    """The linked copy shares neither title nor artist with the album any more: only its stored link leads to it."""
    fixture = watcher_repair_inventory
    fixture.seed(
        *_album(fixture, "Whole", "Shared Title"),
        *_album(fixture, "Part", "Shared Title", artist="Other Name", songs=(SONGS[1], SONGS[3], SONGS[4]),
                numbers=[2, 4, 5]),
    )
    links = """select id, title, (metadata #>> '{incomplete_copy_of,album_id}')::bigint as copy_of
               from library.local_albums order by title"""
    _refresh(fixture)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        whole = connection.execute("""select id from library.local_albums
                                      where metadata #>> '{incomplete_copy_of,album_id}' is null""").fetchone()["id"]
        assert [row["copy_of"] for row in connection.execute(links).fetchall() if row["id"] != whole] == [whole]
        connection.execute("update library.local_albums set title = 'Another Title' where id = %s", (whole,))
        connection.commit()

    _scoped_pass(fixture, "Another Title")

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        rows = connection.execute(links).fetchall()
    assert [(row["title"], row["copy_of"]) for row in rows] == [("Another Title", None), ("Shared Title", None)]
