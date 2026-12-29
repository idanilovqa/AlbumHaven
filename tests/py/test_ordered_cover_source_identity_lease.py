"""The cover source identity owner leases its connection per pass, never across its idle wait."""

from __future__ import annotations

from music_app.services import ordered_cover_sources as sources


class _Leases:
    def __init__(self):
        self.open = 0
        self.taken = 0
        self.rolled_back = 0

    def __call__(self):
        return self

    def __enter__(self):
        self.open += 1
        self.taken += 1
        return self

    def __exit__(self, *_exc_info):
        self.open -= 1

    def rollback(self):
        self.rolled_back += 1


class _Waits:
    """The owner's stop event: notes the leases open at each wait and stops the owner at the last one."""

    def __init__(self, leases, passes):
        self._leases = leases
        self._left = passes
        self.seen = []

    def wait(self, seconds):
        self.seen.append((seconds, self._leases.open))
        self._left -= 1
        return self._left < 0

    def is_set(self):
        return False


def _owner(leases, passes, run_pass):
    owner = sources.OrderedCoverSourceIdentityOwner({}, progress=lambda fields: None, connect=leases)
    owner._stop = _Waits(leases, passes)
    owner.run_pass = run_pass
    return owner


def test_the_owner_holds_no_lease_while_it_waits_for_its_next_pass():
    leases = _Leases()
    during = []
    owner = _owner(leases, 2, lambda connection: during.append(leases.open))

    owner._run()

    assert during == [1, 1]
    assert leases.taken == 2
    assert owner._stop.seen == [(0.0, 0), (sources.IDLE_SECONDS, 0), (sources.IDLE_SECONDS, 0)]


def test_a_failed_pass_is_rolled_back_and_waits_for_its_retry_without_a_lease():
    leases = _Leases()

    def fail(connection):
        raise RuntimeError("the pass failed")

    owner = _owner(leases, 1, fail)

    owner._run()

    assert leases.rolled_back == 1
    assert owner._stop.seen == [(0.0, 0), (sources.FAILED_RETRY_SECONDS, 0)]


def test_a_lease_that_fails_after_the_first_pass_waits_for_its_retry_instead_of_stopping_the_owner():
    leases = _Leases()
    ran = []

    def connect():
        if leases.taken == 1 and not ran[1:]:
            ran.append("refused")
            raise RuntimeError("no connection could be leased")
        return leases

    owner = sources.OrderedCoverSourceIdentityOwner({}, progress=lambda fields: None, connect=connect)
    owner._stop = _Waits(leases, 3)
    owner.run_pass = lambda connection: ran.append("pass")

    owner._run()

    assert ran == ["pass", "refused", "pass"]
    assert [seconds for seconds, _open in owner._stop.seen] == [
        0.0, sources.IDLE_SECONDS, sources.FAILED_RETRY_SECONDS, sources.IDLE_SECONDS,
    ]


def test_an_owner_that_cannot_lease_at_start_says_so_and_retries_like_any_later_failure(caplog):
    leases = _Leases()
    refused = []

    def connect():
        if not refused:
            refused.append(True)
            raise RuntimeError("the database is unavailable")
        return leases

    ran = []
    owner = sources.OrderedCoverSourceIdentityOwner({}, progress=lambda fields: None, connect=connect)
    owner._stop = _Waits(leases, 2)
    owner.run_pass = lambda connection: ran.append("pass")

    with caplog.at_level("ERROR", logger="music_app"):
        owner._run()

    assert ran == ["pass"]
    assert [seconds for seconds, _open in owner._stop.seen] == [0.0, sources.FAILED_RETRY_SECONDS, sources.IDLE_SECONDS]
    assert [record.levelname for record in caplog.records] == ["ERROR"]
