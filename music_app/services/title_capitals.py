"""Which capital letters of a source's title a tag takes: those the title's language writes; and which accents it
keeps: all its own.

A program cannot know every name, so a rule judges only what it can: Cyrillic titles capitalise the first word and
names, English titles every word but the small ones. A word whose proposed capital breaks its language's rule keeps
the tag's; every other change of the title goes on.
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable
from difflib import SequenceMatcher
from itertools import zip_longest

_WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)*")
_CYRILLIC = re.compile(r"[Ѐ-ӿ]")
# Small words of an English title: lower-case except first and last.
_ENGLISH_SMALL = frozenset("a an the and but or nor as at by for in of on to via per".split())
# Written either way in English titles: adverb or preposition, a credit's join word, a foreign article.
_ENGLISH_EITHER = frozenset("off up out so yet feat ft vs v x n o de la le el van von der du da di etc".split())
# MusicBrainz's editors tell the adverb ("Come On Over") from the preposition; a source that capitalises every word does not.
_ADVERBS = frozenset({"in", "on", "by"})
# Words that name a title's language. A word two of the languages share says nothing and is left out.
_LANGUAGE_WORDS = {
    "en": "the of and you my your is it with this from when what that we are not be i'm don't it's love her his",
    "de": "der das und ich ist nicht ein eine mein dein im von zu für mit auf wir dich mich",
    "fr": "les des et je une dans pour est mon ma où au aux sur avec pas ne moi toi c'est",
    "es": "los las y del una por mi tu con yo sin más corazón",
    "it": "il di che per non della delle sono amore gli nel ti",
    "pt": "os não um uma em meu minha você dos",
    "nl": "het een ik niet voor mijn",
    "nordic": "och att jag det är på som og jeg ikke min din ei",
    "pl": "w na nie się z jest dla",
}
_LANGUAGES = {word: language for language, words in _LANGUAGE_WORDS.items() for word in words.split()}


def title_language(title: object, album_language: str | None = None) -> str | None:
    """The language whose capitals a title follows: "cyrillic" by its letters, else the one its own function words
    name, else its album's (``voted_language`` of its titles), though never English for a title with accented
    letters. None where nothing says."""
    text = str(title or "")
    if _CYRILLIC.search(text):
        return "cyrillic"
    own = voted_language([text])
    if own is None and album_language == "en" and any(letter.isalpha() and not letter.isascii() for letter in text):
        return None
    return own or album_language


def voted_language(titles: Iterable[object]) -> str | None:
    """The language most function words of the titles belong to; None on a tie or without any."""
    votes = Counter(language for title in titles for word in _WORD.findall(str(title or "").casefold().replace("’", "'"))
                    if (language := _LANGUAGES.get(word)))
    (first, count), (_second, runner_up) = (votes.most_common(2) + [(None, 0)] * 2)[:2]
    return first if count > runner_up else None


def settled_capitals(current: object, proposed: str, language: str | None, *, trusted: bool) -> str:
    """``proposed`` with the tag's capitals on each word both hold where the proposal's break the rule of the
    title's ``language``. Without a rule for it (a name, another language, none found: None), a ``trusted`` source's
    capitals stand and any other's never replace the tag's."""
    current = str(current or "")
    judged = language in ("cyrillic", "en")
    if not judged and trusted or judged and current.isupper():
        return proposed
    tag, words = list(_WORD.finditer(current)), list(_WORD.finditer(proposed))
    matching = SequenceMatcher(None, [_folded(word) for word in tag], [_folded(word) for word in words], autojunk=False)
    # A title shouted whole is a sleeve's lettering, no language's capitals.
    shouted = judged and proposed.isupper() and len(words) > 1
    settled, end = [], 0
    for block in matching.get_matching_blocks():
        for offset in range(block.size):
            word = words[block.b + offset]
            # The tag's letters with the source's apostrophe ("don’t").
            own = "".join(theirs if theirs in "'’" and ours in "'’" else ours
                          for ours, theirs in zip_longest(tag[block.a + offset].group(), word.group(), fillvalue=""))
            # Letters spelled otherwise ("é" for "e") are the source's to correct: only the same letters are recased.
            if own != word.group() and own.casefold() == word.group().casefold() and not (
                    judged and not shouted and _follows(own, proposed, word, language, trusted)):
                settled += proposed[end:word.start()], own
                end = word.end()
    return "".join(settled) + proposed[end:]


def with_accents(current: object, proposed: str) -> str:
    """``proposed`` with each accent the tag writes where the source has the bare letter ("Björn" for "Bjorn", "ё" for
    "е"): leaving accents out is a lack of the source. An accent the source adds or writes otherwise is its own."""
    current, proposed = (unicodedata.normalize("NFC", str(text or "")) for text in (current, proposed))
    tag, words = list(_WORD.finditer(current)), list(_WORD.finditer(proposed))
    matching = SequenceMatcher(None, [_folded(word) for word in tag], [_folded(word) for word in words], autojunk=False)
    letters = list(proposed)
    for block in matching.get_matching_blocks():
        for ours, theirs in zip(tag[block.a:block.a + block.size], words[block.b:block.b + block.size]):
            if len(ours.group()) == len(theirs.group()):
                for place, (own, bare) in enumerate(zip(ours.group(), theirs.group()), start=theirs.start()):
                    if _without_accent(own).casefold() == bare.casefold() != own.casefold():
                        letters[place] = own.upper() if bare.isupper() else own.lower()
    return "".join(letters)


def _without_accent(letter: str) -> str:
    """A Latin or Greek letter, or "ё", without its accents; every other letter ("й", "が") is one of its own."""
    base = unicodedata.normalize("NFD", letter)[0]
    return base if letter in "ёЁ" or unicodedata.name(base, "").startswith(("LATIN", "GREEK")) else letter


def _folded(word: re.Match[str]) -> str:
    text = unicodedata.normalize("NFKD", word.group().casefold().replace("’", "'"))
    return "".join(letter for letter in text if not unicodedata.combining(letter))


def _follows(own: str, title: str, word: re.Match[str], language: str, trusted: bool) -> bool:
    """Whether the proposed ``word`` may replace the tag's ``own`` capitals of it."""
    raised = own[0].islower() and word.group()[0].isupper()
    lowered = own[0].isupper() and word.group()[0].islower()
    before, after = title[:word.start()], title[word.end():]
    if not raised and not lowered or before.endswith(("-", "‐", "‑")):
        return not (language == "cyrillic" and raised)
    if language == "cyrillic":
        # A bracket or a dash opens no new sentence.
        return not raised or not _CYRILLIC.search(own) or not re.search(r"[^.!?:/\"«“„\s]\s*$", before)
    # An edited source lowers what its guideline does ("(live)", a title of another language): only a small word it
    # raises inside a title breaks the rule.
    if lowered and trusted:
        return True
    first = not re.search(r"[\w,;&+]['’]?\s*$", before)
    last = not re.match(r"[\s,;&+'’]*\w", after)
    name = own.casefold()
    # A small word beside a bracket or a pause reads either way: "Goodbye (To the Shore)", "(Don't Forget To) Wait".
    if name in _ENGLISH_EITHER or name in _ENGLISH_SMALL and (
            re.search(r"(?:[(\[]|\.\.\.|…)\s*$", before) or re.match(r"\s*(?:[()\[\]]|\.\.\.|…)", after)):
        return trusted or raised and last
    capital = name not in _ENGLISH_SMALL or first or last
    return raised if capital else lowered or trusted and name in _ADVERBS
