"""Stored release decisions name the matcher version that made them, and the idle sweep queues
the automatic decisions an older version made that the versions since can change. A change to
the matcher's rules that leaves the version alone leaves those decisions stale. This test pins
the rules' fingerprint to the version: when it fails, bump the version by adding it to
``RELEASE_MATCHER_SCOPES`` with its scope (and say what changed in its comment), then record the
new version and fingerprint here. Record a new fingerprint under the same version only for a
change that cannot alter any decision, such as a rename."""
from __future__ import annotations

import ast
import hashlib
from pathlib import Path

from music_app.services.musicbrainz_release_identity import RELEASE_MATCHER_SCOPES, RELEASE_MATCHER_VERSION

PINNED_VERSION = 23
# 16: matches certain although a credit, a title, the speed or the track count differs (certainty_marker).
# 17: the main discs of an edition are read from the release group's editions (edition_main_discs).
# 18: lengths in place prove a release with a few off or under a near title; an edition an album opens with;
# an album titled in another language is its release group by its lengths; songs titled as the release at their own
# places are those songs, though a length fits another better.
# Also 18: joined bonus albums (0484) are set aside and put back; an album without one is decided as before;
# refresh_release_groups (0938) looks release groups up again for their genres and decides nothing.
# A group's original release (group_original, 0957) is stored for the series lists and decides nothing.
# 19: orders kept whole, fewer certain short albums, restarted numbers, groups of the album's year, names of untagged
# files and folders; letters of another script in a Latin word count as the ones they look like
# (an album without a release is asked again each week, so 0967 need not name it); 0967 queues the albums the others
# can change, so its scope is "named".
# Also 19: a joined bonus album's songs in a second edition's folder are a set of their own (0971); no release decision
# reads the sets.
# Also 19: an edition of the album's year with other lengths does not keep it from its year's group (queued by 0978).
# Also 19: a decision the database refuses is left out of its job (musicbrainz_refused_data); it decides nothing else.
# Also 19: an album whose job was not answered whole keeps its release group too (holds_match); no rule reads that.
# Also 19: an album left undecided names the releases it was compared with (0975); a candidate decides nothing.
# Also 19: a job's result says that it joined albums (decided_joins), so the worker applies the join at once.
# Also 19: an artist credited with others on every matched album is settled by his own name; no release decision
# reads that, and an artist still in review is looked at again when his albums next are.
# 20: an album title with umlauts is also the one that spells them out; 0993 queues the undecided albums titled so.
# 21: a later disc is a bonus disc by its songs only after discs holding the whole standard edition.
# 22: no release decision changes; the joins of whole discs of one release are decided again (0997 queues them).
# 23: no release decision changes; the volumes of a box stand apart and a set joins only its release's first disc.
PINNED_FINGERPRINT = "b8b058ab95fcf535006b3ccfcec8862cd4ffe8198e32460bb2cb36e69eacac52"

# The modules whose rules decide a release; their docstrings and comments do not count.
_MATCHER_MODULES = ("musicbrainz_release_identity", "musicbrainz_enrichment", "musicbrainz_evidence",
                    "musicbrainz_track_order", "musicbrainz_album_credit_match", "musicbrainz_leftovers",
                    "tracklist_sections", "musicbrainz_musical_keys", "album_one_copy", "release_versions",
                    "musicbrainz_original_year")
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
        # ascii(), not repr(): which characters repr() escapes differs between Python versions.
        digest.update(ascii(_shape(ast.parse(source))).encode("ascii"))
    return digest.hexdigest()


def test_a_change_to_the_matcher_rules_bumps_its_version():
    assert (RELEASE_MATCHER_VERSION, matcher_fingerprint()) == (PINNED_VERSION, PINNED_FINGERPRINT), (
        "The release matcher's rules changed: add a version to RELEASE_MATCHER_SCOPES so the sweep makes its "
        "decisions again, then record the version and fingerprint in this test.")


def test_the_fingerprint_ignores_docstrings_and_comments():
    plain = _shape(ast.parse("def rule(x):\n    return x + 1\n"))
    documented = _shape(ast.parse('def rule(x):\n    """Adds one."""\n    # one more\n    return x + 1\n'))
    changed = _shape(ast.parse("def rule(x):\n    return x + 2\n"))
    assert plain == documented != changed


def test_every_matcher_version_declares_what_its_sweep_re_checks():
    """A bump without a scope would leave the sweep guessing: each version from the first declared
    one names "all", "uncertain" (everything but releases whose tracks pair in order), "parts" (albums without a
    release whose title names a part), "discs" (the releases of albums of several discs) or "named" (none by itself:
    the version's migration queues the albums it names)."""
    first = min(RELEASE_MATCHER_SCOPES)
    assert RELEASE_MATCHER_VERSION == max(RELEASE_MATCHER_SCOPES)
    assert sorted(RELEASE_MATCHER_SCOPES) == list(range(first, RELEASE_MATCHER_VERSION + 1))
    assert set(RELEASE_MATCHER_SCOPES.values()) <= {"all", "uncertain", "parts", "discs", "named"}
    assert RELEASE_MATCHER_SCOPES[first] == "all"
    # The edition rules of 12 (closest lengths, then the earliest) reach releases paired in order too.
    assert RELEASE_MATCHER_SCOPES[12] == "all"
