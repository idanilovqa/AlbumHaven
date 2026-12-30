"""The eight genres of New Releases, read from the tags MusicBrainz, ListenBrainz and Discogs give an album."""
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


def is_excluded(tags: Iterable[str]) -> bool:
    return bool(_EXCLUDED_TAGS.search(" ".join([str(tag) for tag in tags][:3])))
