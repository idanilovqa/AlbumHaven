"""When two folders are copies of one album: the rule Duplicate files lists copies by, also asked before a folder's
files are proposed to move into another folder."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable


def duplicate_card_text(value: object) -> str:
    """A title or name as Duplicate files compares it: words without case, accents, apostrophes or punctuation."""
    text = unicodedata.normalize("NFKD", str(value or "").casefold())
    text = "".join(character for character in text if not unicodedata.combining(character))
    text = text.replace("'", "").replace("’", "")
    return " ".join(re.sub(r"[\W_]+", " ", text, flags=re.UNICODE).split())


def share_a_song(left: Iterable[tuple[object, object]], right: Iterable[tuple[object, object]]) -> bool:
    """Whether two folders' songs, each (disc number, title), hold one titled song on the same disc. Folders holding
    different discs are parts of one album, whatever they are called."""
    def titled(songs):
        return {(int(disc or 0) or 1, text) for disc, title in songs
                if (text := duplicate_card_text(title)) and text != "unknown track"}

    return not titled(left).isdisjoint(titled(right))
