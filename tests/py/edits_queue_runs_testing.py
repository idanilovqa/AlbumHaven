"""Approve all and Undo all of the Edits Queue as the background worker decides them, for tests without a worker."""
from __future__ import annotations

from music_app.services.musicbrainz_correction_decision_runs import MusicBrainzCorrectionDecisionRuns


def decision_runs(repository) -> MusicBrainzCorrectionDecisionRuns:
    """The background run on the same database and settings as ``repository``."""
    runs = object.__new__(MusicBrainzCorrectionDecisionRuns)
    runs.__dict__.update(repository.__dict__)
    return runs


def decide_all(service, *, action: str, section: str) -> int:
    """A run of ``action`` over one section, from its request to its last batch; how many changes it decided."""
    runs, now = decision_runs(service._repository), service._now()
    if runs.start(action=action, sections=[section], actor_account_id=None, observed_at=now) is None:
        assert not (runs.latest() or {"completed_at": now})["completed_at"] is None, "another run is still open"
        return 0
    more, total = True, 0
    while more:
        more, decided, _undone_by = runs.decide_next(observed_at=now)
        total += decided
    return total
