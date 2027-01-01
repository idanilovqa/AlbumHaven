"""The names a ripper or a player writes where it knows none, in the languages they come in: "Pista 1", "Titel 03",
"Álbum desconocido (01/02/2003 4:05:06)". Such a value says nothing and is replaced whole.

The matcher has its own, English reader (``filename_evidence.is_placeholder``); this one is for corrections alone.
"""
from __future__ import annotations

import re

_TRACK_WORDS = ("audio ?track|track|pista|piste|titel|traccia|faixa|sp[åo]r|raita|[śs]cie[żz]ka|utw[óo]r|stopa|skladba|par[çc]a"
                "|дорожка|трек|композиция|トラック|音轨|音軌|트랙")
_NUMBERED = re.compile(rf"(?:{_TRACK_WORDS})\s*(?:n[ro]?[.º°]?|№|#)?\s*0*(\d{{1,3}})", re.IGNORECASE)
_UNKNOWN = ("unknown|desconocid[oa]|desconhecid[oa]|inconnue?|unbekannte[rs]?|sconosciut[oa]|onbekende?|okänd|ukendt|ukjent"
            "|nieznan[ya]|неизвестн(?:ый|ая|ое)|tuntematon|bilinmeyen")
_ALBUM, _ARTIST = "album|álbum|альбом", "artist[ae]?|artiest|artysta|intérprete|interprete|interpret|künstler|kunstner|wykonawca|исполнитель|артист"
_UNTITLED = "untitled|sin título|sans titre|ohne titel|senza titolo|sem título|bez tytułu|без названия"
_WHOLE = {
    "title": re.compile(rf"{_UNTITLED}|(?:{_UNKNOWN})", re.IGNORECASE),
    # A ripper dates an album it knows nothing of.
    "album": re.compile(rf"(?:{_UNTITLED}|(?:{_UNKNOWN})\s+(?:{_ALBUM})|(?:{_ALBUM})\s+(?:{_UNKNOWN})|不明なアルバム|未知专辑)(?:\s*[(\[][\d\s/.:,apm-]+[)\]])?", re.IGNORECASE),
    "artist": re.compile(rf"(?:{_UNKNOWN})\s+(?:{_ARTIST})|(?:{_ARTIST})\s+(?:{_UNKNOWN})|不明なアーティスト|未知艺术家", re.IGNORECASE)}


def placeholder_number(title: object) -> int | None:
    """The number a title without a name gives its track: 7 for "Pista 07"."""
    found = _NUMBERED.fullmatch(str(title or "").strip(" []()\t"))
    return int(found[1]) if found else None


def names_nothing(field: str, value: object) -> bool:
    """Whether a tag holds such a value; ``field``: title, album, artist or album_artist."""
    field = "artist" if field == "album_artist" else field
    text = str(value or "").strip()
    return field in _WHOLE and (bool(_WHOLE[field].fullmatch(text.strip("[]"))) or field == "title" and placeholder_number(text) is not None)


__all__ = ["names_nothing", "placeholder_number"]
