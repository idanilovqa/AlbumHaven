const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const { mountPageRuntime } = require('./helpers/pageRuntime.js');

// FTC-COVERS-037: a cover chosen while its search still ran was dropped, and the search then ended in the panel as
// "No covers found". The page's own Cover Look Up, Save and notification panel run here; the server is a stand-in
// that, like the app's, ends the search as chosen only when the page told it of the choice.
const ALBUM = { album_id: 41, key: 'artist::album', name: 'Album', album_artist: 'Artist', year: '1999', cover_ref: 'front-ref',
  tracks: [{ path: 'Artist/Album/song.flac' }] };

test('a cover chosen while its search runs ends that search as Art chosen in the panel', async ({ page }) => {
  const search = { id: 'search-1', status: 'running', progress: 40, result_kind: '', artist: 'Artist', album: 'Album', year: '1999',
    created_at: '2026-01-05T10:59:00Z', album_payload: ALBUM, notification_action_taken: false };
  let chosen = false;
  const errors = await mountPageRuntime(page, ({ path }) => {
    const running = search.status === 'running';
    if (path === '/utilities/cover-lookup/tasks') {
      return { ok: true, tasks: [search], next_cursor: null, total_count: 1, active_count: running ? 1 : 0,
        finished_count: running ? 0 : 1, membership_revision: 'one' };
    }
    if (path === '/utilities/cover-lookup/task/search-1/mark-action-taken') { chosen = true; return { ok: true, task: search }; }
    if (path === '/utilities/cover-lookup/local-select') {
      return { ok: true, updated_albums: [{ ...ALBUM, cover_ref: 'back-ref', cover_selection_origin: 'user' }] };
    }
    if (path === '/utilities/cover-lookup/gallery') {
      return { ok: true, local_inventory_complete: true, local_inventory_available: true, other_art: [], task: search, candidate_snapshot: null,
        local_covers: [{ candidate_cover_ref: 'front-ref', filename: 'front.jpg', width: 600, height: 600, is_active: true },
          { candidate_cover_ref: 'back-ref', filename: 'back.jpg', width: 600, height: 600, is_active: false }] };
    }
    return null;
  });
  await page.evaluate(async (album) => {
    await loadCoverLookupTasks({ toast: false });
    await openCoverLookupModal({ ...album });
    state.coverLookup.modal.taskId = 'search-1';
  }, ALBUM);

  await page.locator('[data-select-local-cover="back-ref"]').click();
  await page.locator('[data-save-cover-lookup-remote="1"]').click();
  await expect(page.locator('#cover-lookup-modal')).toBeHidden();
  await page.getByRole('button', { name: /^Cover art lookups/ }).click();
  const card = page.locator('#cover-lookup-drawer-body .cover-lookup-task-card');
  await expect(card).toContainText('Searching');

  Object.assign(search, { status: 'completed', progress: 100, result_kind: 'no-results', finished_at: '2026-01-05T11:00:30Z',
    notification_completed_at: '2026-01-05T11:00:30Z', notification_action_taken: chosen });
  await page.clock.runFor(3000);

  await expect(card).toContainText('Art chosen');
  await expect(card).toBeVisible();
  await expect(card).not.toContainText('No covers found');
  await expect(card).not.toContainText('Searching');
  expect(errors).toEqual([]);
});
