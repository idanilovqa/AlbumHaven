"""How well one Discogs release fits a local album (MusicBrainz Delivery 4). Pure: no request, no database.

The tracks decide whether a release counts at all, by the MusicBrainz matcher's own evidence
(``album_signals``) and pairing (``pair_tracks``); what tells editions of one album apart (barcode, catalogue
number, year, country, format, label) only ranks those that count. Each point is stated as a reason.

A release is read as listed, or with its multi-part tracks joined (a suite Discogs lists part by part that
the library holds as one file); and whole, or one disc of it.

``fit``: "exact", every file has its track and every track its file, in order and at its length;
"strong", certainly this album with every file on it, a length unknown or off or its tracks titled otherwise;
"partial", most of the album's songs, some missing or extra; None, not this album. ``holds_all``: every file is on it,
so the files can be this edition with tracks missing. ``reordered``: it holds them in another order, so it is the
album's edition only when no other certainly is the album with the files in theirs. ``aside``: how many karaoke or
instrumental copies of the album's own songs were not counted, as it lists none of them; an edition with them is closer.
"""
from __future__ import annotations

import re
from collections import Counter

from music_app.services.country_names import COUNTRY_NAMES
from music_app.services.discogs_album_search import without_karaoke
from music_app.services.discogs_suggestions import supported
from music_app.services.musicbrainz_discogs_fallback import _another_part, pair_discogs_tracks, release_credits_artist
from music_app.services.musicbrainz_evidence import album_level, album_signals, fold, year_of
from music_app.services.musicbrainz_track_order import lengths_agree_in_place, paired_lengths_agree, same_track_title
from music_app.services.release_suggestion_rule import agreeing_songs
from music_app.services.release_versions import (
    is_other_performance, marked_files, may_pair, mostly_other_recordings, one_sided_performance, whole_performance)

# Raised when the rules below change: every album is then compared again as its artist's job next runs.
SCORER_VERSION = 6
FIT_RANK = {"exact": 3, "strong": 2, "partial": 1}
_CERTAIN = frozenset({"track_list", "track_count"})
# A partial fit still holds this share of the album's songs, and at least two of them.
_PARTIAL_SHARE = 0.6
_LENGTHS_ALONE_TRACKS = 3
# A release of another title is the album from this many songs of the same titles, or from this many of the same lengths,
# each this close in seconds: a song sung again in another language is mostly further off.
_FEWEST_SAME_SONGS = 3
_FEWEST_SAME_LENGTHS = 5
_SAME_LENGTH_SECONDS = 2
# One file's length against a whole release's: gaps and transfers differ by less.
_ONE_FILE_SHARE = 0.05
_TITLES_NAMED = 5
# Tracks that differ, stored beside the closest edition: a release that shares almost nothing is told in words.
_ROWS_KEPT = 60
_ROW_TEXT = 200
_SAME_ARTIST = "Same artist"

# Points a release earns; the tracks carry most of them. They add up to 100.
_SONGS, _COMPLETE, _LENGTHS = 30, 12, 22
_LINKED, _BARCODE, _CATNO, _YEAR, _FORMAT, _LABEL, _COUNTRY = 8, 9, 5, 5, 4, 3, 2
# A fact that contradicts the album's costs half of what agreeing earns.
_AGAINST = 0.5

# "3a", "A1.b": lettered parts of one numbered track. "A", "B" alone are vinyl sides of one track each.
_LETTERED = re.compile(r"^(.*\d)\.?([a-z])$")
# As ``fold`` writes them.
_FORMAT_FAMILIES = (
    ("cassette", ("cassette", "mc")), ("vinyl", ("vinyl", "lp", "shellac", "flexi disc")),
    ("cd", ("cd", "cdr", "sacd", "hdcd")), ("file", ("file", "digital media")),
    ("dvd", ("dvd", "blu ray", "vhs", "video", "laserdisc")),
)
_COUNTRY_CODES = {name.casefold(): code for code, name in COUNTRY_NAMES.items()} | {
    "us": "US", "usa": "US", "uk": "GB", "ussr": "SU", "czech republic": "CZ", "europe": "XE", "worldwide": "XW",
    "south korea": "KR"}
_CATNO_NOISE = re.compile(r"[\W_]+")


def joined_tracks(tracks: list[dict[str, object]]) -> list[dict[str, object]] | None:
    """The tracklist with each multi-part track as one track: a suite under its index entry, or lettered
    parts of one number ("3a", "3b"). None when it has none."""
    groups: list[tuple[object, list[dict[str, object]]]] = []
    for track in tracks:
        suite = track.get("suite") or {}
        lettered = _LETTERED.match(str(track.get("position") or "").strip())
        key = ("suite", suite.get("number")) if suite else (
            "letter", track.get("disc"), lettered.group(1)) if lettered else None
        if key and groups and groups[-1][0] == key:
            groups[-1][1].append(track)
        else:
            groups.append((key, [track]))
    if all(len(parts) == 1 for _key, parts in groups):
        return None
    return [parts[0] if len(parts) == 1 else _one_track(parts) for _key, parts in groups]


def _one_track(parts: list[dict[str, object]]) -> dict[str, object]:
    suite = parts[0].get("suite") or {}
    lengths = [part.get("length") for part in parts]
    return {**parts[0], "title": suite.get("title") or " / ".join(str(part.get("title") or "") for part in parts),
            "length": suite.get("length") or (sum(lengths) if all(lengths) else None)}


def format_families(names) -> set[str]:
    """The kinds of medium format names say ("12\\" Vinyl" and "LP" are both vinyl)."""
    words = {fold(name) for name in names or [] if name}
    return {family for family, known in _FORMAT_FAMILIES for word in words
            if any(re.search(rf"(?<!\w){re.escape(name)}(?!\w)", word) for name in known)}


def _country_code(value: object) -> str | None:
    """A Discogs country name or an ISO code as a code; None for one that names several or none."""
    text = str(value or "").strip()
    return text.upper() if text.upper() in COUNTRY_NAMES else _COUNTRY_CODES.get(text.casefold())


def _named_in(value: object, text: str, *, shortest: int) -> bool:
    """Whether a catalogue number or label stands in the album's title or folder name."""
    compact = _CATNO_NOISE.sub("", str(value or "")).casefold()
    return len(compact) >= shortest and compact in _CATNO_NOISE.sub("", text).casefold()


def edition_facts(album: dict[str, object], release: dict[str, object], *,
                  linked: bool = False) -> tuple[float, list[dict[str, object]]]:
    """What tells this edition from the album's others: points and reasons. ``album["known"]`` holds what the
    album's MusicBrainz release says of its edition (barcode, year, country, formats); ``album["names"]`` its
    title and folder name. A fact unknown on either side counts for nothing, and the year in the files' tags is
    never compared: it cannot be trusted."""
    known = album.get("known") or {}
    points, reasons = 0.0, []

    def tell(key: str, worth: float, agrees: bool, text: str, *, against: bool = True) -> None:
        nonlocal points
        points += worth if agrees else -worth * _AGAINST if against else 0
        reasons.append({"key": key, "agrees": agrees, "text": text})

    if linked:
        tell("linked", _LINKED, True, "MusicBrainz links this release")
    barcode = re.sub(r"\D", "", str(known.get("barcode") or "")).lstrip("0")
    barcodes = {str(code).lstrip("0") for code in release.get("barcodes") or []} - {""}
    if barcode and barcodes:
        tell("barcode", _BARCODE, barcode in barcodes, "Same barcode" if barcode in barcodes else "Another barcode")
    year = year_of(release.get("released") or release.get("year"))
    known_year = year_of(known.get("year"))
    if year and known_year:
        tell("year", _YEAR, year == known_year, f"Released in {year}")
    country, ours = _country_code(release.get("country")), _country_code(known.get("country"))
    if country and ours:
        tell("country", _COUNTRY, country == ours, f"Released in {release.get('country')}")
    formats = release.get("formats") or []
    theirs = format_families([item.get("name") if isinstance(item, dict) else item for item in formats])
    local = format_families(known.get("formats"))
    if theirs and local:
        name = next((item.get("name") if isinstance(item, dict) else item for item in formats), "")
        tell("format", _FORMAT, bool(theirs & local), f"Format: {name}")
    names = str(album.get("names") or "")
    labels = release.get("labels") or []
    # Only a name that is there tells anything: most folders name neither.
    catno = next((item["catno"] for item in labels if _named_in(item.get("catno"), names, shortest=5)
                  and any(sign.isdigit() for sign in item["catno"])), None)
    if catno:
        tell("catno", _CATNO, True, f"Catalogue number {catno} is in your folder name")
    # A label named like the album or its artist (a private release) would always be in the folder name.
    own = f"{album.get('title')} {album.get('local_name')}"
    label = next((item["name"] for item in labels if _named_in(item.get("name"), names, shortest=5)
                  and not _named_in(item.get("name"), own, shortest=5)), None)
    if label:
        tell("label", _LABEL, True, f"Label {label} is in your folder name")
    return points, reasons


def _readings(tracks: list[dict[str, object]]):
    """(disc, joined, tracks) for every way a release can be the album: whole or one of its discs, as listed
    or with multi-part tracks joined."""
    for joined, listed in ((False, tracks), (True, joined_tracks(tracks))):
        if not listed:
            continue
        yield None, joined, listed
        discs = sorted({track["disc"] for track in listed})
        for disc in discs if len(discs) > 1 else ():
            yield disc, joined, [track for track in listed if track["disc"] == disc]


def score_release(album: dict[str, object], release: dict[str, object], *, agreement: str,
                  linked: bool = False) -> dict[str, object] | None:
    """The release's best reading for the album (title, tracks in disc and track order, ``known``, ``names``),
    or None when it is not this album. ``agreement`` is how the titles agree. ``unpaired``: the places in the
    album's tracks of the files the release does not hold."""
    best, aside = _best_reading(album, release, agreement), 0
    bare = without_karaoke(album)
    if bare is not album and not (best and best[-1]["holds_all"]):
        alone = _best_reading(bare, release, agreement)
        if alone and alone[-1]["holds_all"]:
            best, aside = alone, len(album["tracks"]) - len(bare["tracks"])
    if best is None:
        return None
    _rank, disc, joined, fitted = best
    reasons = fitted["reasons"]
    if aside:
        reasons.append({"key": "copies", "agrees": None, "text": (
            "1 karaoke or instrumental copy is" if aside == 1 else f"{aside} karaoke or instrumental copies are")
            + " not counted"})
    if disc is not None:
        reasons.append({"key": "disc", "agrees": None, "text": f"Your album is disc {disc} of this release"})
    if joined or fitted["split"]:
        reasons.append({"key": "joined", "agrees": True, "text": "Its multi-part tracks are one file each"})
    points, facts = edition_facts(album, release, linked=linked)
    return {"fit": "strong" if aside and fitted["fit"] == "exact" else fitted["fit"], "holds_all": fitted["holds_all"],
            "reordered": fitted["reordered"], "aside": aside, "unpaired": fitted["unpaired"],
            "score": max(0, min(100, round(fitted["points"] + points))),
            "reasons": reasons + facts, "disc_position": disc}


def _best_reading(album, release, agreement) -> tuple | None:
    """(rank, disc, joined, fit) of the release's reading that fits best, None when none does."""
    best = None
    for disc, joined, tracks in _readings(release.get("tracks") or []):
        fitted = _fit(album, release, tracks, agreement, disc)
        if fitted is None:
            continue
        rank = (FIT_RANK[fitted["fit"]], fitted["points"], disc is None, not joined)
        if best is None or rank > best[0]:
            best = (rank, disc, joined, fitted)
    return best


def same_songs(album: dict[str, object], release: dict[str, object]) -> str | None:
    """Whether a release of the album's artist under another title (translated, misspelt) holds the album's songs, as
    many as the files: "album" when it is the album, its lengths agreeing too, or every length alone within 2 s from
    five songs (titles in another language or script, or none in the files); "songs" when only the titles agree, so
    another edition of it may be; None when it does not."""
    local, tracks = marked_files(album.get("tracks") or [], album.get("title")), release.get("tracks") or []
    if len(local) != len(tracks) or len(local) < _FEWEST_SAME_SONGS or mostly_other_recordings(local, tracks):
        return None
    signals = album_signals({**album, "tracks": local}, {"tracks": tracks})
    if _another_part(album, release, signals):
        return None
    # Titles that cannot be compared count as agreeing in the signals once the lengths do ("lengths_only").
    if "lengths_only" in signals or not _CERTAIN <= signals:
        return "album" if len(local) >= _FEWEST_SAME_LENGTHS and all(
            file.get("duration_seconds") and track.get("length") and abs(
                float(file["duration_seconds"]) - float(track["length"]) / 1000) <= _SAME_LENGTH_SECONDS
            for file, track in zip(local, tracks)) else None
    in_place = lengths_agree_in_place(local, tracks)
    # At other lengths a live album of the same songs, or the studio one of a live one, is another album.
    if not in_place and whole_performance(local, album.get("title")) != whole_performance(
            tracks, *_album_names(release, tracks)):
        return None
    return "album" if in_place or "durations" in signals else "songs"


def _album_names(release, tracks) -> list[object]:
    """What names a reading of the release: its title and its tracks' headings."""
    return [release.get("title"), *{track.get("section") for track in tracks}]


def _fit(album, release, tracks, agreement, disc) -> dict[str, object] | None:
    album = {**album, "tracks": marked_files(album.get("tracks") or [], album.get("title"))}
    local = album["tracks"]
    if not local or not tracks or mostly_other_recordings(local, tracks):
        return None
    # No release date is passed: it would be compared with the year in the files' tags.
    signals = album_signals(album, {"tracks": tracks})
    if _another_part(album, release, signals, disc):
        return None
    level = album_level(agreement, signals)
    # A tracklist titled otherwise (translated) is the album by its count and every length in place.
    lengths_alone = "lengths_only" in signals or (
        not _CERTAIN <= signals and len(local) >= _LENGTHS_ALONE_TRACKS and lengths_agree_in_place(local, tracks))
    if level is None and not lengths_alone or not lengths_alone and "durations" not in signals \
            and is_other_performance(album, tracks, *_album_names(release, tracks)):
        return None
    paired = pair_discogs_tracks(local, tracks, titled=not lengths_alone)
    pairing, missing = paired["pairing"], paired["missing"]
    songs = len(pairing) / len(local)
    # The matcher's own rule for paired songs' lengths (``paired_lengths_agree``), not one of this module's.
    places, listed = Counter(), {}
    for track in tracks:
        places[track["disc"]] += 1
        listed[(track["disc"], places[track["disc"]])] = float(track.get("length") or 0) / 1000
    deltas = [(pair["length_delta_s"], listed.get((pair["release_disc"], pair["release_position"]), 0.0))
              for pair in pairing if pair.get("length_delta_s") is not None]
    close, lengths_agree = paired_lengths_agree(deltas)
    whole = len(pairing) == len(local) and not missing
    if songs == 1 and (lengths_alone or (level == "strong" and _CERTAIN <= signals)):
        exact = whole and not lengths_alone and paired["quality"] == "order_exact" \
            and len(deltas) == len(local) and lengths_agree
        fit = "exact" if exact else "strong"
    elif songs == 1 or (len(pairing) >= 2 and songs >= _PARTIAL_SHARE):
        fit = "partial"
    else:
        return None
    reordered = paired["quality"] == "reordered"
    return {
        "fit": fit, "holds_all": songs == 1, "reordered": reordered, "unpaired": list(paired["unpaired"]),
        "split": any(pair["joined"] == "split" for pair in pairing),
        "points": _SONGS * songs + _COMPLETE * (1 - len(missing) / len(tracks)) + _LENGTHS * close / len(local),
        "reasons": _track_reasons(len(local), len(pairing), len(missing), len(deltas), close, lengths_agree,
                                  reordered=reordered, lengths_alone=lengths_alone)}


def _track_reasons(local: int, paired: int, missing: int, known: int, close: int, lengths_agree: bool, *,
                   reordered: bool, lengths_alone: bool) -> list[dict[str, object]]:
    reasons = [{"key": "tracks", "agrees": paired == local,
                "text": ("Its track agrees" if local == 1 else f"All {local} tracks agree") if paired == local
                else f"{paired} of your {_count(local)} are on it"}]
    if lengths_alone:
        reasons.append({"key": "titles", "agrees": None, "text": "Tracks are titled otherwise; their lengths agree"})
    if missing:
        reasons.append({"key": "missing", "agrees": False, "text": f"It lists {_count(missing)} you do not have"})
    if not known:
        reasons.append({"key": "lengths", "agrees": None, "text": "Discogs lists no track lengths"})
    else:
        reasons.append({"key": "lengths", "agrees": lengths_agree,
                        "text": "Track lengths agree" if lengths_agree
                        else f"Lengths agree on {close} of {_count(known)}"})
    if reordered:
        reasons.append({"key": "order", "agrees": False, "text": "Its tracks are in another order"})
    return reasons


def may_be_one_file(album: dict[str, object], release: dict[str, object]) -> bool:
    """Whether the album's one file can be the whole release: as long as its tracks together, or they have no
    lengths. Its songs cannot be compared then."""
    local, lengths = list(album.get("tracks") or []), [track.get("length") for track in release.get("tracks") or []]
    if len(local) != 1 or len(lengths) < 2:
        return False
    seconds, whole = float(local[0].get("duration_seconds") or 0), sum(length or 0 for length in lengths) / 1000
    return not seconds or not all(lengths) or abs(seconds - whole) <= _ONE_FILE_SHARE * whole


def _nearest_reading(local, release) -> tuple | None:
    """(how close, tracks, pairing) of the release read the way that holds most of the files."""
    best = None
    for _disc, _joined, tracks in _readings(release.get("tracks") or []):
        paired = pair_discogs_tracks(local, tracks)
        near = len(paired["pairing"]), -len(paired["missing"])
        if best is None or near > best[0]:
            best = near, tracks, paired
    return best


def edition_differences(album: dict[str, object], release: dict[str, object]) -> tuple[tuple[int, int], list[str]]:
    """How close a release that does not fit is, larger is closer, and what differs: tracks, lengths, discs."""
    near, differs, _own, _rows = _compared(album, release)
    return near, differs


def edition_comparison(album: dict[str, object], release: dict[str, object]) -> dict[str, object]:
    """``differs``: what ``edition_differences`` says, for a release shown beside the files. ``tracks``: the same track
    by track, each file or release track that differs once, in the files' order: {"position", "title", "seconds",
    "remote_position", "remote_title", "remote_seconds", "change"}, the change being "absent" (the release lacks the
    file), "missing" (the files lack the track), "length", "position" or "title". Titles are compared only where the
    order agrees. Empty when more differ than are kept. ``album_differs``: what differs of the album, not of a track."""
    _near, differs, own, rows = _compared(album, release)
    return {"differs": differs, "album_differs": own, "tracks": rows if len(rows) <= _ROWS_KEPT else []}


def _compared(album, release) -> tuple[tuple[int, int], list[str], list[str], list[dict[str, object]]]:
    """(how close, everything that differs, what differs of the album alone, what differs track by track)."""
    local = marked_files(album.get("tracks") or [], album.get("title"))
    best = _nearest_reading(local, release)
    if best is None:
        none = ["Discogs lists no tracks for it"]
        return (0, 0), none, none, []
    near, tracks, paired = best
    places, listed, track_places = Counter(), {}, {}
    for track in tracks:
        places[track["disc"]] += 1
        listed[(track["disc"], places[track["disc"]])] = track
        track_places[id(track)] = track["disc"], places[track["disc"]]
    missing = [listed[(item["release_disc"], item["release_position"])] for item in paired["missing"]]
    whole = whole_performance(local, album.get("title")) | whole_performance(tracks, *_album_names(release, tracks))
    absent, other_lengths, changes = [], [], _paired_changes(local, listed, paired)
    for index in paired["unpaired"]:
        file = local[index]
        same = next((track for track in missing if track.get("length") and file.get("duration_seconds")
                     and same_track_title(file.get("title"), track.get("title"))
                     and may_pair(file, track) and not one_sided_performance(file, track, whole)), None)
        changes[index] = ("absent", None) if same is None else ("length", same)
        if same is None:
            absent.append(file)
            continue
        missing.remove(same)
        other_lengths.append(f"{file.get('title')} (yours {_clock(float(file['duration_seconds']))}, "
                             f"there {_clock(same['length'] / 1000)})")
    signals = album_signals({**album, "tracks": local}, {"tracks": tracks})
    own = ["Its title names another part"] if _another_part(album, release, signals) else []
    texts = list(own)
    if absent:
        texts.append(f"{len(absent)} of your {_count(len(local))} {'is' if len(absent) == 1 else 'are'} not on it: "
                     + _named([str(file.get("title") or "untitled") for file in absent]))
    if missing:
        texts.append(f"It lists {_count(len(missing))} you do not have: "
                     + _named([str(track.get("title") or "untitled") for track in missing]))
    if other_lengths:
        texts.append("Other lengths: " + _named(other_lengths))
    discs = len({track["disc"] for track in release["tracks"]})
    ours = len({file.get("disc_number") or 1 for file in local})
    if discs != ours:
        own.append(f"It has {discs} disc{'' if discs == 1 else 's'}, your album {ours}")
        texts.append(own[-1])

    def place(disc: object, number: object) -> str:
        return "" if not number else f"{disc}-{number}" if max(discs, ours) > 1 else str(number)

    def row(file: dict[str, object] | None, track: dict[str, object] | None, change: str) -> dict[str, object]:
        return {"position": place(file.get("disc_number") or 1, file.get("track_number")) if file else "",
                "title": str(file.get("title") or "")[:_ROW_TEXT] if file else "",
                "seconds": round(float(file.get("duration_seconds") or 0)) if file else 0,
                "remote_position": place(*track_places[id(track)]) if track else "",
                "remote_title": str(track.get("title") or "")[:_ROW_TEXT] if track else "",
                "remote_seconds": round((track.get("length") or 0) / 1000) if track else 0, "change": change}

    rows = [row(local[index], track, change) for index, (change, track) in sorted(changes.items())]
    rows += [row(None, track, "missing") for track in missing]
    return near, texts or ["Its tracks are other recordings"], own, rows


def _paired_changes(local, listed, paired) -> dict[int, tuple[str, dict[str, object]]]:
    """{the file's index: (change, its track)} of the files the release holds at another place or under another title.
    One kind alone: where the order differs, titles are not compared."""
    unpaired, changes = set(paired["unpaired"]), {}
    one_disc = len({disc for disc, _place in listed}) == 1
    # A pairing lists its pairs in the files' own order.
    for index, pair in zip((index for index in range(len(local)) if index not in unpaired), paired["pairing"]):
        at = pair["release_disc"], pair["release_position"]
        if paired["quality"] == "reordered":
            # One disc of a set is compared as an album of its own.
            if pair["track_number"] and (pair["track_number"] != at[1] or not one_disc and pair["disc_number"] != at[0]):
                changes[index] = "position", listed[at]
        elif not pair["joined"] and fold(local[index].get("title")) != fold(listed[at].get("title")):
            changes[index] = "title", listed[at]
    return changes


def release_songs(album: dict[str, object], release: dict[str, object]) -> dict[str, int]:
    """{"agreeing", "files"}: how many of the album's files agree with the release's songs by title and length
    (``agreeing_songs``), in the reading of the release that holds the most of them."""
    files = album.get("tracks") or []
    read = [agreeing_songs(files, tracks) for _disc, _joined, tracks in _readings(release.get("tracks") or [])]
    return {"agreeing": max((found["agreeing"] for found in read), default=0), "files": len(files)}


def suggestion_evidence(album: dict[str, object], names: tuple[str, ...], songs: dict[str, int], *, artist: object,
                        release: dict[str, object]) -> list[str] | None:
    """What speaks for a release that is not decided to be the album, or None when its songs do not support it
    (``songs``, of ``release_songs``): nothing else makes a suggestion. In order: the songs, its artist where it is the
    album's (the matched Discogs artist by id, or by name: ``names``; ``artist`` is how the release credits it), the
    year MusicBrainz knows."""
    if not supported(songs):
        return None
    evidence = [f"{songs['agreeing']} of your {_count(songs['files'])}"]
    matched = album.get("discogs_artist_id")
    by_id = matched and any(str(credit.get("id")) == str(matched) for credit in release.get("artists") or [])
    if by_id or str(artist or "").strip() and release_credits_artist(names, {"artists": [{"name": str(artist)}]}):
        evidence.append(_SAME_ARTIST)
    known_year = year_of((album.get("known") or {}).get("year"))
    if known_year and year_of(release.get("released") or release.get("year")) == known_year:
        evidence.append(f"Released in {known_year}")
    return evidence


def suggestion_order(release: dict[str, object]) -> tuple[float, bool, bool]:
    """Suggestions sort by this: the largest share of the files first, then the album's own artist, then its year."""
    songs, fits = release["songs"], release["fits"]
    return (-songs["agreeing"] / songs["files"], _SAME_ARTIST not in fits,
            not any(fit.startswith("Released in") for fit in fits))


def _clock(seconds: float) -> str:
    return f"{round(seconds) // 60}:{round(seconds) % 60:02d}"


def _count(number: int) -> str:
    return f"{number} track{'' if number == 1 else 's'}"


def _named(texts: list[str]) -> str:
    more = len(texts) - _TITLES_NAMED
    return ", ".join(text[:120] for text in texts[:_TITLES_NAMED]) + (f" and {more} more" if more > 0 else "")


def edition_order(edition: dict[str, object]) -> tuple:
    """Sorts scored editions best first, the same on every run: the fit, the fewest files it lacks or that were not
    counted, the files' own order before another, the score, then the lower id."""
    return (-FIT_RANK[edition["fit"]], len(edition["unpaired"]) + edition["aside"], edition["reordered"],
            -edition["score"], int(edition["release"]["id"]))


def promising_versions(album: dict[str, object], versions: list[dict[str, object]], *,
                       main_release: int | None = None) -> list[int]:
    """A master's versions worth reading, the likeliest first: by what the version list already says (year,
    country, format, catalogue number), the main release first among equals, then one of each year and format before
    a second: pressings of one year mostly hold the same tracks. Video versions are left out."""
    ranked, alike = [], Counter()
    for place, version in enumerate(versions):
        formats = [*(version.get("major_formats") or []), str(version.get("format") or "")]
        families = format_families(formats)
        if families and families <= {"dvd"}:
            continue
        points, _reasons = edition_facts(album, {
            "year": version.get("year"), "country": version.get("country"), "formats": formats,
            "labels": [{"name": version.get("label"), "catno": version.get("catno")}]})
        kind = (points, version.get("year"), *sorted(families))
        ranked.append((-points, version["id"] != main_release, alike[kind], place, version["id"]))
        alike[kind] += 1
    return [item[-1] for item in sorted(ranked)]
