"""An announcement too large for one notification is sent as parts and applied once, whole
(music_app/worker/announcement_parts.py)."""
from __future__ import annotations

import json
import logging
import random

from music_app.worker import announce_to_web
from music_app.worker.announcement_parts import PART_KIND, PART_SECONDS, PartAssembler, payloads
from music_app.worker.runner import BackgroundRunner

POSTGRES_NOTIFY_LIMIT = 8000  # a payload must be shorter than this many bytes


class Connection:
    def __init__(self):
        self.statements = []
        self.sent = []

    def execute(self, sql, params):
        self.statements.append(sql)
        channel, payload = params
        self.sent.extend([payload] if isinstance(payload, str) else payload)


def _runner(heard):
    runner = BackgroundRunner.__new__(BackgroundRunner)
    runner.logger = logging.getLogger("test")
    runner.announcements = {"watch-commit": heard.append}
    runner._announcement_parts = PartAssembler()
    return runner


def _large_fields(paths=4000, revision=7):
    return {
        "revision": revision,
        "affected_album_keys": [f"artist-{index}::album-{index}" for index in range(paths // 10)],
        "active_track_paths": [f"/fixture-library/ärtist-{index}/album/{index:05}.flac" for index in range(paths)],
    }


def test_an_announcement_that_fits_is_sent_as_one_plain_notification():
    connection = Connection()
    announce_to_web(connection, "watch-commit", revision=7)

    assert connection.statements == ["select pg_notify(%s, %s)"]
    assert json.loads(connection.sent[0]) == {"kind": "watch-commit", "revision": 7}


def test_a_large_announcement_is_sent_in_one_statement_as_parts_that_each_fit():
    connection = Connection()
    announce_to_web(connection, "watch-commit", **_large_fields())

    assert len(connection.statements) == 1
    assert len(connection.sent) > 10
    assert max(len(part.encode("utf-8")) for part in connection.sent) < POSTGRES_NOTIFY_LIMIT
    assert {json.loads(part)["kind"] for part in connection.sent} == {PART_KIND}


def test_web_applies_a_large_announcement_once_whole_whatever_order_its_parts_arrive_in():
    connection = Connection()
    fields = _large_fields()
    announce_to_web(connection, "watch-commit", **fields)
    heard = []
    runner = _runner(heard)
    parts = list(connection.sent)
    random.Random(3).shuffle(parts)

    for part in parts[:-1]:
        runner.announced(part)
    assert heard == [], "nothing is applied before the last part"
    runner.announced(parts[-1])

    assert heard == [{"kind": "watch-commit", **fields}]


def test_an_announcement_missing_any_one_part_is_never_applied():
    connection = Connection()
    announce_to_web(connection, "watch-commit", **_large_fields())
    for missing in (0, len(connection.sent) // 2, len(connection.sent) - 1):
        heard = []
        runner = _runner(heard)
        for index, part in enumerate(connection.sent):
            if index != missing:
                runner.announced(part)
        assert heard == [], f"applied without part {missing}"


def test_parts_interleaved_from_two_senders_apply_neither_and_never_mix():
    first, second = Connection(), Connection()
    announce_to_web(first, "watch-commit", **_large_fields(2000, revision=1))
    announce_to_web(second, "watch-commit", **_large_fields(3000, revision=2))
    heard = []
    runner = _runner(heard)

    for index in range(max(len(first.sent), len(second.sent))):
        for sent in (first.sent, second.sent):
            if index < len(sent):
                runner.announced(sent[index])

    assert heard == []
    # Each sent whole afterwards, one after the other as Postgres queues them, is applied.
    for part in first.sent + second.sent:
        runner.announced(part)
    assert [(message["revision"], len(message["active_track_paths"])) for message in heard] == [(1, 2000), (2, 3000)]


def test_parts_whose_rest_is_missing_are_dropped_by_the_next_announcement_which_is_applied(caplog):
    connection = Connection()
    announce_to_web(connection, "watch-commit", **_large_fields())
    heard = []
    runner = _runner(heard)
    for part in connection.sent[:-1]:
        runner.announced(part)

    with caplog.at_level(logging.WARNING, logger="test"):
        runner.announced(json.dumps({"kind": "watch-commit", "revision": 8}))
    runner.announced(connection.sent[-1])  # the late last part finds nothing to complete

    assert heard == [{"kind": "watch-commit", "revision": 8}]
    assert "arrived incomplete" in caplog.text
    assert runner._announcement_parts.drop() is True  # only that one late part waits; nothing older is kept


def test_waiting_parts_are_kept_for_one_announcement_only_and_dropped_after_the_bound():
    now = [100.0]
    assembler = PartAssembler(clock=lambda: now[0])
    sets = []
    for revision in range(5):
        connection = Connection()
        announce_to_web(connection, "watch-commit", **_large_fields(1000, revision=revision))
        sets.append(connection.sent)
        assembler.take(json.loads(connection.sent[0]))
        assert len(assembler._received) == 1, "an unfinished announcement is replaced, not kept beside the next"

    now[0] += PART_SECONDS - 1
    assert assembler.drop_stale() is False
    now[0] += 1
    assert assembler.drop_stale() is True
    assert assembler._received == {} and assembler.drop() is False


def test_the_exact_limit_is_not_split_and_one_byte_more_is():
    from music_app.worker.announcement_parts import MAX_PAYLOAD_BYTES

    assert payloads("x" * MAX_PAYLOAD_BYTES) == ["x" * MAX_PAYLOAD_BYTES]
    assert len(payloads("x" * (MAX_PAYLOAD_BYTES + 1))) == 2
