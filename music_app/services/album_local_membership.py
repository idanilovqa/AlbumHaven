from __future__ import annotations

import re
from collections import Counter, defaultdict
from pathlib import PurePosixPath, PureWindowsPath
from collections.abc import Collection, Iterable, Mapping
from functools import lru_cache

from music_app.services import foreground_requests
from music_app.services.rule_state_postgres import pending_exception_override_payload_sql

# Older scans stored this label for any folder of two album names. The strict multi-album folder rule owns the
# reason now (multi_album_folders; owner, fix A, 2026-11-25): a stored copy of it is read as no label, and the
# stored scan entries are never rewritten.
OBSOLETE_MIXED_FOLDER_LABEL = "Mixed album metadata in one folder"


def current_membership_label(label: object) -> str | None:
    """A stored membership label as the current rule reads it: the obsolete mixed-folder label is none."""
    text = str(label or "").strip()
    return text if text and text != OBSOLETE_MIXED_FOLDER_LABEL else None


DISC_FOLDER = re.compile(r"(?<![A-Za-z0-9])(?:cd|disc|disk)\s*[-_.]?\s*\d{1,2}(?![A-Za-z0-9])", re.I)


def physical_album_root(path: object) -> str:
    text = str(path or "").strip()
    kind = PureWindowsPath if "\\" in text or re.match(r"^[A-Za-z]:", text) else PurePosixPath
    parent = kind(text).parent
    if DISC_FOLDER.search(parent.name):
        parent = parent.parent
    return str(parent).casefold() if kind is PureWindowsPath else str(parent)


def physical_album_folder(path: object) -> str:
    text = str(path or "").strip()
    kind = PureWindowsPath if "\\" in text or re.match(r"^[A-Za-z]:", text) else PurePosixPath
    parent = kind(text).parent
    return str(parent).casefold() if kind is PureWindowsPath else str(parent)


def rejected_local_album_paths(
    entries: Iterable[Mapping[str, object]], *, cooperative: bool = False, own_folder_copies: bool = True,
) -> dict[str, str]:
    """Exclude redundant subset copies while preserving distinct tagged releases. ``own_folder_copies=False`` is
    the rule before a folder of one album's songs counted as its copy, for the one-time copy label pass."""
    from music_app.services.non_album_view_payloads import is_loose_track_album_value
    from music_app.services.metadata import NON_ALBUM_EXCEPTION_VALUES, normalize_exception_value
    from music_app.services.untagged_folder_albums import in_its_folders_album

    physical_sources: dict[tuple[str, str], list[Mapping[str, object]]] = defaultdict(list)
    physical_roots_by_folder: dict[tuple[str, str, str], str] = {}
    # Each tagged file with its folder: the literal parent memo above, else its path (derived only if needed).
    placed: list[tuple[Mapping[str, object], object]] = []
    untagged: dict[str, str] = {}
    for count, entry in enumerate(entries, start=1):
        if cooperative:  # a whole-library build steps aside for requests (2026-12-02)
            foreground_requests.pause_every(count, max_wait_seconds=0.05)
        entry = in_its_folders_album(entry)
        if (
            normalize_exception_value(entry.get("exception_type"))
            in NON_ALBUM_EXCEPTION_VALUES.values()
            or is_loose_track_album_value(entry.get("album"))
        ):
            continue
        path = str(entry.get("path") or "")
        missing_tags = KEPT_LOOSE_LABEL if keeps_loose_album(entry) else missing_album_identity_tags(entry)
        if missing_tags:
            if path:
                untagged[path] = missing_tags
            continue
        if path:
            normalized_path = path.strip()
            folder_identity = None
            if normalized_path and not normalized_path.endswith(("/", "\\")):
                windows_path = "\\" in normalized_path or re.match(r"^[A-Za-z]:", normalized_path)
                separator_index = (
                    max(normalized_path.rfind("/"), normalized_path.rfind("\\"))
                    if windows_path
                    else normalized_path.rfind("/")
                )
                if separator_index >= 0:
                    folder_identity = (
                        str(entry.get("library_root_id") or ""),
                        "windows" if windows_path else "posix",
                        normalized_path[:separator_index],
                    )
            physical_root = (
                physical_roots_by_folder.get(folder_identity)
                if folder_identity is not None
                else None
            )
            if physical_root is None:
                physical_root = physical_album_root(path)
                if folder_identity is not None:
                    physical_roots_by_folder[folder_identity] = physical_root
            physical_sources[(str(entry.get("library_root_id") or ""), physical_root)].append(entry)
            placed.append((entry, folder_identity or ("", "path", path)))
    rejected: dict[str, str] = {}
    sources: dict[tuple[str, str, str, str], list[list[Mapping[str, object]]]] = defaultdict(list)
    # The physical folder of each group, and whether it also holds files of another album.
    placement: dict[int, tuple[tuple[str, str], bool]] = {}

    count = 0
    for physical_key, files in physical_sources.items():
        groups: dict[tuple[str, str, str, str], list[Mapping[str, object]]] = defaultdict(list)
        for entry in files:
            count += 1
            if cooperative:
                foreground_requests.pause_every(count, max_wait_seconds=0.05)
            groups[_identity(entry)].append(entry)
        for identity, group in groups.items():
            sources[identity].append(group)
            placement[id(group)] = (physical_key, len(groups) > 1)
    compared = 0
    for source_groups in sources.values():
        # Strict subsets require competing physical sources. Ordinary albums do
        # not need per-track signatures during a browse projection.
        if len(source_groups) < 2:
            continue
        compared += 1
        if cooperative:
            foreground_requests.pause_every(compared, 10, 0.05)
        copies = [
            (group, {
                (_text(entry.get("title")), _text(entry.get("artist") or entry.get("album_artist")), _duration(entry.get("duration_seconds")))
                for entry in group
                if _text(entry.get("title"))
            })
            for group in source_groups
        ]
        # A proven copy stays a duplicate wherever it sits: a folder of copied songs holds several
        # album names, and that never turns a copy into a mixed-folder problem (owner, 2026-11-24).
        for files, signatures in copies:
            fuller = [other_files for other_files, other in copies if signatures and signatures < other]
            if fuller and (not own_folder_copies or _outside_its_album(files, fuller, placement)):
                rejected.update((str(entry["path"]), "Duplicate track outside album folder") for entry in files)
    rejected.update(_lone_tracks_in_mixed_folders(
        [(entry, folder) for entry, folder in placed if str(entry["path"]) not in rejected],
        {identity: sum(len(group) for group in groups) for identity, groups in sources.items()},
        cooperative=cooperative))
    rejected.update(untagged)
    return rejected


def _outside_its_album(files: list[Mapping[str, object]], fuller: list[list[Mapping[str, object]]],
                       placement: Mapping[int, tuple[tuple[str, str], bool]]) -> bool:
    """A part of an album's songs is a duplicate track outside its album folder when it is one file, when its
    folder holds other albums' files, or when its folder holds a fuller copy's folder (loose in the artist
    folder). A folder of that album's songs alone is the album's copy, complete or not, like a whole copy."""
    (root, folder), mixed = placement[id(files)]
    if len(files) == 1 or mixed:
        return True
    prefix = folder.replace("\\", "/").rstrip("/") + "/"
    return any(other_root == root and other_folder.replace("\\", "/").startswith(prefix)
               for other_files in fuller for (other_root, other_folder), _mixed in [placement[id(other_files)]])


LONE_TRACK_LABEL = "Single track in a folder of unrelated tracks"
# The album titles a folder holds before its lone files are loose tracks rather than albums (two is an album plus
# one stray, which stays an album).
_MIXED_FOLDER_TITLES = 3


def _identity(entry: Mapping[str, object]) -> tuple[str, str, str, str]:
    return (_text(entry.get("album_artist") or entry.get("artist")), _text(entry.get("album")),
            _text(entry.get("edition")), _text(entry.get("year")))


def _lone_tracks_in_mixed_folders(
    placed: list[tuple[Mapping[str, object], object]], files_by_identity: Mapping[tuple[str, str, str, str], int],
    *, cooperative: bool = False,
) -> dict[str, str]:
    """The files that are their album's only file and sit in a physical folder of at least three album titles
    (album and edition, whatever the album artist) where no other file has their title, outside a strict
    multi-album folder. ``placed`` pairs each file with its folder key."""
    from music_app.services.multi_album_folders import strict_multi_album_folders

    by_folder: dict[object, list[Mapping[str, object]]] = defaultdict(list)
    titles: dict[object, Counter] = defaultdict(Counter)
    for count, (entry, folder) in enumerate(placed, start=1):
        if cooperative:
            foreground_requests.pause_every(count, max_wait_seconds=0.05)
        by_folder[folder].append(entry)
        titles[folder][(_text(entry.get("album")), _text(entry.get("edition")))] += 1
    mixed = [folder for folder, counted in titles.items() if len(counted) >= _MIXED_FOLDER_TITLES]
    if not mixed:
        return {}
    strict = strict_multi_album_folders((
        {**entry, "_album_files_elsewhere": files_by_identity[_identity(entry)] > 1}
        for folder in mixed for entry in by_folder[folder]), cooperative=cooperative)
    return {str(entry["path"]): LONE_TRACK_LABEL
            for folder in mixed if physical_album_folder(by_folder[folder][0]["path"]) not in strict
            for entry in by_folder[folder]
            if files_by_identity[_identity(entry)] == 1
            and titles[folder][(_text(entry.get("album")), _text(entry.get("edition")))] == 1}


_PLACEHOLDER_ARTISTS = frozenset({"", "unknown artist"})
_PLACEHOLDER_ALBUMS = frozenset({"", "unknown album"})


UNTAGGED_LABEL = "Missing artist and album"


def missing_album_identity_tags(entry: Mapping[str, object]) -> str | None:
    """Name the absent tags that keep a file out of every album.

    Blank or placeholder artist and album values mean the tags are absent, so
    the file is a loose track, never an "Unknown Artist" or "Unknown Album".
    A song that takes them from its folder's release lacks neither.
    """
    artist_missing, album_missing = identity_tags_missing(entry)
    if (artist_missing or album_missing) and entry.get("album_from_names"):
        return None
    if artist_missing and album_missing:
        return None if entry.get("album_from_folder") else UNTAGGED_LABEL
    if artist_missing:
        return "Missing artist"
    if album_missing:
        return "Missing album"
    return None


def identity_tags_missing(entry: Mapping[str, object]) -> tuple[bool, bool]:
    """Whether the file's own tags name no artist, and no album."""
    missing = (all(_text(entry.get(field)) in _PLACEHOLDER_ARTISTS for field in ("album_artist", "artist")),
               _text(entry.get("album")) in _PLACEHOLDER_ALBUMS)
    # What ripping programs write in other languages, and with the day they read the disc, counts only where neither tag
    # names anything: an artist may well have an album called "Untitled".
    if not all(missing) and _names_nothing("album", str(entry.get("album") or "")) and all(
            _names_nothing("artist", str(entry.get(field) or "")) for field in ("album_artist", "artist")):
        return True, True
    return missing


@lru_cache(maxsize=65536)
def _names_nothing(field: str, value: str) -> bool:
    from music_app.services.filename_evidence import is_placeholder

    return is_placeholder(field, value)


def untagged(entry: Mapping[str, object]) -> bool:
    """Whether the file's own tags name neither an artist nor an album."""
    return all(identity_tags_missing(entry))


# How a file entry without an album artist says so, as the tag readers and the stored entries write it: compared as it
# is, once for every file of a library.
NO_ALBUM_ARTIST = frozenset({None, "", "Unknown Artist"})


def folder_album_identities(entries: Collection[object]) -> dict[str, dict[str, object]]:
    """The artist and year its folder's album gives each file that lacks only its artist tag, by path: the files of
    its folder with its album tag name one album artist (``_album_artist_beside``), that artist's at most one year and
    one edition, its own, and its disc and number are free among them all. The other files are left out. Without such a
    file this is one look at each file's album artist; with one, only the files with its album tag are looked at
    further."""
    from music_app.services.utils import safe_int

    lacking: dict[tuple[str, str], list[Mapping[str, object]]] = defaultdict(list)
    for entry in [entry for entry in entries
                  if isinstance(entry, dict) and entry.get("album_artist") in NO_ALBUM_ARTIST]:
        if entry.get("path") and identity_tags_missing(entry) == (True, False) and _of_an_album(entry):
            lacking[_folder(entry["path"]), _text(entry["album"])].append(entry)
    if not lacking:
        return {}
    named: dict[tuple[str, str], list[Mapping[str, object]]] = defaultdict(list)
    albums = {album for _folder_path, album in lacking}
    tags = {tag: _text(tag) for tag in {entry.get("album") for entry in entries if isinstance(entry, dict)}}
    tags = {tag: album for tag, album in tags.items() if album in albums}
    for entry in [entry for entry in entries if isinstance(entry, dict) and entry.get("album") in tags]:
        key = (_folder(entry.get("path")), tags[entry.get("album")])
        if key in lacking and not any(identity_tags_missing(entry)) and _of_an_album(entry):
            named[key].append(entry)
    found: dict[str, dict[str, object]] = {}
    for key, album in named.items():
        artist, own = _album_artist_beside(*key, album)
        editions = {_text(entry.get("edition")) for entry in own}
        years = {year: entry for entry in own if (year := safe_int(entry.get("year")))}
        if not artist or len(editions) != 1 or len(years) > 1:
            continue
        places = Counter(_place(entry) for entry in (*album, *lacking[key]))
        source = next(iter(years.values()), own[0])
        for entry in lacking[key]:
            place = _place(entry)
            if place is not None and places[place] == 1 and _text(entry.get("edition")) in editions:
                found[str(entry["path"])] = {
                    "album_artist": artist, "artist": artist, "artists": [artist],
                    "year": source.get("year"), "release_date": source.get("release_date")}
    return found


def _album_artist_beside(folder: str, title: str, album: list[Mapping[str, object]]
                         ) -> tuple[str | None, list[Mapping[str, object]]]:
    """The one artist the tagged songs of ``folder`` with the album tag ``title`` name, and that artist's songs. One
    name spelled otherwise in some tags is one artist, spelled as most have it. Where a tag names somebody else, the
    artist counts only as that of more than half of the songs and by a folder around them too; the name always comes
    from a tag."""
    by_name: dict[str, list[Mapping[str, object]]] = defaultdict(list)
    for entry in album:
        by_name[_text(entry.get("album_artist") or entry.get("artist"))].append(entry)
    if len(by_name) == 1:
        [name] = by_name
        return _as_tagged(by_name[name]), album
    most = max(map(len, by_name.values()))
    leading = [name for name, songs in by_name.items() if len(songs) == most]
    around = _names_around(folder, title)
    in_folder = [name for name in by_name if name in around]
    name = leading[0] if len(leading) == 1 else next((name for name in leading if name in in_folder), None)
    if name is None:
        return None, []
    spellings = {name, *(other for other in by_name if other != name and _one_spelling(name, other))}
    own = [entry for spelling in spellings for entry in by_name[spelling]]
    if len(own) != len(album) and not (len(own) * 2 > len(album) and spellings & set(in_folder)):
        return None, []
    return _as_tagged(by_name[name]), own


def _as_tagged(songs: list[Mapping[str, object]]) -> str:
    """The artist as most of the songs write it."""
    return Counter(str(entry.get("album_artist") or entry.get("artist")) for entry in songs).most_common(1)[0][0]


def _names_around(folder: str, title: str) -> set[str]:
    """What the folders of an album may name as its artist: "Artist", or a part of "Artist - 1999 - Album". The drive,
    the album's own name, a genre, a collection and a disc name none."""
    from music_app.services.filename_evidence import names_genre, names_no_artist_folder

    parts = [part.strip() for part in re.split(r"[\\/]", folder) if part.strip() and not part.strip().endswith(":")]
    names = {name for part in parts for name in (part, *re.split(r"\s+[-–—]\s+", part))}
    return {_text(name) for name in names
            if _text(name) != title and not names_genre(name) and not names_no_artist_folder(name)}


# The letters a name needs for one of another spelling to be the same name.
_SPELLED_LETTERS = 6


def _one_spelling(name: str, other: str) -> bool:
    """Whether two artist tags are one name: written without accents, or with one letter wrong, missing or too many."""
    from music_app.services.musicbrainz_correction_kinds import edit_distance, plain_letters

    left, right = plain_letters(name), plain_letters(other)
    return bool(left) and (left == right or min(len(left), len(right)) >= _SPELLED_LETTERS
                           and edit_distance(left, right, limit=1) <= 1)


def _folder(path: object) -> str:
    """The folder part of a path as it is written: the files of one folder are written alike."""
    text = str(path or "")
    return text[:max(text.rfind("/"), text.rfind("\\"))]


def _of_an_album(entry: Mapping[str, object]) -> bool:
    """Whether the file is neither set aside as no album's track nor a loose track with a filled-in album."""
    from music_app.services.metadata import normalize_exception_value

    return not normalize_exception_value(entry.get("exception_type")) and not keeps_loose_album(entry)


def _place(entry: Mapping[str, object]) -> tuple[int, int] | None:
    """The disc and track number of a file; None without a number."""
    from music_app.services.utils import safe_int

    number = safe_int(entry.get("track_number"))
    return (safe_int(entry.get("disc_number")) or 1, number) if number and number > 0 else None


# A loose track whose missing album tag the app filled from its MusicBrainz match (0761). No problem: Problematic
# Files does not list it.
KEPT_LOOSE_LABEL = "Loose track with its album filled in"


def keeps_loose_album(entry: Mapping[str, object]) -> bool:
    """Whether the file's album tag is still the one the app wrote into a loose track (``kept_loose_album``): the
    file is then grouped like an untagged one. A tag a person changed differs, and the ordinary rules apply."""
    kept = _text(entry.get("kept_loose_album"))
    return bool(kept) and kept == _text(entry.get("album"))


def _text(value: object) -> str:
    return " ".join(str(value or "").casefold().split())


def _duration(value: object) -> int:
    try:
        return int(value or 0)
    except (ValueError, TypeError):
        return 0


def physical_album_folder_sql(path_expression: str) -> str:
    path = f"""case when library.local_path_style({path_expression}) = 'windows'
      then replace(library.local_path_key({path_expression}), chr(92), '/')
      else library.local_path_key({path_expression}) end"""
    return f"regexp_replace({path}, '/[^/]*$', '')"


def album_tracks_sql(album: str) -> str:
    """The from item `tracks`: every column of the tracks of the album row `album`, found by album_id alone. Check
    their library on the row, outside it: with library_id in the lookup, a plan without statistics also reads the
    library_id index, one entry for every track of the library."""
    return f"(select tracks.* from library.local_tracks tracks where tracks.album_id = {album}.id offset 0) tracks"


def physical_album_folder_display_sql(path_expression: str) -> str:
    """``physical_album_folder_sql``'s folder in the path's own letter case: shown, never compared or grouped."""
    path = f"""case when library.local_path_style({path_expression}) = 'windows'
      then regexp_replace(replace(btrim({path_expression}), chr(92), '/'), '/+$', '')
      else library.local_path_key({path_expression}) end"""
    return f"regexp_replace({path}, '/[^/]*$', '')"


def physical_album_root_sql(path_expression: str) -> str:
    parent = physical_album_folder_sql(path_expression)
    name = f"regexp_replace({parent}, '^.*/', '')"
    return f"""case when {name} ~* '(^|[^[:alnum:]])(cd|disc|disk)[[:space:]]*[-_.]?[[:space:]]*[0-9]{{1,2}}([^[:alnum:]]|$)'
      then regexp_replace({parent}, '/[^/]*$', '') else {parent} end"""


def local_album_membership_ctes_sql(*, scope_album_key: bool = False, scope_file_ids: bool = False) -> str:
    """Classify existing inventory without changing tags or deleting files."""
    if not scope_album_key:
        # Scan publication owns full physical classification. Browse reads its
        # durable projection instead of rebuilding every source on each request.
        problem_files = """
            select id, track_id, private_path, library_root_id,
              metadata #>> '{scan_cache,file_entry,local_album_membership_problem}' as problem
            from library.local_track_files
            where __FILE_KEY__ scan_cache_stale is false
              and nullif(metadata #>> '{scan_cache,file_entry,local_album_membership_problem}', '') is not null
              -- current_membership_label: the obsolete stored mixed-folder label is no label.
              and metadata #>> '{scan_cache,file_entry,local_album_membership_problem}'
                <> 'Mixed album metadata in one folder'
            offset 0
        """
        if scope_file_ids:
            # Each scoped file by its key: the sparse partial index read every membership-problem file of the
            # library before the scope kept one folder's (audit 2026-12-09, BI-20).
            source = "physical_scope_file_ids cross join lateral (" + problem_files.replace(
                "__FILE_KEY__", "id = physical_scope_file_ids.id and") + ") files"
        else:
            # Planned alone so the sparse partial index from 0112 drives it; joined
            # to the roots first, it read every file's metadata root by root.
            source = "(" + problem_files.replace("__FILE_KEY__", "") + ") files"
        return """
        local_album_membership as materialized (
          select files.id as file_id, files.track_id, files.private_path, files.problem
          from __SOURCE__
          join library.library_roots roots on roots.id = files.library_root_id and roots.is_active is true
          join bootstrap_context on bootstrap_context.library_id = roots.library_id
        )
        """.replace("__SOURCE__", source)
    seeds = ""
    scope_join = ""
    if scope_album_key:
        seed_folder = physical_album_folder_sql("seed_files.private_path")
        seeds = f"""
        local_membership_selected_albums as materialized (
          select albums.id from library.local_albums albums join bootstrap_context
            on bootstrap_context.library_id = albums.library_id
          where albums.album_key = %(album_key)s
        ),
        local_membership_selected_files as materialized (
          select seed_files.id as file_id, seed_files.library_root_id,
            {seed_folder} as physical_folder
          from library.local_track_files seed_files join library.local_tracks seed_tracks
            on seed_tracks.id = seed_files.track_id
          where seed_tracks.album_id in (select id from local_membership_selected_albums)
            and seed_files.scan_cache_stale is false
        ),
        local_membership_selected_folders as materialized (
          select distinct library_root_id, physical_folder
          from local_membership_selected_files
        ),
        local_membership_parent_index as materialized (
          select exists (
            select 1
            from pg_index
            where indexrelid = to_regclass('library.local_track_files_active_physical_parent_idx')
              and indisvalid and indisready and indislive
          ) as available
        ),
        local_membership_candidate_file_ids as materialized (
          select file_id from local_membership_selected_files
          union
          select candidate_files.id
          from local_membership_selected_folders selected_folders
          cross join lateral (
            select scoped_files.id
            from library.local_track_files scoped_files
            where (select available from local_membership_parent_index)
              and scoped_files.library_root_id = selected_folders.library_root_id
              and {physical_album_folder_sql("scoped_files.private_path")} = selected_folders.physical_folder
              and scoped_files.scan_cache_stale is false
            offset 0
          ) candidate_files
        ),"""
        scope_join = "join local_membership_candidate_file_ids candidate_scope on candidate_scope.file_id = files.id"
    return r"""
        __SCOPE_SEEDS__
        local_membership_track_overrides as materialized (
          select distinct on (library_id, track_id) library_id, track_id, override_payload
          from library.exception_overrides where track_id is not null
          order by library_id, track_id, updated_at desc, id desc
        ),
        local_membership_files as materialized (
          select files.id as file_id, tracks.id as track_id, tracks.library_id,
            files.library_root_id, files.private_path,
          __PHYSICAL_ROOT__ as physical_root,
          __PHYSICAL_FOLDER__ as physical_folder,
            regexp_replace(lower(btrim(coalesce(files.scan_file_album, tracks.metadata ->> 'album', albums.title, ''))), '[[:space:]]+', ' ', 'g') as album_name,
            regexp_replace(lower(btrim(coalesce(files.scan_file_album_artist, tracks.metadata ->> 'album_artist', ''))), '[[:space:]]+', ' ', 'g') as album_artist,
            regexp_replace(lower(btrim(coalesce(files.metadata #>> '{scan_cache,file_entry,edition}', albums.metadata ->> 'edition', ''))), '[[:space:]]+', ' ', 'g') as edition,
            btrim(coalesce(files.scan_file_year, albums.release_year::text, '')) as release_year,
            case when nullif(btrim(coalesce(files.metadata #>> '{scan_cache,file_entry,title}', tracks.title, '')), '') is not null
            then jsonb_build_array(
              regexp_replace(lower(btrim(coalesce(files.metadata #>> '{scan_cache,file_entry,title}', tracks.title, ''))), '[[:space:]]+', ' ', 'g'),
              regexp_replace(lower(btrim(coalesce(files.metadata #>> '{scan_cache,file_entry,artist}', artists.name, ''))), '[[:space:]]+', ' ', 'g'),
              trunc(coalesce(tracks.duration_seconds, 0))::bigint
            )::text end as track_signature
          from library.local_track_files files
          __SCOPE_JOIN__
          join library.local_tracks tracks on tracks.id = files.track_id
          join bootstrap_context on bootstrap_context.library_id = tracks.library_id
          join library.library_roots roots on roots.id = files.library_root_id and roots.is_active is true
          left join library.local_albums albums on albums.id = tracks.album_id
          left join library.local_artists artists on artists.id = tracks.artist_id
          left join library.exception_overrides membership_path_override
            on membership_path_override.library_id = tracks.library_id and membership_path_override.track_key = files.private_path
          left join local_membership_track_overrides membership_track_override
            on membership_track_override.library_id = tracks.library_id and membership_track_override.track_id = tracks.id
           and membership_path_override.id is null
          cross join lateral (select __PENDING_OVERRIDE__ as override_payload) membership_pending_override
          where files.scan_cache_stale is false
            and coalesce(files.scan_file_album, tracks.metadata ->> 'album', albums.title, '')
              !~* '^[![:space:]\[\(-]*non[[:space:]_-]*album([[:space:]]|$)'
            and lower(btrim(coalesce(case
              -- An override a held publication kept back already counts (rule_state_postgres's intents).
              when membership_pending_override.override_payload is not null
                then membership_pending_override.override_payload ->> 'exception_type'
              when membership_path_override.override_payload ? 'exception_type' then membership_path_override.override_payload ->> 'exception_type'
              when jsonb_typeof(membership_path_override.override_payload) = 'string' then membership_path_override.override_payload #>> '{}'
              when membership_track_override.override_payload ? 'exception_type' then membership_track_override.override_payload ->> 'exception_type'
              when jsonb_typeof(membership_track_override.override_payload) = 'string' then membership_track_override.override_payload #>> '{}'
              else files.metadata #>> '{scan_cache,file_entry,exception_type}' end, ''))) not in ('interview', 'non-album rarity', 'non album rarity', 'custom collection')
        ),
        -- A folder of copied songs holds several album names; its copies are still compared (owner, 2026-11-24).
        local_membership_sources as materialized (
          select files.library_id, files.library_root_id, files.physical_root,
            files.album_name, files.album_artist, files.edition, files.release_year,
            coalesce(array_agg(distinct files.track_signature) filter (where files.track_signature is not null), array[]::text[]) as signatures,
            count(*) as file_count
          from local_membership_files files
          group by files.library_id, files.library_root_id, files.physical_root,
            files.album_name, files.album_artist, files.edition, files.release_year
        ),
        local_membership_orphan_sources as materialized (
          select distinct source.library_id, source.library_root_id, source.physical_root,
            source.album_name, source.album_artist, source.edition, source.release_year
          from local_membership_sources source
          join local_membership_sources other
            on other.library_id = source.library_id and other.album_name = source.album_name
           and other.album_artist = source.album_artist and other.edition = source.edition and other.release_year = source.release_year
           and cardinality(source.signatures) < cardinality(other.signatures)
           and cardinality(source.signatures) > 0
           and source.signatures <@ other.signatures
          -- As _outside_its_album: one file, a folder holding other albums' files, or a folder holding the fuller
          -- copy's folder. A folder of that album's songs alone is its copy, complete or not.
          where source.file_count = 1
            or starts_with(replace(other.physical_root, chr(92), '/'), replace(source.physical_root, chr(92), '/') || '/')
              and other.library_root_id = source.library_root_id
            or exists (
              select 1 from local_membership_sources neighbour
              where neighbour.library_id = source.library_id and neighbour.library_root_id = source.library_root_id
                and neighbour.physical_root = source.physical_root
                and (neighbour.album_name, neighbour.album_artist, neighbour.edition, neighbour.release_year)
                  is distinct from (source.album_name, source.album_artist, source.edition, source.release_year))
        ),
        local_album_membership as materialized (
          select files.file_id, files.track_id, files.private_path,
            -- As rejected_local_album_paths: a file is labelled only when the rule rejects it. Whether its folder
            -- holds several albums is the album's verdict (multi_album_folders), never a file label (6a047a0af).
            case when source.library_id is not null then 'Duplicate track outside album folder' else null end as problem
          from local_membership_files files
          left join local_membership_orphan_sources source
            on source.library_id = files.library_id and source.library_root_id = files.library_root_id
           and source.physical_root = files.physical_root and source.album_name = files.album_name
           and source.album_artist = files.album_artist and source.edition = files.edition and source.release_year = files.release_year
        )
    """.replace("__PHYSICAL_ROOT__", physical_album_root_sql("files.private_path")).replace(
        "__PHYSICAL_FOLDER__", physical_album_folder_sql("files.private_path")
    ).replace("__SCOPE_SEEDS__", seeds).replace("__SCOPE_JOIN__", scope_join).replace(
        "__PENDING_OVERRIDE__", pending_exception_override_payload_sql("tracks.library_id", "files.private_path")
    )
