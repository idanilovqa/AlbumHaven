"""The worker of the Edits Queue's Approve all and Undo all: batches to the end, a start that goes on, a clean end."""
from __future__ import annotations

import asyncio
import threading
from datetime import datetime, timezone

from music_app.routes.musicbrainz_correction_decisions_asgi import EditsQueueDecisionRunner

NOW = datetime(2026, 11, 16, 10, 20, tzinfo=timezone.utc)


class Runs:
    """``batches``: what each call answers, True for more, an error to raise."""

    def __init__(self, *batches, undone_by=None):
        self.batches, self.failed, self.threads, self.undone_by = list(batches), [], set(), undone_by

    def decide_next(self, *, observed_at):
        self.threads.add(threading.get_ident())
        answer = self.batches.pop(0) if self.batches else False
        if isinstance(answer, Exception):
            raise answer
        return answer, 1, self.undone_by

    def fail(self, *, observed_at):
        self.failed.append(observed_at)


def _runner(runs):
    return EditsQueueDecisionRunner(runs, now=lambda: NOW, retry_seconds=0)


def test_a_run_is_decided_to_its_last_batch_off_the_event_loop():
    runs = Runs(True, True, False, True)

    asyncio.run(_runner(runs).decide_open_run())

    assert runs.batches == [True] and runs.failed == []
    assert threading.get_ident() not in runs.threads


def test_a_batch_that_fails_twice_is_tried_again_and_a_third_failure_in_a_row_ends_the_run():
    error = RuntimeError("deadlock")
    recovered = Runs(error, error, True, error, error, False)
    asyncio.run(_runner(recovered).decide_open_run())
    assert recovered.batches == [] and recovered.failed == [], "each batch has its own tries"

    ended = Runs(True, error, error, error, True)
    asyncio.run(_runner(ended).decide_open_run())
    assert ended.batches == [True] and ended.failed == [NOW]


def test_the_writer_is_told_of_each_batch_that_undid_loose_tracks_also_when_the_run_then_fails():
    error = RuntimeError("deadlock")
    for runs, told in ((Runs(True, False, undone_by=3), [3, 3]), (Runs(True, error, error, error, undone_by=3), [3]),
                       (Runs(True, False), [])):
        accounts = []
        asyncio.run(EditsQueueDecisionRunner(runs, now=lambda: NOW, retry_seconds=0,
                                             after_undo=accounts.append).decide_open_run())
        assert accounts == told


def test_the_look_ups_are_told_once_when_a_run_has_ended_and_not_when_it_failed():
    error = RuntimeError("deadlock")
    for runs, told in ((Runs(True, True, False), [1]), (Runs(True, error, error, error), [])):
        ended = []
        asyncio.run(EditsQueueDecisionRunner(runs, now=lambda: NOW, retry_seconds=0,
                                             after_run=lambda: ended.append(1)).decide_open_run())
        assert ended == told


def test_the_look_for_an_open_run_waits_for_a_starts_first_requests_and_a_stop_ends_the_wait():
    from music_app.services import foreground_requests

    async def scenario():
        runs, stopped = Runs(True, False), Runs(True, False)
        runner, left = _runner(runs), _runner(stopped)
        with foreground_requests.foreground_request():
            runner.start()
            left.start()
            await asyncio.sleep(0.3)
            assert runs.batches == [True, False], "no batch beside a request"
            await asyncio.wait_for(left.stop(), 5)
        while runs.batches:
            await asyncio.sleep(0.01)
        await runner.stop()
        assert stopped.batches == [True, False]

    asyncio.run(asyncio.wait_for(scenario(), 10))


def test_a_start_goes_on_with_a_run_a_stop_left_open_and_a_request_wakes_the_worker():
    async def scenario():
        runs = Runs(True, False)
        runner = _runner(runs)
        runner.start()
        while runs.batches:
            await asyncio.sleep(0.01)
        runs.batches = [True, False]
        await asyncio.sleep(0.05)
        assert runs.batches == [True, False], "nothing is asked while nothing was requested"
        runner.wake()
        while runs.batches:
            await asyncio.sleep(0.01)
        await runner.stop()

    asyncio.run(asyncio.wait_for(scenario(), 10))
