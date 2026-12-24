"""Whether a CUE sheet whose FILE line names no file can be the sheet of the one audio file beside it.

The image was usually renamed after the sheet was written, so the sheet's own FILE line does not settle it. A sheet of
another album left in the folder must not give the file its songs: such a sheet is another file's, and is replaced.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from difflib import SequenceMatcher
from pathlib import Path

from music_app.services.cue_program import CueProgram, index_one_frame
from music_app.services.suite_titles import fold

# Words that name no album or artist: what the file is, its place in a set, a folder that gathers albums.
_SAYS_NOTHING = frozenset("""
    a an and the of va various artist artists unknown untitled album albums ep lp cd cds disc disk side vol volume part
    track audio image cdimage iso rip range flac ape wav wv mp3 lossless music library new arrivals downloads
""".split())
_DISC_FOLDER = re.compile(r"(?:cd|disc|disk)\s*\d*")
_ONE_WORD = 0.8
# "Album (Remastered)": the edition in brackets is no part of the name.
_BRACKETS = re.compile(r"[(\[][^)\]]*[)\]]")


def _words(name: object) -> tuple[str, ...]:
    """The words of ``name`` that can tell an album or artist from another; none for "CD 1" or "Various Artists"."""
    return tuple(word for word in fold(_BRACKETS.sub(" ", str(name or ""))).split()
                 if word not in _SAYS_NOTHING and not re.fullmatch(r"(?:cd|disc|disk)?\d+", word))


def _comparable(one: tuple[str, ...], other: tuple[str, ...]) -> bool:
    """Both say something, in one script: a name and its romanization cannot be told apart or together."""
    return bool(one and other) and bool(re.search("[a-z]", "".join(one))) == bool(re.search("[a-z]", "".join(other)))


def _agree(one: tuple[str, ...], other: tuple[str, ...]) -> bool:
    """One name holds every word of the other, a typo aside: a folder names its artist and album together."""
    shorter, longer = sorted((one, other), key=len)
    return all(any(word == near or SequenceMatcher(None, word, near).ratio() >= _ONE_WORD for near in longer)
               for word in shorter)


def sheet_fits(program: CueProgram, image: Path, *, tagged_names: Iterable[object], seconds: float | None) -> bool:
    """Whether the one-file sheet ``program`` can be ``image``'s: its last song starts before the file ends
    (``seconds``, None when unknown), and either its FILE line holds the file's name or is held by it, or its album or artist agrees
    with the file's own tags (``tagged_names``), its name or its folders'. Names that say nothing turn no sheet away."""
    starts = [frame for track in program.tracks if (frame := index_one_frame(track)) is not None]
    # Stored lengths are whole seconds, rounded down.
    if seconds and starts and max(starts) >= (seconds + 1) * 75:
        return False
    line = Path(program.files[0].replace("\\", "/")).stem
    # A rename adds or drops words ("Album.by.uploader"): one name holds the other whole.
    named, own_name = fold(line).split(), fold(image.stem).split()
    if named and own_name and (set(named) <= set(own_name) or set(own_name) <= set(named)):
        return True
    folders = [folder.name for folder in image.parents][:3]
    own = [image.stem, folders[0] if folders else "", *tagged_names]
    if len(folders) > 1 and _DISC_FOLDER.fullmatch(fold(folders[0])):
        own.append(folders[1])
    sheet_names = [_words(program.album_title), _words(program.performer)]
    own_names, around = [_words(name) for name in own], [_words(name) for name in folders]
    if (old := _words(line)) and any(_comparable(old, name) and _agree(old, name) for name in own_names):
        return True
    pairs = [(sheet, name) for sheet in sheet_names for name in own_names if _comparable(sheet, name)]
    return not pairs or any(_agree(*pair) for pair in pairs) or any(
        _comparable(sheet, name) and _agree(sheet, name) for sheet in sheet_names for name in around)
