import assert from 'node:assert/strict';
import { expect } from '@playwright/test';
import { authenticatedPageGet } from './authenticatedPageRequest.js';

export function problemDetailExpectation(payload) {
  assert.ok(payload && String(payload.key || ''), 'Detail oracle requires a stable album key');
  const repair = (payload.repair_preview_rows || []).find(row => row.field === 'album');
  const title = String(repair?.repaired || payload.name || payload.raw_name || '');
  assert.ok(title, 'Detail oracle requires an independently supplied title');
  const proposals = (payload.suggested_edits || []).filter(item => item?.id && item.eligible !== false);
  const paths = new Set();
  for (const row of payload.track_problem_rows || []) {
    if ((row.reasons || []).some(reason => !['Missing cover art', 'Poor art quality'].includes(reason))
      || proposals.some(item => item.path === row.path)) paths.add(String(row.path || ''));
  }
  for (const proposal of proposals) paths.add(String(proposal.path || ''));
  assert.ok(!paths.has(''), 'Rendered-track oracle cannot contain a blank path');
  const albumRows = Array.isArray(payload.album_problem_rows)
    ? payload.album_problem_rows : (payload.problem_reasons || []).map(reason => ({ reason }));
  return {
    key: String(payload.key), title, hasEncodingRepairs: Boolean(payload.has_encoding_repairs),
    trackPaths: (payload.tracks || []).map(track => String(track.path || '')),
    renderedPaths: [...paths],
    albumReasons: albumRows.map(row => row.reason === 'Missing year' ? row.reason : row.display_reason || row.reason),
    emptyText: albumRows.length ? 'Only album-level problems found. No per-track problems.' : 'No per-track problems found.',
  };
}

export function expectProblematicRenderedIdentity(actual, summaryItem, projection, requireTracks = true) {
  const expectedKey = String(summaryItem?.key || '');
  assert.ok(expectedKey, 'Pre-action summary key is required');
  assert.equal(projection.key, expectedKey);
  assert.equal(actual.activeKey, expectedKey);
  assert.equal(actual.selectedKey, expectedKey);
  assert.equal(actual.runtimeKey, expectedKey);
  assert.equal(actual.title, projection.title);
  assert.equal(actual.headingVisible, true, 'Requested detail heading must actually be visible');
  const exactUnique = (values, expected, label) => {
    assert.ok(Array.isArray(values), `${label} must be an array`);
    assert.equal(new Set(values).size, values.length, `${label} must not contain duplicate identities`);
    assert.deepEqual([...values].sort(), [...expected].sort(), `${label} must match immutable server evidence`);
  };
  exactUnique(actual.trackPaths, projection.trackPaths, 'Selected album tracks');
  if (Array.isArray(summaryItem.track_paths)) exactUnique(actual.trackPaths, summaryItem.track_paths, 'Summary track identity');
  exactUnique(actual.renderedPaths, projection.renderedPaths, 'Rendered problem tracks');
  assert.equal(new Set(actual.visibleRenderedPaths).size, actual.visibleRenderedPaths.length, 'Visible tracks cannot repeat');
  assert.ok(actual.visibleRenderedPaths.every(path => projection.renderedPaths.includes(path)), 'Visible track identity must belong to requested detail');
  if (requireTracks) assert.ok(projection.renderedPaths.length > 0, 'This scenario requires a track-bearing immutable oracle');
  if (projection.renderedPaths.length) {
    assert.ok(actual.visibleRenderedPaths.length > 0, 'Expected real visible rendered tracks, not an empty or hidden table');
    assert.ok(actual.visibleRenderedPaths.includes(projection.renderedPaths[0]), 'The known first expected problem track must be visible');
  } else {
    assert.deepEqual(actual.visibleRenderedPaths, []);
    assert.equal(actual.emptyText, projection.emptyText);
    exactUnique(actual.albumReasons, projection.albumReasons, 'Album-level problems');
  }
  if (projection.hasEncodingRepairs) {
    assert.equal(actual.convertedText, 'Displaying: converted tags');
    assert.equal(actual.convertedPressed, 'true');
  }
}

export function expectProblematicNavigationRecords(records, expectedKey, expectedTitle) {
  assert.ok(expectedKey && expectedTitle, 'Navigation requires independent key and title');
  for (const record of records) {
    assert.ok(Number.isInteger(record.detailRenderCount) && record.detailRenderCount >= 0,
      'Every observation must retain its exact detail mutation count');
    assert.equal(record.detailRender, record.detailRenderCount > 0);
  }
  const detailRenders = records.filter(record => record.detailRender);
  assert.equal(detailRenders.reduce((total, record) => total + record.detailRenderCount, 0), 1,
    'Exactly one root detail content replacement is required');
  assert.equal(detailRenders.length, 1);
  assert.equal(detailRenders[0].activeKey, expectedKey);
  assert.equal(detailRenders[0].detailTitle, expectedTitle);
  for (const record of records) {
    if (record.activeKey) assert.equal(record.activeKey, expectedKey, 'No wrong transient active selection');
    if (record.detailTitle) {
      assert.equal(record.selectedKey, expectedKey, 'A titled detail must retain its selected model key');
      assert.equal(record.runtimeKey, expectedKey, 'A titled detail must retain its detail model key');
      assert.equal(record.detailTitle, expectedTitle, 'No wrong transient detail');
      if (!record.activeKey) {
        assert.equal(record.detailMutation, false, 'An absent active row is allowed only during list-only mutations');
        assert.equal(record.selectedRowMounted, false, 'A mounted selected row must remain active');
      }
    }
  }
}

// The list's rows in the order the client shows them (utility-list-builders.js compareProblematicItems),
// one per key.
function mergeProblematicPages(...pages) {
  const byKey = new Map();
  for (const item of pages.flat()) if (item?.key && !byKey.has(String(item.key))) byKey.set(String(item.key), item);
  const text = (item, field) => String(item?.[field] || '').toLowerCase();
  return [...byKey.values()].sort((left, right) => (
    text(left, 'name').localeCompare(text(right, 'name'))
    || text(left, 'album_artist').localeCompare(text(right, 'album_artist'))
    || String(left?.year || '').localeCompare(String(right?.year || ''))
    || text(left, 'key').localeCompare(text(right, 'key'))
  ));
}

// Every Problematic Files row the server pages out. The first page is the unbounded read and carries the first
// page of the owner's Artist rows; the album rows continue by cursor, and the Artist rows by their own pages only
// when that first Artist page is full (the route's default page size).
const PROBLEMATIC_DEFAULT_PAGE_SIZE = 50;

async function readEveryProblematicPage(page) {
  const readPages = async (query) => {
    const items = [];
    let first = null;
    let last = null;
    let cursor = '';
    do {
      const params = new URLSearchParams(query);
      if (cursor) params.set('cursor', cursor);
      const suffix = String(params);
      const response = await authenticatedPageGet(page, `/utilities/problematic-files${suffix ? `?${suffix}` : ''}`);
      assert.equal(response.ok(), true, 'Fallback problematic summary request must succeed');
      last = await response.json();
      first ??= last;
      items.push(...(Array.isArray(last.items) ? last.items : []));
      cursor = last.has_more ? String(last.next_cursor || '') : '';
    } while (cursor);
    // A page says it is complete only when no page follows it.
    assert.notEqual(last.complete, false, 'Fallback problematic summary must be complete');
    return { first, items };
  };
  const isArtist = item => item?.entity_kind === 'artist';
  const albums = await readPages({});
  const firstArtists = (albums.first.items || []).filter(isArtist);
  const artists = firstArtists.length >= PROBLEMATIC_DEFAULT_PAGE_SIZE
    ? (await readPages({ artists: 'true' })).items.filter(isArtist)
    : firstArtists;
  const albumItems = albums.items.filter(item => !isArtist(item));
  const items = artists.length
    ? [...albumItems, ...artists].sort((left, right) => {
      // Code-point order of the lowercased name, as the server's stable merge sorted them.
      const [a, b] = [left, right].map(item => String(item?.name || '').toLowerCase());
      return a < b ? -1 : a > b ? 1 : 0;
    })
    : albumItems;
  return { ...albums.first, items };
}

export function observeProblematicDetails(page) {
  const details = new Map();
  const pending = new Set();
  const errors = [];
  let summary = null;
  let albumPageItems = [];
  // The response bytes of the album pages that make the summary (the payload budget applies to them).
  let albumPageBytes = 0;
  let summaryBytes = 0;
  let artistPageItems = [];
  // Arrival order of summaries. Chrome may drop an older body before the capture
  // reads it; that is tolerated only while a newer complete summary is captured.
  let summarySequence = 0;
  let capturedSummarySequence = 0;
  let droppedSummarySequence = 0;
  const remember = (key, payload) => {
    assert.ok(key && payload && payload.key === key, 'Observed detail must match the independently requested key');
    details.set(key, JSON.stringify(payload));
  };
  const responseListener = response => {
    const url = new URL(response.url());
    if (!['/utilities/problematic-files', '/utilities/problematic-files/detail'].includes(url.pathname)) return;
    const isDetail = url.pathname.endsWith('/detail');
    const sequence = isDetail ? 0 : ++summarySequence;
    const task = (async () => {
      assert.equal(response.ok(), true, 'Normal problematic data response must succeed');
      let payload;
      let bytes = 0;
      try {
        payload = await response.json();
        if (!isDetail && typeof response.body === 'function') bytes = (await response.body()).byteLength;
      } catch (error) {
        // Superseded detail requests and older summaries can lose their bodies before this
        // read. Callers poll for every detail they assert on; summary() requires the newest.
        if (!/No resource with given identifier found/.test(String(error?.message))) throw error;
        if (sequence) droppedSummarySequence = Math.max(droppedSummarySequence, sequence);
        return;
      }
      if (isDetail) {
        remember(url.searchParams.get('album_key'), payload);
      } else {
        assert.ok(Array.isArray(payload.items), 'Normal summary must expose its complete items');
        // The list is paged (BUGFIX-14): its unfiltered pages and its Artist pages, read as the list is
        // scrolled, make the complete summary once the last album page has arrived. A search or filter
        // answer (q, reason) is never part of it.
        const filtered = url.searchParams.has('q') || url.searchParams.has('reason');
        if (!filtered && url.searchParams.has('artists')) {
          if (!url.searchParams.get('cursor')) artistPageItems = [];
          artistPageItems.push(...payload.items);
        } else if (!filtered) {
          if (!url.searchParams.get('cursor')) {
            albumPageItems = [];
            albumPageBytes = 0;
          }
          albumPageItems.push(...payload.items);
          albumPageBytes += bytes;
          const lastPage = payload.complete !== false || payload.has_more === false;
          if (lastPage && sequence > capturedSummarySequence) {
            capturedSummarySequence = sequence;
            summary = JSON.stringify(mergeProblematicPages(albumPageItems, artistPageItems));
            summaryBytes = albumPageBytes;
          }
        }
        assert.ok(!payload.initial_detail || payload.items.some(item => item.key === payload.initial_detail.key),
          'Any initial detail must belong to captured summary');
        if (payload.initial_detail) remember(payload.initial_detail.key, payload.initial_detail);
      }
    })().catch(error => errors.push(error)).finally(() => pending.delete(task));
    pending.add(task);
  };
  page.on('response', responseListener);
  const settle = async () => {
    while (pending.size) await Promise.all([...pending]);
    if (errors.length) throw new AggregateError(errors, 'Problematic evidence capture failed');
  };
  return {
    async summary() {
      await settle();
      if (!summary) {
        // Let a complete response queued behind a bounded first page reach the listener.
        await new Promise(resolve => setImmediate(resolve));
        await settle();
      }
      if (!summary) {
        const payload = await readEveryProblematicPage(page);
        assert.ok(Array.isArray(payload.items), 'Fallback problematic summary must expose items');
        const keys = payload.items.map(item => String(item?.key || ''));
        assert.ok(keys.every(Boolean), 'Fallback problematic summary identities must be nonempty');
        assert.equal(new Set(keys).size, keys.length, 'Fallback problematic summary identities must be unique');
        assert.ok(!payload.initial_detail || payload.items.some(item => item.key === payload.initial_detail.key),
          'Fallback initial detail must belong to its summary');
        if (payload.initial_detail) remember(payload.initial_detail.key, payload.initial_detail);
        capturedSummarySequence = ++summarySequence;
        summary = JSON.stringify(payload.items);
      }
      assert.ok(summary, 'Capture must be installed before the normal summary request');
      assert.ok(capturedSummarySequence > droppedSummarySequence, 'The newest complete summary body must be captured');
      return JSON.parse(summary);
    },
    async summaryBytes() { await settle(); return summaryBytes; },
    async detail(key) { await settle(); return details.has(key) ? JSON.parse(details.get(key)) : null; },
    async dispose() { page.off('response', responseListener); await settle(); },
  };
}

export async function exerciseProblematicNativeJumps({ page, shell, capture, expectedTotal, minimumMiddleStart = 0 }) {
  const initial = await shell.readProblemSelectionEvidence();
  assert.equal(initial.query, '', 'Rapid full-list validation requires the cleared normal search');
  assert.deepEqual(initial.filters, [], 'Rapid full-list validation requires no active problem filter');
  const summary = await capture.summary();
  const keys = summary.map(item => String(item.key));
  assert.equal(new Set(keys).size, keys.length, 'Complete summary identities must be unique');
  assert.equal(Number(await shell.resultCount.textContent()), summary.length);
  if (expectedTotal !== undefined) assert.equal(summary.length, expectedTotal);
  assert.ok(summary.length > 10);
  const requiresTrackRows = item => Array.isArray(item.track_paths) && item.track_paths.length > 0
    && (item.problem_reasons || []).some(reason => ['Missing track title', 'Missing track artist',
      'Missing track number', 'Invalid track number', 'Album name mismatch', 'Album artist mismatch',
      'Year mismatch', 'Inconsistent year'].includes(reason));
  const midpoint = summary[Math.floor(summary.length / 2)];
  const origin = summary[0];
  const records = [];
  const settledWindow = async target => {
    await expect.poll(async () => {
      const view = await shell.readProblemVirtualWindow();
      return Math.abs(view.offset - target) <= 1 && view.viewportCovered
        && JSON.stringify(view.keys) === JSON.stringify(keys.slice(view.start, view.end));
    }, { timeout: 10000 }).toBe(true);
    const view = await shell.readProblemVirtualWindow();
    assert.equal(new Set(view.keys).size, view.keys.length);
    assert.equal(view.keys.length, view.end - view.start);
    assert.ok(view.keys.length <= 60, 'The list must remain virtualized');
    return view;
  };
  const wheel = async target => {
    const view = await shell.readProblemVirtualWindow();
    assert.ok(view.extent > view.viewport, 'Rapid-jump scenario requires genuine offscreen content');
    const bounds = await shell.tree.boundingBox();
    assert.ok(bounds);
    await page.mouse.move(bounds.x + bounds.width / 2, bounds.y + bounds.height / 2);
    await page.mouse.wheel(view.horizontal ? target - view.offset : 0, view.horizontal ? 0 : target - view.offset);
    return settledWindow(target);
  };
  const select = async (item, requireTracks) => {
    const row = shell.rowByKey(item.key);
    await expect(row).toBeVisible();
    await row.click();
    await expect(row).toHaveAttribute('aria-current', 'true');
    await expect.poll(async () => Boolean(await capture.detail(item.key))).toBe(true);
    const expected = problemDetailExpectation(await capture.detail(item.key));
    await expect(shell.heading).toHaveText(expected.title);
    if (expected.renderedPaths.length) {
      await shell.waitForProblematicSummarySettled();
      await shell.detailTrackByPath(expected.renderedPaths[0]).scrollIntoViewIfNeeded();
    }
    await expect(async () => {
      expectProblematicRenderedIdentity(await shell.readProblemSelectionEvidence(), item, expected, requireTracks);
    }).toPass({ timeout: 10000 });
    return expected;
  };
  for (let round = 0; round < 2; round += 1) {
    const before = await shell.readProblemVirtualWindow();
    const target = Math.floor((before.extent - before.viewport) / 2);
    const started = Date.now();
    const middle = await wheel(target);
    assert.ok(middle.start >= minimumMiddleStart);
    assert.ok(middle.visibleKeys.includes(midpoint.key), 'Actual midpoint must remain in the intended native window');
    // Declare the track-bearing identity from the immutable summary before any
    // selection; a missing expected track table cannot choose an easier oracle.
    const trackCandidate = requiresTrackRows(midpoint) ? midpoint : summary.find(item => (
      middle.visibleKeys.includes(item.key) && requiresTrackRows(item)
    ));
    await select(midpoint, requiresTrackRows(midpoint));
    assert.ok(trackCandidate, 'Expected a predeclared track-bearing row within the midpoint window');
    await select(trackCandidate, true);
    const middleMs = Date.now() - started;
    const returnStarted = Date.now();
    const returned = await wheel(0);
    assert.equal(returned.start, 0);
    assert.ok(returned.visibleKeys.includes(origin.key));
    await select(origin, false);
    records.push({ round, total: summary.length, middle: { start: middle.start, end: middle.end, mounted: middle.keys.length, selectedKey: midpoint.key, trackKey: trackCandidate.key, durationMs: middleMs },
      returned: { start: returned.start, end: returned.end, mounted: returned.keys.length, selectedKey: origin.key, durationMs: Date.now() - returnStarted } });
  }
  return records;
}
