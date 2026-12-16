"""Stored release decisions name the matcher version that made them, and the idle sweep queues
every automatic decision of an older version. A change to the matcher's rules that leaves the
version alone leaves those decisions stale. This test pins the rules' fingerprint to the version:
when it fails, bump ``RELEASE_MATCHER_VERSION`` (and say what changed in its comment), then record
the new version and fingerprint here. Record a new fingerprint under the same version only for a
change that cannot alter any decision, such as a rename."""
from __future__ import annotations

import ast
import hashlib
from pathlib import Path

from music_app.services.musicbrainz_release_identity import RELEASE_MATCHER_VERSION

PINNED_VERSION = 7
PINNED_FINGERPRINT = "97392c924bf96f004e61b2c3196c50539046ac984d17bdce5907588fff5211c9"

# The modules whose rules decide a release; their docstrings and comments do not count.
_MATCHER_MODULES = ("musicbrainz_release_identity", "musicbrainz_enrichment", "musicbrainz_evidence",
                    "musicbrainz_track_order", "musicbrainz_album_credit_match", "musicbrainz_leftovers",
                    "tracklist_sections")
_SERVICES = Path(__file__).resolve().parents[2] / "music_app" / "services"


def _shape(node: object) -> object:
    """An AST as nested tuples, docstrings and empty fields left out, so that one Python version's
    new empty fields (type parameters) change nothing."""
    if isinstance(node, list):
        return tuple(_shape(item) for item in node
                     if not (isinstance(item, ast.Expr) and isinstance(item.value, ast.Constant)
                             and isinstance(item.value.value, str)))
    if not isinstance(node, ast.AST):
        return node
    fields = ((name, _shape(getattr(node, name, None))) for name in node._fields)
    return (type(node).__name__, *((name, value) for name, value in fields if value not in (None, ())))


def matcher_fingerprint() -> str:
    digest = hashlib.sha256()
    for module in _MATCHER_MODULES:
        source = (_SERVICES / f"{module}.py").read_text(encoding="utf-8")
        digest.update(repr(_shape(ast.parse(source))).encode("utf-8"))
    return digest.hexdigest()


def test_a_change_to_the_matcher_rules_bumps_its_version():
    assert (RELEASE_MATCHER_VERSION, matcher_fingerprint()) == (PINNED_VERSION, PINNED_FINGERPRINT), (
        "The release matcher's rules changed: bump RELEASE_MATCHER_VERSION so the sweep makes its "
        "decisions again, then record the version and fingerprint in this test.")


def test_the_fingerprint_ignores_docstrings_and_comments():
    plain = _shape(ast.parse("def rule(x):\n    return x + 1\n"))
    documented = _shape(ast.parse('def rule(x):\n    """Adds one."""\n    # one more\n    return x + 1\n'))
    changed = _shape(ast.parse("def rule(x):\n    return x + 2\n"))
    assert plain == documented != changed
