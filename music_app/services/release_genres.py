"""The eight genres of New Releases, read from the tags MusicBrainz, ListenBrainz and Discogs give an album.

An album has one main genre and is found under every filter its exact genres belong to (owner, 2027-01-01): Prog holds
progressive rock and metal and everything Prog Archives counts as prog; Metal holds what is heavy, hard rock included;
Rock the rest of rock; and prog folk is in Prog and in Folk."""
from __future__ import annotations

import re
from collections.abc import Iterable

# First match wins, in this order.
_GENRE_RULES = tuple((name, re.compile(pattern, re.I)) for name, pattern in (
    ("Prog", r"prog|krautrock|canterbury"),
    ("Metal", r"metal|doom|djent|sludge"),
    ("World", r"^world|afrobeat|afro-?|latin|cumbia|mbalax|desert blues|flamenco|fado|african|balkan|turkish|raga|persian"),
    ("Folk", r"folk|singer.songwriter|celtic|americana"),
    ("Jazz", r"jazz|fusion|bossa"),
    ("Electronic", r"electro|techno|house|ambient|synth|idm|trance|drum and bass|downtempo|trip hop|experimental|drone"),
    ("Rock", r"rock|punk|grunge|shoegaze|blues|hardcore|emo|indie"),
    ("Pop", r"pop|soul|r&b|funk|disco"),
))
# Every rule a genre's name meets puts the album under that filter. A name is read whole: "progressive house" is no prog.
_NOT_PROG = r"house|trance|techno|breaks|bluegrass|country|hip.?hop|rap|soul|r&b|funk"
_FILTER_RULES = tuple((name, re.compile(pattern, re.I), re.compile(but, re.I) if but else None) for name, pattern, but in (
    ("Prog", r"prog|krautrock|canterbury|zeuhl|rock in opposition|^rio$|avant.?garde (?:rock|metal)|avant.?(?:rock|metal)"
             r"|experimental (?:rock|metal)|post.?metal|art.?rock|space.?rock|psych\w* (?:rock|metal|folk)|^psychedelic$"
             r"|symphonic rock|math.?rock|post.?rock|technical (?:\w+ )*metal|tech.?death|djent|dissonant"
             r"|jazz.?rock|rock.?jazz|jazz.?fusion|^fusion|raga rock|indo.?prog|berlin school", _NOT_PROG),
    ("Metal", r"metal|doom|djent|sludge|thrash|grindcore|deathgrind|mathcore|hard.?rock|heavy (?:rock|psych)|nwobhm|stoner|crossover thrash", r"^metalworks$"),
    ("Rock", r"rock|punk|grunge|shoegaze|blues|post.?hardcore|^hardcore$|^emo|screamo|^indie|britpop|new wave|garage(?! house)|^psychedelic$|aor", r"rocksteady"),
    ("Folk", r"folk|singer.?songwriter|celtic|americana|bluegrass|sea shanty|medieval|troubadour|old.?time|appalachian|nordic trad", r"^folktronica$"),
    ("World", r"^world|^ethnic|afro|highlife|juju|soukous|mbalax|gnawa|ra[iï]$|desert blues|tishoumaren|ethio|africa|latin|cumbia|salsa|samba|tango|mpb"
              r"|bossa|choro|forr[oó]|flamenco|fado|balkan|klezmer|gypsy|romani|rebetiko|turkish|anatolian|arab|persian|raga|hindustani|carnatic|qawwali"
              r"|gamelan|throat singing|celtic|reggae|calypso|son cubano|andean|nordic folk|oriental|middle eastern|indigenous", r"latin (?:pop|rap|trap)|reggaeton"),
    ("Jazz", r"jazz|fusion|bossa|bebop|hard bop|big band|swing|canterbury", r"new jack swing"),
    ("Electronic", r"electro|techno|house|ambient|synth|idm|trance|drum and bass|dubstep|downtempo|trip.?hop|berlin school|vaporwave|industrial"
                   r"|ebm|folktronica|glitch|breakbeat|darkwave|chillwave|drone", r"(?:ambient|drone|atmospheric) (?:\w+ )*metal|drone doom|house of"),
    ("Pop", r"pop|soul|r&b|funk|disco|idol", r"funk metal|k.?pop idol survival"),
))
# The tags after these are single votes that say little about an album.
_FILTER_TAGS = 8
_BROAD = {name.lower() for name, _rule in _GENRE_RULES} | {"alternative", "progressive"}
_EXCLUDED_TAGS = re.compile(r"hip.?hop|rap|trap|k-?pop|j-?pop|idol|vocaloid|classical|country|children|anime|visual kei|comedy", re.I)


def genre_for_tags(tags: Iterable[str]) -> str:
    names = [str(tag) for tag in tags][:4]
    if not names or _EXCLUDED_TAGS.search(" ".join(names[:3])):
        return ""
    for name in names:
        for genre, rule in _GENRE_RULES:
            if rule.search(name):
                return genre
    return ""


def known_genres(tags: Iterable[str]) -> list[str]:
    """The tags that name music: people also tag artists by country, year or label."""
    return [str(tag) for tag in tags if any(rule.search(str(tag)) for _genre, rule in _GENRE_RULES)]


def shown_genres(*sources: Iterable[str]) -> list[str]:
    """The genres a card and Album Details name (owner, 2027-01-01): three at most, in lower case, from the sources in
    the order they are trusted. A word as broad as a filter ("metal") is left out beside an exact one ("black metal")."""
    names = list(dict.fromkeys(name for source in sources for tag in source if (name := str(tag).strip().lower())))
    return ([name for name in names if name not in _BROAD] or names)[:3]


def filter_genres(tags: Iterable[str], main: str = "") -> list[str]:
    """Every filter an album is found under: its main genre's first, then those of its exact genres."""
    names = [str(tag) for tag in tags][:_FILTER_TAGS]
    found = {genre for name in names for genre, rule, but in _FILTER_RULES
             if rule.search(name) and not (but and but.search(name))}
    # One metal word makes no rock record of a metal album, nor "rock" beside it: heaviness is what parts the two.
    if main == "Metal" and not any("rock" in name.lower() and name.lower() != "rock" for name in names):
        found.discard("Rock")
    return ([main] if main else []) + [genre for genre, *_rules in _FILTER_RULES if genre in found and genre != main]


def is_excluded(tags: Iterable[str]) -> bool:
    return bool(_EXCLUDED_TAGS.search(" ".join([str(tag) for tag in tags][:3])))
