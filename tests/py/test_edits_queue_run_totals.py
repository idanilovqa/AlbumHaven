"""Which stored states' totals a run of the Edits Queue counts by (0961): those of the changes it decides."""
from music_app.services import edits_queue_states as states
from music_app.services.musicbrainz_correction_decision_runs import _to_decide
from music_app.services.musicbrainz_corrections import ROW_ACTIONS


def _counted(action, chosen=None, left=(), **kind):
    return set(_to_decide(action, list(ROW_ACTIONS[action][1]), chosen, left, **kind))


def test_what_is_decided_already_is_in_none_of_a_runs_totals():
    waiting = {states.PENDING, states.HELD}
    approved = {states.APPROVED, states.APPROVED_SHOWN, states.FAILED_APPROVED}
    applied = {states.APPLIED, states.CHOSEN, states.APPLIED_SHOWN, states.FAILED_APPLIED, states.FAILED_CHOSEN}
    assert _counted("approve") == waiting
    assert _counted("unapprove") == approved
    assert _counted("undo") == waiting | approved | applied
    # A loose track's written change is listed as an applied one, and undone as one.
    assert _counted("undo", loose=True) == waiting | approved | applied | {states.WRITTEN}


def test_a_filtered_run_counts_only_the_filters_states_and_those_it_lists_after_they_left():
    assert _counted("approve", [states.PENDING, states.APPROVED], [states.APPROVED]) == {states.PENDING}
    assert _counted("undo", [states.APPROVED, states.UNDONE], [states.APPROVED]) == {
        states.APPROVED, states.left_section(states.APPROVED)}
    assert _counted("approve", [states.APPROVED]) == set()
