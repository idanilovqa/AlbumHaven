"""One name for each role on an album. Pages write roles in their own language and form ("Composers", "вокал"); a fact keeps
the name from here and the page's words beside it."""
from __future__ import annotations

import re

OTHER = "other"
ROLES = (
    "vocals", "backing vocals", "guitar", "lead guitar", "rhythm guitar", "acoustic guitar", "bass", "double bass", "drums",
    "percussion", "keyboards", "piano", "organ", "synthesizer", "accordion", "violin", "viola", "cello", "flute", "saxophone",
    "clarinet", "trumpet", "trombone", "harmonica", "all instruments", "other instrument", "programming", "orchestra", "choir",
    "conductor", "songwriter", "composer", "lyricist", "arranger", "producer", "executive producer", "recording engineer", "mixing",
    "mastering", "remixer", "artwork", "photography", "design", OTHER)
_ALSO = {
    "vocals": ("vocal", "vocalist", "singer", "lead vocals", "lead vocal", "voice", "solo vocals", "soloist"),
    "backing vocals": ("backing vocal", "background vocals", "harmony vocals"),
    "guitar": ("guitars", "guitarist", "electric guitar"), "bass": ("bass guitar", "bassist", "electric bass"), "drums": ("drummer",),
    "keyboards": ("keyboard", "keys", "keyboardist"), "piano": ("pianist",), "synthesizer": ("synth", "synths", "synthesizers"),
    "saxophone": ("sax",), "all instruments": ("instruments",), "programming": ("programmer",),
    "songwriter": ("written", "written by", "writer", "author", "songwriting"), "composer": ("music", "music by", "composed", "composed by"),
    "lyricist": ("lyrics", "lyrics by", "words", "words by", "text"), "arranger": ("arranged", "arranged by", "arrangement"),
    "producer": ("produced", "produced by", "production"),
    "recording engineer": ("engineer", "engineered", "engineered by", "recorded", "recorded by", "recording", "sound engineer"),
    "mixing": ("mixed", "mixed by", "mixer", "mix", "mixing engineer"), "mastering": ("mastered", "mastered by", "mastering engineer"),
    "remixer": ("remix", "remixed by"), "artwork": ("art", "cover", "cover art", "illustration", "illustrator"),
    "photography": ("photo", "photos", "photographer"), "design": ("designer", "graphic design", "layout")}
_RUSSIAN = {
    "vocals": ("вокал", "голос", "пение", "ведущий вокал"), "backing vocals": ("бэк-вокал", "бэк вокал", "бэквокал", "подпевки"),
    "guitar": ("гитара", "гитары", "электрогитара"), "lead guitar": ("соло-гитара",), "rhythm guitar": ("ритм-гитара",),
    "acoustic guitar": ("акустическая гитара",), "bass": ("бас", "бас-гитара", "бас гитара"), "double bass": ("контрабас",),
    "drums": ("ударные", "барабаны"), "percussion": ("перкуссия",), "keyboards": ("клавишные", "клавиши"), "piano": ("фортепиано", "рояль", "пианино"),
    "organ": ("орган",), "synthesizer": ("синтезатор", "синтезаторы"), "accordion": ("аккордеон", "баян"), "violin": ("скрипка",), "viola": ("альт",),
    "cello": ("виолончель",), "flute": ("флейта",), "saxophone": ("саксофон",), "clarinet": ("кларнет",), "trumpet": ("труба",),
    "trombone": ("тромбон",), "harmonica": ("губная гармоника", "губная гармошка"), "programming": ("программирование",), "orchestra": ("оркестр",),
    "choir": ("хор",), "conductor": ("дирижёр", "дирижер"), "composer": ("музыка", "композитор"), "lyricist": ("текст", "тексты", "слова", "стихи", "автор текста", "автор текстов"),
    "arranger": ("аранжировка", "аранжировки", "аранжировщик"), "producer": ("продюсер",), "recording engineer": ("звукорежиссёр", "звукорежиссер", "запись"),
    "mixing": ("сведение",), "mastering": ("мастеринг",), "artwork": ("обложка", "художник"), "photography": ("фото", "фотограф"), "design": ("дизайн",)}
_TURKISH = {
    "vocals": ("vokal", "vokaller"), "guitar": ("gitar",), "drums": ("davul",), "keyboards": ("klavye",),
    "composer": ("besteci", "besteciler"), "songwriter": ("yazar", "yazarlar"), "lyricist": ("söz yazarı", "söz yazarları"),
    "arranger": ("aranjör",), "producer": ("yapımcı", "yapımcılar", "prodüktör")}
_NAMES = {name: name for name in ROLES} | {
    also: name for names in (_ALSO, _RUSSIAN, _TURKISH) for name, others in names.items() for also in others}


def role_words(value: object) -> list[tuple[str, str]]:
    """Each role a text names, with its words there; ``OTHER`` for one that has no name here."""
    parts = re.split(r"\s*(?:[,;/&]|\band\b|\bи\b)\s*", " ".join(str(value or "").casefold().split()))
    return [(_NAMES.get(part) or _NAMES.get(part.removesuffix("s")) or OTHER, part) for part in parts if part]


def standard_roles(value: object) -> list[str]:
    """The roles a text names, each once."""
    return list(dict.fromkeys(name for name, _words in role_words(value)))


__all__ = ["OTHER", "ROLES", "role_words", "standard_roles"]
