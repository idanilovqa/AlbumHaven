const assert = require('node:assert/strict');
const test = require('node:test');

test('continued-listen evidence lists each part, the stored listens and the statistics change, without paths', async () => {
  const { describeContinuedListen } = await import('../e2e/helpers/continuedListenEvidence.js');
  const firstPart = {
    session_id: 'a', sequence: 3, measured_listened_seconds: 13.2, max_measured_contiguous_seconds: 13.2,
    finalized: true, finished_fully: false, started_at: 't0', ended_at: 't1',
    segments: [{ start_seconds: 0, end_seconds: 13.2 }], path: 'C:/music/private.mp3',
  };
  const secondPart = {
    session_id: 'b', sequence: 5, measured_listened_seconds: 22.9, max_measured_contiguous_seconds: 22.9,
    finalized: true, finished_fully: true, started_at: 't2', ended_at: 't3',
    segments: [{ start_seconds: 9.1, end_seconds: 32 }], path: 'C:/music/private.mp3',
  };
  const completion = {
    status: 200,
    request: { ...secondPart, continues: { session_id: 'a', track_ref: 'ref' }, title: 'Song' },
    response: { entry: {
      id: 'listen-1', measured_listened_seconds: 36.1, finalized: true, finished_fully: true,
      scrobble_eligible: true, scrobbled: true, listen_parts: [firstPart, secondPart], track_ref: 'ref',
    } },
  };
  const failed = { status: 0, request: { session_id: 'b' }, response: { ok: false, error: 'net::ERR_FAILED', path: 'C:/music/private.mp3' } };
  const evidence = JSON.parse(describeContinuedListen({
    journey: { scrobbles: [failed], completions: [completion] },
    statistics: { full_plays: 8, partial_plays: 2, total_listening_seconds: 136.1, label: 'x' },
    statisticsBaseline: { full_plays: 7, partial_plays: 2, total_listening_seconds: 100 },
  }));

  assert.deepEqual(evidence.statisticsChange, { full_plays: 1, partial_plays: 0, total_listening_seconds: 136.1 - 100 });
  assert.deepEqual(evidence.storedListens.map((listen) => listen.id), ['listen-1']);
  assert.deepEqual(
    evidence.storedListens[0].listen_parts.map((part) => [part.session_id, part.segments]),
    [['a', [{ start_seconds: 0, end_seconds: 13.2 }]], ['b', [{ start_seconds: 9.1, end_seconds: 32 }]]],
  );
  assert.deepEqual(evidence.writes.map((write) => [write.kind, write.status]), [['scrobble', 0], ['complete', 200]]);
  assert.deepEqual(evidence.writes[0].stored, { ok: false, error: 'net::ERR_FAILED' });
  assert.deepEqual(evidence.writes[1].sent.continues, { session_id: 'a' });
  assert.doesNotMatch(JSON.stringify(evidence), /private\.mp3|track_ref|"title"/u);
});
