"""Route contracts proved in-process with stand-ins, after BI-20 moved the route's registry contract to a real
database (audit 2026-12-09). The registry entry now budgets the table rows Postgres reads; these keep the
statements, filesystem and in-memory work each stand-in test proved, with their budgets unchanged (owner
decision 2026-12-10).

    measure_scale_pair(run=run, **in_process_proof(interaction_id))
"""
from __future__ import annotations

_A = "py:routes/api_wave_a_asgi_routes.py#"
_C = "py:routes/musicbrainz_corrections_asgi.py#"
_D = "py:routes/api_wave_d_asgi_routes.py#"
_R = "py:routes/api_read_asgi_routes.py#"

_PROOFS = {
    _R + "utilities_duplicate_copy_preview": (
        (20, 1000),
        {"pool_leases": 1, "sql_statements": 1, "filesystem_enumerations": 0, "stat_calls": 0, "path_resolves": 0,
         "open_calls": 0, "builder_calls": 0},
        "stat_calls",
    ),
    _A + "utilities_remove_duplicate_copy": (
        (20, 1000),
        {"pool_leases": 2, "sql_statements": 2, "transactions": 1, "filesystem_enumerations": 2, "stat_calls": 37,
         "path_resolves": 36, "open_calls": 0, "builder_calls": 0},
        "stat_calls",
    ),
    _A + "confirm_missing_album_removal": ((20, 1000), {"filesystem_enumerations": 0, "stat_calls": 13, "open_calls": 0}, "stat_calls"),
    _A + "mark_album_version": ((20, 14000), {"candidate_rows": 0, "membership_rows": 0, "scanned_rows": 29}, "candidate_rows"),
    _A + "rescan_missing_album": ((10, 400), {"sql_statements": 2, "stat_calls": 4, "filesystem_enumerations": 0}, "stat_calls"),
    _A + "tag_editor_fold_decision": ((20, 160000), {"sql_statements": 10, "returned_rows": 12, "candidate_rows": 2}, "returned_rows"),
    _A + "tag_editor_folder_files": ((20, 1000), {"filesystem_enumerations": 1, "stat_calls": 11, "media_parses": 3}, "stat_calls"),
    # 11 statements: one reservation statement for the Postgres save locks.
    _A + "utilities_edit_tags": (
        (20, 160000),
        {"sql_statements": 11, "returned_rows": 37, "affected_rows": 5, "builder_calls": 2, "candidate_rows": 0,
         "membership_rows": 0, "filesystem_enumerations": 0, "stat_calls": 17, "open_calls": 0},
        "membership_rows",
    ),
    # 32 statements: a deferred write also publishes its own albums' gallery membership (FTC-TAGS-050), a constant
    # number of keyed statements; with no library context in the stand-in test that is its one context read.
    _A + "utilities_move_album": ((20, 160000), {"builder_calls": 0, "returned_rows": 6, "sql_statements": 32, "invalidations": 1}, "returned_rows"),
    _D + "albums_selected_covers_read": (
        (20, 1000),
        {"candidate_rows": 0, "membership_rows": 0, "filesystem_enumerations": 0, "stat_calls": 4, "path_resolves": 18,
         "open_calls": 0, "media_parses": 0},
        "stat_calls",
    ),
    _D + "albums_selected_covers_save": (
        (20, 1000),
        {"candidate_rows": 0, "membership_rows": 0, "filesystem_enumerations": 0, "stat_calls": 19, "path_resolves": 27,
         "open_calls": 0, "media_parses": 0},
        "stat_calls",
    ),
    _D + "utilities_fetch_cover": ((20, 14000), {"filesystem_enumerations": 0, "stat_calls": 4, "open_calls": 0, "media_parses": 0}, "stat_calls"),
    _D + "utilities_fetch_covers_unsuccessful": ((20, 160000), {"candidate_rows": 0, "builder_calls": 1}, "candidate_rows"),
    _C + "clear_applied": (
        (10, 15000),
        {"pool_leases": 1, "sql_statements": 10, "candidate_rows": 12},
        "candidate_rows",
    ),
    _C + "decide_rows": (
        (10, 15000),
        {"pool_leases": 1, "sql_statements": 10, "candidate_rows": 12},
        "candidate_rows",
    ),
    _C + "get_edits_queue": (
        (10, 15000),
        {"pool_leases": 3, "sql_statements": 6, "candidate_rows": 600},
        "candidate_rows",
    ),
    # The filter's menu: whether the states are complete, and the totals by state and kind.
    _C + "get_edits_queue_filter": (
        (10, 15000),
        {"pool_leases": 2, "sql_statements": 2, "candidate_rows": 0},
        "candidate_rows",
    ),
    # One page of the Flat view: the next and the moved albums and the next loose tracks (51 each at most, a track's
    # changes at most four), and the kept albums' rows by key.
    _C + "get_edits_queue_flat_page": (
        (60, 15000),
        {"pool_leases": 1, "sql_statements": 4, "candidate_rows": 357},
        "candidate_rows",
    ),
    _C + "get_edits_queue_page": (
        (10, 15000),
        {"pool_leases": 1, "sql_statements": 2, "candidate_rows": 60},
        "candidate_rows",
    ),
    _C + "list_correction_albums": (
        (10, 15000),
        {"pool_leases": 1, "sql_statements": 3, "candidate_rows": 102},
        "candidate_rows",
    ),
    _A + "utilities_combine_album_folders": (
        (20, 1000),
        {"pool_leases": 3, "sql_statements": 11, "transactions": 5, "filesystem_enumerations": 4, "stat_calls": 59, "path_resolves": 7, "open_calls": 3, "builder_calls": 0},
        "stat_calls",
    ),
    _C + "undo_written_cue": (
        (20, 14000),
        {"pool_leases": 3, "sql_statements": 4, "filesystem_enumerations": 0, "stat_calls": 2, "path_resolves": 3, "open_calls": 1, "media_parses": 0},
        "stat_calls",
    ),
}


def in_process_proof(interaction_id: str) -> dict[str, object]:
    """`measure_scale_pair` arguments for the interaction's in-process proof, none of which may grow."""
    (small, large), budgets, growth = _PROOFS[interaction_id]
    registry = {"interactions": [{
        "id": interaction_id, "cardinalities": {"small": small, "production": large}, "budgets": budgets,
        "growth": {"metric": growth, "largeMinusSmallMax": 0},
    }]}
    return {"interaction_id": interaction_id, "small": small, "large": large, "budgets": budgets,
            "growth": (growth, 0), "registry": registry}
