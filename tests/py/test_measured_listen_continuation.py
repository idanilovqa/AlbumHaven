"""A listen continued after a reload or a short stop is one listen (owner decision 2026-12-11).

The owner heard half of a song, reloaded the page, then heard the second half: the listen history
and the play counts showed two listens and Last.fm got two scrobbles. A listen of the same track
whose first played frame is within 5 s of where the account's last listen stopped, and that follows
that listen's reload handoff or starts within 2 minutes on the same device, joins it: one row, its
seconds summed, and one scrobble timed at the first part's start. Real isolated Postgres.
"""
import uuid

import pytest

from music_app.services import lastfm_retry, lastfm_sync_bridge as bridge, listen_history as history
from music_app.services.lastfm import LastfmError, LastfmSession, LastfmSubmissionOutcome
from music_app.services.lastfm_postgres import LastfmPostgresAdapter
from music_app.services.listen_history_postgres import PostgresListenHistoryAdapter
from music_app.services.playback_session_payloads import normalize_playback_track_payload
from tests.py.test_settings_measured_listen_ledger import ledger, listen_time, listen_unix, measured, rows

# A five-minute song: Last.fm counts it after 150 s.
DURATION = 300
SESSION = LastfmSession('continuation-owner', 'continuation-session', '')


class Provider:
    """The stubbed Last.fm: every submission it was handed, with its timestamp."""

    def __init__(self, *outcomes):
        self.calls = []
        self.outcomes = list(outcomes)

    def __call__(self, config, item, *, session):
        self.calls.append(item['timestamp'])
        outcome = self.outcomes.pop(0) if self.outcomes else None
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def part(owner, *, device, session, sequence=1, heard, start, end, started=0, ended=None,
         finalized=True, continues=None):
    """One page's listen write: [heard] seconds from position [start] to [end], begun [started] s
    and ended [ended] s after the fixture listens' start."""
    entry = measured(
        owner, device_id=device, session_id=session, sequence=sequence, finalized=finalized,
        measured_listened_seconds=heard, max_measured_contiguous_seconds=heard,
        total_listened_seconds=heard, max_contiguous_seconds=heard, duration_seconds=DURATION,
        started_at=listen_time(started), started_at_unix=listen_unix(started),
        ended_at=listen_time(started + heard if ended is None else ended),
        segments=[{'start_seconds': start, 'end_seconds': end}],
        library_track_id=str(owner['track_id']),
    )
    if continues is not None:
        entry['continues'] = continues
    return entry


def write(store, entry, provider, *, owner=None):
    """A /playback/session/scrobble or /complete write of [entry]."""
    owner = owner or store['own']
    body, status = bridge.record_playback_session_complete(
        store['config'], dict(entry), account_id=owner['account_id'], library_id=owner['library_id'],
        lastfm_session=SESSION, user_timezone='UTC',
        normalize_playback_track_payload=normalize_playback_track_payload,
        is_meaningful_listen_session=history.is_meaningful_listen_session,
        append_listen_history_entry=history.append_listen_history_entry,
        update_listen_history_entry=history.update_listen_history_entry,
        scrobble_track=provider, log_lastfm_scrobble_event=lambda *args, **kwargs: None,
    )
    assert status == 200
    return body


def hand_off(store, entry, handoff_id, provider):
    """The reload handoff route: the leaving page's completion is stored with its handoff inside the
    staging transaction, then submitted to Last.fm."""
    owner = store['own']
    prepared, _digest = bridge.prepare_handoff_completion(
        dict(entry), user_timezone='UTC', account_id=owner['account_id'], library_id=owner['library_id'],
        is_meaningful_listen_session=history.is_meaningful_listen_session,
    )
    with PostgresListenHistoryAdapter(store['config']).connect() as connection:
        stored = bridge.persist_measured_playback_completion(
            store['config'], prepared, account_id=owner['account_id'], library_id=owner['library_id'],
            connection=connection, append_listen_history_entry=history.append_listen_history_entry,
            handoff_id=handoff_id,
        )
    bridge.record_playback_session_complete(
        store['config'], dict(entry), account_id=owner['account_id'], library_id=owner['library_id'],
        lastfm_session=SESSION, user_timezone='UTC',
        normalize_playback_track_payload=normalize_playback_track_payload,
        is_meaningful_listen_session=history.is_meaningful_listen_session,
        append_listen_history_entry=history.append_listen_history_entry,
        update_listen_history_entry=history.update_listen_history_entry,
        scrobble_track=provider, log_lastfm_scrobble_event=lambda *args, **kwargs: None,
        persisted_entry=stored,
    )
    return stored


def statistics(store):
    owner = store['own']
    return history.build_measured_playback_statistics(
        store['config'], account_id=owner['account_id'], library_id=owner['library_id'])


def ids():
    return str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())


def test_half_then_reload_then_the_second_half_is_one_listen_scrobbled_once_at_its_start(ledger):
    owner = ledger['own']
    device, first, second = ids()
    handoff = str(uuid.uuid4())
    provider = Provider()
    # The first page hears half the song, crossing Last.fm's point, and is reloaded.
    hand_off(ledger, part(owner, device=device, session=first, heard=150, start=0, end=150), handoff, provider)
    assert provider.calls == [listen_unix(0)]
    # The reloaded page plays on from where the first stopped; its own writes name the listen it continues.
    continues = {'session_id': first, 'handoff_id': handoff}
    write(ledger, part(owner, device=device, session=second, heard=20, start=150.4, end=170.4, started=152,
                       finalized=False, continues=continues), provider)
    write(ledger, part(owner, device=device, session=second, sequence=2, heard=150, start=150.4, end=300,
                       started=152, continues=continues), provider)

    stored = rows(ledger)
    assert len(stored) == 1
    assert str(stored[0]['session_id']) == first
    assert float(stored[0]['measured_listened_seconds']) == 300
    assert stored[0]['finalized'] is True
    payload = stored[0]['metadata']['source_payload']
    assert payload['started_at_unix'] == listen_unix(0)
    assert payload['scrobble_eligible'] is True and payload['scrobbled'] is True
    assert provider.calls == [listen_unix(0)]
    assert statistics(ledger) == {'full_plays': 1, 'partial_plays': 0, 'total_listening_seconds': 300.0}


def test_two_parts_short_of_lastfms_point_scrobble_once_when_together_they_cross_it(ledger):
    owner = ledger['own']
    device, first, second = ids()
    handoff = str(uuid.uuid4())
    provider = Provider()
    hand_off(ledger, part(owner, device=device, session=first, heard=100, start=0, end=100), handoff, provider)
    assert provider.calls == []
    continues = {'session_id': first, 'handoff_id': handoff}
    # 100 s + 40 s is still short of 150 s.
    write(ledger, part(owner, device=device, session=second, heard=40, start=101, end=141, started=103,
                       finalized=False, continues=continues), provider)
    assert provider.calls == []
    # Together they cross it: one scrobble, at the time the first part started.
    write(ledger, part(owner, device=device, session=second, sequence=2, heard=50, start=101, end=151,
                       started=103, finalized=False, continues=continues), provider)
    assert provider.calls == [listen_unix(0)]
    write(ledger, part(owner, device=device, session=second, sequence=3, heard=120, start=101, end=221,
                       started=103, continues=continues), provider)

    assert provider.calls == [listen_unix(0)]
    stored = rows(ledger)
    assert len(stored) == 1 and float(stored[0]['measured_listened_seconds']) == 220
    assert statistics(ledger)['full_plays'] == 1 and statistics(ledger)['partial_plays'] == 0


def test_a_restart_from_the_beginning_is_a_second_listen(ledger):
    owner = ledger['own']
    device, first, second = ids()
    handoff = str(uuid.uuid4())
    provider = Provider()
    hand_off(ledger, part(owner, device=device, session=first, heard=100, start=0, end=100), handoff, provider)
    write(ledger, part(owner, device=device, session=second, heard=100, start=0, end=100, started=102,
                       continues={'session_id': first, 'handoff_id': handoff}), provider)

    assert len(rows(ledger)) == 2
    assert statistics(ledger)['partial_plays'] == 2


@pytest.mark.parametrize('position', [94.0, 106.0], ids=['seek-back', 'seek-ahead'])
def test_a_start_far_from_where_the_last_listen_stopped_is_a_second_listen(ledger, position):
    owner = ledger['own']
    device, first, second = ids()
    handoff = str(uuid.uuid4())
    provider = Provider()
    hand_off(ledger, part(owner, device=device, session=first, heard=100, start=0, end=100), handoff, provider)
    write(ledger, part(owner, device=device, session=second, heard=60, start=position, end=position + 60,
                       started=102, continues={'session_id': first, 'handoff_id': handoff}), provider)

    assert len(rows(ledger)) == 2


def test_a_start_on_the_same_device_within_two_minutes_continues_without_a_handoff(ledger):
    owner = ledger['own']
    device, first, second = ids()
    provider = Provider()
    write(ledger, part(owner, device=device, session=first, heard=100, start=0, end=100), provider)
    write(ledger, part(owner, device=device, session=second, heard=100, start=100, end=200, started=100 + 115,
                       continues={'session_id': first}), provider)

    stored = rows(ledger)
    assert len(stored) == 1 and float(stored[0]['measured_listened_seconds']) == 200
    assert provider.calls == [listen_unix(0)]


def test_a_gap_over_two_minutes_without_a_handoff_is_a_second_listen(ledger):
    owner = ledger['own']
    device, first, second = ids()
    provider = Provider()
    write(ledger, part(owner, device=device, session=first, heard=100, start=0, end=100), provider)
    write(ledger, part(owner, device=device, session=second, heard=100, start=100, end=200, started=100 + 121,
                       continues={'session_id': first}), provider)

    assert len(rows(ledger)) == 2
    assert provider.calls == []


def test_another_device_never_continues_a_listen(ledger):
    owner = ledger['own']
    device, first, second = ids()
    provider = Provider()
    write(ledger, part(owner, device=device, session=first, heard=100, start=0, end=100), provider)
    write(ledger, part(owner, device=str(uuid.uuid4()), session=second, heard=100, start=100, end=200,
                       started=105, continues={'session_id': first}), provider)

    assert len(rows(ledger)) == 2


def test_a_different_track_is_never_merged(ledger, tmp_path):
    owner = ledger['own']
    other_path = (tmp_path / 'other-track.flac').resolve()
    other_path.write_bytes(b'other-track-identity-fixture')
    with ledger['connect']() as connection:
        other_track = connection.execute(
            "insert into library.local_tracks(library_id,track_key,title,duration_seconds) "
            "values(%s,%s,'Other title',300) returning id",
            (owner['library_id'], 'continuation-other-' + uuid.uuid4().hex),
        ).fetchone()['id']
        connection.execute('insert into library.local_track_files(track_id,private_path) values(%s,%s)',
                           (other_track, str(other_path)))
    other = {**owner, 'track_id': other_track, 'path': str(other_path)}
    device, first, second = ids()
    handoff = str(uuid.uuid4())
    provider = Provider()
    hand_off(ledger, part(owner, device=device, session=first, heard=100, start=0, end=100), handoff, provider)
    write(ledger, part(other, device=device, session=second, heard=100, start=100, end=200, started=102,
                       continues={'session_id': first, 'handoff_id': handoff}), provider)

    stored = rows(ledger)
    assert sorted(row['track_id'] for row in stored) == sorted([owner['track_id'], other_track])
    assert all(float(row['measured_listened_seconds']) == 100 for row in stored)


def test_a_listen_played_in_between_ends_the_continuation(ledger, tmp_path):
    """Only the account's most recent listen is continued."""
    owner = ledger['own']
    other_path = (tmp_path / 'between-track.flac').resolve()
    other_path.write_bytes(b'between-track-identity-fixture')
    with ledger['connect']() as connection:
        other_track = connection.execute(
            "insert into library.local_tracks(library_id,track_key,title,duration_seconds) "
            "values(%s,%s,'Between',300) returning id",
            (owner['library_id'], 'continuation-between-' + uuid.uuid4().hex),
        ).fetchone()['id']
        connection.execute('insert into library.local_track_files(track_id,private_path) values(%s,%s)',
                           (other_track, str(other_path)))
    other = {**owner, 'track_id': other_track, 'path': str(other_path)}
    device, first, second = ids()
    provider = Provider()
    write(ledger, part(owner, device=device, session=first, heard=100, start=0, end=100), provider)
    write(ledger, part(other, device=device, session=str(uuid.uuid4()), heard=20, start=0, end=20, started=101),
          provider)
    write(ledger, part(owner, device=device, session=second, heard=100, start=100, end=200, started=122,
                       continues={'session_id': first}), provider)

    assert len(rows(ledger)) == 3


def test_the_first_parts_late_replay_keeps_the_joined_listen(ledger):
    """The leaving page's kept completion, replayed after the continuation joined it, changes nothing."""
    owner = ledger['own']
    device, first, second = ids()
    handoff = str(uuid.uuid4())
    provider = Provider()
    leaving = part(owner, device=device, session=first, heard=100, start=0, end=100)
    hand_off(ledger, leaving, handoff, provider)
    continues = {'session_id': first, 'handoff_id': handoff}
    write(ledger, part(owner, device=device, session=second, heard=120, start=100, end=220, started=102,
                       continues=continues), provider)
    write(ledger, {**leaving, 'replay': True}, provider)
    write(ledger, part(owner, device=device, session=second, heard=120, start=100, end=220, started=102,
                       continues=continues), provider)

    stored = rows(ledger)
    assert len(stored) == 1 and float(stored[0]['measured_listened_seconds']) == 220
    assert provider.calls == [listen_unix(0)]


def test_a_retry_after_a_failed_scrobble_does_not_scrobble_the_continued_listen_twice(ledger, monkeypatch):
    config = {**ledger['config'], 'LASTFM_API_ENABLED': True}
    store = {**ledger, 'config': config}
    owner = ledger['own']
    LastfmPostgresAdapter(config).save_settings(
        {'username': 'continuation-owner', 'session_key': 'continuation-fixture'}, account_id=owner['account_id'])
    device, first, second = ids()
    handoff = str(uuid.uuid4())
    # Last.fm is down when the reloaded page hands the first half over.
    provider = Provider(LastfmError('Service Offline (Last.fm error 11)', code=11, retryable=True))
    hand_off(store, part(owner, device=device, session=first, heard=150, start=0, end=150), handoff, provider)
    assert provider.calls == [listen_unix(0)]
    assert rows(ledger)[0]['metadata']['source_payload']['scrobbled'] is False

    retried = []
    monkeypatch.setattr(lastfm_retry, 'scrobble_tracks', lambda config, payloads, *, session: (
        retried.extend(payload['timestamp'] for payload in payloads),
        [LastfmSubmissionOutcome(sent=True, accepted=1, outcome='accepted') for _payload in payloads])[1])
    monkeypatch.setattr(lastfm_retry, 'record_retry_results', lambda *args, **kwargs: None)
    monkeypatch.setattr(lastfm_retry, 'log_app_event', lambda *args, **kwargs: None)
    lastfm_retry.retry_pending_lastfm_scrobbles(config, account_id=owner['account_id'], reauthenticated=True)
    assert retried == [listen_unix(0)]

    continues = {'session_id': first, 'handoff_id': handoff}
    write(store, part(owner, device=device, session=second, heard=150, start=150, end=300, started=152,
                      continues=continues), provider)
    lastfm_retry.retry_pending_lastfm_scrobbles(config, account_id=owner['account_id'], reauthenticated=True)

    assert provider.calls == [listen_unix(0)]
    assert retried == [listen_unix(0)]
    stored = rows(ledger)
    assert len(stored) == 1 and float(stored[0]['measured_listened_seconds']) == 300
    assert stored[0]['metadata']['source_payload']['scrobbled'] is True


def test_a_failed_first_scrobble_is_sent_once_by_the_continuation(ledger):
    owner = ledger['own']
    device, first, second = ids()
    handoff = str(uuid.uuid4())
    provider = Provider(LastfmError('Service Offline (Last.fm error 11)', code=11, retryable=True))
    hand_off(ledger, part(owner, device=device, session=first, heard=150, start=0, end=150), handoff, provider)
    continues = {'session_id': first, 'handoff_id': handoff}
    write(ledger, part(owner, device=device, session=second, heard=20, start=150, end=170, started=152,
                       finalized=False, continues=continues), provider)
    write(ledger, part(owner, device=device, session=second, sequence=2, heard=150, start=150, end=300,
                       started=152, continues=continues), provider)

    # The failed submission, then one accepted one; both at the first part's start.
    assert provider.calls == [listen_unix(0), listen_unix(0)]
    payload = rows(ledger)[0]['metadata']['source_payload']
    assert payload['scrobbled'] is True and payload['scrobble_submission_state'] == 'accepted'
