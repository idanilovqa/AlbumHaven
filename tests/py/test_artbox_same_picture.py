"""Owner rule (2026-12-08): one picture, judged by stored picture signatures, is never saved into both artboxes."""

from __future__ import annotations

import json
from pathlib import Path

from music_app.services.artbox_same_picture import repeats_other_artbox

_IMAGES = json.loads(
    (Path(__file__).resolve().parents[1] / "fixtures" / "picture-signature" / "synthetic-covers.json")
    .read_text(encoding="utf-8")
)["images"]
_ALBUM = Path("/Music/Artist/Album")
FRONT, COPY, BACK, UNLISTED = (str(_ALBUM / name) for name in ("front.png", "front-copy.jpg", "back.png", "x.jpg"))
SIGNATURES = {str(_ALBUM / name): image["picture_signature"] for name, image in _IMAGES.items()}


def test_a_new_copy_of_the_other_artboxs_picture_is_refused():
    assert repeats_other_artbox([COPY], [FRONT], signatures=SIGNATURES)
    assert repeats_other_artbox([FRONT], [COPY], signatures=SIGNATURES)


def test_a_different_picture_is_allowed():
    assert not repeats_other_artbox([BACK], [FRONT], signatures=SIGNATURES)
    assert not repeats_other_artbox([BACK], [], signatures=SIGNATURES)


def test_the_same_file_is_refused_even_without_a_stored_signature():
    assert repeats_other_artbox([UNLISTED], [UNLISTED], signatures={})


def test_an_unsigned_picture_is_judged_only_by_its_path():
    assert not repeats_other_artbox([UNLISTED], [FRONT], signatures=SIGNATURES)


def test_a_picture_already_saved_in_its_own_artbox_stays_allowed_while_it_is_kept():
    """Holy Wars: the saved shared choice is kept; once unselected, the rule applies again."""
    assert not repeats_other_artbox([COPY], [FRONT], kept=[COPY], signatures=SIGNATURES)
    assert repeats_other_artbox([COPY], [FRONT], kept=[], signatures=SIGNATURES)
