"""What the library owner pastes of a page the app cannot open, read by the app itself: a track list, the page's copied
text, or its source.

Source is never shown or run: a site's own reader (``music_site_pages``) takes what its layout gives, ``music_page_data`` what
any page says of its album for programs, and the page's text is what is left of it without scripts, styles and markup, as of
a page the app downloaded. Text is read line by line: a track list, numbered or not, with or without lengths; a line-up
("name - instruments", "produced by name"); label, catalogue number, date and genres. Whatever stands around them (menus,
comments, adverts) is no such line and is passed over. ``unsure`` says that the text may hold a track list this reader cannot
make out, which is then Claude's to copy; ``lists`` are those of a text that has several, of which the album may be one.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace

from music_app.services.album_research_links import site_of
from music_app.services.album_research_pages import page_text
from music_app.services.album_research_roles import OTHER, standard_roles
from music_app.services.music_page_data import page_data
from music_app.services.music_page_tracks import page_tracks, part_heading
from music_app.services.music_site_pages import album_page, written_day

# As much as a page's source weighs; what is read of it is far less.
PASTE_LIMIT_BYTES = 2_000_000
TRACK_LIMIT, PEOPLE_LIMIT, GENRE_LIMIT = 200, 60, 8
_LINE_LIMIT = 200  # A longer line is prose.
_SOURCE = re.compile(r"<(?:!doctype|html|head|body|div|table|tr|td|span|script|meta|link|section|ul|li|h[1-6]|p|a)\b", re.IGNORECASE)
_CLOCK = re.compile(r"(?<![\d:.])(?:(\d{1,2}):)?(\d{1,3}):([0-5]\d)(?![\d:])")
_NUMBER = re.compile(r"^(?:(?P<disc>\d{1,2})[-.](?P<of_disc>\d{1,2})|(?P<side>[A-H])(?P<of_side>\d{1,2})|(?P<number>\d{1,3}))"
                     r"(?:(?P<mark>\s*[.):]+\s*|\s+[-–—]\s+)|\s+)(?P<rest>\S.*)$")
_NUMBER_ALONE = re.compile(r"^(\d{1,3})\s*[.)]?$")
_HEADING_LIMIT = 80
_EDGES = " \t-–—―·•|:;,"
_TERM = r"\s*(?:[:\t]|\s[-–—]\s)\s*(?P<value>.*)$"
_TERMS = {
    "label": r"(?:record\s+)?(?:labels?|лейблы?|издатель)",
    "catalogue_number": r"catalog(?:ue)?(?:\s*(?:id|number|no\.?|#))?|cat\.?\s*(?:no\.?|#)|каталожный номер|номер по каталогу",
    "date": r"release date|released|release year|year|дата (?:выхода|выпуска|релиза|издания)|год(?: выпуска| издания| выхода)?",
    "genres": r"genres?|styles?|жанры?|стиль"}
_FACTS = {name: re.compile(rf"^(?:{term}){_TERM}", re.IGNORECASE) for name, term in _TERMS.items()}
_HEADS = {name: re.compile(rf"^(?:{term})$", re.IGNORECASE) for name, term in _TERMS.items()}
# What the line after a term alone must hold to be its value.
_IS_VALUE = {"label": re.compile(r"^[^\W\d_]|^[«\"“]").search, "catalogue_number": re.compile(r"\d").search, "date": written_day,
             "genres": re.compile(r"^[^\W\d_]").search}
_BOX_LINES = 30
_RUNS_LIMIT = 50  # More numbered runs than this are no choice between lists.
_NOTE = re.compile(r"\[\d{1,3}\]")  # A wiki page's mark of a source.
_LINEUP = re.compile(r"^(?:line-?\s?up|band members|members|personnel|musicians|credits|состав|участники|музыканты)\b[^:]{0,40}:?$", re.IGNORECASE)
_PERSON = re.compile(r"^(?P<name>[^\t:()–—]{2,80}?)\s*(?:\t+|\s[-–—]\s|:\s|\s\()\s*(?P<role>[^\t]{2,160}?)\)?$")
_DONE_BY = re.compile(r"^(?P<role>[^\W\d][\w ,&/-]{2,60}?)\s+by\s*:?\s+(?P<name>\S.{1,160}?)\.?$", re.IGNORECASE)
# Words that name a role in a line-up and much else on a page.
_VAGUE = frozenset("art cover design keys layout mix music photo photos text voice words альт музыка обложка орган слова стихи текст тексты труба фото хор".split())
_PLACED = frozenset(("recorded", "recording", "запись", "записано"))  # What follows is a place or a day, unless "by" does.
_ON_SONGS = re.compile(r"\s*(?:\bon\s+[\"“«]|[(«\"“]).*$")  # 'vocals on "Song"', "saxophone (Song)"
_LINEUP_GAP = 2  # Lines between people: a heading and its link. More are a page's next part.
_SMALL_WORDS = frozenset("al bin da de del della den der di dos du el la le of the ten ter van von y zu".split())
# What a copied page puts beside a track, which is no part of its title.
_BESIDE = re.compile(r"\s*\b(?:show lyrics|lyrics|instrumental|\(loading lyrics\.\.\.\))\s*$", re.IGNORECASE)


@dataclass(frozen=True)
class Paste:
    """``text``: the page's text, which every value is held against and which alone goes to Claude. The rest is what this
    reader takes: ``tracks`` [{disc, title, length in milliseconds or None}], ``lineup`` [{name, role, written}]."""

    text: str
    title: str | None = None
    artist: str | None = None
    tracks: tuple[dict[str, object], ...] = ()
    lineup: tuple[dict[str, str], ...] = ()
    label: str | None = None
    catalogue_number: str | None = None
    date: str | None = None
    genres: tuple[str, ...] = ()
    lists: tuple[tuple[dict[str, object], ...], ...] = ()  # In place of ``tracks`` where there are several.
    unsure: bool = False  # There may be a track list this reader cannot make out.
    guessed: bool = field(default=False)  # The tracks are lines that little marks as an album's list.

    @property
    def has_facts(self) -> bool:
        return bool(self.lineup or self.label or self.catalogue_number or self.date or self.genres)


def read_paste(url: str, pasted: str) -> Paste:
    """``pasted`` as the page of ``url``: source is read by its site's layout where there is one, else by what it says for
    programs and by its text."""
    if len(_SOURCE.findall(pasted[:200_000])) < 3:
        return _read_text(pasted)
    text = page_text(pasted)
    if found := album_page(site_of(url) or "", pasted):
        return Paste(text=text, title=found["title"], artist=found["artist"], tracks=tuple(found["tracks"]),
                     lineup=tuple(found["lineup"][:PEOPLE_LIMIT]), label=found["label"],
                     catalogue_number=found["catalogue_number"], date=found["date"])
    said, paste = page_data(url, pasted), _read_text(text)
    return _with_data(paste, said) if said else paste


def _with_data(paste: Paste, said: Mapping[str, object]) -> Paste:
    """What the page says for programs, and of its text what that lacks."""
    tracks = said["tracks"]
    # The text may have the lengths of the same list.
    timed = len(paste.tracks) == len(tracks) and all(track["length"] for track in paste.tracks)
    if not tracks or timed and not all(track["length"] for track in tracks):
        tracks, unsure, lists, guessed = paste.tracks, paste.unsure, paste.lists, paste.guessed
    else:
        unsure, lists, guessed = False, (), False
    # Written out, since every value is held against the page's text.
    written = [said["title"], said["artist"], *(track["title"] for track in said["tracks"]),
               *(f"{term}: {said[name]}" for term, name in (("Label", "label"), ("Catalogue number", "catalogue_number"), ("Release date", "date")) if said[name]),
               *([f"Genres: {', '.join(said['genres'])}"] if said["genres"] else [])]
    return replace(paste, text="\n".join([paste.text, *filter(None, written)]), title=said["title"], artist=said["artist"], tracks=tuple(tracks),
                   label=said["label"] or paste.label, catalogue_number=said["catalogue_number"] or paste.catalogue_number,
                   date=written_day(said["date"]) or paste.date, genres=tuple(said["genres"]) or paste.genres,
                   unsure=unsure, lists=lists, guessed=guessed)


def _read_text(text: str) -> Paste:
    lines = [line for raw in text.splitlines() if (line := raw.strip())]
    facts, people, rest = _facts(lines)
    lists, unsure, guessed = _tracks(text, rest)
    alone = len(lists) == 1
    return Paste(text="\n".join(" ".join(line.split()) for line in lines), tracks=tuple(lists[0]) if alone else (), lineup=tuple(people[:PEOPLE_LIMIT]),
                 label=facts.get("label"), catalogue_number=facts.get("catalogue_number"), date=written_day(facts.get("date")),
                 genres=tuple(dict.fromkeys(part for part in re.split(r"\s*[,;/|]\s*", facts.get("genres") or "") if part))[:GENRE_LIMIT],
                 lists=() if alone else tuple(map(tuple, lists)), unsure=unsure, guessed=guessed)


def _facts(lines: list[str]) -> tuple[dict[str, str], list[dict[str, str]], list[str]]:
    """The terms and the people the lines give, and the lines that are neither."""
    facts: dict[str, str] = {}
    people: list[dict[str, str]] = []
    rest: list[str] = []
    in_lineup, strange, wanted, boxed = False, 0, None, _boxed(lines)
    for place, line in enumerate(lines):
        if wanted:  # A term on a line of its own has its value on the next.
            facts.setdefault(wanted, _NOTE.sub("", " ".join(line.split()))[:256])
            wanted = None
            continue
        term = next(((name, found["value"].strip()) for name, form in _FACTS.items() if (found := form.match(line))), None)
        if term:
            in_lineup = False
            if term[1]:
                facts.setdefault(term[0], _NOTE.sub("", " ".join(term[1].split()))[:256])
            else:
                wanted = term[0]
        elif place in boxed:
            in_lineup, wanted = False, boxed[place]
        elif _LINEUP.match(line):
            in_lineup, strange = True, 0
        elif len(line) <= _LINE_LIMIT and not _CLOCK.search(line) and not _NUMBER.match(line) and (found := _people(line, in_lineup)):
            people.extend(found)
            strange = 0
        else:
            strange += 1
            in_lineup = in_lineup and strange <= _LINEUP_GAP
            rest.append(line)
    return facts, list({(person["name"], person["role"]): person for person in people}.values()), rest


def _boxed(lines: list[str]) -> dict[int, str]:
    """The lines that are a term alone with its value on the next line, as the box of a wiki page is copied: which term. One
    such line may be a menu's or a table's; two that differ and stand close are a box, of which the first counts."""
    heads = {place: name for place, line in enumerate(lines) if len(line) <= 40 for name, form in _HEADS.items() if form.match(line)}
    box: dict[int, str] = {}
    last = 0
    for place, name in heads.items():
        value = lines[place + 1] if place + 1 < len(lines) and place + 1 not in heads else ""
        if not _IS_VALUE[name](value) or len(value) > 100:
            continue
        if box and place - last > _BOX_LINES:
            if len(set(box.values())) > 1:
                break
            box = {}
        box[place], last = name, place
    return box if len(set(box.values())) > 1 else {}


def _people(line: str, in_lineup: bool) -> list[dict[str, str]]:
    """Those a line names with what they do: "name - instruments", "instrument: names" or "produced by names". Outside a line-up
    only where an instrument or a role is named: "artist - album" is no person."""
    if (found := _DONE_BY.match(line)) and _is_role(found["role"]):
        return _of_role(found["role"], found["name"])
    if not (found := _PERSON.match(line)):
        return []
    name, role = found["name"].strip(_EDGES), " ".join(found["role"].split()).strip(_EDGES)
    if role.count("(") > role.count(")"):  # Its own last bracket, which the form takes for the one round the role.
        role += ")"
    if not name or not role or _LINEUP.match(name) or name.casefold() in _PLACED or "](" in line:
        return []
    roles = standard_roles(_ON_SONGS.sub("", role)) or [OTHER]
    if _is_role(name) and OTHER in roles:
        return _of_role(name, role) if in_lineup or name.casefold() not in _VAGUE else []
    if all(known == OTHER for known in roles):  # Where people are listed, a dash or a column says what a word of its own is.
        named = in_lineup and ":" not in line and not line[len(found["name"]):].lstrip().startswith("(")
    else:
        named = in_lineup or _is_name(name) or OTHER not in roles
    return [{"name": name, "role": role, "written": role}] if named else []


def _is_role(words: str) -> bool:
    return OTHER not in (standard_roles(words) or [OTHER])


def _is_name(words: str) -> bool:
    """Whether they are written as a person's or a group's name is."""
    parts = words.split()
    return len(parts) <= 5 and ":" not in words and all(not part[0].islower() or part in _SMALL_WORDS for part in parts)


def _of_role(role: str, names: str) -> list[dict[str, str]]:
    """Each of ``names`` that is written as a name is."""
    return [{"name": name, "role": role, "written": role} for part in re.split(r"\s*[,;&/]\s*|\s+(?:and|и|[-–—])\s+", names)
            if (name := part.strip(_EDGES)) and _is_name(name)]


def _tracks(text: str, lines: list[str]) -> tuple[list[list[dict[str, object]]], bool, bool]:
    """The track lists, whether there may be one that cannot be read or told from the others, and whether the only one is a
    guess."""
    if sure := page_tracks(text):
        return [sure], False, False
    runs = _numbered(lines)
    if len(runs) == 1:
        # Without lengths a page's contents or a shop's ranks look the same.
        return runs, False, 2 * len(runs[0]) < len(lines) and not any(track["length"] for track in runs[0])
    listed = [line for line in lines if not _heading(line)]
    # Nothing but short lines: a list somebody typed or copied by itself.
    if not runs and 2 <= len(listed) <= TRACK_LIMIT and all(len(line) <= _LINE_LIMIT and re.search(r"\w", line) for line in lines):
        disc, tracks = 1, []
        for line in lines:
            if part := _heading(line):
                disc = part[1] if tracks and part[0] == "disc" else disc
            else:
                tracks.append({"disc": disc, **_titled(line)})
        if all(track["title"] for track in tracks):
            return [tracks], False, True
    return runs, len(runs) > 1 or sum(1 for line in lines if _CLOCK.search(line) and len(line) <= _LINE_LIMIT) >= 3, False


def _heading(line: str) -> tuple[str, int] | None:
    """Which disc or side a heading starts."""
    return part_heading(line) if len(line) <= _HEADING_LIMIT else None


def _titled(line: str) -> dict[str, object]:
    """A track's line without its number: the title, and the length where it has one."""
    cells = [cell.strip() for cell in line.split("\t") if cell.strip()]
    clocks = [clock for cell in cells[1:] or cells for clock in [_CLOCK.search(cell)] if clock]
    words = cells[0] if len(cells) > 1 else line
    if clocks and len(cells) < 2:
        words = line[:clocks[0].start()] + line[clocks[0].end():]
    title = _BESIDE.sub("", " ".join(re.sub(r"\(\s*\)|\[\s*\]", " ", words).split())).strip(_EDGES)
    if len(title) > 2 and title[0] + title[-1] in ('""', "“”", "«»", "„“", "''"):
        title = title[1:-1].strip()
    length = clocks[0] if clocks else None
    return {"title": title[:512], "length": ((int(length[1] or 0) * 60 + int(length[2])) * 60 + int(length[3])) * 1000 if length else None}


def _numbered(lines: list[str]) -> list[list[dict[str, object]]]:
    """Every run of lines numbered from 1 upwards, a later disc's or side's with the run it follows; one of a single line is
    none. A number may stand on a line of its own, before its title."""
    runs: list[list[dict[str, object]]] = []
    tracks: list[dict[str, object]] = []
    disc, expected, heading, marked = 1, 1, None, False

    def close() -> None:
        nonlocal tracks, disc, expected
        if len(tracks) > 1 and len(runs) < _RUNS_LIMIT and tracks not in runs:
            runs.append(tracks[:TRACK_LIMIT])
        tracks, disc, expected = [], 1, 1

    place = 0
    while place < len(lines):
        line = lines[place]
        place += 1
        if part := _heading(line):
            heading = part
            continue
        if _CLOCK.fullmatch(line):
            if tracks and tracks[-1]["length"] is None:
                tracks[-1]["length"] = _titled(f"x\t{line}")["length"]  # A length on a line after its track.
            continue
        side = own_disc = None
        if alone := _NUMBER_ALONE.match(line):
            number = int(alone[1])
            rest = lines[place] if place < len(lines) else ""
            if number not in (1, expected) or not rest or _CLOCK.fullmatch(rest) or _NUMBER_ALONE.match(rest) and not (
                    place + 1 < len(lines) and _CLOCK.fullmatch(lines[place + 1])):
                continue  # A count of something, or a page's number.
            place += 1
        elif found := _NUMBER.match(line) if len(line) <= _LINE_LIMIT else None:
            number, rest = int(found["of_disc"] or found["of_side"] or found["number"]), found["rest"]
            if tracks and marked and not found["mark"]:
                continue  # "2 hearts" among the lines of a song, in a list written "2. Title".
            own_disc, side = found["disc"] and int(found["disc"]), found["side"] and ord(found["side"]) - 64
        else:
            continue
        group = own_disc or side
        if number == 1 and tracks:
            if heading == ("disc", disc + 1) or own_disc and own_disc == (tracks[-1]["group"] or 0) + 1:
                disc, expected = disc + 1, 1  # The next disc of the same list.
            elif heading and heading[0] == "side" and heading[1] > 1 or side and side == (tracks[-1]["group"] or 0) + 1:
                expected = 1
            else:
                close()
        heading = None
        if number == expected and (group is None or not tracks or expected == 1 or group == tracks[-1]["group"]):
            titled = _titled(rest)
            if titled["title"]:
                marked = marked if tracks else bool(alone or found["mark"])
                tracks.append({"disc": own_disc or disc, **titled, "group": group})
                expected += 1
    close()
    return [[{name: track[name] for name in ("disc", "title", "length")} for track in run] for run in runs]


__all__ = ["PASTE_LIMIT_BYTES", "Paste", "read_paste"]
