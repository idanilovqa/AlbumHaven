export function coverLookupFixtureEndpoint(testInfo, pathname) {
  // Runner-managed configs (performance targets) expose the fixture only through the environment.
  const providerBaseURL = String(
    testInfo?.config?.metadata?.providerBaseURL || process.env.ALBUM_HAVEN_FAKE_E2E_PROVIDER_BASE_URL || '',
  ).trim();
  if (!providerBaseURL) {
    throw new Error('The isolated Playwright config must expose its fixture-owned provider base URL.');
  }
  const endpoint = new URL(pathname, providerBaseURL);
  if (!['127.0.0.1', 'localhost'].includes(endpoint.hostname)) {
    throw new Error(`Refusing to control a non-loopback cover provider fixture at ${endpoint.origin}.`);
  }
  return endpoint;
}

export async function readJsonResponse(response, operation) {
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(`${operation} failed with HTTP ${response.status}: ${JSON.stringify(payload)}`);
  }
  return payload;
}

export function isCoverLookupCancellationSettledBeforeArchiveWork(evidence) {
  const musicbrainzStarted = Number(evidence?.musicbrainz_started);
  const musicbrainzCompleted = Number(evidence?.musicbrainz_completed);
  return Number.isInteger(musicbrainzStarted)
    && musicbrainzStarted >= 1
    && musicbrainzStarted <= 2
    && Number.isInteger(musicbrainzCompleted)
    && musicbrainzCompleted >= 0
    && musicbrainzCompleted <= musicbrainzStarted
    && evidence?.cover_art_archive_requests === 0
    && evidence?.later_provider_released === true;
}

export async function setCoverLookupLaterProviderGate(testInfo, action) {
  const endpoint = coverLookupFixtureEndpoint(testInfo, '/cover-lookup-fixture/control');
  const response = await fetch(endpoint, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action }),
  });
  return readJsonResponse(response, `Cover lookup fixture action ${action}`);
}

export async function setCoverLookupCandidateImageGate(testInfo, action) {
  const endpoint = coverLookupFixtureEndpoint(testInfo, '/cover-lookup-fixture/control');
  const response = await fetch(endpoint, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action }),
  });
  return readJsonResponse(response, `Cover lookup candidate image action ${action}`);
}

export async function setCoverLookupProviderMode(testInfo, mode) {
  const endpoint = coverLookupFixtureEndpoint(testInfo, '/cover-lookup-fixture/control');
  const response = await fetch(endpoint, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action: 'set-mode', mode }),
  });
  return readJsonResponse(response, `Cover lookup fixture mode ${mode}`);
}

export async function setOwnedLegacyCoverRepairProvider(testInfo, target) {
  const response = await fetch(coverLookupFixtureEndpoint(testInfo, '/cover-lookup-fixture/control'), {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action: 'set-owned-legacy-repair', artist: target.artist, album: target.album, albums: target.albums }),
  });
  return readJsonResponse(response, 'Owned legacy cover repair provider');
}

export async function setCoverLookupProviderLatency(testInfo, delaySeconds) {
  const endpoint = coverLookupFixtureEndpoint(testInfo, '/cover-lookup-fixture/control');
  const response = await fetch(endpoint, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      action: 'set-itunes-search-delay',
      delay_seconds: delaySeconds,
    }),
  });
  return readJsonResponse(response, `Cover lookup fixture Apple search delay ${delaySeconds}`);
}

export async function resetCoverLookupProviderEvidence(testInfo) {
  const endpoint = coverLookupFixtureEndpoint(testInfo, '/cover-lookup-fixture/control');
  const response = await fetch(endpoint, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action: 'reset-evidence' }),
  });
  return readJsonResponse(response, 'Cover lookup fixture evidence reset');
}

export async function setPastedCoverSaveHeld(testInfo, held) {
  const response = await fetch(coverLookupFixtureEndpoint(testInfo, '/cover-lookup-fixture/control'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action: held ? 'hold-pasted-cover-save' : 'release-pasted-cover-save' }),
  });
  return readJsonResponse(response, `Pasted cover save ${held ? 'hold' : 'release'}`);
}

// Releases the held pasted cover save as a failure: the server answers 500 and writes nothing.
export async function failHeldPastedCoverSave(testInfo) {
  const response = await fetch(coverLookupFixtureEndpoint(testInfo, '/cover-lookup-fixture/control'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action: 'fail-pasted-cover-save' }),
  });
  return readJsonResponse(response, 'Pasted cover save failure');
}

// Holds the real complete Problematic Files list so a test can prove the bounded page works first.
export async function setProblematicCompleteListHeld(testInfo, held) {
  const response = await fetch(coverLookupFixtureEndpoint(testInfo, '/cover-lookup-fixture/control'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action: held ? 'hold-problematic-complete-list' : 'release-problematic-complete-list' }),
  });
  return readJsonResponse(response, `Problematic Files complete list ${held ? 'hold' : 'release'}`);
}

// Holds the real Cover Look Up gallery answer, so a test can prove the lookup is on screen before it.
export async function setCoverLookupGalleryHeld(testInfo, held) {
  const response = await fetch(coverLookupFixtureEndpoint(testInfo, '/cover-lookup-fixture/control'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action: held ? 'hold-cover-lookup-gallery' : 'release-cover-lookup-gallery' }),
  });
  return readJsonResponse(response, `Cover Look Up gallery ${held ? 'hold' : 'release'}`);
}

// Holds the real cover-search cancel, so a test can let the search end while a pressed Cancel is on its way.
export async function setCoverLookupCancelHeld(testInfo, held) {
  const response = await fetch(coverLookupFixtureEndpoint(testInfo, '/cover-lookup-fixture/control'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action: held ? 'hold-cover-lookup-cancel' : 'release-cover-lookup-cancel' }),
  });
  return readJsonResponse(response, `Cover search cancel ${held ? 'hold' : 'release'}`);
}

// Arms the isolated app so the next library-wide Loose Tracks answer is the store's "preparing" (deferred) answer;
// the answers after it are the real projection.
export async function setNextLibraryLooseTracksAnswerDeferred(testInfo, deferred) {
  const response = await fetch(coverLookupFixtureEndpoint(testInfo, '/cover-lookup-fixture/control'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action: deferred ? 'defer-next-library-loose-tracks' : 'reset-library-loose-tracks-deferral' }),
  });
  return readJsonResponse(response, `Library Loose Tracks deferral ${deferred ? 'armed' : 'reset'}`);
}

export async function readCoverLookupProviderEvidence(testInfo) {
  const endpoint = coverLookupFixtureEndpoint(testInfo, '/cover-lookup-fixture/evidence');
  const response = await fetch(endpoint, { headers: { Accept: 'application/json' } });
  return readJsonResponse(response, 'Cover lookup fixture evidence read');
}
