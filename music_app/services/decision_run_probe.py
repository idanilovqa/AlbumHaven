"""Run-only: follows a decision the earlier or the new way, as the test asks, and times each library-wide build."""
import json
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODE, LOG = ROOT / "decision-run-mode.txt", ROOT / "decision-run-builds.txt"


def _note(name, started, **more):
    with LOG.open("a", encoding="utf-8") as log:
        log.write(json.dumps({"name": name, "ms": round((time.perf_counter() - started) * 1000, 1), **more}) + "\n")


def _timed(owner, name, label):
    own = getattr(owner, name)

    def run(*args, **kwargs):
        started = time.perf_counter()
        try:
            return own(*args, **kwargs)
        finally:
            _note(label, started)
    setattr(owner, name, run)


def install():
    from music_app.services import library_browse_postgres as browse, problematic_index
    from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository
    _timed(browse.PostgresLibraryBrowseRepository, "_load_utility_rules_rows", "rules build")
    _timed(browse, "_load_duplicate_candidate_album_ids", "duplicates looked up")
    _timed(problematic_index, "_maintain", "problematic files marks")
    _timed(MusicBrainzCorrectionsPostgresRepository, "refresh", "corrections compared")
    own = browse._relation_alias_maps_sql

    def alias_sql(*args, **kwargs):
        _note("alias maps read whole", time.perf_counter())
        return own(*args, **kwargs)
    browse._relation_alias_maps_sql = alias_sql
    _timed(browse.PostgresLibraryBrowseRepository, "_read_relation_alias_maps", "alias maps, read or kept")


def follow(library_state, config, album_keys):
    from music_app.services import state
    code, prewarm = (MODE.read_text(encoding="utf-8").split() if MODE.exists() else ("cure", "0"))
    config["ALBUM_HAVEN_UTILITY_PROJECTION_PREWARM_ENABLED"] = prewarm == "1"
    started = time.perf_counter()
    if code == "before":
        state.invalidate_targeted_library_projections(
            library_state, config, revision=int(library_state.get("inventory_mutation_revision") or 0),
            affected_album_keys=album_keys)
    else:
        state.invalidate_shown_value_projections(library_state, config, affected_album_keys=album_keys)
    _note(f"follow {code} {prewarm}", started, albums=len(album_keys))
