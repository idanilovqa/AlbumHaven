"""Golden cover pictures for tests: the synthetic drawings in tests/fixtures/picture-signature.

A test that needs a user's chosen picture writes one of these where its scenario keeps it and compares the album
against the revision the app itself computes for those bytes, never a made-up revision (owner, 2026-12-09).
"""
import base64
import json
from functools import cache
from pathlib import Path

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "picture-signature" / "synthetic-covers.json"


@cache
def golden_cover_bytes(name: str = "front.png") -> bytes:
    """One synthetic picture's bytes: front.png, front-copy.jpg (the same drawing as JPEG) or back.png."""
    return base64.b64decode(json.loads(FIXTURE.read_text(encoding="utf-8"))["images"][name]["base64"])


def write_golden_cover(path: Path, name: str = "front.png") -> str:
    """Write the golden picture ``name`` at ``path``; returns its revision as the app computes it."""
    from music_app.services.cover_workflow import cover_revision_for_path

    path = Path(path)
    path.write_bytes(golden_cover_bytes(name))
    return cover_revision_for_path(path)
