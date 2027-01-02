// MusicBrainz data corrections and the Edits Queue (Delivery 2, S4), and the
// Edits Queue tables (desktop and phone, waiting and with a selection).
const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const root = path.join(__dirname, '..', '..');
// What the Edits Queue says for as long as any part of it is still being read.
const LOADING_TEXT = 'Loading the Edits Queue…';
const read = (relative) => fs.readFileSync(path.join(root, relative), 'utf8');
const indexTemplate = read('music_app/templates/index.html');
// The page's stylesheets in the app's own order, those its partials link in their places: a theme's colours come after the
// page's defaults.
const linkedTemplate = indexTemplate.replace(/\{% include "(partials\/(?:navigation-tree-assets|appearance-bootstrap)\.html)" %\}/g,
  (_include, partial) => read(`music_app/templates/${partial}`));
const stylesheets = [...linkedTemplate.matchAll(/filename='(css\/[^']+)'|href="\/static\/(css\/[^"?{]+)/g)]
  .map((match) => path.join(root, 'music_app', 'static', match[1] || match[2]))
  .filter((file) => fs.existsSync(file));

const CASE_ROW = { field: 'title', label: 'Track 1 title', disc_number: 1, track_number: 1, current_value: 'tovarelimaan',
  proposed_value: 'Tovarêlimaan', kind: 'accents', mode: 'auto', state: 'applied' };
const ARTIST_ROW = { field: 'album_artist', label: 'Album artist', disc_number: 0, track_number: 0,
  current_value: 'Fixture Singer', proposed_value: 'Fixture Band', kind: 'album_artist_renamed', mode: 'review', state: 'pending' };

// How far the row strayed from its place, read every frame while `act` runs and for 600 ms after it started
// (a row no longer mounted counts as gone: 1e9).
async function rowStrayed(page, { id, top }, act) {
  await page.evaluate(({ rowId, rowTop }) => {
    window.rowStrayed = new Promise((resolve) => {
      let worst = 0;
      const startedAt = performance.now();
      const sample = () => {
        const row = document.querySelector(`[data-edits-queue-row="${CSS.escape(rowId)}"]`);
        worst = Math.max(worst, row ? Math.abs(row.getBoundingClientRect().top - rowTop) : 1e9);
        if (performance.now() - startedAt < 600) requestAnimationFrame(sample);
        else resolve(worst);
      };
      requestAnimationFrame(sample);
    });
  }, { rowId: id, rowTop: top });
  await act();
  return page.evaluate(() => window.rowStrayed);
}

// The shared search field as the page's template holds it for the Edits Queue: the macro's own markup with the
// template's arguments, so the field under test is the shared one.
function editsQueueSearchTemplate() {
  const held = read('music_app/templates/partials/primary-modals.html').match(/<template id="edits-queue-search-template">([\s\S]*?)<\/template>/)[1];
  const call = held.match(/\{% call\(action_class\) search_input\('([^']+)', placeholder='([^']+)', label='([^']+)', button_type='([^']+)'\) %\}([\s\S]*?)\{% endcall %\}/);
  const shared = read('music_app/templates/partials/search-input.html');
  const macro = shared.match(/\{% macro search_input\([^)]*\) -%\}([\s\S]*?)\{%- endmacro %\}/)[1];
  const icon = shared.match(/\{% macro search_filter_icon\(\) -%\}([\s\S]*?)\{%- endmacro %\}/)[1];
  const actions = call[5].replace('{{ action_class }}', 'search-field-button').replace('{{ search_filter_icon() }}', icon);
  const values = { input_id: call[1], placeholder: call[2], label: call[3], button_type: call[4], name: 'q', value: '', button_label: 'Search' };
  const field = macro.replace(/\{% if caller is defined %\}[\s\S]*?\{% endif %\}/, () => actions)
    .replace(/\{% if [^%]*%\}[\s\S]*?\{% endif %\}/g, '').replace(/\{\{ (\w+) \}\}/g, (_match, name) => values[name]);
  return `<template id="edits-queue-search-template">${held.replace(call[0], () => field)}</template>`;
}

async function mount(page, { width = 1440, height = 900, phone = false } = {}) {
  await page.setViewportSize({ width, height });
  // As the app hosts it: on a phone a page inside the scrolling page outlet; else a dialog under its row of tabs.
  const [before, after] = phone
    ? ['<main class="shell-main-surface has-mobile-page" style="display:flex;flex-direction:column;height:100vh"><div class="mobile-page-outlet" id="mobile-page-outlet">', '</div></main>'] : ['', ''];
  await page.setContent(`<!doctype html><html><body class="has-dark-theme">
    ${before}<div class="utility-modal${phone ? ' is-mobile-page' : ''}" id="utility-modal" data-active-tab="edits-queue">
      <div class="utility-modal-dialog" role="dialog" aria-label="Settings">
        <div class="utility-modal-header"></div>
        <div class="utility-modal-body">
          <aside class="utility-sidebar"><div class="utility-list" id="utility-problematic-list"></div></aside>
          <section class="utility-detail" id="utility-problematic-detail"></section>
        </div>
      </div>
    </div>${after}${editsQueueSearchTemplate()}</body></html>`);
  for (const file of stylesheets) await page.addStyleTag({ path: file });
  await page.evaluate((template) => {
    const node = document.createElement('script');
    Object.assign(node, { id: 'navigation-tree-item-template', type: 'text/plain', textContent: template });
    document.head.append(node);
  }, read('music_app/templates/components/navigation-tree-item.html'));
  await page.addScriptTag({ content: `
    window.state = { utility: { activeTab: 'edits-queue', problematicFiles: [] } };
    window.AlbumHavenCapabilities = { allows: (action) => action === 'library.metadata_matches.review' };
    window.showToast = () => {};
    // The cover URL helpers live in modal-and-overlay-helpers.js, not loaded here: no cover art.
    window.buildAlbumDisplayCoverUrl = () => '';
    window.buildAlbumLightboxCoverUrl = () => '';
    window.getUtilityModalElements = () => ({ overlay: document.getElementById('utility-modal'),
      detail: document.getElementById('utility-problematic-detail'), list: document.getElementById('utility-problematic-list') });
  ` });
  for (const file of [
    'music_app/static/js/button-component.js',
    'music_app/static/js/navigation-tree.js',
    'music_app/static/js/runtime/search-input.js',
    'music_app/static/js/runtime/markup-format-helpers.js',
    'music_app/static/js/runtime/alert-components.js',
    'music_app/static/js/runtime/album-artbox.js',
    'music_app/static/js/runtime/compact-data-table.js',
    'music_app/static/js/runtime/browser-scheduling-helpers.js',
    'music_app/static/js/runtime/player-track-source.js',
    'music_app/static/js/runtime/album-track-table.js',
    'music_app/static/js/runtime/utility-list-builders.js',
    'music_app/static/js/runtime/problematic-files-virtual-list.js',
    'music_app/static/js/runtime/gallery-main-components.js',
    'music_app/static/js/runtime/album-details-components.js',
    'music_app/static/js/runtime/musicbrainz-corrections.js',
    'music_app/static/js/runtime/edits-queue-filter.js',
    'music_app/static/js/runtime/trigger-anchor.js',
  ]) {
    await page.addScriptTag({ path: path.join(root, file) });
  }
  // The app's delegated click handler (bootstrap-utility-event-handlers.js) hands Edits Queue clicks over.
  await page.addScriptTag({ content: "document.addEventListener('click', (event) => handleMusicBrainzCorrectionEvent(event));" });
}

// Round 4's example rows: [artist, album, track number, track title, field, current, proposed, kind, state].
const QUEUE_ROWS = {
  applied: [
    ['Glass Orchard', 'amber field', 0, null, 'album', 'amber field', 'Amber Field', 'case', 'applied'],
    ['Glass Orchard', 'amber field', 1, 'quiet water', 'title', 'quiet water', 'Quiet Water', 'case', 'applied'],
    ['Paper Lamps', 'Cafe Lune', 4, 'Cafe Lune', 'title', 'Cafe Lune', 'Café Lune', 'accents', 'undone'],
  ],
  review: [
    ['Paper Lamps', 'Distant Harbour (Remastered)', 0, null, 'album', 'Distant Harbour (Remastered)', 'Distant Harbour', 'edition_suffix', 'approved'],
    ['Paper Lamps', 'Distant Harbour (Remastered)', 0, null, 'album_artist', 'Paper Lamps', 'The Paper Lamps', 'album_artist_renamed', 'approved'],
    ['Glass Orchard', 'Copper Hills', 0, null, 'album_artist', 'Glass Orchard', 'Glass Orchard & Mira Vale', 'album_artist_renamed', 'pending'],
    ['Harbor Lights', 'Night Ferry', 0, null, 'album_artist', 'Harbor Lights', 'Harbor Lights & Quay Choir', 'album_artist_renamed', 'pending'],
    ['Harbor Lights', 'Night Ferry', 3, 'Lantern Sng', 'title', 'Lantern Sng', 'Lantern Song', 'track_title', 'pending'],
    ['Harbor Lights', 'Night Ferry', 5, 'Quay Dusk', 'title', 'Quay Dusk', 'Quay at Dusk', 'track_title', 'pending'],
  ],
};

// Shows the one-page Edits Queue with the given sections' rows (waiting for approval first).
async function showQueue(page, { sections = ['review', 'applied'], unsaved = false } = {}) {
  await page.evaluate(([listed, withUnsaved]) => {
    const pages = {};
    const bySection = {};
    const merged = new Map();
    for (const [section, entries] of listed) {
      const rows = entries.map(([artist, album, track, trackTitle, field, current, proposed, kind, rowState]) => {
        const row = { section, album_key: album.toLowerCase(), album_title: album, artist_name: artist, field,
          disc_number: track ? 1 : 0, track_number: track, track_title: trackTitle, current_value: current,
          proposed_value: proposed, kind, state: rowState, release_mbid: '00000000-0000-4000-8000-0000000000c2' };
        return { ...row, id: editsQueueRowId(row) };
      });
      bySection[section] = [...new Set(rows.map((row) => row.kind))].map((kind) => {
        const own = rows.filter((row) => row.kind === kind);
        pages[`${section}:${kind}`] = { rows: own, nextAfter: null };
        const group = merged.get(kind) || { kind, albums: 0, rows: 0, sections: [] };
        group.albums += new Set(own.map((row) => row.album_key)).size;
        group.rows += own.length;
        group.sections.push(section);
        merged.set(kind, group);
        return { kind, albums: new Set(own.map((row) => row.album_key)).size, rows: own.length };
      });
    }
    Object.assign(editsQueue, {
      settings: { auto_submit_bulks: false, next_run_at: null }, writeCount: 9, sections: bySection,
      kinds: [...merged.values()], selected: new Set(), pages,
    });
    // Decisions answer at once and are recorded; the counts stay as shown.
    window.sentDecisions = [];
    window.fetch = async (url, options = {}) => {
      if (options.method === 'POST') window.sentDecisions.push([url, JSON.parse(options.body)]);
      const body = options.method === 'POST' ? { decided: 1 } : { write_count: editsQueue.writeCount,
        sections: Object.fromEntries(Object.entries(editsQueue.sections).map(([name, kinds]) => [name, { kinds, pages: {} }])) };
      return { ok: true, status: 200, json: async () => body };
    };
    // An Edit Tags save the server never answered, held on this device; Undo discards it.
    window.discardedSaves = [];
    let saves = withUnsaved ? [{ id: 'save-1', state: 'waiting', album: { key: 'orchard sessions', name: 'Orchard Sessions',
      album_artist: 'Glass Orchard', tracks: [{ path: 'fixture/01.flac', disc_number: 1, track_number: 1, title: 'morning wren', artist: 'Glass Orchard' }] },
    // The artist was changed and changed back: the save still names it, with the value it had.
    updates: { 'fixture/01.flac': { title: 'Morning Wren', genre: 'Chamber Folk', artist: 'Glass Orchard' } } }] : [];
    const listeners = [];
    window.AlbumHavenPendingTagEdits = { unsaved: () => saves, resend() {},
      subscribe: (listener) => { listeners.push(listener); return () => {}; },
      discard: (id) => { window.discardedSaves.push(id); saves = saves.filter((save) => save.id !== id); listeners.forEach((listener) => listener()); } };
    applyEditsQueueUnsavedKind();
    renderUtilityEditsQueue();
  }, [sections.map((section) => [section, QUEUE_ROWS[section]]), unsaved]);
}

// Holds a row still for longer than the track tables' hold, then lets go: the row is selected.
async function holdRow(page, row) {
  const box = await row.locator('[data-cdt-column="field"], [data-cdt-column="summary"]').filter({ visible: true }).first().boundingBox();
  await page.mouse.move(box.x + 4, box.y + box.height / 2);
  await page.mouse.down();
  await page.waitForTimeout(700);
  await page.mouse.up();
}

test('D1: a data correction entry shows its label and its changes with their status, and no Add to queue', async ({ page }) => {
  await mount(page);
  await page.evaluate(([caseRow, artistRow]) => {
    document.getElementById('utility-modal').setAttribute('data-active-tab', 'problematic-files');
    document.getElementById('utility-problematic-detail').innerHTML = buildMusicBrainzCorrectionProblemDetail({
      key: 'musicbrainz-correction:lumor', entity_kind: 'musicbrainz_correction', name: 'Lumor Ïvel',
      album_artist: 'Fixture Singer', year: 1974,
      musicbrainz_correction: { album_key: 'lumor', corrections: [caseRow, artistRow] },
    });
  }, [CASE_ROW, ARTIST_ROW]);
  const detail = page.locator('#utility-problematic-detail');

  await expect(detail.locator('.alert-label--warning')).toHaveText('Data Correction Needed');
  await expect(detail.getByRole('columnheader')).toHaveText(['Tag', 'In your files', 'MusicBrainz', 'Status']);
  await expect(detail.getByRole('row').nth(1).getByRole('cell')).toHaveText(['Track 1 title', 'tovarelimaan', 'Tovarêlimaan', 'Applied']);
  await expect(detail.getByRole('row').nth(2).getByRole('cell')).toHaveText(['Album artist', 'Fixture Singer', 'Fixture Band', 'Waiting for approval']);
  await expect(detail.getByRole('button', { name: /Add to queue|Apply changes/ })).toHaveCount(0);
});

const ALBUM_ARTIST_ROW = `[data-edits-queue-row*='"night ferry","album_artist"']`;
const queueRow = (detail, text) => detail.getByRole('row').filter({ hasText: text });

test('R4: changes waiting for approval are a table per kind with full album context, the old → new change and one top pair', async ({ page }) => {
  await mount(page);
  await showQueue(page, { sections: ['review'] });
  const detail = page.locator('#utility-problematic-detail');

  await expect(page.locator('.utility-sidebar')).toBeHidden();
  await expect(detail.getByRole('tab')).toHaveCount(0);
  // One top-level pair, beside Write to files; the sections carry a name and a count only.
  const top = detail.locator('[data-edits-queue-top]');
  await expect(top.getByRole('button')).toHaveText(['Approve all', 'Undo all', 'Clear applied']);
  await expect(detail.getByRole('button', { name: /^(Approve|Undo) (all|selected|kind)$/ })).toHaveCount(2);
  await expect(top.getByRole('button', { name: 'Approve all' })).toHaveAttribute('aria-pressed', 'false');
  await expect(top.getByRole('button', { name: 'Approve all' })).toHaveClass(/ui-button--tonal/);
  await expect(detail.getByRole('switch', { name: 'Auto submit bulks' })).toHaveAttribute('aria-checked', 'false');
  const write = detail.getByRole('button', { name: 'Write to files (9)' });
  await expect(write).toBeDisabled();
  expect(Number(await write.evaluate((node) => getComputedStyle(node).opacity))).toBeLessThan(1);
  await expect(detail.locator('.album-track-table__disc-heading')).toHaveText([
    'Edition or version suffix1 album, 1 change', 'Album artist: a different name3 albums, 3 changes',
    'Track title: substantial change1 album, 2 changes']);
  await expect(detail.locator('.album-track-table__disc-heading').getByRole('button')).toHaveCount(0);

  await expect(detail.getByRole('table').first().getByRole('columnheader').filter({ visible: true }))
    .toHaveText(['Artist', 'Album', 'Track', 'Field', 'Change', 'Source']);
  const lantern = queueRow(detail, 'Lantern Sng');
  await expect(lantern.getByRole('cell').filter({ visible: true }).first()).toHaveText('Harbor Lights');
  for (const [column, value] of [['album', 'Night Ferry'], ['track', '3 · Lantern Sng'], ['field', 'Title']]) {
    await expect(lantern.locator(`[data-cdt-column="${column}"]`)).toHaveText(value);
  }
  // The change: the old value muted, →, the new value as the label pill, on one center line.
  const change = lantern.locator('[data-cdt-column="change"] .alert-label-change');
  await expect(change.locator('.alert-label-change__from')).toHaveText('Lantern Sng');
  await expect(change.locator('.alert-label')).toHaveText('Lantern Song');
  const centers = await change.evaluate((node) => [...node.children].map((child) => {
    const box = child.getBoundingClientRect();
    return box.top + box.height / 2;
  }));
  expect(Math.max(...centers) - Math.min(...centers)).toBeLessThanOrEqual(1);

  // Approve is hollow green until approved, then solid; every row has Approve and Undo.
  const approved = queueRow(detail, 'The Paper Lamps').getByRole('button', { name: 'Approve', exact: true });
  const waiting = queueRow(detail, 'Copper Hills').getByRole('button', { name: 'Approve', exact: true });
  await expect(approved).toHaveClass(/ui-button--primary/);
  await expect(approved).toHaveAttribute('aria-pressed', 'true');
  await expect(waiting).toHaveClass(/ui-button--tonal/);
  await expect(waiting).toHaveAttribute('aria-pressed', 'false');
  await expect(detail.getByRole('row').filter({ has: page.getByRole('button', { name: 'Undo', exact: true }) })).toHaveCount(6);
  // The headers stand over their values: the actions column is the same width in every table.
  const lefts = await detail.locator('[data-cdt-column="change"]').filter({ visible: true }).evaluateAll((nodes) =>
    [...new Set(nodes.map((node) => Math.round(node.getBoundingClientRect().left)))]);
  expect(lefts).toHaveLength(1);
});

test('R4: holding a row selects it, a click adds another, the top pair relabels in place and × resets it', async ({ page }) => {
  await mount(page);
  await showQueue(page, { sections: ['review'] });
  const detail = page.locator('#utility-problematic-detail');
  const top = detail.locator('[data-edits-queue-top]');
  const copper = queueRow(detail, 'Copper Hills');
  // By its change: once it is approved, the album's other rows name the new artist too.
  const quay = detail.locator(ALBUM_ARTIST_ROW);

  await copper.locator('[data-cdt-column="field"]').click();
  await expect(copper).not.toHaveAttribute('aria-selected', 'true');
  await holdRow(page, copper);
  await expect(copper).toHaveAttribute('aria-selected', 'true');
  await expect(copper).toHaveClass(/album-track-table__row--selected/);
  await quay.locator('[data-cdt-column="field"]').click();
  await expect(quay).toHaveAttribute('aria-selected', 'true');
  // The selection's count stands in its buttons; nothing else says it.
  await expect(top.getByRole('button')).toHaveText(['Approve selected (2)', 'Undo selected (2)', 'Clear applied', '']);
  await expect(top).toHaveText('Approve selected (2)Undo selected (2)Clear applied');
  await expect(top.getByRole('button', { name: 'Clear selection' })).toBeVisible();
  await expect(top.getByRole('button', { name: 'Approve selected' })).toHaveClass(/ui-button--tonal/);

  await top.getByRole('button', { name: 'Approve selected' }).click();
  await expect.poll(() => page.evaluate(() => window.sentDecisions)).toEqual([['/api/musicbrainz/corrections/rows/approve', {
    section: 'review', rows: [
      { album_key: 'copper hills', field: 'album_artist', disc_number: 0, track_number: 0, current_value: 'Glass Orchard', proposed_value: 'Glass Orchard & Mira Vale' },
      { album_key: 'night ferry', field: 'album_artist', disc_number: 0, track_number: 0, current_value: 'Harbor Lights', proposed_value: 'Harbor Lights & Quay Choir' }] }]]);
  await expect(copper.getByRole('button', { name: 'Approve', exact: true })).toHaveClass(/ui-button--primary/);
  await expect(top.getByRole('button')).toHaveText(['Approve all', 'Undo all', 'Clear applied']);

  await holdRow(page, quay);
  await expect(top.getByRole('button', { name: 'Approve selected' })).toHaveClass(/ui-button--primary/);
  await top.getByRole('button', { name: 'Clear selection' }).click();
  await expect(quay).not.toHaveAttribute('aria-selected', 'true');
  await expect(top.getByRole('button')).toHaveText(['Approve all', 'Undo all', 'Clear applied']);

  // A solid Approve clears its approval; a row's Undo sends that row alone.
  await copper.getByRole('button', { name: 'Approve', exact: true }).click();
  await expect(copper.getByRole('button', { name: 'Approve', exact: true })).toHaveClass(/ui-button--tonal/);
  await queueRow(detail, 'Quay at Dusk').getByRole('button', { name: 'Undo', exact: true }).click();
  // An undone row keeps its place, with Redo.
  await expect(queueRow(detail, 'Quay at Dusk').getByRole('button', { name: 'Redo', exact: true })).toBeVisible();
  expect((await page.evaluate(() => window.sentDecisions)).slice(1).map(([url, body]) => [url, body.rows.map((row) => row.current_value)]))
    .toEqual([['/api/musicbrainz/corrections/rows/unapprove', ['Glass Orchard']], ['/api/musicbrainz/corrections/rows/undo', ['Quay Dusk']]]);
});

// Drags with real mouse events from the first character of `text` to its last, inside `locator`.
async function dragAcrossText(page, locator, text) {
  const box = await locator.evaluate((element, wanted) => {
    const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      const start = node.data.indexOf(wanted);
      if (start < 0) continue;
      const range = document.createRange();
      range.setStart(node, start); range.setEnd(node, start + 1);
      const first = range.getBoundingClientRect();
      range.setStart(node, start + wanted.length - 1); range.setEnd(node, start + wanted.length);
      const last = range.getBoundingClientRect();
      return { x0: first.left + 1, x1: last.right - 0.5, y: (first.top + first.bottom) / 2 };
    }
    return null;
  }, text);
  expect(box, `"${text}" is drawn`).not.toBeNull();
  await page.mouse.move(box.x0, box.y);
  await page.mouse.down();
  for (let step = 1; step <= 6; step += 1) await page.mouse.move(box.x0 + ((box.x1 - box.x0) * step) / 6, box.y);
  await page.mouse.up();
}

test('D2-08: a row\'s text highlights with the mouse and copies without selecting the row, and a hold or a drag off the text still selects rows', async ({ page }) => {
  await mount(page);
  // The library document confines a highlight to the table it started in (gallery-main-interactions.js installs it).
  await page.evaluate(() => installPanelSelectionBoundary());
  await showQueue(page, { sections: ['review'] });
  const detail = page.locator('#utility-problematic-detail');
  const top = detail.locator('[data-edits-queue-top]');
  const selected = detail.locator('[data-edits-queue-row][aria-selected="true"]');
  const highlighted = () => page.evaluate(() => String(document.getSelection()).trim());
  const lantern = queueRow(detail, 'Lantern Sng');

  // Every text of a row: its artist, album and track, the value in the files and the suggested one.
  for (const [column, text] of [['artist', 'Harbor Lights'], ['album', 'Night Ferry'], ['track', 'Lantern Sng'],
    ['field', 'Title'], ['change', 'Lantern Sng'], ['change', 'Lantern Song']]) {
    await dragAcrossText(page, lantern.locator(`[data-cdt-column="${column}"]`), text);
    expect(await highlighted(), `${column}: "${text}"`).toBe(text);
    await expect(selected, 'a highlight selects no row').toHaveCount(0);
  }
  // Ctrl+C copies it: the browser's copy carries the highlighted text.
  await page.evaluate(() => document.addEventListener('copy', () => { window.copied = String(document.getSelection()); }));
  await page.keyboard.press('Control+C');
  expect(await page.evaluate(() => window.copied?.trim())).toBe('Lantern Song');
  // Nothing was decided, and the top pair still stands for the whole page.
  expect(await page.evaluate(() => window.sentDecisions)).toEqual([]);
  await expect(top.getByRole('button')).toHaveText(['Approve all', 'Undo all', 'Clear applied']);

  // Holding a row still selects it.
  await holdRow(page, lantern);
  await expect(lantern).toHaveAttribute('aria-selected', 'true');
  await expect(top.getByRole('button', { name: 'Approve selected' })).toHaveText('Approve selected (1)');
  await top.getByRole('button', { name: 'Clear selection' }).click();
  await expect(selected).toHaveCount(0);

  // A drag that starts off the text selects the rows it crosses and highlights nothing more. The three album artist
  // rows are changes to a whole album: their Track cell is empty.
  const artistRows = detail.locator('[data-edits-queue-kind-group="album_artist_renamed"] [data-edits-queue-row]');
  await expect(artistRows).toHaveCount(3);
  const blank = async (row) => {
    const cell = row.locator('[data-cdt-column="track"]');
    await expect(cell).toHaveText('');
    const box = await cell.boundingBox();
    return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
  };
  const [from, to] = [await blank(artistRows.first()), await blank(artistRows.last())];
  const before = await highlighted();
  await page.mouse.move(from.x, from.y);
  await page.mouse.down();
  await page.mouse.move(to.x, to.y, { steps: 8 });
  await page.mouse.up();
  await expect(selected).toHaveCount(3);
  await expect(top.getByRole('button', { name: 'Approve selected' })).toHaveText('Approve selected (3)');
  expect(await highlighted()).toBe(before);
});

// P1-08: the queue page and the Log History console as Settings holds them, in one pane, over one stand-in server
// that remembers what was cleared and undone.
const WRITTEN_ENTRY = { id: 'e41', action: 'MusicBrainz tags written', source: 'musicbrainz', artist: 'Glass Orchard',
  album: 'amber field', undo_ref: 'tags:41', timestamp: '2026-11-21T10:21:00Z' };

async function mountQueueWithHistory(page, viewport) {
  await mount(page, viewport);
  await page.evaluate((entry) => {
    const server = { cleared: false, undone: false, requests: [] };
    window.server = server;
    const album = (state) => ({ album_key: 'amber field', album_title: 'amber field', artist_name: 'Glass Orchard',
      release_mbid: '00000000-0000-4000-8000-0000000000c2', rows: [{ field: 'title', disc_number: 1, track_number: 1,
        track_title: 'quiet water', current_value: 'quiet water', proposed_value: 'Quiet Water', kind: 'case', state }] });
    const queue = () => {
      // A cleared change is listed again once it is undone.
      const listed = server.undone ? [album('undone')] : server.cleared ? [] : [album('applied')];
      const applied = listed.length ? { kinds: [{ kind: 'case', albums: 1, rows: 1 }], pages: { case: { albums: listed, next_after: null } } }
        : { kinds: [], pages: {} };
      return { write_count: 0, settings: { auto_submit_bulks: false, next_run_at: null },
        sections: { review: { kinds: [], pages: {} }, applied } };
    };
    const reply = (body) => Promise.resolve({ ok: true, status: 200, json: async () => body });
    window.fetch = (url, options = {}) => {
      const method = options.method || 'GET';
      const path = String(url).split('?')[0];
      // The queue's reads and every change sent.
      if (path === '/api/musicbrainz/corrections/edits' || method === 'POST') server.requests.push(`${method} ${path}`);
      if (path === '/api/musicbrainz/corrections/edits') return reply(queue());
      if (path === '/api/musicbrainz/lookups') return reply({ batches: [] });
      if (path === '/api/musicbrainz/corrections/clear-applied') { server.cleared = true; return reply({}); }
      if (path === '/api/musicbrainz/corrections/history/undo' && method === 'POST') { server.undone = true; return reply({ undone: true }); }
      if (path.startsWith('/utilities/log-history')) {
        return reply({ ok: true, items: [entry], snapshot: 's', revision: '1', allowed_actions: { 'library.logs.read': true } });
      }
      return reply({ state: server.undone ? 'undone' : 'ready', questions: [] });
    };
    Object.assign(state.utility, { logHistory: [], allowedActions: { 'library.logs.read': true } });
    window.formatLogHistoryTimestamp = (value) => String(value || '');
  }, WRITTEN_ENTRY);
  for (const file of ['browser-dialog-helpers.js', 'utility-log-history-query.js', 'utility-log-history-ui.js']) {
    await page.addScriptTag({ path: path.join(root, 'music_app/static/js/runtime', file) });
  }
  await page.evaluate(() => {
    window.renderUtilityLogHistory = () => {
      if (state.utility.activeTab !== 'log-history') return;
      document.getElementById('utility-problematic-detail').innerHTML = buildUtilityLogHistoryConsole(getUtilityLogHistoryController().getState());
    };
    document.addEventListener('click', (event) => {
      const action = event.target.closest('#utility-problematic-detail [data-log-history-action]')?.getAttribute('data-log-history-action');
      if (action === 'undo-write') handleUtilityLogHistoryAction(action);
    });
    // Settings shows one tab at a time in this pane.
    window.showTab = (tab) => {
      state.utility.activeTab = tab;
      document.getElementById('utility-modal').setAttribute('data-active-tab', tab);
    };
  });
}

for (const [name, viewport] of [['a phone (390 px)', { width: 390, height: 844, phone: true }], ['desktop', { width: 1440, height: 900 }]]) {
  test(`P1-08: on ${name} Clear applied takes the applied changes off the list, and one undone from Log History is listed again as Undone`, async ({ page }) => {
    const errors = [];
    page.on('pageerror', (error) => errors.push(error.message));
    await mountQueueWithHistory(page, viewport);
    await page.evaluate(() => loadUtilityEditsQueue(true));
    const detail = page.locator('#utility-problematic-detail');
    const change = queueRow(detail, 'quiet water');
    await expect(change).toHaveCount(1);
    await expect(change.getByText('Applied', { exact: true })).toBeVisible();

    const clear = detail.getByRole('button', { name: 'Clear applied', exact: true });
    await expect(clear).toBeEnabled();
    await clear.click();
    await expect(change).toHaveCount(0);
    await expect(detail).toContainText('Nothing is waiting for approval, and nothing was applied automatically.');
    // With nothing listed there is nothing to clear: the top buttons are gone.
    await expect(clear).toHaveCount(0);

    // Its write is still in Log History, with Undo.
    await page.evaluate(async (id) => { showTab('log-history'); await selectUtilityLogHistoryEvent(id); }, WRITTEN_ENTRY.id);
    await expect(detail.getByRole('heading', { name: 'MusicBrainz tags written' })).toBeVisible();
    await expect(detail).toContainText('Glass Orchard · amber field');
    const undo = detail.getByRole('button', { name: 'Undo this write', exact: true });
    await expect(undo).toBeEnabled();
    await undo.click();
    await expect(detail.locator('.ui-status-badge', { hasText: 'Undone' })).toBeVisible();
    await expect(detail.getByRole('button', { name: 'Undo this write' })).toHaveCount(0);

    // Opened again, the queue reads once more by itself and lists the change as Undone.
    await page.evaluate(async () => { showTab('edits-queue'); await loadUtilityEditsQueue(); });
    await expect(change).toHaveCount(1);
    await expect(change.getByText('Undone', { exact: true })).toBeVisible();
    await expect(change.getByText('Applied', { exact: true })).toHaveCount(0);
    expect(await page.evaluate(() => window.server.requests)).toEqual([
      'GET /api/musicbrainz/corrections/edits', 'POST /api/musicbrainz/corrections/clear-applied',
      'GET /api/musicbrainz/corrections/edits', 'POST /api/musicbrainz/corrections/history/undo',
      'GET /api/musicbrainz/corrections/edits']);
    expect(errors).toEqual([]);
  });
}

// The queue as its own read fills it: a stand-in server answers with `sections` ({ review, applied }, each a list of
// [kind, albums]; an album is { album_key, album_title, artist_name, track_count, rows }) and records every change sent.
async function readQueueFrom(page, sections) {
  await page.evaluate(async (listed) => {
    window.sentChanges = [];
    const section = (kinds = []) => ({
      kinds: kinds.map(([kind, albums]) => ({ kind, albums: albums.length, rows: albums.reduce((sum, album) => sum + album.rows.length, 0) })),
      pages: Object.fromEntries(kinds.map(([kind, albums]) => [kind, { albums: albums.map((album) => ({ source: 'musicbrainz',
        release_mbid: '00000000-0000-4000-8000-0000000000c2', ...album, rows: album.rows.map((row) => ({ kind, ...row })) })), next_after: null }])) });
    window.fetch = async (url, options = {}) => {
      const path = String(url).split('?')[0];
      if (options.method === 'POST') window.sentChanges.push([path, JSON.parse(options.body || '{}')]);
      const body = options.method === 'POST' ? { decided: 1 } : path === '/api/musicbrainz/lookups' ? { batches: [] }
        : { write_count: 0, settings: { auto_submit_bulks: false, next_run_at: null },
          sections: { review: section(listed.review), applied: section(listed.applied) } };
      return { ok: true, status: 200, json: async () => body };
    };
    await loadUtilityEditsQueue(true);
  }, sections);
}

const songArtist = (track, state) => ({ field: 'artist', disc_number: 1, track_number: track, track_title: `Harbor Song ${track}`,
  current_value: 'The Fixture Machine', proposed_value: 'Fixture Machine', state });
const VIEWPORTS = [['a phone (390 px)', { width: 390, height: 844, phone: true }], ['desktop', { width: 1440, height: 900 }]];

for (const [name, viewport] of VIEWPORTS) {
  test(`D2-05: on ${name} a change that is the same for every song of an album is one row, and its Undo takes back every song`, async ({ page }) => {
    await mount(page, viewport);
    await readQueueFrom(page, { applied: [['track_artist_renamed', [
      { album_key: 'volume two', album_title: 'Fixture Volume Two', artist_name: 'The Fixture Machine', track_count: 3,
        rows: [1, 2, 3].map((track) => songArtist(track, 'applied')) },
      // Three of nine songs: one row for the run, never one per song.
      { album_key: 'night ferry', album_title: 'Night Ferry', artist_name: 'Harbor Lights', track_count: 9,
        rows: [1, 2, 3].map((track) => songArtist(track, 'applied')) }]]] });
    const detail = page.locator('#utility-problematic-detail');
    await expect(detail.locator('[data-edits-queue-row]')).toHaveCount(2);
    const whole = queueRow(detail, 'Fixture Volume Two');
    await expect(whole).toHaveCount(1);
    await expect(whole).toContainText('all 3 tracks');
    await expect(whole).not.toContainText('Harbor Song');
    await expect(whole.locator('.alert-label').filter({ visible: true })).toHaveText('Fixture Machine');
    await expect(queueRow(detail, 'Night Ferry')).toContainText('tracks 1–3');
    if (viewport.phone) await insideScreen(page, detail);

    await whole.getByRole('button', { name: 'Undo', exact: true }).click();
    await expect.poll(() => page.evaluate(() => window.sentChanges.map(([url, body]) =>
      [url, body.section, body.rows.map((row) => [row.album_key, row.track_number])])))
      .toEqual([['/api/musicbrainz/corrections/rows/undo', 'applied', [['volume two', 1], ['volume two', 2], ['volume two', 3]]]]);
  });
}

for (const [name, viewport] of VIEWPORTS) {
  test(`P1-02: on ${name} an album title and its edition are one row in Solid Black, the edition on its own line, and one Undo takes back both`, async ({ page }) => {
    await mount(page, viewport);
    await require('./appearanceFixture').applyFixtureAppearance(page, { palette_id: 'black', panel_index: 0 });
    const own = { disc_number: 0, track_number: 0, mode: 'auto', state: 'applied' };
    const edition = (current, proposed) => ({ ...own, field: 'edition', current_value: current, proposed_value: proposed });
    await readQueueFrom(page, { applied: [['edition_suffix', [
      { album_key: 'night ferry', album_title: 'Night Ferry (Live)', artist_name: 'Harbor Lights', track_count: 9,
        rows: [{ ...own, field: 'album', current_value: 'Night Ferry (Live)', proposed_value: 'Night Ferry' }, edition('', 'Live')] },
      { album_key: 'amber field', album_title: 'Amber Field', artist_name: 'Glass Orchard', track_count: 9,
        rows: [edition('', 'Remastered')] }]]] });
    await expect(page.locator('html')).toHaveAttribute('data-appearance-palette', 'black');
    const detail = page.locator('#utility-problematic-detail');
    await expect(detail.locator('[data-edits-queue-row]')).toHaveCount(2);
    const both = queueRow(detail, 'Night Ferry');
    await expect(both).toContainText('Album title and edition');
    const [title, below] = [0, 1].map((at) => both.locator('.edits-queue-change').filter({ visible: true }).nth(at));
    await expect(title).toHaveText(/Night Ferry \(Live\)\s*→?\s*Night Ferry/);
    await expect(below).toHaveText(/Edition: none\s*→?\s*Live/);
    const [first, second, row] = await Promise.all([title.boundingBox(), below.boundingBox(), both.boundingBox()]);
    expect(second.y).toBeGreaterThanOrEqual(first.y + first.height - 1);
    expect(second.y + second.height).toBeLessThanOrEqual(row.y + row.height + 1);
    const alone = queueRow(detail, 'Amber Field');
    await expect(alone).toContainText(/none\s*→?\s*Remastered/);
    await expect(alone).not.toContainText('Album title and edition');
    if (viewport.phone) await insideScreen(page, detail);

    await both.getByRole('button', { name: 'Undo', exact: true }).click();
    await expect.poll(() => page.evaluate(() => window.sentChanges.map(([url, body]) => [url, body.rows.map((entry) => [entry.album_key, entry.field])])))
      .toEqual([['/api/musicbrainz/corrections/rows/undo', [['night ferry', 'album'], ['night ferry', 'edition']]]]);
  });
}

// Longer than two lines of the widest change column.
const LONG_TITLE = 'Lantern Song for the Lighthouse Keepers of the Northern Breakwater, Sung at Low Water in the Early Morning Fog, '
  + 'with the Harbor Choir Answering from the Far Pier and the Ferry Bell Counting Every Verse until the Tide Turns Again, '
  + 'as Heard on the Last Night of the Season before the Lamps Were Put Out (Second Evening Version, Complete)';

// An old value has no line limit: on a phone it wraps inside its row, one unbroken word included (insideScreen).
const LONG_OLD_TITLE = `Quay Dusk ${'Harborlightsandferrybells'.repeat(4)} and every verse the choir sang from the far pier that night`;

for (const [name, viewport] of VIEWPORTS) {
  test(`D2-04: on ${name} Grouped and Flat list the same changes, no row overlaps another, and a long new value takes at most two lines`, async ({ page }) => {
    await mount(page, viewport);
    const album = (artist, title, rows) => ({ album_key: title.toLowerCase(), album_title: title, artist_name: artist, track_count: 9, rows });
    const change = (field, track, from, to, state) => ({ field, disc_number: track ? 1 : 0, track_number: track,
      track_title: track ? from : null, current_value: from, proposed_value: to, state });
    await readQueueFrom(page, {
      review: [
        ['album_artist_renamed', [album('Glass Orchard', 'Copper Hills', [change('album_artist', 0, 'Glass Orchard', 'Glass Orchard & Mira Vale', 'pending')]),
          album('Harbor Lights', 'Night Ferry', [change('album_artist', 0, 'Harbor Lights', 'Harbor Lights & Quay Choir', 'approved')])]],
        ['track_title', [album('Harbor Lights', 'Night Ferry', [change('title', 3, 'Lantern Sng', LONG_TITLE, 'pending'),
          change('title', 5, LONG_OLD_TITLE, 'Quay at Dusk', 'pending')])]]],
      applied: [
        ['case', [album('Glass Orchard', 'amber field', [change('album', 0, 'amber field', 'Amber Field', 'applied'),
          change('title', 1, 'quiet water', 'Quiet Water', 'applied')])]],
        ['accents', [album('Paper Lamps', 'Cafe Lune', [change('title', 4, 'Cafe Lune', 'Café Lune', 'undone')])]]] });
    const detail = page.locator('#utility-problematic-detail');
    const controls = detail.locator('.edits-queue-controls');
    const rows = detail.locator('[data-edits-queue-row]');
    // What each view lists: every row's id, and how the rows and the long value's pill are drawn.
    const shown = async () => {
      const ids = (await rows.evaluateAll((nodes) => nodes.map((node) => node.getAttribute('data-edits-queue-row')))).sort();
      const boxes = (await rows.evaluateAll((nodes) => nodes.map((node) => node.getBoundingClientRect().toJSON())))
        .sort((a, b) => a.top - b.top);
      boxes.slice(1).forEach((box, index) => expect(box.top, 'a row starts under the row before it')
        .toBeGreaterThanOrEqual(boxes[index].bottom - 1));
      const pill = queueRow(detail, 'Lantern Sng').locator('.alert-label').filter({ visible: true });
      await expect(pill).toHaveAttribute('title', LONG_TITLE);
      const drawn = await pill.evaluate((node) => {
        const style = getComputedStyle(node);
        const edges = ['paddingTop', 'paddingBottom', 'borderTopWidth', 'borderBottomWidth'].reduce((sum, key) => sum + parseFloat(style[key]), 0);
        const line = parseFloat(style.lineHeight) || parseFloat(style.fontSize) * 1.2;
        return { lines: (node.getBoundingClientRect().height - edges) / line, left: node.getBoundingClientRect().left,
          right: node.getBoundingClientRect().right, width: window.innerWidth };
      });
      expect(drawn.lines, 'the long value wraps').toBeGreaterThan(1.5);
      expect(drawn.lines, 'to at most two lines').toBeLessThanOrEqual(2.1);
      expect(drawn.left).toBeGreaterThanOrEqual(0);
      expect(drawn.right).toBeLessThanOrEqual(drawn.width);
      if (viewport.phone) await insideScreen(page, detail);
      return ids;
    };

    await expect(rows).toHaveCount(7);
    await expect(detail.locator('[data-edits-queue-kind-group]')).toHaveCount(4);
    const grouped = await shown();
    expect(new Set(grouped).size).toBe(7);

    await controls.getByRole('button', { name: 'Flat', exact: true }).click();
    await expect(controls.getByRole('button', { name: 'Flat', exact: true })).toHaveAttribute('aria-pressed', 'true');
    await expect(detail.locator('[data-edits-queue-kind-group]')).toHaveCount(0);
    await expect(detail.locator('[data-edits-queue-flat-count]')).toHaveText('7 changes');
    await expect(rows).toHaveCount(7);
    expect(await shown(), 'Flat lists the changes Grouped lists').toEqual(grouped);
    // Each row keeps its own state and buttons in Flat.
    await expect(queueRow(detail, 'Café Lune').getByText(viewport.phone ? /App: old · File: old/ : /^Undone$/).filter({ visible: true })).toBeVisible();
    await expect(queueRow(detail, 'Quay Choir').getByRole('button', { name: 'Approve', exact: true })).toHaveAttribute('aria-pressed', 'true');

    await controls.getByRole('button', { name: 'Grouped', exact: true }).click();
    await expect(detail.locator('[data-edits-queue-kind-group]')).toHaveCount(4);
    expect(await shown()).toEqual(grouped);
  });
}

test('R4: Clear applied sits beside Undo all at its size and is enabled only with applied changes', async ({ page }) => {
  await mount(page);
  await showQueue(page, { sections: ['review'] });
  const detail = page.locator('#utility-problematic-detail');
  const top = detail.locator('[data-edits-queue-top]');
  const clear = top.getByRole('button', { name: 'Clear applied' });
  await expect(clear).toBeDisabled();

  await showQueue(page);
  await expect(clear).toBeEnabled();
  const box = async (name) => top.getByRole('button', { name, exact: true }).evaluate((node) => {
    const rect = node.getBoundingClientRect();
    return { height: rect.height, middle: rect.top + rect.height / 2, size: getComputedStyle(node).fontSize };
  });
  const [undo, cleared] = [await box('Undo all'), await box('Clear applied')];
  expect(Math.abs(cleared.height - undo.height)).toBeLessThanOrEqual(1);
  expect(Math.abs(cleared.middle - undo.middle)).toBeLessThanOrEqual(1);
  expect(cleared.size).toBe(undo.size);
});

test('R4: one page lists every kind, waiting first, each row with its own state', async ({ page }) => {
  await mount(page);
  await showQueue(page);
  const detail = page.locator('#utility-problematic-detail');

  await expect(detail.getByRole('tab')).toHaveCount(0);
  await expect(detail.locator('.album-track-table__disc-heading')).toHaveText([
    'Edition or version suffix1 album, 1 change', 'Album artist: a different name3 albums, 3 changes',
    'Track title: substantial change1 album, 2 changes', 'Case only1 album, 2 changes', 'Accents1 album, 1 change']);
  // A change applied automatically says so and can be undone; an undone one says so and can be redone.
  const quiet = queueRow(detail, 'quiet water');
  await expect(quiet.locator('[data-cdt-column="track"]')).toHaveText('1 · quiet water');
  await expect(quiet.locator('.ui-status-badge')).toHaveText('Applied');
  await expect(quiet.getByRole('button')).toHaveText(['Undo']);
  // The badge sits beside its Undo at the small button's height, text size and center line.
  const [badge, undo] = await Promise.all([quiet.locator('.ui-status-badge'), quiet.getByRole('button', { name: 'Undo' })]
    .map((node) => node.evaluate((element) => {
      const box = element.getBoundingClientRect();
      return { height: box.height, middle: box.top + box.height / 2, size: getComputedStyle(element).fontSize };
    })));
  expect(Math.abs(badge.height - undo.height)).toBeLessThanOrEqual(1);
  expect(Math.abs(badge.middle - undo.middle)).toBeLessThanOrEqual(1);
  expect(badge.size).toBe(undo.size);
  const undone = queueRow(detail, 'Café Lune');
  await expect(undone.locator('.ui-status-badge')).toHaveText('Undone');
  await expect(undone.getByRole('button')).toHaveText(['Redo']);
  // A change waiting for approval shows its Approve.
  await expect(queueRow(detail, 'Copper Hills').getByRole('button')).toHaveText(['Approve', 'Undo']);
  await expect(queueRow(detail, 'Copper Hills').locator('.ui-status-badge')).toHaveCount(0);

  await detail.locator('[data-edits-queue-top]').getByRole('button', { name: 'Undo all' }).click();
  await expect.poll(() => page.evaluate(() => window.sentDecisions)).toEqual([
    ['/api/musicbrainz/corrections/rows/undo', { all: true }]]);
});

test('R4: an Edit Tags save the server never answered is listed in its fields\' kinds, Applied with Undo, and Undo discards it', async ({ page }) => {
  await mount(page);
  await showQueue(page, { unsaved: true });
  const detail = page.locator('#utility-problematic-detail');

  await expect(detail).not.toContainText(/not saved yet/i);
  await expect(detail.locator('.album-track-table__disc-heading')).toContainText([
    'Track title: substantial change2 albums, 3 changes', 'Other tags1 album, 1 change']);
  for (const value of [/Morning Wren/, /Chamber Folk/]) {
    const row = queueRow(detail, value);
    await expect(row.locator('[data-cdt-column="actions"] .ui-status-badge')).toHaveText('Applied');
    await expect(row.getByRole('button')).toHaveText(['Undo']);
    // A small "Manual edit" label on the row's line, right after its change.
    const [change, manual] = await Promise.all([row.locator('[data-cdt-column="change"] .alert-label-change'),
      row.locator('[data-cdt-column="change"] .ui-status-badge')].map((node) => node.evaluate((element) => element.getBoundingClientRect().toJSON())));
    await expect(row.locator('[data-cdt-column="change"] .ui-status-badge')).toHaveText('Manual edit');
    expect(manual.left).toBeGreaterThan(change.right);
    // The old value, the arrow, the new value's label and "Manual edit" stand on one centre line.
    const centres = await row.locator('[data-cdt-column="change"]').evaluate((cell) => Object.fromEntries(
      [['old', '.alert-label-change__from'], ['arrow', '.alert-label-change__arrow'], ['new', '.alert-label-change > .alert-label'],
        ['manual', '.ui-status-badge']].map(([name, selector]) => {
        const box = cell.querySelector(selector).getBoundingClientRect();
        return [name, (box.top + box.bottom) / 2];
      })));
    expect(Math.max(...Object.values(centres)) - Math.min(...Object.values(centres)), JSON.stringify(centres)).toBeLessThanOrEqual(0.5);
  }
  // A tag the save leaves as it was is no change: only the two changed tags are listed.
  await expect(detail.locator('[data-cdt-column="change"] .ui-status-badge', { hasText: 'Manual edit' })).toHaveCount(2);
  await expect(queueRow(detail, 'Copper Hills').getByText('Manual edit')).toHaveCount(0);
  await queueRow(detail, /Morning Wren/).getByRole('button', { name: 'Undo', exact: true }).click();
  await expect(queueRow(detail, /Morning Wren/)).toHaveCount(0);
  await expect(queueRow(detail, /Chamber Folk/)).toHaveCount(0);
  await expect(detail.locator('.album-track-table__disc-heading').filter({ hasText: 'Other tags' })).toHaveCount(0);
  expect(await page.evaluate(() => [window.discardedSaves, window.sentDecisions])).toEqual([['save-1'], []]);
});

test('I1: album details show the a.k.a. title dimmed, at the title size, after the title and before the year', async ({ page }) => {
  await mount(page);
  await page.evaluate(() => {
    document.body.innerHTML = buildAlbumDetailsHeaderHtml({ artist: 'Fixture Singer', album: 'Lumor Ïvel', year: '1974',
      alternativeTitles: ['Other Fixture Title'] });
  });
  const primary = page.locator('.album-details-header__primary');
  const aka = primary.locator('.album-details-header__aka');

  await expect(primary).toHaveText('Fixture Singer • Lumor Ïvel (a.k.a. Other Fixture Title) • 1974');
  const styles = await Promise.all([primary, aka].map((node) => node.evaluate((element) => {
    const style = getComputedStyle(element);
    return { size: style.fontSize, color: style.color };
  })));
  expect(styles[1].size).toBe(styles[0].size);
  expect(styles[1].color).not.toBe(styles[0].color);
});

// Phones too, on the phone settings page.
test('R4: on a phone each row is one cell beside Approve and, under it, Undo at the small button size, within the screen', async ({ page }) => {
  await mount(page, { width: 390, height: 844, phone: true });
  await showQueue(page);
  const detail = page.locator('#utility-problematic-detail');

  await expect(page.locator('.utility-sidebar')).toBeHidden();
  await expect(detail.getByRole('switch', { name: 'Auto submit bulks' })).toBeVisible();
  await expect(detail.getByRole('button', { name: 'Write to files (9)' })).toBeDisabled();
  expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);
  const row = queueRow(detail, 'Lantern Sng');
  for (const column of ['artist', 'album', 'track', 'field', 'change']) await expect(row.locator(`[data-cdt-column="${column}"]`)).toBeHidden();
  const summary = row.locator('[data-cdt-column="summary"]');
  // What changes, ending with its source; then its field, and the change under it.
  await expect(summary.locator('> div')).toHaveCount(2);
  await expect(summary.locator('.edits-queue-row-title__text')).toHaveText('Harbor Lights · Night Ferry · 3 · Lantern Sng');
  await expect(summary.locator('> div').first().locator('.ui-external-link')).toHaveCount(1);
  await expect(summary.locator('> div').nth(1).locator('.edits-queue-row-field')).toHaveText('Title · App: old · File: old');
  await expect(summary.locator('> div').nth(1).locator('.alert-label')).toHaveText('Lantern Song');
  const box = (locator) => locator.evaluate((node) => node.getBoundingClientRect().toJSON());
  const [title, icon, field, from] = await Promise.all([summary.locator('.edits-queue-row-title__text'),
    summary.locator('.ui-external-link').first(), summary.locator('.edits-queue-row-field'),
    summary.locator('.alert-label-change__from')].map(box));
  expect(icon.left, 'the source at the end of the first line').toBeGreaterThanOrEqual(title.right);
  expect(Math.abs((icon.top + icon.bottom) / 2 - (title.top + title.bottom) / 2)).toBeLessThanOrEqual(4);
  expect(field.top).toBeGreaterThanOrEqual(title.bottom - 1);
  expect(from.top, 'the field on a line of its own over its change').toBeGreaterThanOrEqual(field.bottom - 1);
  expect(Math.abs(field.left - from.left)).toBeLessThanOrEqual(1);
  // No column header over the one-cell rows: each table's first row starts at its top edge.
  for (const table of await detail.locator('.compact-data-table').all()) {
    const [frame, first] = await Promise.all([table, table.locator('[data-edits-queue-row]').first()].map(box));
    expect(first.top - frame.top).toBeLessThanOrEqual(1);
  }
  const [approve, undo] = await Promise.all(['Approve', 'Undo'].map((name) => row.getByRole('button', { name, exact: true }).boundingBox()));
  expect(undo.y, 'under each other').toBeGreaterThanOrEqual(approve.y + approve.height);
  expect(Math.abs(undo.x + undo.width - approve.x - approve.width), 'ending at the same edge').toBeLessThanOrEqual(1);
  for (const target of [approve, undo]) {
    expect(Math.round(target.height), 'the small size, as the Undone badge').toBe(26);
    expect(target.x).toBeGreaterThanOrEqual(0);
    expect(target.x + target.width).toBeLessThanOrEqual(390);
  }
  await holdRow(page, row);
  await expect(row).toHaveAttribute('aria-selected', 'true');
  await expect(detail.locator('[data-edits-queue-top]').getByRole('button', { name: 'Approve selected' })).toBeVisible();
});

for (const width of [360, 390]) {
  test(`R4: at ${width} px a row's old and new value share one line where they fit, and nothing leaves the screen`, async ({ page }) => {
    await mount(page, { width, height: 844, phone: true });
    await showQueue(page);
    const detail = page.locator('#utility-problematic-detail');
    const box = (locator) => locator.evaluate((node) => node.getBoundingClientRect().toJSON());
    // Old, arrow and new share one line exactly where the change has the room for them beside the row's buttons.
    const changes = await detail.locator('.edits-queue-row-change--field .edits-queue-row-change__text').evaluateAll((nodes) => nodes
      .filter((node) => node.querySelector('.alert-label-change__from') && node.querySelector('.alert-label')).map((node) => {
        const [from, to] = ['.alert-label-change__from', '.alert-label'].map((part) => node.querySelector(part).getBoundingClientRect());
        return { room: node.closest('.edits-queue-row-line').clientWidth - 12, needed: from.width + to.width,
          apart: Math.abs((from.top + from.bottom) / 2 - (to.top + to.bottom) / 2) };
      }));
    expect(changes.length).toBeGreaterThan(0);
    // The arrow and its gaps take less than 48 px.
    for (const change of changes.filter((each) => each.needed + 48 <= each.room)) expect(change.apart).toBeLessThanOrEqual(4);
    for (const line of await detail.locator('.edits-queue-row-change--field').all()) {
      const [field, change] = await Promise.all([line.locator('.edits-queue-row-field'), line.locator('.edits-queue-row-change__text')]
        .map((part) => part.count().then((count) => (count ? box(part) : null))));
      if (field) expect(change.top).toBeGreaterThanOrEqual(field.bottom - 1);
      expect(change.right).toBeLessThanOrEqual(width);
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);
  });
}

// A phone's folder row: one compact unit, its Move to line hanging from its change.
test('R4: on a phone a folder row reads as one unit (album and field, source beside its folder) with its Move to line attached under it', async ({ page }) => {
  await mount(page, { width: 390, height: 844, phone: true });
  await page.addScriptTag({ path: path.join(root, 'music_app/static/js/path-input.js') });
  await page.evaluate(() => {
    window.AlbumHavenCapabilities = { allows: (action) => ['library.metadata_matches.review', 'library.files.move'].includes(action) };
    const row = { section: 'review', album_key: 'ember season', album_title: 'Ember Season', artist_name: 'Fixture Avenue',
      field: 'folder', disc_number: 0, track_number: 0, current_value: 'shared', proposed_value: '1:7',
      kind: 'release_folder', state: 'pending', local_track_id: 7, move_parent: 'X:/Fixture Library/Fixture Avenue',
      folder_name: '2018 - Fixture Avenue - Ember Season', release_mbid: '00000000-0000-4000-8000-0000000000c3' };
    const listed = { ...row, id: editsQueueRowId(row) };
    Object.assign(editsQueue, { settings: { auto_submit_bulks: false, next_run_at: null }, writeCount: 0, selected: new Set(),
      sections: { review: [{ kind: 'release_folder', albums: 1, rows: 1 }] },
      kinds: [{ kind: 'release_folder', albums: 1, rows: 1, sections: ['review'] }],
      pages: { 'review:release_folder': { rows: [listed], nextAfter: null } } });
    renderUtilityEditsQueue();
  });
  const detail = page.locator('#utility-problematic-detail');
  expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);
  const row = detail.locator('[data-edits-queue-row]').first();
  const move = detail.locator('[data-edits-queue-move]').first();
  const summary = row.locator('[data-cdt-column="summary"]');

  // Two lines, not one per part: the album with its field, then the source icon beside the folder it moves from.
  await expect(summary.locator('> *')).toHaveCount(2);
  await expect(summary.locator('> *').first()).toHaveText('Fixture Avenue · Ember Season · Folder');
  const box = (locator) => locator.evaluate((node) => node.getBoundingClientRect().toJSON());
  // A folder name too long for a phone wraps: the icon sits beside its first line.
  const firstLine = (locator) => locator.evaluate((node) => {
    const range = document.createRange();
    range.selectNodeContents(node);
    return range.getClientRects()[0].toJSON();
  });
  const [icon, from, to, fromLine] = await Promise.all([...[summary.locator('.ui-external-link').first(),
    summary.locator('.alert-label-change__from'), summary.locator('.alert-label-change .alert-label')].map(box),
  firstLine(summary.locator('.alert-label-change__from'))]);
  expect(Math.abs((icon.top + icon.bottom) / 2 - (fromLine.top + fromLine.bottom) / 2), 'source icon beside its folder').toBeLessThanOrEqual(4);
  expect(from.left).toBeGreaterThan(icon.right);
  expect(to.top, 'New folder on the change line or right under it').toBeLessThan(from.bottom + from.height + 6);
  const rowBox = await box(row);
  expect(rowBox.height, 'no stretched row').toBeLessThanOrEqual(110);

  // The Move to line hangs from that row: no gap between them, its elbow starting at the row's foot under the
  // change's own column, and its box within the screen.
  const moveBox = await box(move);
  expect(Math.abs(moveBox.top - rowBox.bottom)).toBeLessThanOrEqual(1);
  const elbow = await move.evaluate((node) => {
    const style = getComputedStyle(node, '::before');
    const own = node.getBoundingClientRect();
    return { top: own.top + parseFloat(style.top), left: own.left + parseFloat(style.left), height: parseFloat(style.height) };
  });
  expect(Math.abs(elbow.top - moveBox.top)).toBeLessThanOrEqual(1);
  expect(elbow.left).toBeGreaterThanOrEqual(icon.left - 1);
  expect(elbow.left).toBeLessThan(from.left);
  expect(elbow.height).toBeGreaterThan(0);
  const field = await box(move.locator('.edits-queue-move__field'));
  expect(field.right).toBeLessThanOrEqual(390);
  // The field is the row's tallest item, so both tops are one edge; the browser places the two boxes on its
  // 1/64 px layout grid separately and they may differ by a few of those steps. Half a pixel is not a visible lift.
  expect(field.top).toBeGreaterThanOrEqual(moveBox.top - 0.5);
});

// A folder row's Move to box: the whole path where it is known; else empty, with no Approve to press and why.
for (const viewport of [{ width: 1440, height: 900 }, { width: 390, height: 844, phone: true }]) {
  test(`a folder row shows its whole target path; one without a folder cannot be approved and says why (${viewport.width} px)`, async ({ page }) => {
    await mount(page, viewport);
    await page.addScriptTag({ path: path.join(root, 'music_app/static/js/path-input.js') });
    await page.evaluate(() => {
      window.AlbumHavenCapabilities = { allows: (action) => ['library.metadata_matches.review', 'library.files.move'].includes(action) };
      const base = { section: 'review', artist_name: 'Fixture Avenue', field: 'folder', state: 'pending', mode: 'review',
        move_parent: null, move_folder: null, release_mbid: '00000000-0000-4000-8000-0000000000c3' };
      const rows = [
        { ...base, album_key: 'ember season', album_title: 'Ember Season', folder_name: '2018 - Fixture Avenue - Ember Season',
          kind: 'album_folder', disc_number: 0, track_number: 0, current_value: 'Ember Season (bonus tracks)',
          proposed_value: 'Ember Season', local_track_id: 7, move_home: 'X:/Fixture Library/Fixture Avenue/Ember Season' },
        { ...base, album_key: 'quiet harbor', album_title: 'Quiet Harbor', folder_name: '2020 - Fixture Avenue - Quiet Harbor',
          kind: 'release_folder', disc_number: 1, track_number: 3, current_value: 'shared', proposed_value: '1:3',
          track_title: 'Lantern Song', local_track_id: 9 },
      ].map((row) => ({ ...row, id: editsQueueRowId(row) }));
      const groups = rows.map((row) => ({ kind: row.kind, albums: 1, rows: 1 }));
      Object.assign(editsQueue, { settings: { auto_submit_bulks: false, next_run_at: null }, writeCount: 0, selected: new Set(),
        sections: { review: groups }, kinds: groups.map((group) => ({ ...group, sections: ['review'] })),
        pages: Object.fromEntries(rows.map((row) => [`review:${row.kind}`, { rows: [row], nextAfter: null }])) });
      renderUtilityEditsQueue();
    });
    const detail = page.locator('#utility-problematic-detail');
    const rowOf = (title) => detail.locator('[data-edits-queue-row]').filter({ hasText: title });
    const boxes = detail.locator('[data-edits-queue-move] input');

    await expect(boxes).toHaveCount(2);
    await expect(detail.getByRole('textbox', { name: 'Folder to move the files to' })).toHaveValue('X:/Fixture Library/Fixture Avenue/Ember Season');
    await expect(detail.getByRole('textbox', { name: 'Folder for the album' })).toHaveValue('');
    await expect(rowOf('Ember Season').getByRole('button', { name: 'Approve' })).toBeEnabled();
    await expect(rowOf('Ember Season')).not.toContainText('Choose a folder first');
    await expect(rowOf('Quiet Harbor').getByRole('button', { name: 'Approve' })).toBeDisabled();
    // The table keeps its other layout's change cell hidden: the reason is on screen once.
    const reasonShown = rowOf('Quiet Harbor').getByText('Choose a folder first').filter({ visible: true });
    await expect(reasonShown).toHaveCount(1);
    // The reason stays inside its row and the screen.
    const [row, reason] = await Promise.all([rowOf('Quiet Harbor'), reasonShown]
      .map((part) => part.evaluate((node) => node.getBoundingClientRect().toJSON())));
    expect(reason.top).toBeGreaterThanOrEqual(row.top);
    expect(reason.bottom).toBeLessThanOrEqual(row.bottom + 0.5);
    expect(reason.right).toBeLessThanOrEqual(viewport.width);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);
  });
}

// At 390 px every table of the queue fits the screen, and every row's actions are inside it.
const insideScreen = async (page, scope) => {
  expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth), 'no sideways page scroll').toBeLessThanOrEqual(0);
  const tables = await scope.locator('.compact-data-table').evaluateAll((nodes) => nodes.map((node) => node.scrollWidth - node.clientWidth));
  expect(tables.length).toBeGreaterThan(0);
  for (const extra of tables) expect(extra, 'no sideways table scroll').toBeLessThanOrEqual(0);
  const buttons = await scope.locator('[data-edits-queue-row] [data-cdt-column="actions"] button').evaluateAll((nodes) => nodes
    .map((node) => node.getBoundingClientRect().toJSON()));
  expect(buttons.length).toBeGreaterThan(0);
  for (const target of buttons) {
    expect(target.left).toBeGreaterThanOrEqual(0);
    expect(target.right).toBeLessThanOrEqual(390);
    expect(Math.round(target.height), 'the small size, as the Undone badge').toBe(26);
  }
};

test('R4: at 390 px every Edits Queue table fits the screen, with every row\'s actions inside it', async ({ page }) => {
  await mount(page, { width: 390, height: 844, phone: true });
  await showQueue(page);
  const detail = page.locator('#utility-problematic-detail');
  await insideScreen(page, detail);
  // The header's buttons too.
  for (const name of [/^Approve all$/, /^Undo all$/, /^Clear applied$/]) {
    const target = await detail.locator('[data-edits-queue-top]').getByRole('button', { name }).boundingBox();
    expect(target.x + target.width).toBeLessThanOrEqual(390);
    expect(Math.round(target.height), 'the small size, as the Undone badge').toBe(26);
  }
});

test('R4: at 390 px albums in one file fit the screen, Couldn\'t write CUE keeps a gap from its pill, and Split and Undo stay inside', async ({ page }) => {
  await mount(page, { width: 390, height: 844, phone: true });
  await page.evaluate(() => {
    window.AlbumHavenCapabilities = { allows: (action) => ['library.metadata_matches.review', 'library.files.move',
      'library.files.edit_tags'].includes(action) };
    const make = (album, artist, field, kind, state, extra = {}) => {
      const row = { section: 'review', album_key: album.toLowerCase(), album_title: album, artist_name: artist, field,
        disc_number: 0, track_number: 0, current_value: 'One file', proposed_value: '12', kind, state,
        release_mbid: '00000000-0000-4000-8000-0000000000c4', ...extra };
      return { ...row, id: editsQueueRowId(row) };
    };
    const split = [make('Fixture Tidewater Hours', 'Fixture Kite', 'split', 'one_file_split', 'pending')];
    const cue = [make('Fixture Northbound Static', 'The Fixture Engines', 'cue', 'one_file_cue', 'pending'),
      make('Fixture Salt and Cedar', 'Fixture Halloway', 'cue', 'one_file_cue', 'approved', { reason: 'The CUE sheet could not be written.' })];
    Object.assign(editsQueue, { settings: { auto_submit_bulks: false, next_run_at: null }, writeCount: 1, selected: new Set(),
      sections: { review: [{ kind: 'one_file_split', albums: 1, rows: 1 }, { kind: 'one_file_cue', albums: 2, rows: 2 }] },
      kinds: [{ kind: 'one_file_split', albums: 1, rows: 1, sections: ['review'] }, { kind: 'one_file_cue', albums: 2, rows: 2, sections: ['review'] }],
      pages: { 'review:one_file_split': { rows: split, nextAfter: null }, 'review:one_file_cue': { rows: cue, nextAfter: null } } });
    renderUtilityEditsQueue();
  });
  const detail = page.locator('#utility-problematic-detail');
  await insideScreen(page, detail);
  const failed = queueRow(detail, /Fixture Salt and Cedar/).first();
  const box = (locator) => locator.evaluate((node) => node.getBoundingClientRect().toJSON());
  const [pill, badge] = await Promise.all([failed.locator('[data-cdt-column="summary"] .alert-label'),
    failed.locator('[data-cdt-column="summary"] .ui-status-badge')].map(box));
  const apart = badge.top >= pill.bottom ? badge.top - pill.bottom : badge.left - pill.right;
  expect(apart, 'a gap between the pill and the badge').toBeGreaterThanOrEqual(4);
  for (const name of ['Split', 'Undo']) await expect(failed.getByRole('button', { name, exact: true })).toBeInViewport();
});

// A finished split and conversion stay listed with what became of the old file: the sentence comes from the server.
const OLD_FILES = {
  split: '“Fixture Tidewater Hours.mp3” could not be moved to the Recycle Bin: there is not enough room in it. The old file stays in its folder.',
  convert: '“Fixture Low Tide.ape” was moved to the Recycle Bin.' };
for (const [name, viewport] of [['a phone (390 px)', { width: 390, height: 844, phone: true }],
  ['desktop', { width: 1440, height: 900 }]]) {
  test(`on ${name} a finished split and conversion say what became of the old file, with no Undo`, async ({ page }) => {
    await mount(page, viewport);
    await page.evaluate((said) => {
      window.AlbumHavenCapabilities = { allows: () => true };
      window.finishedPosts = [];
      window.fetch = (url, options = {}) => {
        window.finishedPosts.push([url, options.method]);
        return Promise.resolve({ ok: true, status: 200, json: async () => ({}) });
      };
      const make = (album, field, kind, count, extra) => {
        const row = { section: 'applied', album_key: album.toLowerCase(), album_title: album, artist_name: 'Fixture Kite', field,
          disc_number: 0, track_number: 0, current_value: 'APE', proposed_value: count, kind, state: 'finished',
          release_mbid: '00000000-0000-4000-8000-0000000000c6', ...extra };
        return { ...row, id: editsQueueRowId(row) };
      };
      const split = [make('Fixture Tidewater Hours', 'split', 'one_file_split', '12', { old_file: said.split })];
      // Suggested again after its old file was restored: a row of its own beside the finished one.
      const convert = [make('Fixture Low Tide', 'convert', 'files_convert', '1', { old_file: said.convert, made: 'mp3' })];
      const again = { ...convert[0], section: 'review', state: 'pending', old_file: null, made: null };
      const kinds = [{ kind: 'one_file_split', albums: 1, rows: 1 }, { kind: 'files_convert', albums: 1, rows: 1 }];
      Object.assign(editsQueue, { settings: { auto_submit_bulks: false, next_run_at: null, rare_lossless_format: 'flac' },
        writeCount: 0, selected: new Set(), sections: { review: [kinds[1]], applied: kinds },
        kinds: [{ ...kinds[0], sections: ['applied'] }, { ...kinds[1], sections: ['review', 'applied'] }],
        pages: { 'applied:one_file_split': { rows: split, nextAfter: null }, 'applied:files_convert': { rows: convert, nextAfter: null },
          'review:files_convert': { rows: [{ ...again, id: editsQueueRowId(again) }], nextAfter: null } } });
      renderUtilityEditsQueue();
    }, OLD_FILES);
    const detail = page.locator('#utility-problematic-detail');
    if (viewport.phone) await insideScreen(page, detail);
    for (const [album, change, said] of [[/Fixture Tidewater Hours/, /One file\s*→\s*12 files/, OLD_FILES.split],
      [/Fixture Low Tide.*MP3/s, /1 file\s*→\s*MP3/, OLD_FILES.convert]]) {
      const row = queueRow(detail, album).first();
      await expect(row).toContainText(change);
      await expect(row.getByText('Applied', { exact: true })).toBeVisible();
      await expect(row.getByRole('button', { name: /^(Undo|Split|Convert|Approve)$/ })).toHaveCount(0);
      const line = detail.getByText(said, { exact: true });
      await expect(line).toBeInViewport({ ratio: 1 });
      await expect(line.locator('xpath=..').getByText('Old file', { exact: true })).toBeVisible();
      const [above, below] = await Promise.all([row, line].map((item) => item.boundingBox()));
      expect(below.y, 'the line stands under its row').toBeGreaterThanOrEqual(above.y + above.height - 1);
    }
    // The change suggested again keeps its own button and the library's format.
    const waiting = queueRow(detail, /Fixture Low Tide.*FLAC/s).first();
    await expect(waiting.getByRole('button', { name: 'Convert', exact: true })).toBeVisible();

    // Selected alone, a finished change is decided by nothing, and never stands for the whole page.
    await page.evaluate(() => {
      const [row] = editsQueue.pages['applied:one_file_split'].rows;
      editsQueue.selected = new Set([row.id]);
      return decideEditsQueueTop('undo');
    });
    expect(await page.evaluate(() => window.finishedPosts)).toEqual([]);
  });
}

// An album whose songs are separate files in a rare lossless format: its row and its Convert dialog, the shared
// form dialog (partials/app-form-modal.html) holding the shared compact table.
const CONVERT_FILES = [['01 - Low Water at the Northern Breakwater (Early Version)', 185],
  ['02 - Slack', 62], ['03 - Spring Tide Over the Salt Flats, Parts One and Two', 240]];
for (const [name, viewport] of [['a phone (390 px)', { width: 390, height: 844, phone: true }],
  ['desktop', { width: 1440, height: 900 }]]) {
  test(`2b: on ${name} a rare lossless album's conversion row and its Convert dialog fit the screen and approve with the dialog's format`, async ({ page }) => {
    await mount(page, viewport);
    await page.evaluate((markup) => document.body.insertAdjacentHTML('beforeend', markup),
      read('music_app/templates/partials/app-form-modal.html').replace(/{%[^]*?%}|{{[^]*?}}/g, ''));
    await page.addScriptTag({ path: path.join(root, 'music_app/static/js/runtime/browser-dialog-helpers.js') });
    await page.evaluate((files) => {
      window.AlbumHavenCapabilities = { allows: (action) => ['library.metadata_matches.review', 'library.files.move']
        .includes(action) };
      const kinds = [{ kind: 'files_convert', albums: 1, rows: 1 }];
      window.convertPosts = [];
      const reply = (body) => Promise.resolve({ ok: true, status: 200, json: async () => body });
      window.fetch = (url, options = {}) => {
        if (String(url).includes('/convert-plan')) {
          return reply({ formats: 'WavPack', format: 'flac', dsd: false, files: files.map(([title, seconds]) => (
            { name: `${title}.wv`, new_name: `${title}.flac`, length_seconds: seconds })) });
        }
        if (options.method === 'POST') { window.convertPosts.push(JSON.parse(options.body)); return reply({ decided: 1 }); }
        return reply({ section: 'all', sections: { review: { kinds, pages: {} }, applied: { kinds: [], pages: {} } },
          write_count: 1, settings: { auto_submit_bulks: false, next_run_at: null, rare_lossless_format: 'flac' } });
      };
      const row = { section: 'review', album_key: 'fixture tide tables', album_title: 'Fixture Tide Tables',
        artist_name: 'The Fixture Breakwater Ensemble', field: 'convert', disc_number: 0, track_number: 0,
        current_value: 'WavPack', proposed_value: '3', kind: 'files_convert', state: 'pending',
        release_mbid: '00000000-0000-4000-8000-0000000000c5' };
      Object.assign(editsQueue, { settings: { auto_submit_bulks: false, next_run_at: null, rare_lossless_format: 'flac' },
        writeCount: 0, selected: new Set(), sections: { review: kinds },
        kinds: [{ ...kinds[0], sections: ['review'] }],
        pages: { 'review:files_convert': { rows: [{ ...row, id: editsQueueRowId(row) }], nextAfter: null } } });
      renderUtilityEditsQueue();
    }, CONVERT_FILES);
    const detail = page.locator('#utility-problematic-detail');
    await expect(detail.getByText('Album in a rare lossless format: conversion suggested')).toBeVisible();
    const row = queueRow(detail, /Fixture Tide Tables/).first();
    await expect(row.locator('[data-cdt-column="summary"] .alert-label-change')).toHaveText(/3 files\s*→\s*FLAC/);
    if (viewport.phone) await insideScreen(page, detail);
    const convert = row.getByRole('button', { name: 'Convert', exact: true });
    await expect(convert).toBeInViewport();
    // No Approve all: a conversion is approved only from its dialog.
    await expect(detail.locator('[data-edits-queue-top]').getByRole('button', { name: /^Approve all$/ })).toHaveCount(0);
    await expect(detail.locator('[data-edits-queue-top]').getByRole('button', { name: /^Undo all$/ })).toBeVisible();

    await convert.click();
    const dialog = page.locator('#app-form-modal');
    await expect(dialog).toBeVisible();
    await expect(dialog.getByText('Convert 3 files to FLAC?')).toBeVisible();
    await expect(dialog.getByText('3 WavPack files are converted to FLAC files, without quality loss. '
      + 'Each new file keeps its track\'s tags and cover. '
      + 'Each original file is removed only after every new file is written and checked.')).toBeVisible();
    const table = dialog.locator('#edits-queue-convert-files');
    await expect(table.getByRole('row').filter({ hasText: '.wv' })).toHaveCount(3);
    for (const [title] of CONVERT_FILES) {
      await expect(table.getByText(`${title}.wv`, { exact: true })).toBeVisible();
      await expect(table.getByText(`${title}.flac`, { exact: true })).toBeVisible();
    }
    // Nothing scrolls sideways or leaves the screen: long names wrap inside the dialog.
    expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);
    expect(await table.evaluate((node) => node.scrollWidth - node.clientWidth), 'no sideways table scroll').toBeLessThanOrEqual(0);
    const cells = await table.locator('[data-cdt-column]').evaluateAll((nodes) => nodes
      .map((node) => node.getBoundingClientRect().toJSON()).filter((box) => box.width > 0));
    expect(cells.length).toBeGreaterThan(0);
    for (const cell of cells) {
      expect(cell.left).toBeGreaterThanOrEqual(0);
      expect(cell.right).toBeLessThanOrEqual(viewport.width);
    }
    const cancel = dialog.getByRole('button', { name: 'Cancel', exact: true });
    const approve = dialog.getByRole('button', { name: 'Approve', exact: true });
    for (const button of [cancel, approve]) await expect(button).toBeInViewport();

    await cancel.click();
    await expect(dialog).toBeHidden();
    expect(await page.evaluate(() => window.convertPosts.length), 'Cancel decides nothing').toBe(0);

    await convert.click();
    await expect(dialog).toBeVisible();
    await approve.click();
    await expect(dialog).toBeHidden();
    await expect.poll(() => page.evaluate(() => window.convertPosts)).toEqual([{ section: 'review', split_format: 'flac',
      rows: [{ album_key: 'fixture tide tables', field: 'convert', disc_number: 0, track_number: 0,
        current_value: 'WavPack', proposed_value: '3' }] }]);
  });
}

test('R4: on a phone Write to files and Auto submit sit flush to their sides right under the header, and a wrapped change keeps clear of its neighbours', async ({ page }) => {
  await mount(page, { width: 390, height: 844, phone: true });
  await showQueue(page);
  const detail = page.locator('#utility-problematic-detail');
  const box = (locator) => locator.evaluate((node) => node.getBoundingClientRect().toJSON());
  // Write to files at the left edge, the Auto submit switch at the right, on one line below the top pair.
  const [controls, write, auto, top, view] = await Promise.all([detail.locator('.edits-queue-controls'),
    detail.getByRole('button', { name: /^Write to files/ }), detail.locator('#edits-queue-auto-submit'),
    detail.getByRole('button', { name: 'Approve all' }), detail.locator('.edits-queue-controls .ui-text-switch')].map(box));
  const search = await box(detail.getByRole('searchbox', { name: 'Search changes' }));
  expect(Math.abs(write.left - controls.left), 'Write to files flush left').toBeLessThanOrEqual(1);
  expect(Math.abs(controls.right - auto.right), 'Auto submit flush right').toBeLessThanOrEqual(1);
  expect(await detail.locator('#edits-queue-auto-submit').evaluate((node) => {
    const range = document.createRange();
    range.selectNodeContents(node.querySelector('span:not([class])'));
    return new Set([...range.getClientRects()].map((rect) => Math.round(rect.top))).size;
  }), 'its text on one line').toBe(1);
  expect(Math.abs((write.top + write.bottom) / 2 - (auto.top + auto.bottom) / 2)).toBeLessThanOrEqual(1);
  expect(write.top).toBeGreaterThanOrEqual(top.bottom);
  // No dead space above the controls: no margin over the queue on a phone, and the first line (the search box with the
  // View switch beside it; the top pair on the line under them) sits within the controls' own padding.
  await expect(detail.locator('.edits-queue-body')).toHaveCSS('margin-top', '0px');
  expect(search.top - controls.top, 'little space above the search box').toBeLessThanOrEqual(16);
  expect(Math.abs((view.top + view.bottom) / 2 - (search.top + search.bottom) / 2), 'the view beside the search box').toBeLessThanOrEqual(1);
  expect(view.left).toBeGreaterThanOrEqual(search.right);
  expect(top.top, 'the top pair under the search box').toBeGreaterThanOrEqual(search.bottom);

  // A change label wrapped to a second line stays under its row's first line, which ends with the source badge, and
  // clear of the buttons beside it.
  const harbour = queueRow(detail, /Distant Harbour \(Remastered\)/).first();
  const [label, source, actions] = await Promise.all([harbour.locator('[data-cdt-column="summary"] .alert-label-change'),
    harbour.locator('[data-cdt-column="summary"] .ui-external-link').first(), harbour.locator('[data-cdt-column="actions"] button').first()].map(box));
  expect(label.top - source.bottom, 'the change below the source badge').toBeGreaterThanOrEqual(0);
  const lines = await harbour.locator('[data-cdt-column="summary"] > *').evaluateAll((nodes) => nodes.map((node) => {
    const range = document.createRange();
    range.selectNodeContents(node);
    return Math.max(...[...range.getClientRects()].map((rect) => rect.right));
  }));
  for (const right of lines) expect(actions.left - right, 'room before the buttons').toBeGreaterThanOrEqual(12);
});

// The Grouped/Flat, selection, bulk and Write line stays at the top of the Edits Queue while a
// long list scrolls, on desktop and phone; no row hides under it.
for (const phone of [false, true]) {
  test(`R5: the Edits Queue controls stay at the top of a long list${phone ? ' on a phone' : ''}`, async ({ page }) => {
    await mount(page, phone ? { width: 390, height: 844, phone: true } : { width: 1440, height: 900 });
    await page.evaluate(() => {
      const rows = Array.from({ length: 80 }, (_, index) => {
        const row = { album_key: `album ${index}`, album_title: `Album ${index}`, artist_name: 'Glass Orchard', field: 'title',
          disc_number: 1, track_number: 1, track_title: `song ${index}`, current_value: `song ${index}`,
          proposed_value: `Song ${index}`, kind: 'case', state: 'applied', section: 'applied' };
        return { ...row, id: editsQueueRowId(row) };
      });
      Object.assign(editsQueue, { selected: new Set(),
        settings: { auto_submit_bulks: false, next_run_at: null }, writeCount: 80,
        sections: { review: [], applied: [{ kind: 'case', albums: 80, rows: 80 }] },
        kinds: [{ kind: 'case', albums: 80, rows: 80, sections: ['applied'] }], pages: { 'applied:case': { rows, nextAfter: null } } });
      renderUtilityEditsQueue();
    });
    const detail = page.locator('#utility-problematic-detail');
    const controls = detail.locator('.edits-queue-controls');
    const scrollToEnd = () => controls.evaluate((node) => {
      let parent = node.parentElement;
      while (!/(auto|scroll)/.test(getComputedStyle(parent).overflowY)) parent = parent.parentElement;
      parent.scrollTop = parent.scrollHeight;
      return { scrolled: parent.scrollTop, top: parent.getBoundingClientRect().top };
    });
    const pinned = async () => {
      const { scrolled, top } = await scrollToEnd();
      expect(scrolled).toBeGreaterThan(0);
      // The list mounts the rows of the new range on its next frame: measure once the last row is mounted.
      await expect(detail.locator('[data-edits-queue-row]').filter({ hasText: 'Album 79' })).toHaveCount(1);
      const bar = await controls.boundingBox();
      expect(Math.abs(bar.y - top), 'the controls sit at the top of the scroll area').toBeLessThanOrEqual(1);
      // The first row below them is not under them: the point just below the bar is that row's.
      expect(await controls.evaluate((node) => {
        const bottom = node.getBoundingClientRect().bottom;
        const row = [...document.querySelectorAll('[data-edits-queue-row]')].find((item) => item.getBoundingClientRect().bottom > bottom + 4);
        const probe = document.elementFromPoint(row.getBoundingClientRect().left + 8, Math.max(row.getBoundingClientRect().top, bottom) + 2);
        return Boolean(probe && row.contains(probe));
      })).toBe(true);
    };
    await pinned();
    // While pinned the controls still answer.
    for (const name of ['Flat', 'Grouped']) {
      await controls.getByRole('button', { name, exact: true }).click();
      await expect(controls.getByRole('button', { name, exact: true })).toHaveAttribute('aria-pressed', 'true');
    }
    await pinned();
    // A row's control reached by keyboard from below scrolls into view below the bar, not under it.
    const target = detail.locator('[data-edits-queue-row-action]').nth(10);
    await target.focus();
    // The row that holds the focus: rows mount above it as the list scrolls, so it is no longer the eleventh.
    const [focused, bar] = await Promise.all([detail.locator('[data-edits-queue-row-action]:focus').boundingBox(), controls.boundingBox()]);
    expect(focused.y).toBeGreaterThanOrEqual(bar.y + bar.height);
  });
}

// A long queue mounts only the rows near the screen, each kind in the shared virtualized list. A kind's next page
// arrives into that kind alone: the rows on screen keep their place, and the rows it adds are filled in.
for (const phone of [false, true]) {
  test(`R27: long kinds mount only rows near the screen and keep their place as pages arrive${phone ? ' on a phone' : ''}`, async ({ page }) => {
    await mount(page, phone ? { width: 390, height: 844, phone: true } : { width: 1440, height: 900 });
    await page.evaluate((onPhone) => {
      const modal = document.getElementById('utility-modal');
      if (onPhone) {
        const outlet = Object.assign(document.createElement('div'), { className: 'mobile-page-outlet' });
        outlet.style.height = '780px';
        modal.before(outlet);
        outlet.append(modal);
        window.usesMobilePageLayout = () => true;
      } else {
        document.querySelector('.utility-modal-dialog').style.height = '800px';
        document.querySelector('.utility-modal-body').style.height = '100%';
      }
      const album = (kind, index) => ({ album_key: `${kind} ${index}`, album_title: `${kind} album ${index}`,
        artist_name: 'Glass Orchard', rows: [{ field: 'title', disc_number: 1, track_number: 1, track_title: `song ${index}`,
          current_value: `song ${index}`, proposed_value: `Song ${index}`, kind, state: 'applied' }] });
      const first = (kind) => ({ albums: Array.from({ length: 50 }, (_, index) => album(kind, index)), next_after: '["x","49"]' });
      const kinds = ['case', 'accents', 'spacing'];
      window.pageReads = [];
      window.fetch = async (url) => {
        const kind = url.match(/edits\/(\w+)\?/)?.[1];
        if (kind) window.pageReads.push(url);
        const offset = 50 * (window.pageReads.filter((read) => read.includes(`/${kind}?`)).length - (url.includes('after=') ? 0 : 1));
        const collapsed = decodeURIComponent(url.match(/collapsed=([^&]*)/)?.[1] || '').split(',');
        // Each kind holds the 900 albums its count says, so its pages end.
        const body = kind ? { albums: Array.from({ length: 50 }, (_, index) => album(kind, offset + index)),
          next_after: offset + 50 < 900 ? '["x","y"]' : null }
          : { write_count: 0, settings: {}, sections: { review: { kinds: [], pages: {} }, applied: {
            kinds: kinds.map((name) => ({ kind: name, albums: 900, rows: 900 })),
            pages: Object.fromEntries(kinds.filter((name) => !collapsed.includes(name)).map((name) => [name, first(name)])) } } };
        return { ok: true, status: 200, json: async () => body };
      };
      // Spacing was collapsed before: its rows wait until it opens.
      Object.assign(editsQueue, { selected: new Set(), collapsed: new Set(['spacing']) });
    }, phone);
    await page.evaluate(() => loadUtilityEditsQueue(true));
    const detail = page.locator('#utility-problematic-detail');
    const mounted = () => detail.locator('[data-edits-queue-row]').count();
    const scroller = () => detail.locator('.edits-queue-controls').evaluateHandle((node) => {
      let parent = node.parentElement;
      while (!/(auto|scroll)/.test(getComputedStyle(parent).overflowY)) parent = parent.parentElement;
      return parent;
    });

    // The list's spacers hold each unmounted row's place at the mounted rows' height: that of a row after a row
    // (the first mounted row has no rule above it, so it is 1 px shorter than every row an unmounted one stands for).
    const strideOf = (kind) => page.evaluate((name) => {
      const body = document.querySelector(`#edits-queue-${name} .compact-data-table-body`);
      const rows = [...body.querySelectorAll('[data-edits-queue-row]')];
      const after = body.querySelector('[data-problematic-virtual-spacer="after"]').getBoundingClientRect().height;
      const count = editsQueue.pages[`applied:${name}`].rows.length - Number(body.dataset.problematicVirtualEnd);
      return { stride: rows[1].getBoundingClientRect().height, spacer: after / count };
    }, kind);
    const { stride, spacer } = await strideOf('case');
    expect(Math.abs(spacer - stride)).toBeLessThan(0.5);
    // At most a screen and its overscan per kind, however many rows each holds. The bound follows the rows' measured
    // height (rows were made shorter, so a screen holds more of them): each open kind's list (case and accents;
    // spacing is collapsed) mounts the rows a window holds and the shared list's overscan of 6 on each side. What it
    // stands for is checked at the end: the same bound holds once the kind has read many more rows.
    const nearScreen = 2 * (Math.ceil(await page.evaluate(() => window.innerHeight) / stride) + 2 * 6);
    const readRows = () => page.evaluate(() => editsQueue.pages['applied:case'].rows.length);
    const readFirst = await readRows();
    expect(await mounted(), 'only the rows near the screen').toBeLessThanOrEqual(nearScreen);
    const reads = await page.evaluate(() => window.pageReads);
    expect(reads.filter((url) => !url.includes('/case?')), 'the kinds below the screen or collapsed read nothing yet').toEqual([]);
    expect(reads.length, 'the kind on screen reads a few screens ahead, not to its end').toBeLessThanOrEqual(3);

    // Scroll into the first kind: the row at the top of the screen stays there while its next pages arrive.
    const handle = await scroller();
    const scrolled = await handle.evaluate((node, by) => { node.scrollTop += by; return node.scrollTop; }, stride * 60);
    await expect.poll(() => page.evaluate(() => window.pageReads.length)).toBeGreaterThan(reads.length);
    const top = await handle.evaluate((node) => node.getBoundingClientRect().top + 120);
    const anchor = await page.evaluate((y) => {
      const row = [...document.querySelectorAll('[data-edits-queue-row]')].find((item) => item.getBoundingClientRect().bottom > y);
      return { id: row.getAttribute('data-edits-queue-row'), y: row.getBoundingClientRect().top };
    }, top);
    await page.evaluate(() => loadEditsQueueKindMore('case'));
    await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    const after = await page.evaluate((id) => document.querySelector(`[data-edits-queue-row="${CSS.escape(id)}"]`)?.getBoundingClientRect().top, anchor.id);
    expect(after).toBeCloseTo(anchor.y, 0);

    // Scrolling to the first kind's end mounts its last rows, filled in; the rows mounted stay bounded.
    // Rows mounting as pages arrive never move the scroll, so a page read once does not lead to the next.
    await page.waitForTimeout(300);
    expect(await handle.evaluate((node) => node.scrollTop)).toBe(scrolled);
    const settled = await page.evaluate(() => window.pageReads.length);
    await handle.evaluate((node) => {
      const table = document.getElementById('edits-queue-case');
      node.scrollTop += table.getBoundingClientRect().bottom - node.getBoundingClientRect().bottom;
    });
    await page.waitForTimeout(300);
    expect(await page.evaluate(() => window.pageReads.length) - settled, 'the end reads its next pages, a few').toBeLessThanOrEqual(4);
    await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    const shown = page.locator('#edits-queue-case [data-edits-queue-row]').last();
    await expect(shown).toContainText(/case album \d+.*Song \d+/s);
    expect(await readRows(), 'the kind now holds many more rows than it first read').toBeGreaterThanOrEqual(2 * readFirst);
    expect(await mounted(), 'and still mounts only the rows near the screen').toBeLessThanOrEqual(nearScreen);

    // The collapsed kind, opened, reads its first page once and mounts its rows at their own height.
    const spacing = page.locator('[data-edits-queue-kind-group="spacing"] > summary');
    await spacing.scrollIntoViewIfNeeded();
    await spacing.click();
    await expect(page.locator('#edits-queue-spacing [data-edits-queue-row]').first()).toContainText(/spacing album 0.*Song 0/s);
    // Its first page is read once; a phone's short screens may read a page ahead, as the kind on screen does.
    const spacingReads = (await page.evaluate(() => window.pageReads)).filter((url) => url.includes('/spacing?'));
    expect(spacingReads.filter((url) => !url.includes('after=')))
      .toEqual(['/api/musicbrainz/corrections/edits/spacing?section=applied&limit=50']);
    expect(spacingReads.length, 'a page or two ahead, not to its end').toBeLessThanOrEqual(3);
    const opened = await strideOf('spacing');
    expect(Math.abs(opened.spacer - opened.stride)).toBeLessThan(0.5);

    // Back in the first kind, closing and opening the kind below never moves the row at the top of the screen.
    await handle.evaluate((node, by) => { node.scrollTop = by; }, scrolled);
    await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    const place = await page.evaluate((y) => {
      const row = [...document.querySelectorAll('[data-edits-queue-row]')].find((item) => item.getBoundingClientRect().bottom > y);
      return { id: row.getAttribute('data-edits-queue-row'), y: row.getBoundingClientRect().top };
    }, top);
    for (const step of ['closed', 'opened']) {
      await spacing.evaluate((node) => node.click());
      await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      const now = await page.evaluate((id) => document.querySelector(`[data-edits-queue-row="${CSS.escape(id)}"]`)?.getBoundingClientRect().top, place.id);
      expect(now, `the kind below ${step}, the row stays`).toBeCloseTo(place.y, 0);
    }
  });
}

// A release found by sound is saved in the background: its row leaves the open queue by itself.
for (const { name, viewport } of [{ name: 'a desktop', viewport: { width: 1440, height: 900 } },
  { name: 'a phone', viewport: { width: 390, height: 844, phone: true } }]) {
  test(`EQ-SOUND: on ${name} a saved release leaves the open queue by itself: an open dialog, the loaded pages, the selection and what is on screen stay`, async ({ page }) => {
    await mount(page, viewport);
    await page.evaluate((markup) => document.body.insertAdjacentHTML('beforeend', markup),
      read('music_app/templates/partials/app-form-modal.html').replace(/{%[^]*?%}|{{[^]*?}}/g, ''));
    await page.addScriptTag({ path: path.join(root, 'music_app/static/js/runtime/browser-dialog-helpers.js') });
    await page.evaluate((onPhone) => {
      if (onPhone) window.usesMobilePageLayout = () => true;
      else {
        document.querySelector('.utility-modal-dialog').style.height = '800px';
        document.querySelector('.utility-modal-body').style.height = '100%';
      }
      window.AlbumHavenCapabilities = { allows: (action) => ['library.metadata_matches.review', 'library.files.move'].includes(action) };
      const album = (key, row) => ({ album_key: key, album_title: key, artist_name: 'Glass Orchard', track_count: 5, rows: [row] });
      const waiting = { disc_number: 0, track_number: 0, mode: 'review' };
      const sound = (key) => album(key, { ...waiting, field: 'release', current_value: '', state: 'approved', kind: 'sound_release',
        proposed_value: '33333333-3333-4333-8333-333333333333', sound: { title: 'Harbour Glass', agreeing: 4, songs: 5 } });
      const song = (index) => album(`case ${index}`, { field: 'title', disc_number: 1, track_number: 1, track_title: `song ${index}`,
        current_value: `song ${index}`, proposed_value: `Song ${index}`, kind: 'case', mode: 'auto', state: 'applied' });
      const songs = (from) => Array.from({ length: 50 }, (_, index) => song(from + index));
      const convert = album('tide', { ...waiting, field: 'convert', current_value: 'WavPack', proposed_value: '1',
        kind: 'files_convert', state: 'pending' });
      window.sounds = ['sound one', 'sound two', 'sound three'];
      window.pageReads = [];
      window.fetch = async (url) => {
        const address = String(url);
        const collapsed = decodeURIComponent(address.match(/collapsed=([^&]*)/)?.[1] || '').split(',');
        const shown = (pages) => Object.fromEntries(Object.entries(pages).filter(([kind]) => !collapsed.includes(kind)));
        let body;
        if (address.includes('/convert-plan')) {
          body = { formats: 'WavPack', format: 'flac', dsd: false, files: [{ name: 'a.wv', new_name: 'a.flac', length_seconds: 60 }] };
        } else if (address.includes('/edits/case?')) {
          window.pageReads.push(address);
          body = { albums: songs(50), next_after: null };
        } else {
          const count = window.sounds.length;
          body = { write_count: 0, settings: { rare_lossless_format: 'flac' }, sections: {
            review: { kinds: [...(count ? [{ kind: 'sound_release', albums: count, rows: count }] : []), { kind: 'files_convert', albums: 1, rows: 1 }],
              pages: shown({ ...(count ? { sound_release: { albums: window.sounds.map(sound), next_after: null } } : {}),
                files_convert: { albums: [convert], next_after: null } }) },
            applied: { kinds: [{ kind: 'case', albums: 100, rows: 100 }], pages: shown({ case: { albums: songs(0), next_after: '["x","49"]' } }) } } };
        }
        return { ok: true, status: 200, json: async () => body };
      };
      window.save = (key) => {
        window.sounds = window.sounds.filter((other) => other !== key);
        return followEditsQueueSoundReleases(new Map([[key, 'left']]));
      };
      Object.assign(editsQueue, { selected: new Set(), collapsed: new Set() });
    }, Boolean(viewport.phone));
    await page.evaluate(() => loadUtilityEditsQueue(true));
    const soundRows = page.locator('#edits-queue-sound_release [data-edits-queue-row]');
    await expect(soundRows).toHaveCount(3);

    // The one being saved says "Saving" over its row: no cell or button changes its size or place, no other row says
    // it, and nothing is read for it.
    const boxes = () => page.evaluate(() => [...document.querySelectorAll('#utility-problematic-detail [data-edits-queue-row], #utility-problematic-detail [data-edits-queue-row] [role="cell"], #utility-problematic-detail [data-edits-queue-row] button')]
      .map((node) => JSON.stringify(node.getBoundingClientRect())));
    const plain = await boxes();
    const requests = await page.evaluate(() => { window.requests = 0; const read = window.fetch; window.fetch = (...given) => { window.requests += 1; return read(...given); }; });
    await page.evaluate(() => followEditsQueueSoundReleases(new Map([['sound two', 'saving']])));
    const saving = page.locator('[data-edits-queue-row][data-cdt-busy-label]');
    await expect(saving).toHaveCount(1);
    await expect(saving).toContainText('sound two');
    await expect(saving).toHaveAttribute('aria-busy', 'true');
    expect(await saving.evaluate((row) => {
      const over = getComputedStyle(row, '::after');
      // Inside the row's own border: its dividing line to the next row stays in sight.
      return [over.content, over.position, Math.abs(parseFloat(over.width) - row.clientWidth) < 1, Math.abs(parseFloat(over.height) - row.clientHeight) < 1];
    }), 'the word covers its row up to the dividing line').toEqual(['"Saving"', 'absolute', true, true]);
    expect(await boxes()).toEqual(plain);
    // A click on it neither decides nor selects it, and the wheel over it still scrolls the queue.
    const box = await saving.boundingBox();
    await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
    await saving.getByRole('button', { name: 'Undo', exact: true }).click({ force: true });
    // Nor does the keyboard: its buttons are off, and Space on the row neither selects it nor scrolls the list away.
    for (const button of await saving.getByRole('button').all()) await expect(button).toBeDisabled();
    await saving.focus();
    await expect(saving).toBeFocused();
    const places = await boxes();
    await page.keyboard.press('Space');
    await page.keyboard.press('Enter');
    await page.evaluate(() => new Promise((resolve) => setTimeout(resolve, 400)));
    expect(await boxes(), 'the keys moved the list').toEqual(places);
    expect(await page.evaluate(() => [editsQueue.selected.size, window.requests])).toEqual([0, 0]);
    await page.screenshot({ path: test.info().outputPath(`saving-${viewport.width}.png`) });
    // It moves on to the next row, and a row not saved after all is as before.
    await page.evaluate(() => followEditsQueueSoundReleases(new Map([['sound two', 'held'], ['sound three', 'saving']])));
    await expect(saving).toHaveCount(1);
    await expect(saving).toContainText('sound three');
    await page.evaluate(() => followEditsQueueSoundReleases(new Map([['sound three', 'held']])));
    await expect(saving).toHaveCount(0);
    expect(await boxes()).toEqual(plain);
    expect(await page.evaluate(() => window.requests), 'nothing is read for it').toBe(0);

    await page.getByRole('button', { name: 'Convert', exact: true }).click();
    const dialog = page.locator('#app-form-modal');
    await expect(dialog).toBeVisible();
    await page.evaluate(() => window.save('sound one'));
    await expect(soundRows).toHaveCount(2);
    await expect(dialog.getByRole('button', { name: 'Approve', exact: true })).toBeVisible();
    await dialog.getByRole('button', { name: 'Cancel', exact: true }).click();
    await expect(dialog).toBeHidden();

    await page.evaluate(() => loadEditsQueueKindMore('case'));
    await expect.poll(() => page.evaluate(() => editsQueue.pages['applied:case'].rows.length)).toBe(100);
    await page.evaluate(async () => {
      let scroller = document.querySelector('.edits-queue-controls').parentElement;
      while (!/(auto|scroll)/.test(getComputedStyle(scroller).overflowY)) scroller = scroller.parentElement;
      const frames = () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      // The first page's 50 rows and, above them, the headings and the other kinds, up to 13 rows' height.
      scroller.scrollTop = document.querySelector('#edits-queue-case [data-edits-queue-row]').getBoundingClientRect().height * 70;
      await frames();
      editsQueue.selected = new Set([editsQueue.pages['applied:case'].rows[70].id]);
      renderUtilityEditsQueue();
      await frames();
    });
    const seen = () => page.evaluate(() => {
      const row = [...document.querySelectorAll('[data-edits-queue-row]')].find((node) => node.getBoundingClientRect().bottom > editsQueueVisibleTop());
      return { id: row.dataset.editsQueueRow, top: row.getBoundingClientRect().top };
    });
    const before = await seen();
    expect(before.id, 'scrolled into the second loaded page').toMatch(/case [5-9]\d/);
    const reads = await page.evaluate(() => window.pageReads.length);
    for (const saved of ['sound two', 'sound three']) {
      const strayed = await rowStrayed(page, before, () => page.evaluate((key) => window.save(key), saved));
      expect(strayed, `${saved} left: the first row on screen never moves`).toBeLessThanOrEqual(1);
    }
    await expect(page.locator('[data-edits-queue-kind-group="sound_release"]')).toHaveCount(0);
    expect((await seen()).id).toBe(before.id);
    expect(await page.evaluate(() => [editsQueue.pages['applied:case'].rows.length, editsQueue.selected.size, window.pageReads.length]))
      .toEqual([100, 1, reads]);
  });

  test(`EQ-SOUND: on ${name} the last kind closed at the page's end stays where it is when a release above it is saved`, async ({ page }) => {
    await mount(page, viewport);
    await page.evaluate((onPhone) => {
      if (onPhone) window.usesMobilePageLayout = () => true;
      else {
        document.querySelector('.utility-modal-dialog').style.height = '800px';
        document.querySelector('.utility-modal-body').style.height = '100%';
      }
      const row = (section, key, kind, field, proposed) => {
        const listed = { section, album_key: key, album_title: key, artist_name: 'Glass Orchard', track_count: 5, field, kind,
          disc_number: 0, track_number: 0, current_value: key, proposed_value: proposed, state: section === 'review' ? 'pending' : 'applied',
          sound: { title: 'Harbour Glass', agreeing: 4, songs: 5 } };
        return { ...listed, id: editsQueueRowId(listed) };
      };
      const many = (kind) => Array.from({ length: 30 }, (_, index) => row('applied', `${kind} ${index}`, kind, 'album', `Album ${index}`));
      const review = [{ kind: 'sound_release', albums: 1, rows: 1 }];
      const applied = [{ kind: 'accents', albums: 30, rows: 30 }, { kind: 'case', albums: 30, rows: 30 }];
      window.fetch = async () => ({ ok: true, status: 200, json: async () => ({ write_count: 0, settings: {},
        sections: { review: { kinds: [], pages: {} }, applied: { kinds: applied, pages: {} } } }) });
      Object.assign(editsQueue, { settings: {}, writeCount: 0, selected: new Set(), collapsed: new Set(),
        sections: { review, applied }, kinds: [...review, ...applied].map((group) => ({ ...group, sections: [group === review[0] ? 'review' : 'applied'] })),
        pages: { 'review:sound_release': { rows: [row('review', 'sound one', 'sound_release', 'release', '33333333-3333-4333-8333-333333333333')], nextAfter: null },
          'applied:accents': { rows: many('accents'), nextAfter: null }, 'applied:case': { rows: many('case'), nextAfter: null } } });
      renderUtilityEditsQueue();
    }, Boolean(viewport.phone));
    const frames = () => page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    const heading = page.locator('[data-edits-queue-kind-group="case"] > summary');
    // The last kind's heading near the top of the screen: closed, the page is too short to keep it there by itself.
    await heading.evaluate((node) => {
      let scroller = node.parentElement;
      while (!/(auto|scroll)/.test(getComputedStyle(scroller).overflowY)) scroller = scroller.parentElement;
      scroller.scrollTop += node.getBoundingClientRect().top - editsQueueVisibleTop() - 120;
    });
    await frames();
    await heading.evaluate((node) => node.click());
    await frames();
    const place = () => heading.evaluate((node) => node.getBoundingClientRect().top);
    const before = await place();
    await page.evaluate(() => followEditsQueueSoundReleases(new Map([['sound one', 'left']])));
    await frames();
    await expect(page.locator('[data-edits-queue-kind-group="sound_release"]')).toHaveCount(0);
    expect(Math.abs(await place() - before)).toBeLessThanOrEqual(1);
  });
}

// Many releases listed, saved one after another: each says "Saving" over its own row. Nothing else is drawn again or
// moves, and no step holds the page up.
test('EQ-SOUND: "Saving" passing over the rows of a long queue touches only the row it stands on, with no long task', async ({ page }) => {
  await mount(page, { width: 1440, height: 900 });
  await page.evaluate(async () => {
    document.querySelector('.utility-modal-dialog').style.height = '800px';
    document.querySelector('.utility-modal-body').style.height = '100%';
    const album = (key, row) => ({ album_key: key, album_title: key, artist_name: 'Glass Orchard', track_count: 5, rows: [row] });
    const many = (count, build) => Array.from({ length: count }, (_, index) => build(index));
    const sounds = many(1000, (index) => album(`sound ${index}`, { field: 'release', disc_number: 0, track_number: 0, mode: 'review',
      current_value: '', state: 'approved', kind: 'sound_release', proposed_value: '33333333-3333-4333-8333-333333333333',
      sound: { title: 'Harbour Glass', agreeing: 4, songs: 5 } }));
    const songs = many(1000, (index) => album(`case ${index}`, { field: 'title', disc_number: 1, track_number: 1, track_title: `song ${index}`,
      current_value: `song ${index}`, proposed_value: `Song ${index}`, kind: 'case', mode: 'auto', state: 'applied' }));
    const kinds = (kind) => [{ kind, albums: 1000, rows: 1000 }];
    window.fetch = async () => ({ ok: true, status: 200, json: async () => ({ write_count: 0, settings: {}, sections: {
      review: { kinds: kinds('sound_release'), pages: { sound_release: { albums: sounds, next_after: null } } },
      applied: { kinds: kinds('case'), pages: { case: { albums: songs, next_after: null } } } } }) });
    Object.assign(editsQueue, { selected: new Set(), collapsed: new Set() });
    await loadUtilityEditsQueue(true);
  });
  const rows = page.locator('#edits-queue-sound_release [data-edits-queue-row]');
  await expect(rows.nth(9)).toBeVisible();
  await settleFrames(page);
  const ids = await rows.evaluateAll((nodes) => nodes.slice(0, 10).map((node) => node.dataset.editsQueueRow));
  const boxes = () => page.evaluate(() => [...document.querySelectorAll('[data-edits-queue-row], [data-edits-queue-row] [role="cell"]')]
    .map((node) => JSON.stringify(node.getBoundingClientRect())));
  const before = await boxes();
  const stop = await watchOtherRows(page, ids);
  const longTasks = await page.evaluate(async () => {
    const seen = [];
    const observer = new PerformanceObserver((list) => seen.push(...list.getEntries().map((entry) => Math.round(entry.duration))));
    observer.observe({ type: 'longtask' });
    const frames = () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    for (let index = 0; index < 10; index += 1) {
      followEditsQueueSoundReleases(new Map([[`sound ${index - 1}`, 'held'], [`sound ${index}`, 'saving']]));
      await frames();
      const over = [...document.querySelectorAll('[data-cdt-busy-label]')].map((row) => row.textContent);
      if (over.length !== 1 || !over[0].includes(`sound ${index}`)) throw new Error(`"Saving" stands over ${JSON.stringify(over)}, not sound ${index}`);
    }
    seen.push(...observer.takeRecords().map((entry) => Math.round(entry.duration)));
    observer.disconnect();
    return seen;
  });
  const others = await stop();
  expect(others.rows, 'other rows are on the page').toBeGreaterThan(5);
  expect(others.changed).toEqual([]);
  expect(await boxes(), 'no row or cell moved or changed its size').toEqual(before);
  expect(longTasks, 'tasks of 50 ms or more').toEqual([]);
});

// The end of a long kind and the headings of the kinds below it can be on screen together; the long kind reads on
// there. Its next page arriving, and a kind below closing or opening (alone, or as a page arrives), leave the rows
// above where they are: each is watched every frame, so the step that moves them is the one named.
test('R27: with a long kind\'s end and the kinds below it on screen, a page arriving and a kind closing or opening never move the rows above', async ({ page }) => {
  await mount(page, { width: 1440, height: 900 });
  await page.evaluate(() => {
    document.querySelector('.utility-modal-dialog').style.height = '800px';
    document.querySelector('.utility-modal-body').style.height = '100%';
    const album = (kind, index) => ({ album_key: `${kind} ${index}`, album_title: `${kind} album ${index}`,
      artist_name: 'Glass Orchard', rows: [{ field: 'title', disc_number: 1, track_number: 1, track_title: `song ${index}`,
        current_value: `song ${index}`, proposed_value: `Song ${index}`, kind, state: 'applied' }] });
    const longPage = (offset) => Array.from({ length: 50 }, (_, index) => album('case', offset + index));
    const short = (kind, count) => ({ albums: Array.from({ length: count }, (_, index) => album(kind, index)),
      next_after: null });
    // Each next page of the long kind waits until the test lets it through.
    window.pageGates = [];
    let pagesRead = 0;
    window.fetch = async (url) => {
      const paged = /edits\/case\?/.test(url);
      if (paged) await new Promise((resolve) => window.pageGates.push(resolve));
      if (paged) pagesRead += 1;
      const body = paged ? { albums: longPage(50 * pagesRead), next_after: pagesRead < 17 ? '["x","y"]' : null }
        : { write_count: 0, settings: {}, sections: { review: { kinds: [], pages: {} }, applied: {
          kinds: [{ kind: 'case', albums: 900, rows: 900 }, { kind: 'punctuation', albums: 3, rows: 3 },
            { kind: 'spacing', albums: 4, rows: 4 }],
          pages: { case: { albums: longPage(0), next_after: '["x","49"]' }, punctuation: short('punctuation', 3),
            spacing: short('spacing', 4) } } } };
      return { ok: true, status: 200, json: async () => body };
    };
    Object.assign(editsQueue, { selected: new Set(), collapsed: new Set() });
  });
  await page.evaluate(() => loadUtilityEditsQueue(true));
  const detail = page.locator('#utility-problematic-detail');
  const scroller = await detail.locator('.edits-queue-controls').evaluateHandle((node) => {
    let parent = node.parentElement;
    while (!/(auto|scroll)/.test(getComputedStyle(parent).overflowY)) parent = parent.parentElement;
    return parent;
  });
  // The kind that closes and opens has another kind below it, so the list is not at its end when it closes.
  const summary = page.locator('[data-edits-queue-kind-group="punctuation"] > summary');
  const rowsRead = () => page.evaluate(() => editsQueue.pages['applied:case'].rows.length);
  const waiting = () => page.evaluate(() => window.pageGates.length);
  const release = () => page.evaluate(() => window.pageGates.shift()());
  const settled = () => page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  // That kind's heading brought into the lower part of the list (or the list scrolled to its end); then the first
  // row below the controls.
  const place = async ({ atEnd = false } = {}) => {
    const offBy = await scroller.evaluate((node, [heading, end]) => {
      const wanted = node.getBoundingClientRect().top + node.clientHeight * 0.7;
      node.scrollTop = end ? node.scrollHeight : node.scrollTop + heading.getBoundingClientRect().top - wanted;
      return end ? 0 : heading.getBoundingClientRect().top - wanted;
    }, [await summary.elementHandle(), atEnd]);
    expect(Math.abs(offBy), 'the heading reaches its place: the list is not at its end').toBeLessThanOrEqual(1);
    await settled();
    await expect(summary).toBeInViewport();
    return page.evaluate(() => {
      const below = document.querySelector('.edits-queue-controls').getBoundingClientRect().bottom + 4;
      const row = [...document.querySelectorAll('[data-edits-queue-row]')].find((item) => item.getBoundingClientRect().top >= below);
      return { id: row.getAttribute('data-edits-queue-row'), top: row.getBoundingClientRect().top };
    });
  };
  // A page that arrived with the kinds below on screen waits; the list takes it in once they are off the screen, and
  // reads on when its new end is brought back.
  const placeAtNewEnd = async () => {
    await scroller.evaluate((node) => { node.scrollTop -= node.clientHeight; });
    await settled();
    await expect(summary).not.toBeInViewport();
    return place();
  };
  const strayed = (row, act) => rowStrayed(page, row, act);
  const nextPageArrives = async () => {
    const before = await rowsRead();
    await release();
    await expect.poll(rowsRead).toBe(before + 50);
  };

  await expect.poll(waiting, 'the long kind, its end near the screen, asks for its next page').toBeGreaterThan(0);
  expect(await rowsRead(), 'and holds its first page until that one arrives').toBe(50);
  let row = await place({ atEnd: true });
  expect(row.id, 'the row at the top is one of the long kind').toContain('case');
  expect(await strayed(row, nextPageArrives), 'a page arriving, the list at its end').toBeLessThanOrEqual(1);

  row = await placeAtNewEnd();
  await expect.poll(waiting, 'its end on the screen, the long kind asks for the page after it').toBeGreaterThan(0);
  expect(await strayed(row, nextPageArrives), 'a page arriving, the kinds below on screen').toBeLessThanOrEqual(1);

  row = await placeAtNewEnd();
  await expect.poll(waiting, 'its end on the screen, the long kind asks for the page after it').toBeGreaterThan(0);
  expect(await strayed(row, () => summary.click()), 'the kind below closed').toBeLessThanOrEqual(1);
  await expect(page.locator('[data-edits-queue-kind-group="punctuation"]')).not.toHaveAttribute('open', /.*/);
  expect(await strayed(row, () => summary.click()), 'the kind below opened').toBeLessThanOrEqual(1);
  expect(await strayed(row, async () => { await summary.click(); await nextPageArrives(); }),
    'the kind below closed as a page arrives').toBeLessThanOrEqual(1);

  // The last kind closing with the list at its end: nothing is left below to scroll into, and still neither its
  // heading nor the rows above move. The room it leaves goes as the user scrolls up.
  const last = page.locator('[data-edits-queue-kind-group="spacing"]');
  const height = () => last.evaluate((node) => node.getBoundingClientRect().height);
  row = await place({ atEnd: true });
  const roomBelow = () => last.evaluate((node) => node.closest('.edits-queue-tables').getBoundingClientRect().bottom
    - node.getBoundingClientRect().bottom);
  const open = await height();
  const room = await roomBelow();
  const headingTop = (await last.locator('> summary').boundingBox()).y;
  const moved = await strayed(row, () => last.locator('> summary').click());
  await expect(last).not.toHaveAttribute('open', /.*/);
  expect(open - await height(), 'the last kind closed').toBeGreaterThan(100);
  expect(moved, 'the last kind closed at the list\'s end: the rows above it').toBeLessThanOrEqual(1);
  expect(Math.abs((await last.locator('> summary').boundingBox()).y - headingTop), 'and its heading').toBeLessThanOrEqual(1);
  expect(await roomBelow(), 'the closed kind leaves its room').toBeGreaterThan(room + 100);
  await scroller.evaluate((node) => { node.scrollTop -= 400; });
  await expect.poll(roomBelow, 'which goes as the user scrolls up').toBeLessThanOrEqual(room + 1);
});

// While Settings is closed the queue goes on: changes are decided elsewhere, a scan brings a new kind, the window gets
// another size. Opened again by the app's own opening, its first painted frame has the rows of where it stands now.
for (const [name, viewport] of VIEWPORTS) {
  test(`a queue that got shorter, and a window that got taller, while Settings was closed open with their rows, on ${name}`, async ({ page }) => {
    await mount(page, viewport);
    const source = (file) => read(`music_app/static/js/runtime/${file}`).replace(/\r\n/g, '\n');
    const between = (text, from, to) => {
      const start = text.indexOf(from);
      const end = text.indexOf(to, start);
      expect(start >= 0 && end > start, `${from} is in the app's script`).toBe(true);
      return text.slice(start, end);
    };
    await page.addScriptTag({ content: `
      var problematicFilesVirtualList = null;
      window.setUtilityActiveTab = () => {};
      window.deferActiveStartupViewForUtilityModal = () => {};
      window.renderUtilityModalContent = () => renderUtilityEditsQueue();
      window.AlbumHavenCapabilities.resolveUtilityTab = (tab) => tab;
      ${between(source('utility-renderers-and-actions.js'), 'function placeUtilityListsOnOpening()', 'function renderProblematicFiles(')}
      ${between(source('utility-loaders-and-cover-lookup.js'), 'let utilityCoverLoadSuspensionToken', 'function openUtilityLogHistoryTab(')}` });
    const result = await page.evaluate(async (phone) => {
      const dialog = document.querySelector('.utility-modal-dialog');
      if (!phone) {
        dialog.style.height = '800px';
        document.querySelector('.utility-modal-body').style.height = '100%';
      }
      const kinds = Object.keys(MUSICBRAINZ_CORRECTION_KINDS).slice(0, 5);
      const answer = (counts) => {
        const albums = (kind, count) => Array.from({ length: count }, (_, index) => ({ album_key: `${kind} ${index}`, album_title: `album ${10 + index}`,
          artist_name: 'Glass Orchard', rows: [{ field: 'title', disc_number: 1, track_number: 1, track_title: `song ${10 + index}`,
            current_value: `song ${10 + index}`, proposed_value: `Song ${10 + index}`, kind, state: 'applied' }] }));
        window.fetch = async () => ({ ok: true, status: 200, json: async () => ({ write_count: 0, settings: {},
          sections: { review: { kinds: [], pages: {} }, applied: { kinds: counts.map(([kind, count]) => ({ kind, albums: count, rows: count })),
            pages: Object.fromEntries(counts.map(([kind, count]) => [kind, { albums: albums(kind, count), next_after: null }])) } } }) });
      };
      const painted = () => new Promise((resolve) => requestAnimationFrame(() => {
        const { port1, port2 } = new MessageChannel();
        port1.onmessage = resolve;
        port2.postMessage(null);
      }));
      const settle = async () => { for (let frame = 0; frame < 6; frame += 1) await painted(); };
      Object.assign(editsQueue, { selected: new Set(), collapsed: new Set() });
      answer(kinds.slice(0, 4).map((kind) => [kind, 50]));
      await loadUtilityEditsQueue(true);
      let scroller = document.querySelector('.edits-queue-controls').parentElement;
      while (!/(auto|scroll)/.test(getComputedStyle(scroller).overflowY)) scroller = scroller.parentElement;
      const overlay = document.getElementById('utility-modal');
      // Each painted frame of the opening: the tallest empty stretch on screen, and the rows on screen.
      const open = async () => {
        const frames = [];
        openUtilityModal({ forceLoad: false });
        for (let frame = 0; frame < 6; frame += 1) {
          await painted();
          const screen = scroller.getBoundingClientRect();
          const shown = ({ top, bottom }) => Math.min(bottom, screen.bottom, innerHeight) - Math.max(top, screen.top, 0);
          frames.push({ empty: Math.max(0, ...[...document.querySelectorAll('[data-problematic-virtual-spacer]')].map((node) => shown(node.getBoundingClientRect()))),
            rows: [...document.querySelectorAll('[data-edits-queue-row]')].filter((node) => shown(node.getBoundingClientRect()) > 1).length,
            top: Math.round(scroller.scrollTop) });
        }
        return frames;
      };
      const heights = () => Object.fromEntries([...document.querySelectorAll('[data-edits-queue-kind-group]')].map((group) => [
        kinds.indexOf(group.getAttribute('data-edits-queue-kind-group')), group.querySelector('.compact-data-table-body').getBoundingClientRect().height]));

      // Far down the last kind; closed and opened with nothing changed.
      scroller.scrollTop = scroller.scrollHeight;
      await settle();
      const stood = Math.round(scroller.scrollTop);
      overlay.hidden = true;
      await settle();
      const unchanged = await open();

      // Closed; three kinds lose most of their rows and a new one joins.
      overlay.hidden = true;
      await settle();
      answer([[kinds[0], 50], [kinds[1], 10], [kinds[2], 10], [kinds[3], 25], [kinds[4], 50]]);
      await loadUtilityEditsQueue(true);
      await settle();
      const shorter = await open();
      await settle();
      const tall = heights();
      const last = document.querySelector(`[data-edits-queue-kind-group="${kinds[4]}"]`);
      scroller.scrollTop = scroller.scrollHeight;
      await settle();
      const atEnd = { rows: [...last.querySelectorAll('[data-edits-queue-row]')].at(-1)?.textContent || '', heights: heights() };
      scroller.scrollTop = 0;
      await settle();
      overlay.hidden = true;
      await settle();
      return { stood, unchanged, shorter, tall, atEnd };
    }, Boolean(viewport.phone));
    const most = (frames, value) => Math.max(...frames.map((frame) => frame[value]));
    const least = (frames, value) => Math.min(...frames.map((frame) => frame[value]));
    expect(result.stood, 'the queue was scrolled down').toBeGreaterThan(1000);
    // On a phone the page that scrolls stays drawn, and is short while Settings is closed: the queue opens at its top.
    const place = viewport.phone ? 0 : result.stood;
    expect(result.unchanged.map((frame) => frame.top), 'it opens at its place').toEqual(result.unchanged.map(() => place));
    expect(most(result.unchanged, 'empty'), 'and is never seen empty').toBeLessThanOrEqual(1);
    expect(most(result.shorter, 'empty'), 'nor when it got shorter while it was closed').toBeLessThanOrEqual(1);
    expect(least(result.shorter, 'rows')).toBeGreaterThan(5);
    // As many rows, as much room: also of the kind that came while nothing could be measured.
    expect(Math.abs(result.tall[4] - result.tall[0]), `heights ${JSON.stringify(result.tall)}`).toBeLessThanOrEqual(2);
    expect(Math.abs(result.tall[3] - result.tall[0] / 2)).toBeLessThanOrEqual(2);
    expect(Math.abs(result.tall[1] - result.tall[0] / 5)).toBeLessThanOrEqual(2);
    expect(result.atEnd.rows, 'the last change ends the new kind').toContain('album 59');
    expect(Math.abs(result.atEnd.heights[4] - result.tall[4])).toBeLessThanOrEqual(2);

    // The window grows while Settings is closed: its first frame fills it.
    await page.setViewportSize({ width: viewport.width, height: viewport.height + 900 });
    const grown = await page.evaluate(async (phone) => {
      if (!phone) document.querySelector('.utility-modal-dialog').style.height = '1700px';
      openUtilityModal({ forceLoad: false });
      const empty = [];
      for (let frame = 0; frame < 6; frame += 1) {
        await new Promise((resolve) => requestAnimationFrame(() => {
          const { port1, port2 } = new MessageChannel();
          port1.onmessage = resolve;
          port2.postMessage(null);
        }));
        empty.push(Math.max(0, ...[...document.querySelectorAll('[data-problematic-virtual-spacer]')].map((node) => {
          const { top, bottom } = node.getBoundingClientRect();
          return Math.min(bottom, innerHeight) - Math.max(top, 0);
        })));
      }
      return empty;
    }, Boolean(viewport.phone));
    expect(Math.max(...grown), `empty stretch in each frame: ${grown}`).toBeLessThanOrEqual(1);
  });
}

// Every open kind mounted a screen of rows, however far below the screen it stood: twelve kinds held 364 rows. A kind
// far below now holds a few, and its rows are there in every painted frame once it comes into view: by a scroll, by a
// jump, and when the long kind above it is closed.
for (const [name, viewport] of VIEWPORTS) {
  test(`R27: twelve open kinds mount only the rows near the screen, and none is ever seen empty, on ${name}`, async ({ page }) => {
    await mount(page, viewport);
    await page.evaluate(async (phone) => {
      if (!phone) {
        document.querySelector('.utility-modal-dialog').style.height = '800px';
        document.querySelector('.utility-modal-body').style.height = '100%';
      }
      const kinds = Object.keys(MUSICBRAINZ_CORRECTION_KINDS).slice(0, 12);
      const albums = (kind) => Array.from({ length: 50 }, (_, index) => ({ album_key: `${kind} ${index}`, album_title: `album ${index}`,
        artist_name: 'Glass Orchard', rows: [{ field: 'title', disc_number: 1, track_number: 1, track_title: `song ${index}`,
          current_value: `song ${index}`, proposed_value: `Song ${index}`, kind, state: 'applied' }] }));
      window.fetch = async () => ({ ok: true, status: 200, json: async () => ({ write_count: 0, settings: {},
        sections: { review: { kinds: [], pages: {} }, applied: { kinds: kinds.map((kind) => ({ kind, albums: 50, rows: 50 })),
          pages: Object.fromEntries(kinds.map((kind) => [kind, { albums: albums(kind), next_after: null }])) } } }) });
      Object.assign(editsQueue, { selected: new Set(), collapsed: new Set() });
      await loadUtilityEditsQueue(true);
      window.queueScroller = document.querySelector('.edits-queue-controls').parentElement;
      while (!/(auto|scroll)/.test(getComputedStyle(queueScroller).overflowY)) queueScroller = queueScroller.parentElement;
      // After `act`, each painted frame's empty stretch: the tallest part of an unmounted rows' spacer on screen.
      window.emptyOnScreen = async (act, frames = 4) => {
        let worst = 0;
        act();
        for (let frame = 0; frame < frames; frame += 1) {
          // A message sent from a frame is handled after that frame was painted.
          await new Promise((resolve) => requestAnimationFrame(() => {
            const { port1, port2 } = new MessageChannel();
            port1.onmessage = resolve;
            port2.postMessage(null);
          }));
          const screen = queueScroller.getBoundingClientRect();
          document.querySelectorAll('[data-edits-queue-kind-group][open] [data-problematic-virtual-spacer]').forEach((node) => {
            const { top, bottom } = node.getBoundingClientRect();
            worst = Math.max(worst, Math.min(bottom, screen.bottom, innerHeight) - Math.max(top, screen.top, 0));
          });
        }
        return worst;
      };
    }, Boolean(viewport.phone));
    const kinds = page.locator('[data-edits-queue-kind-group]');
    await expect(kinds).toHaveCount(12);
    const mounted = () => kinds.evaluateAll((groups) => groups.map((group) => group.querySelectorAll('[data-edits-queue-row]').length));
    const opened = await mounted();
    expect(Math.min(...opened), 'every kind shows its first rows').toBeGreaterThan(0);
    expect(opened.reduce((sum, count) => sum + count, 0), `${opened}`).toBeLessThanOrEqual(200);

    // Settings closed and opened again: no kind mounts or drops a row, neither while nothing is drawn nor on the way back.
    const turned = await page.evaluate(async () => {
      const overlay = document.getElementById('utility-modal');
      const isRow = (node) => node.nodeType === 1 && node.matches('[data-edits-queue-row]');
      const moved = { closed: 0, opened: 0 };
      let records = [];
      const watch = new MutationObserver((seen) => { records.push(...seen); });
      watch.observe(document.querySelector('.edits-queue-tables'), { childList: true, subtree: true });
      const settle = async (when) => {
        for (let frame = 0; frame < 4; frame += 1) await new Promise((resolve) => { requestAnimationFrame(resolve); });
        moved[when] = [...records, ...watch.takeRecords()].flatMap((record) => [...record.addedNodes, ...record.removedNodes]).filter(isRow).length;
        records = [];
      };
      overlay.hidden = true;
      const drawn = document.querySelector('.edits-queue-tables').getClientRects().length;
      await settle('closed');
      overlay.hidden = false;
      moveEditsQueueLists();
      renderUtilityEditsQueue();
      await settle('opened');
      watch.disconnect();
      return { drawn, ...moved };
    });
    expect(turned, 'rows mounted or dropped while Settings is closed, and when it opens again').toEqual({ drawn: 0, closed: 0, opened: 0 });
    expect(await mounted(), 'the same rows are there').toEqual(opened);

    // Drawn anew, as on coming back from another Settings tab: the page is laid out a few times in all. Kind by kind it was three times
    // for each: its sample row, its place, and its place again once its rows were in.
    const session = await page.context().newCDPSession(page);
    await session.send('Performance.enable');
    const layouts = async () => (await session.send('Performance.getMetrics')).metrics.find(({ name }) => name === 'LayoutCount').value;
    const before = await layouts();
    await page.evaluate(() => { editsQueue.drawn = null; renderUtilityEditsQueue(); });
    const drawn = await layouts() - before;
    await session.detach();
    expect(await mounted(), 'the same rows are drawn').toEqual(opened);
    expect(drawn, 'layouts of the page while twelve kinds are drawn').toBeLessThanOrEqual(5);

    // Down through three kinds, half a screen a frame.
    const scrolled = await page.evaluate(async () => {
      const end = document.querySelectorAll('[data-edits-queue-kind-group]')[3].getBoundingClientRect().top;
      let worst = 0;
      for (let gone = 0; gone < end; gone += innerHeight / 2) {
        worst = Math.max(worst, await emptyOnScreen(() => { queueScroller.scrollTop += innerHeight / 2; }, 1));
      }
      return worst;
    });
    expect(scrolled, 'no empty stretch while scrolling').toBeLessThanOrEqual(1);

    // A jump to the ninth kind.
    expect(await page.evaluate(() => emptyOnScreen(() => {
      document.querySelectorAll('[data-edits-queue-kind-group]')[8].scrollIntoView({ block: 'start' });
    })), 'nor after a jump').toBeLessThanOrEqual(1);
    await expect(kinds.nth(8).locator('[data-edits-queue-row]').first()).toContainText('album 0');

    // Back at the top, closing the first two kinds brings the third up without a scroll.
    await page.evaluate(() => { queueScroller.scrollTop = 0; });
    for (const index of [0, 1]) {
      expect(await page.evaluate((nth) => emptyOnScreen(() => {
        document.querySelectorAll('[data-edits-queue-kind-group] > summary')[nth].click();
      }), index), `nor when kind ${index + 1} is closed`).toBeLessThanOrEqual(1);
    }
    await expect(kinds.nth(2).locator('[data-edits-queue-row]').first()).toBeInViewport();
    const closed = await mounted();
    expect(closed.slice(2).reduce((sum, count) => sum + count, 0), `${closed}`).toBeLessThanOrEqual(200);

    // A change far down its kind, brought in by the search for it, stands on the screen.
    const found = await page.evaluate(async () => {
      const kind = editsQueue.kinds[10].kind;
      const row = editsQueueListRows(kind)[30];
      const missing = !document.querySelector(`[data-edits-queue-row="${CSS.escape(row.id)}"]`);
      editsQueue.lists.get(kind).reveal(row.id);
      return { id: row.id, missing };
    });
    expect(found.missing, 'it was not mounted').toBe(true);
    await expect.poll(() => page.evaluate((id) => {
      const { top, bottom } = document.querySelector(`[data-edits-queue-row="${CSS.escape(id)}"]`)?.getBoundingClientRect() || {};
      return top >= 0 && bottom <= innerHeight;
    }, found.id), 'and stands on the screen').toBe(true);
  });
}

// The kinds are drawn together at the height of each kind's first row; here every other row is taller. What the user
// sees is there when the drawing ends, in its first painted frame, and nothing on the screen moves after it: with the
// queue at its top, and drawn anew while the user has scrolled down in it.
for (const [name, viewport] of VIEWPORTS) {
  test(`the kinds' first rows are drawn at once, and rows taller than the first of their kind move nothing on the screen, on ${name}`, async ({ page }) => {
    await mount(page, viewport);
    await page.evaluate(async ({ phone, long }) => {
      if (!phone) {
        document.querySelector('.utility-modal-dialog').style.height = '800px';
        document.querySelector('.utility-modal-body').style.height = '100%';
      }
      const kinds = Object.keys(MUSICBRAINZ_CORRECTION_KINDS).slice(0, 12);
      const albums = (kind) => Array.from({ length: 20 }, (_, index) => ({ album_key: `${kind} ${index}`, album_title: `album ${index}`,
        artist_name: 'Glass Orchard', rows: [{ field: 'title', disc_number: 1, track_number: 1, track_title: `song ${index}`,
          current_value: `song ${index}`, proposed_value: index ? `${long} ${index}` : 'Song', kind, state: 'applied' }] }));
      window.fetch = async () => ({ ok: true, status: 200, json: async () => ({ write_count: 0, settings: {},
        sections: { review: { kinds: [], pages: {} }, applied: { kinds: kinds.map((kind) => ({ kind, albums: 20, rows: 20 })),
          pages: Object.fromEntries(kinds.map((kind) => [kind, { albums: albums(kind), next_after: null }])) } } }) });
      Object.assign(editsQueue, { selected: new Set(), collapsed: new Set() });
      await loadUtilityEditsQueue(true);
      window.queueScroller = document.querySelector('.edits-queue-controls').parentElement;
      while (!/(auto|scroll)/.test(getComputedStyle(queueScroller).overflowY)) queueScroller = queueScroller.parentElement;
      // Draws the queue anew; what is on the screen when the drawing ends, and in each of the next painted frames.
      window.drawAnew = async () => {
        const look = () => {
          const screen = queueScroller.getBoundingClientRect();
          const onScreen = (node) => {
            const { top, bottom } = node.getBoundingClientRect();
            return Math.min(bottom, screen.bottom, innerHeight) - Math.max(top, screen.top, 0);
          };
          const place = (id, node) => [id, node.getBoundingClientRect().top];
          const seen = (selector) => [...document.querySelectorAll(selector)].filter((node) => onScreen(node) > 0);
          return {
            rows: seen('[data-edits-queue-row]').map((node) => place(node.dataset.editsQueueRow, node)),
            headings: seen('[data-edits-queue-kind-group] > summary').map((node) => place(node.parentElement.dataset.editsQueueKindGroup, node)),
            empty: Math.max(0, ...seen('[data-edits-queue-kind-group][open] [data-problematic-virtual-spacer]').map(onScreen)),
          };
        };
        editsQueue.drawn = null;
        renderUtilityEditsQueue();
        const looks = [look()];
        for (let frame = 0; frame < 6; frame += 1) {
          // A message sent from a frame is handled after that frame was painted.
          await new Promise((resolve) => requestAnimationFrame(() => {
            const { port1, port2 } = new MessageChannel();
            port1.onmessage = resolve;
            port2.postMessage(null);
          }));
          looks.push(look());
        }
        return looks;
      };
    }, { phone: Boolean(viewport.phone), long: LONG_TITLE });
    const heights = await page.locator('[data-edits-queue-kind-group]').first().locator('[data-edits-queue-row]')
      .evaluateAll((rows) => rows.slice(0, 2).map((row) => row.getBoundingClientRect().height));
    expect(heights[1], 'the second row is taller than the first').toBeGreaterThan(heights[0] + 8);
    const expectStill = (looks, where) => {
      expect(looks[0].rows.length, `${where}: rows are on the screen when the drawing ends`).toBeGreaterThan(0);
      expect(looks[0].empty, `${where}: and no empty stretch`).toBeLessThanOrEqual(1);
      // Places are fractions of a pixel, and a scroll rounds them: what stays within a pixel has not moved.
      const names = ({ rows, headings }) => [...rows, ...headings].map(([id]) => id);
      const places = ({ rows, headings }) => [...rows, ...headings].map(([, top]) => top);
      looks.slice(1).forEach((look, frame) => {
        expect(names(look), `${where}: painted frame ${frame + 1} shows the same`).toEqual(names(looks[0]));
        const moved = Math.max(...places(look).map((top, index) => Math.abs(top - places(looks[0])[index])));
        expect(moved, `${where}: at the same place in painted frame ${frame + 1}`).toBeLessThan(1);
        expect(look.empty, `${where}: with no empty stretch in painted frame ${frame + 1}`).toBeLessThanOrEqual(1);
      });
    };

    const atTop = await page.evaluate(() => drawAnew());
    expectStill(atTop, 'at the top');
    expect(atTop[0].headings.length, 'the first kind\'s heading is on the screen').toBeGreaterThan(0);

    await page.evaluate(() => {
      queueScroller.scrollTop += document.querySelectorAll('[data-edits-queue-kind-group]')[1].getBoundingClientRect().top;
    });
    expectStill(await page.evaluate(() => drawAnew()), 'scrolled down');
  });
}

// A Shift-click takes everything between its two rows, also what the page has not read: the kind above holds 85,000
// changes of which it read 50. The click asks the server nothing, and the count is the true one.
test('a Shift-click across kinds selects the unread changes between its rows, counts them, and Undo hands them over', async ({ page }) => {
  await mount(page, { width: 1440, height: 900 });
  await page.evaluate(async () => {
    document.querySelector('.utility-modal-dialog').style.height = '800px';
    document.querySelector('.utility-modal-body').style.height = '100%';
    const albums = (kind, from, count) => Array.from({ length: count }, (_, index) => ({ album_key: `${kind} ${from + index}`,
      album_title: `album ${from + index}`, artist_name: 'Glass Orchard', rows: [{ field: 'title', disc_number: 1, track_number: 1,
        track_title: 'song', current_value: `song ${from + index}`, proposed_value: `Song ${from + index}`, kind, mode: 'auto', state: 'applied' }] }));
    const totals = [['case', 85000], ['spacing', 10]];
    window.sent = [];
    window.reads = 0;
    window.fetch = async (url, options = {}) => {
      if (options.method === 'POST') {
        window.sent.push(JSON.parse(options.body));
        const run = { action: 'undo', checked: 0, total: 84950, running: true, failed: false };
        return { ok: true, status: 202, json: async () => (window.sent.at(-1).rests ? { run } : { decided: 1 }) };
      }
      window.reads += 1;
      // A further page of the long kind waits until the test lets it through.
      if (url.includes('after=')) await new Promise((resolve) => { window.letPage = resolve; });
      const body = url.includes('after=') ? { albums: albums('case', 50, 50), next_after: '["x","99"]' }
        : { write_count: 0, seen: '[31, "2026-12-27T10:00:00+00:00"]', settings: {}, sections: { review: { kinds: [], pages: {} }, applied: {
          kinds: totals.map(([kind, rows]) => ({ kind, albums: rows, rows })),
          pages: { case: { albums: albums('case', 0, 50), next_after: '["x","49"]' }, spacing: { albums: albums('spacing', 0, 10), next_after: null } } } } };
      return { ok: true, status: 200, json: async () => body };
    };
    Object.assign(editsQueue, { selected: new Set(), collapsed: new Set() });
    await loadUtilityEditsQueue(true);
  });
  const row = (kind, index) => page.locator(`#edits-queue-${kind} [data-edits-queue-row]`, { hasText: new RegExp(`Song ${index}(?!\\d)`) });
  const place = { position: { x: 4, y: 8 } };
  await holdRow(page, row('case', 2));
  await expect(undoPair(page)).toHaveText('Undo selected (1)');
  await page.locator('[data-edits-queue-kind-group="spacing"] > summary').scrollIntoViewIfNeeded();
  await row('spacing', 3).scrollIntoViewIfNeeded();
  await expect.poll(() => page.evaluate(() => Boolean(window.letPage)), 'the long kind\'s next page is on its way').toBe(true);
  const reads = await page.evaluate(() => window.reads);

  await page.evaluate(() => document.addEventListener('pointerup', () => {
    const from = performance.now();
    setTimeout(() => { window.clicked = performance.now() - from; });
  }, { capture: true, once: true }));
  await row('spacing', 3).locator('[data-cdt-column="field"], [data-cdt-column="summary"]').filter({ visible: true }).first()
    .click({ ...place, modifiers: ['Shift'] });
  // 84,998 of the long kind from the third on, four of the kind below.
  await expect(undoPair(page)).toHaveText('Undo selected (85002)');
  expect(await page.evaluate(() => window.reads), 'the click reads nothing').toBe(reads);
  await expect.poll(() => page.evaluate(() => typeof window.clicked), 'the click is over').toBe('number');
  expect(await page.evaluate(() => window.clicked), 'and holds the page up for no noticeable time').toBeLessThan(200);

  // The page that arrives is selected too, and the count stays.
  await page.evaluate(() => window.letPage());
  await expect.poll(() => page.evaluate(() => editsQueue.pages['applied:case'].rows.length)).toBe(100);
  await expect(undoPair(page)).toHaveText('Undo selected (85002)');
  await page.evaluate(() => editsQueue.lists.get('case').reveal(editsQueueListRows('case')[80].id));
  await expect(row('case', 80)).toHaveClass(/album-track-table__row--selected/);
  await page.evaluate(() => editsQueue.lists.get('case').reveal(editsQueueListRows('case')[0].id));
  await expect(row('case', 1), 'a row above the first click is not').not.toHaveClass(/album-track-table__row--selected/);

  // Undo: the read ones by name, the rest by the place they start at and the two read before it that stay; the queue shows the run.
  await undoPair(page).click();
  await expect(page.locator('[data-edits-queue-deciding]')).toBeVisible();
  const sent = await page.evaluate(() => window.sent);
  expect(sent.map((body) => [body.rows?.length, body.rests, body.seen])).toEqual([[102, undefined, undefined],
    [undefined, [{ section: 'applied', kind: 'case', after: '["x","99"]', before: 2, changes: 84900 }], '[31, "2026-12-27T10:00:00+00:00"]']]);
});

// A queue of 150 albums with one change each, in the order Flat stores them: its pages of 50, and the first page of
// their one kind, which holds every third. Album 10 comes again with the second page, renamed.
// Every kind open in both sections, on a server that answers slowly: `refuse` says how often the reads of a section's
// kind get a 503 first. `window.reads` counts what is on its way; the messages shown are in `window.toasts`.
// `long` names a kind of 2,000 applied albums with six changes each, of which a page brings nine.
async function mountSlowQueue(page, viewport, { refuse = {}, closed = [], long = '', held = false } = {}) {
  await mount(page, viewport);
  await page.evaluate(async ({ phone, refused, collapsed, longKind, barHeld }) => {
    if (!phone) {
      document.querySelector('.utility-modal-dialog').style.height = '800px';
      document.querySelector('.utility-modal-body').style.height = '100%';
    }
    const kinds = Object.keys(MUSICBRAINZ_CORRECTION_KINDS).filter((kind) => kind !== 'loose_track').slice(0, 16);
    const isLong = (kind, section) => kind === longKind && section === 'applied';
    const albums = (kind, section) => Array.from({ length: isLong(kind, section) ? 9 : 3 }, (_, index) => ({ album_key: `${section} ${kind} ${index}`,
      album_title: `${section} ${kind} ${index}`, artist_name: 'Glass Orchard',
      rows: Array.from({ length: isLong(kind, section) ? 6 : 1 }, (__, track) => ({ field: 'title', disc_number: 1, track_number: track + 1,
        track_title: `song ${index} ${track}`, current_value: `song ${index} ${track}`, proposed_value: `Song ${index} ${track}`, kind,
        state: section === 'review' ? 'pending' : 'applied' })) }));
    const listed = (section) => kinds.map((kind) => ({ kind, ...(isLong(kind, section) ? { albums: 2000, rows: 12000 } : { albums: 3, rows: 3 }) }));
    window.toasts = [];
    window.showToast = (message) => window.toasts.push(message);
    window.reads = { flying: 0, most: 0, asked: [], refused: { ...refused } };
    window.fetch = async (url, options = {}) => {
      const [, kind] = String(url).match(/\/corrections\/edits\/(\w+)\?/) || [];
      if (options.method === 'POST') return { ok: true, status: 200, json: async () => ({ decided: 1 }) };
      const section = new URL(url, 'http://queue').searchParams.get('section');
      const name = kind ? `${section}:${kind}` : 'queue';
      window.reads.flying += 1;
      window.reads.most = Math.max(window.reads.most, window.reads.flying);
      window.reads.asked.push(name);
      await new Promise((resolve) => { setTimeout(resolve, 40); });
      window.reads.flying -= 1;
      if (window.reads.refused[name] > 0) {
        window.reads.refused[name] -= 1;
        return { ok: false, status: 503, json: async () => ({ detail: 'MusicBrainz corrections are unavailable.' }) };
      }
      const body = kind ? { albums: albums(kind, section), next_after: isLong(kind, section) ? '["x","y"]' : null } : { write_count: 0, settings: {},
        sections: { review: { kinds: listed('review'), pages: {} }, applied: { kinds: listed('applied'), pages: {} } } };
      return { ok: true, status: 200, json: async () => body };
    };
    Object.assign(editsQueue, { selected: new Set(), collapsed: new Set(collapsed) });
    await loadUtilityEditsQueue(true);
    if (!barHeld) return;
    // The bar is taken as soon as the queue is drawn, before any kind has a row.
    if (document.querySelector('[data-edits-queue-row]')) throw new Error('A row came before the bar was taken.');
    window.queueScroller = document.querySelector('.edits-queue-controls').parentElement;
    while (!/(auto|scroll)/.test(getComputedStyle(queueScroller).overflowY)) queueScroller = queueScroller.parentElement;
    const box = queueScroller.getBoundingClientRect();
    queueScroller.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, buttons: 1, clientX: box.right, clientY: box.top + 20 }));
  }, { phone: Boolean(viewport.phone), refused: refuse, collapsed: closed, longKind: long, barHeld: held });
}
const queueReads = (page) => page.evaluate(() => window.reads);
const kindGroup = (page, kind) => page.locator(`[data-edits-queue-kind-group="${kind}"]`);

for (const [name, viewport] of VIEWPORTS) {
  test(`EQ-READS: on ${name} a queue with every kind open reads two pages at once at most, and one refused read shows no alert and brings its rows later`, async ({ page }) => {
    await mountSlowQueue(page, viewport, { refuse: { 'applied:accents': 1 } });
    const groups = page.locator('[data-edits-queue-kind-group]');
    await expect(groups).toHaveCount(16);
    // The kind on screen comes before the ones below it; the page can be used meanwhile.
    await expect(groups.first().locator('[data-edits-queue-row]').first()).toBeInViewport();
    await groups.first().locator('summary').click();
    await expect(groups.first()).not.toHaveAttribute('open', /.*/);
    await groups.first().locator('summary').click();
    await expect(groups.first().locator('[data-edits-queue-row]')).toHaveCount(6);

    await expect.poll(() => groups.evaluateAll((all) => all.map((group) => group.querySelectorAll('[data-edits-queue-row]').length)),
      { message: 'every kind gets the rows of both its sections', timeout: 15_000 }).toEqual(Array(16).fill(6));
    const reads = await queueReads(page);
    expect(reads.most, 'reads on their way at once').toBeLessThanOrEqual(2);
    expect(reads.asked.filter((read) => read === 'applied:accents'), 'the refused page is asked for once more').toHaveLength(2);
    expect(reads.asked, 'and every other page once').toHaveLength(1 + 32 + 1);
    expect(await page.evaluate(() => window.toasts)).toEqual([]);
    await expect(page.locator('[data-edits-queue-read-again]')).toHaveCount(0);

    // Drawn again as after a decision, no kind that has its rows is read again.
    await page.evaluate(async () => {
      renderUtilityEditsQueue();
      await new Promise((resolve) => { setTimeout(resolve, 200); });
    });
    expect((await queueReads(page)).asked).toHaveLength(34);
  });

  test(`EQ-READS: on ${name} a page that keeps failing says so in its kind with Try again, and no alert is shown, also for a kind the user opened`, async ({ page }) => {
    await mountSlowQueue(page, viewport, { refuse: { 'review:accents': 2, 'review:spacing': 2, 'applied:spacing': 2 }, closed: ['spacing'] });
    const failed = kindGroup(page, 'accents');
    const again = failed.getByRole('button', { name: 'Try again' });
    await expect(again).toBeVisible({ timeout: 15_000 });
    await expect(failed.getByRole('status')).toContainText('These changes could not be loaded.');
    await expect(failed.locator('[data-edits-queue-row]'), 'the section that could be read is listed').toHaveCount(3);
    expect(await page.evaluate(() => window.toasts)).toEqual([]);
    await again.scrollIntoViewIfNeeded();
    const box = await again.boundingBox();
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(viewport.width);
    await again.click();
    await expect(failed.locator('[data-edits-queue-row]')).toHaveCount(6);
    await expect(again).toHaveCount(0);

    // The user opens a closed kind: the same line in its place once its second try failed too, and no alert.
    const opened = kindGroup(page, 'spacing');
    await opened.locator('summary').click();
    await expect(opened.getByRole('button', { name: 'Try again' })).toBeVisible({ timeout: 10_000 });
    expect(await page.evaluate(() => window.toasts)).toEqual([]);
    await expect(opened.getByText(LOADING_TEXT)).toBeHidden();
    await opened.getByRole('button', { name: 'Try again' }).click();
    await expect(opened.locator('[data-edits-queue-row]')).toHaveCount(6);
    await expect(opened.getByRole('button', { name: 'Try again' })).toHaveCount(0);
    expect((await queueReads(page)).most).toBeLessThanOrEqual(2);
  });
}

// An album in several folders names the folder its files leave and the one they go to, with nothing to type; a song of a
// release of its own has the folder of its artist's other albums filled in, and a folder that can't be used says so at once.
for (const [name, viewport] of VIEWPORTS) {
  test(`EQ-FOLDERS: on ${name} folder rows show exactly where files go, and a missing or wrong folder is said and keeps the change unapproved`, async ({ page }) => {
    await mount(page, viewport);
    await page.addScriptTag({ path: path.join(root, 'music_app/static/js/path-input.js') });
    await page.evaluate(async () => {
      window.AlbumHavenCapabilities = { allows: (action) => ['library.metadata_matches.review', 'library.files.move',
        'library.filesystem.browse'].includes(action) };
      const folder = (values) => ({ field: 'folder', disc_number: 0, track_number: 0, state: 'pending', source: 'musicbrainz', ...values });
      const found = { kind: 'release_folder', disc_number: 1, current_value: 'shared' };
      const album = (key, title, artist, rows, facts = {}) => ({ album_key: key, album_title: title, artist_name: artist, year: 2018,
        source: 'musicbrainz', release_mbid: '00000000-0000-4000-8000-0000000000c3', track_count: 9, rows, ...facts });
      window.toasts = [];
      window.showToast = (message) => window.toasts.push(message);
      window.sent = [];
      const review = { album_folder: [album('ember', 'Ember Season', 'Fixture Avenue', [folder({ kind: 'album_folder', local_track_id: 7,
        current_value: 'Ember Season', proposed_value: 'Ember Season', move_from: 'New downloads/Ember Season', move_home: 'X:/Library/Fixture Avenue/Ember Season' })])],
      release_folder: [
        album('northern', 'Northern Tales', null, [folder({ ...found, track_number: 7, proposed_value: '1:7', track_title: 'Lantern Song',
          local_track_id: 41, move_parent: 'X:/Library/Compilations', move_folder: '2019 - Various Artists - Northern Tales',
          move_folder_custom: false })], { folder_name: '2019 - Various Artists - Northern Tales' }),
        album('quay', 'Quay at Dusk', 'Harbor Lights', [folder({ ...found, track_number: 3, proposed_value: '1:3', track_title: 'Night Ferry',
          local_track_id: 42, move_parent: null, move_folder: null, move_folder_custom: null })], { folder_name: '2011 - Harbor Lights - Quay at Dusk' })] };
      window.fetch = async (url, options = {}) => {
        const body = options.body ? JSON.parse(options.body) : null;
        if (options.method) window.sent.push([options.method, url, body]);
        const refused = options.method === 'PUT' && body.parent_path === 'X:/Libary';
        return { ok: !refused, status: refused ? 400 : 200, json: async () => (refused ? { detail: "That folder doesn't exist" }
          : options.method === 'PUT' ? { saved: true, folder_name: body.folder_name } : options.method ? { decided: 1 }
            : { write_count: 0, settings: {}, sections: { applied: { kinds: [], pages: {} }, review: {
              kinds: Object.entries(review).map(([kind, albums]) => ({ kind, albums: albums.length, rows: albums.length })),
              pages: Object.fromEntries(Object.entries(review).map(([kind, albums]) => [kind, { albums, next_after: null }])) } } }) };
      };
      Object.assign(editsQueue, { selected: new Set(), collapsed: new Set() });
      await loadUtilityEditsQueue(true);
    });
    const spread = kindGroup(page, 'album_folder');
    await expect(spread.locator('[data-edits-queue-row]')).toContainText('New downloads/Ember Season');
    // The folder they go to exists: the Move to line names it, and no chip calls it new.
    await expect(spread.locator('[data-edits-queue-row] .alert-label')).toHaveCount(0);
    await expect(spread.locator('[data-edits-queue-row]')).not.toContainText('New folder');
    await expect(spread.getByRole('textbox', { name: 'Folder to move the files to' })).toHaveValue('X:/Library/Fixture Avenue/Ember Season');

    const found = kindGroup(page, 'release_folder');
    const boxes = found.getByRole('textbox', { name: 'Folder for the album' });
    await expect(boxes.nth(0)).toHaveValue('X:/Library/Compilations');
    await expect(found.locator('[data-path-input-suffix]').nth(0)).toHaveText('/2019 - Various Artists - Northern Tales');
    await expect(boxes.nth(1)).toHaveValue('');
    await expect(boxes.nth(1)).toHaveAttribute('placeholder', 'Folder for the album');
    if (process.env.EDITS_QUEUE_PICTURES) await page.screenshot({ path: path.join(process.env.EDITS_QUEUE_PICTURES, `folders-${viewport.width}.png`) });

    // No folder named: the row says so, and its Approve is off.
    const quay = found.locator('[data-edits-queue-row]').filter({ hasText: 'Night Ferry' });
    await expect(quay.getByRole('button', { name: /^Approve/ })).toBeDisabled();
    await expect(quay).toContainText('Choose a folder first');
    const said = found.getByRole('alert');

    // A folder that isn't there: said at once when the box is left, and the text stays.
    await boxes.nth(1).fill('X:/Libary');
    await boxes.nth(1).press('Tab');
    await expect(said).toHaveText("That folder doesn't exist");
    await expect(boxes.nth(1)).toHaveValue('X:/Libary');
    await expect(quay.getByRole('button', { name: /^Approve/ })).toBeDisabled();
    expect(await page.evaluate(() => window.toasts)).toEqual([]);
    if (process.env.EDITS_QUEUE_PICTURES) await page.screenshot({ path: path.join(process.env.EDITS_QUEUE_PICTURES, `folders-wrong-${viewport.width}.png`) });
    const [box, message, screen] = [await boxes.nth(1).boundingBox(), await said.boundingBox(), viewport.width];
    expect(message.y).toBeGreaterThanOrEqual(box.y + box.height - 1);
    expect(message.x + message.width).toBeLessThanOrEqual(screen);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);

    // Put right, the message goes and Approve sends the change.
    await boxes.nth(1).fill('X:/Library/Harbor Lights');
    await boxes.nth(1).press('Tab');
    await expect(said).toHaveCount(0);
    await quay.getByRole('button', { name: /^Approve/ }).click();
    await expect.poll(() => page.evaluate(() => window.sent.filter(([method]) => method === 'POST').map(([, url, body]) => [url,
      body.rows.map((row) => row.album_key)]))).toEqual([['/api/musicbrainz/corrections/rows/approve', ['quay']]]);
  });
}

// The two disc folders of a joined album: each goes to "<year> - <album>/CD<n>" in a folder the user may change.
const DISC_STAYS = 'This folder also holds another album\'s files, so the disc stays where it is.';
async function mountDiscFolders(page, viewport, { allowed = ['library.files.move', 'library.filesystem.browse'], second = {}, artist = 'Mira Vale', alone = false } = {}) {
  await mount(page, viewport);
  await page.addScriptTag({ path: path.join(root, 'music_app/static/js/path-input.js') });
  await page.evaluate(async ([actions, changed, artistName, onlySecond]) => {
    window.AlbumHavenCapabilities = { allows: (action) => ['library.metadata_matches.review', ...actions].includes(action) };
    const disc = (number, from, values = {}) => ({ field: 'folder', disc_number: 0, track_number: 0, state: 'pending', mode: 'review',
      source: 'musicbrainz', kind: 'album_folder', current_value: from, proposed_value: `2002 - Glass Harbour/CD${number}`,
      local_track_id: 20 + number, move_from: from, move_home: 'X:/Music/Mira Vale', ...values });
    const albums = [{ album_key: 'glass harbour', album_title: 'Glass Harbour', artist_name: artistName, year: 2002,
      source: 'musicbrainz', release_mbid: '00000000-0000-4000-8000-0000000000c3', track_count: 9,
      rows: [...(onlySecond ? [] : [disc(1, 'Harbour Mornings')]), disc(2, 'Harbour Nights', changed)] }];
    window.sent = [];
    window.fetch = async (url, options = {}) => {
      if (options.method) window.sent.push([options.method, url, JSON.parse(options.body)]);
      return { ok: true, status: 200, json: async () => (options.method === 'PUT' ? { saved: true, folder_name: '.' }
        : options.method ? { decided: 1 } : { write_count: 0, settings: {}, sections: { applied: { kinds: [], pages: {} },
          review: { kinds: [{ kind: 'album_folder', albums: 1, rows: albums[0].rows.length }], pages: { album_folder: { albums, next_after: null } } } } }) };
    };
    Object.assign(editsQueue, { selected: new Set(), collapsed: new Set() });
    await loadUtilityEditsQueue(true);
  }, [allowed, second, artist, alone]);
  const group = kindGroup(page, 'album_folder');
  await expect(group.locator('[data-edits-queue-row]')).toHaveCount(alone ? 1 : 2);
  return { group, row: (folder) => group.locator('[data-edits-queue-row]').filter({ hasText: folder }),
    boxes: group.getByRole('textbox', { name: 'Folder for the album' }) };
}
const onScreen = async (page, viewport, parts) => {
  for (const part of parts) {
    const box = await part.boundingBox();
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(viewport.width);
  }
  expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);
};

for (const [name, viewport] of VIEWPORTS) {
  test(`EQ-DISCS: on ${name} each disc folder names the folder it goes to, its album folder and disc fixed after the box, and another folder is saved for that disc`, async ({ page }) => {
    const { group, row, boxes } = await mountDiscFolders(page, viewport);
    const rest = group.locator('[data-path-input-suffix]');
    await expect(boxes).toHaveCount(2);
    await expect(rest).toHaveText(['/2002 - Glass Harbour/CD1', '/2002 - Glass Harbour/CD2']);
    for (const at of [0, 1]) await expect(boxes.nth(at)).toHaveValue('X:/Music/Mira Vale');
    await expect(row('Harbour Nights').getByRole('button', { name: 'Approve', exact: true })).toBeEnabled();
    await onScreen(page, viewport, await group.locator('.edits-queue-move__field').all());

    await boxes.nth(1).fill('Y:/Shelf/Mira Vale');
    await boxes.nth(1).press('Tab');
    await expect.poll(() => page.evaluate(() => window.sent.map(([method, url, body]) => [method, url, body.local_track_id, body.parent_path])))
      .toEqual([['PUT', '/api/musicbrainz/corrections/move-target', 22, 'Y:/Shelf/Mira Vale']]);
    await expect(boxes.nth(1)).toHaveValue('Y:/Shelf/Mira Vale');
    await expect(rest.nth(1)).toHaveText('/2002 - Glass Harbour/CD2');
  });

  test(`EQ-DISCS: on ${name} a disc folder with no folder to go to says so and cannot be approved until one is named`, async ({ page }) => {
    const { row, boxes } = await mountDiscFolders(page, viewport, { second: { move_home: null } });
    const approve = row('Harbour Nights').getByRole('button', { name: 'Approve', exact: true });
    await expect(boxes.nth(1)).toHaveValue('');
    await expect(boxes.nth(1)).toHaveAttribute('placeholder', 'Folder for the album');
    await expect(approve).toBeDisabled();
    const reason = row('Harbour Nights').getByText('Choose a folder first').filter({ visible: true });
    await expect(reason).toHaveCount(1);
    await onScreen(page, viewport, [reason]);
    await expect(row('Harbour Mornings').getByRole('button', { name: 'Approve', exact: true })).toBeEnabled();

    await boxes.nth(1).fill('X:/Music/Mira Vale');
    await boxes.nth(1).press('Tab');
    await expect(approve).toBeEnabled();
    await expect(reason).toHaveCount(0);
  });

  test(`EQ-DISCS: on ${name} a disc folder that stays because of another album's files says why in its own row, inside the screen`, async ({ page }) => {
    const { group, row } = await mountDiscFolders(page, viewport, { second: { reason: DISC_STAYS } });
    const said = row('Harbour Nights').getByRole('status', { name: DISC_STAYS, exact: true }).filter({ visible: true });
    await expect(said).toHaveCount(1);
    await onScreen(page, viewport, [said]);
    await expect(row('Harbour Mornings').getByText(DISC_STAYS)).toHaveCount(0);
    await expect(row('Harbour Nights').getByRole('button', { name: 'Approve', exact: true })).toBeEnabled();
    await expect(group.locator('[data-edits-queue-move]')).toHaveCount(2);
  });

  test(`EQ-DISCS: on ${name} disc folders are read but not approved where moving files is not allowed`, async ({ page }) => {
    const { group, row, boxes } = await mountDiscFolders(page, viewport, { allowed: [] });
    for (const folder of ['Harbour Mornings', 'Harbour Nights']) {
      await expect(row(folder).getByText(folder).filter({ visible: true })).toHaveCount(1);
      await expect(row(folder).getByRole('button', { name: 'Approve', exact: true })).toHaveCount(0);
    }
    await expect(boxes).toHaveCount(0);
    await expect(group).not.toContainText('Move to');
    await onScreen(page, viewport, [row('Harbour Mornings'), row('Harbour Nights')]);
  });
}

// An open alert shows its whole text: the text's box lies in the alert's, and nothing covers it or cuts it off.
const readable = (alert) => alert.evaluate((node) => {
  const box = node.getBoundingClientRect();
  const text = node.querySelector('.small-alert__text').getBoundingClientRect();
  const points = [[text.left + 6, text.top + 9], [text.right - 18, text.top + 9], [text.left + 6, text.bottom - 9],
    [text.right - 18, text.bottom - 9], [box.left + box.width / 2, box.top + 2], [box.left + box.width / 2, box.bottom - 2]];
  return { inside: text.left >= box.left && text.right <= box.right + 1 && text.top >= box.top - 1 && text.bottom <= box.bottom + 1,
    wide: box.width >= 200, seen: points.every(([x, y]) => node.contains(document.elementFromPoint(x, y))) };
});

// At the end of its table: a reason of several lines in a table of that one row, which has no room under it and the
// least over it. The table cuts what leaves it.
const LONG_REASON = `${DISC_STAYS} Move the other album's files to a folder of their own, then approve this change again.`;
for (const [name, viewport] of VIEWPORTS) {
  for (const [where, allowed, told, alone] of [['over the Move to line', ['library.files.move'], DISC_STAYS, false],
    ['at the end of its table', [], LONG_REASON, true]]) {
    test(`EQ-DISCS: on ${name} the reason a disc folder stays opens whole ${where}, and the row keeps its height`, async ({ page }) => {
      const { row } = await mountDiscFolders(page, viewport, { allowed, second: { reason: told }, alone });
      const said = row('Harbour Nights').getByRole('status', { name: told, exact: true }).filter({ visible: true });
      const before = await row('Harbour Nights').boundingBox();
      await said.hover();
      await expect.poll(() => readable(said)).toEqual({ inside: true, wide: true, seen: true });
      if (alone) expect((await said.boundingBox()).height, 'a reason of several lines').toBeGreaterThanOrEqual(50);
      await onScreen(page, viewport, [said]);
      expect((await row('Harbour Nights').boundingBox()).height).toBeCloseTo(before.height, 0);
    });
  }

  test(`EQ-DISCS: on ${name} the Move to box in use has one frame, its own`, async ({ page }) => {
    const { boxes } = await mountDiscFolders(page, viewport);
    await boxes.first().click();
    await expect(boxes.first()).toBeFocused();
    await expect(boxes.first()).toHaveCSS('outline-style', 'none');
    await expect(page.locator('.ui-path-input').first()).toHaveCSS('outline-style', 'solid');
  });
}

test('EQ-DISCS: on desktop an artist of one long word wraps in its column and never runs into the album', async ({ page }) => {
  const { row } = await mountDiscFolders(page, VIEWPORTS[1][1], { artist: 'Miravalemiravalemiravalemiravale' });
  const spill = await row('Harbour Nights').locator('[data-cdt-column="artist"]')
    .evaluate((cell) => cell.scrollWidth - cell.clientWidth);
  expect(spill).toBeLessThanOrEqual(0);
});

for (const [name, viewport] of VIEWPORTS) {
  test(`EQ-OFFLINE: on ${name} a press with no connection says the change could not be saved, in no other words, and the row stays as it was`, async ({ page }) => {
    await mount(page, viewport);
    await showQueue(page);
    await page.evaluate(() => {
      window.toasts = [];
      window.showToast = (message) => window.toasts.push(message);
      window.fetch = async () => { throw new TypeError('Failed to fetch'); };
    });
    const row = kindGroup(page, 'track_title').locator('[data-edits-queue-row]').first();
    await row.getByRole('button', { name: 'Undo', exact: true }).click();
    await expect.poll(() => page.evaluate(() => window.toasts)).toEqual(['The change could not be saved.']);
    await expect(row.getByRole('button', { name: 'Undo', exact: true })).toBeEnabled();
    await expect(row.getByRole('button', { name: 'Redo', exact: true })).toHaveCount(0);
  });
}

test('EQ-OFFLINE: where the queue leaves no free spot on desktop, a failed press still shows its message at once, in the top right corner', async ({ page }) => {
  await mount(page);
  await showQueue(page);
  await page.evaluate(() => {
    document.body.insertAdjacentHTML('beforeend', '<div class="toast-layer" id="toast-layer"></div>');
    // Every spot of the dialog holds something to press, as in a queue that fills the window.
    document.querySelector('.utility-modal-dialog').insertAdjacentHTML('beforeend',
      '<span tabindex="0" aria-label="Rows" style="position:fixed;inset:0;pointer-events:none"></span>');
    window.fetch = async () => { throw new TypeError('Failed to fetch'); };
  });
  await page.addScriptTag({ path: path.join(root, 'music_app/static/js/runtime/notification-ui-helpers.js') });
  // A lesser message finds no spot: it waits unseen, and holds nothing back.
  await page.evaluate(() => showToast('Cover lookup slow', 'warning', 3200));
  const waiting = page.locator('.toast').filter({ hasText: 'Cover lookup slow' });
  await expect(waiting).toBeHidden();

  await kindGroup(page, 'track_title').locator('[data-edits-queue-row]').first().getByRole('button', { name: 'Undo', exact: true }).click();
  const said = page.locator('.toast').filter({ hasText: 'The change could not be saved.' });
  await expect(said).toBeVisible();
  await expect(said).toHaveCSS('opacity', '1');
  const box = await said.boundingBox();
  expect(box.y).toBeLessThanOrEqual(15);
  expect(box.x + box.width).toBeGreaterThanOrEqual(1440 - 17);
  expect(box.x + box.width).toBeLessThanOrEqual(1440);
  await expect(waiting).toBeHidden();
});

async function mountFlatQueue(page, { ready = true, albums = 150 } = {}) {
  await page.evaluate(async ([isReady, total]) => {
    document.querySelector('.utility-modal-dialog').style.height = '800px';
    document.querySelector('.utility-modal-body').style.height = '100%';
    const album = (index, artist = 'Glass Orchard') => ({ section: 'applied', album_key: `album ${index}`,
      album_title: `album ${String(index).padStart(3, '0')}`, artist_name: artist, rows: [{ field: 'title', disc_number: 1,
        track_number: 1, track_title: 'song', current_value: `song ${index}`, proposed_value: `Song ${index}`, kind: 'case',
        mode: 'auto', state: 'applied' }] });
    const run = (from, count, step = 1) => Array.from({ length: count }, (_, index) => album(from + index * step));
    window.toasts = [];
    window.showToast = (message) => window.toasts.push(message);
    window.flatReady = isReady;
    window.sent = [];
    window.fetch = async (url, options = {}) => {
      if (options.method === 'POST') window.sent.push(JSON.parse(options.body));
      const start = Number(new URL(url, 'http://queue').searchParams.get('after') || 0);
      const body = options.method === 'POST' ? { decided: 59 }
        : url.includes('/corrections/flat?') ? { albums: [...(start === 50 ? [album(10, 'Yarrow Lane')] : []), ...run(start, 50)],
          next_after: start + 50 < total ? String(start + 50) : null, reached: start >= 50 }
          : { write_count: 0, seen: '[31, "2026-12-27T10:00:00+00:00"]', settings: {}, flat_ready: window.flatReady, sections: {
            review: { kinds: [], pages: {} }, applied: { kinds: [{ kind: 'case', albums: total, rows: total }],
              pages: { case: { albums: run(0, 50, 3), next_after: null } } } } };
      return { ok: true, status: 200, json: async () => body };
    };
    Object.assign(editsQueue, { view: 'grouped', selected: new Set(), collapsed: new Set() });
    await loadUtilityEditsQueue(true);
  }, [ready, albums]);
}

// Flat reads one order from the top, so a Shift-click takes what stands between its two rows, without a message, also
// when an album in the range is renamed while it is open and comes again on the next page.
test('in Flat a Shift-click takes exactly the rows between its two, through a page that arrives and a renamed album', async ({ page }) => {
  await mount(page, { width: 1440, height: 900 });
  await mountFlatQueue(page);
  await page.locator('[data-edits-queue-view="flat"]').click();
  await expect(page.locator('[data-edits-queue-flat-count]')).toHaveText('150 changes');
  const row = (index) => page.locator('#edits-queue-flat [data-edits-queue-row]', { hasText: new RegExp(`Song ${index}(?!\\d)`) });
  const reveal = (index) => page.evaluate((at) => editsQueue.lists.get('flat').reveal(editsQueueListRows('flat')[at].id), index);
  const place = { position: { x: 4, y: 8 } };
  await holdRow(page, row(2));
  await expect(undoPair(page)).toHaveText('Undo selected (1)');

  // Album 10, on screen already, is renamed: the second page brings it again under its new name.
  await reveal(49);
  await expect.poll(() => page.evaluate(() => editsQueueListRows('flat').length)).toBeGreaterThanOrEqual(100);
  await reveal(60);
  await row(60).locator('[data-cdt-column="field"]').click({ ...place, modifiers: ['Shift'] });
  await expect(undoPair(page)).toHaveText('Undo selected (59)');
  expect(await page.evaluate(() => window.toasts), 'without a message').toEqual([]);

  await undoPair(page).click();
  await expect.poll(() => page.evaluate(() => window.sent.length)).toBe(1);
  const sent = await page.evaluate(() => window.sent);
  expect(sent[0].rests).toBeUndefined();
  expect(sent[0].rows.map((entry) => entry.album_key)).toEqual(Array.from({ length: 59 }, (_, index) => `album ${index + 2}`));
});

test('while the scroll bar is held Flat keeps its length through the rows that arrive, and lists them once it is let go', async ({ page }) => {
  await mount(page, { width: 1440, height: 900 });
  // More than Flat reads ahead from its top: a page is left to arrive while the bar is held.
  await mountFlatQueue(page, { albums: 600 });
  await page.locator('[data-edits-queue-view="flat"]').click();
  const loaded = () => page.evaluate(() => editsQueue.pages[EDITS_QUEUE_FLAT_PAGE]?.rows.length);
  await expect.poll(loaded).toBeGreaterThanOrEqual(50);
  await settleFrames(page);
  const height = () => page.evaluate(() => window.queueScroller.scrollHeight);
  const barHeld = () => page.evaluate(() => ProblematicFilesVirtualList.barHeld(editsQueue.drawn.tables));
  // The press lands beside the content, where the area's bar is.
  await page.evaluate(() => {
    window.queueScroller = document.querySelector('.edits-queue-controls').parentElement;
    while (!/(auto|scroll)/.test(getComputedStyle(queueScroller).overflowY)) queueScroller = queueScroller.parentElement;
    const box = queueScroller.getBoundingClientRect();
    queueScroller.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, buttons: 1, clientX: box.right, clientY: box.top + 20 }));
  });
  expect(await barHeld()).toBe(true);
  const [held, listed] = [await height(), await loaded()];
  expect(listed, 'a page is left to arrive').toBeLessThan(600);
  await page.evaluate(() => { editsQueue.lists.get('flat').reveal(editsQueueListRows('flat').at(-1).id); });
  await expect.poll(loaded, 'the next page came').toBeGreaterThan(listed);
  // What nobody asked for meanwhile: a kind's page, and the queue drawn again.
  await page.evaluate(() => { renderEditsQueueKind('case'); renderUtilityEditsQueue(); });
  await settleFrames(page);
  expect(await barHeld(), 'still held').toBe(true);
  expect(await height(), 'the bar stays as long as it was').toBe(held);

  await page.evaluate(() => document.dispatchEvent(new PointerEvent('pointermove', { bubbles: true, buttons: 0 })));
  await expect.poll(height, 'let go, the rows are listed').toBeGreaterThan(held + 1000);
});

test('EQ-READS: a kind whose rows came while the scroll bar was held is listed when the held bar is pulled to it', async ({ page }) => {
  await mountSlowQueue(page, { width: 1440, height: 900 });
  const last = await page.evaluate(() => editsQueue.kinds.at(-1).kind);
  // The bar is taken while the kinds below the screen are still being read.
  await page.evaluate(() => {
    window.queueScroller = document.querySelector('.edits-queue-controls').parentElement;
    while (!/(auto|scroll)/.test(getComputedStyle(queueScroller).overflowY)) queueScroller = queueScroller.parentElement;
    const box = queueScroller.getBoundingClientRect();
    queueScroller.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, buttons: 1, clientX: box.right, clientY: box.top + 20 }));
  });
  const barHeld = () => page.evaluate(() => ProblematicFilesVirtualList.barHeld(editsQueue.drawn.tables));
  expect(await barHeld()).toBe(true);
  expect(await page.evaluate((kind) => editsQueueKindPages(editsQueueGroup(kind)).length, last), 'the last kind is not read yet').toBe(0);
  await expect.poll(() => page.evaluate((kind) => editsQueueKindPages(editsQueueGroup(kind)).length, last),
    { message: 'its rows came', timeout: 15_000 }).toBe(2);
  await settleFrames(page);
  await expect(kindGroup(page, last).locator('[data-edits-queue-row]'), 'outside the screen it waits for the bar').toHaveCount(0);

  // Pulled to the end, still held.
  const length = () => page.evaluate(() => queueScroller.scrollHeight);
  const before = await length();
  await page.evaluate(() => { queueScroller.scrollTop = queueScroller.scrollHeight; });
  await expect(kindGroup(page, last).locator('[data-edits-queue-row]'), 'reached, it lists its rows').toHaveCount(6);
  await expect(kindGroup(page, last).getByText(LOADING_TEXT)).toHaveCount(0);
  expect(await barHeld(), 'still held').toBe(true);
  await settleFrames(page);
  expect(await length(), 'the queue keeps its length under the held bar, so the bar does not move').toBe(before);
  const shown = await page.evaluate((kind) => {
    const body = document.querySelector(`[data-edits-queue-kind-body="${kind}"]`);
    const row = body.querySelector('[data-edits-queue-row]').getBoundingClientRect();
    const room = body.getBoundingClientRect();
    return { inside: row.top >= room.top && row.bottom <= room.bottom, kept: body.style.height !== '' };
  }, last);
  expect(shown, 'its first row is inside the room the kind kept').toEqual({ inside: true, kept: true });

  // Let go: the kind takes its own height.
  await page.evaluate(() => window.dispatchEvent(new PointerEvent('pointerup', { bubbles: true })));
  await settleFrames(page);
  expect(await barHeld()).toBe(false);
  expect(await page.evaluate((kind) => document.querySelector(`[data-edits-queue-kind-body="${kind}"]`).style.height, last)).toBe('');
});

test('EQ-READS: a long kind keeps the room of the page the server brings, so the held bar pulled anywhere over it shows rows', async ({ page }) => {
  // Its first page is nine albums of 2,000, as the server ends a page at about 50 changes.
  const kind = 'album_title';
  await mountSlowQueue(page, { width: 1440, height: 900 }, { long: kind });
  await page.evaluate(async () => {
    // The bar is taken once a row was measured, in the same frame: before that no kind knows its room.
    while (!editsQueueRowStride) await new Promise(requestAnimationFrame);
    window.queueScroller = document.querySelector('.edits-queue-controls').parentElement;
    while (!/(auto|scroll)/.test(getComputedStyle(queueScroller).overflowY)) queueScroller = queueScroller.parentElement;
    const box = queueScroller.getBoundingClientRect();
    queueScroller.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, buttons: 1, clientX: box.right, clientY: box.top + 20 }));
  });
  expect(await page.evaluate((name) => editsQueueKindPages(editsQueueGroup(name)).length, kind), 'held before it is read').toBe(0);
  await expect(kindGroup(page, kind).locator('[data-edits-queue-kind-loading]')).toHaveAttribute('style', /min-height/);
  await expect.poll(() => page.evaluate((name) => editsQueueKindPages(editsQueueGroup(name)).length, kind), { timeout: 15_000 }).toBe(2);
  const length = () => page.evaluate(() => queueScroller.scrollHeight);
  const before = await length();
  const shown = [];
  for (const share of [0.2, 0.5, 0.8, 1, 0.5]) {
    shown.push(await page.evaluate(async ({ name, at }) => {
      const body = () => document.querySelector(`[data-edits-queue-kind-body="${name}"]`).getBoundingClientRect();
      const middle = () => (editsQueueVisibleTop() + queueScroller.getBoundingClientRect().bottom) / 2;
      // The place of the kind at this share of its height comes to the middle of the area, its ends a row's height inside.
      const place = () => body().top + Math.min(Math.max(at * body().height, 90), body().height - 90);
      queueScroller.scrollTop += place() - middle();
      for (let frame = 0; frame < 4; frame += 1) await new Promise(requestAnimationFrame);
      return Boolean(document.elementFromPoint(body().left + body().width / 2, place())?.closest('[data-edits-queue-row]'));
    }, { name: kind, at: share }));
  }
  expect(shown, 'a row wherever the kind is looked at').toEqual([true, true, true, true, true]);
  expect(await page.evaluate(() => ProblematicFilesVirtualList.barHeld(editsQueue.drawn.tables)), 'still held').toBe(true);
  expect(Math.abs(await length() - before), 'the queue keeps its length under the held bar').toBeLessThanOrEqual(1);
});

test('EQ-READS: the last kind listed under a bar held at the end of the queue leaves the queue at its end', async ({ page }) => {
  await mountSlowQueue(page, { width: 1440, height: 900 }, { long: 'sequence_title', held: true });
  expect(await page.evaluate(() => editsQueue.kinds.at(-1).kind), 'the long kind is the last').toBe('sequence_title');
  await expect.poll(() => page.evaluate(() => editsQueueKindPages(editsQueueGroup('sequence_title')).length), { timeout: 15_000 }).toBe(2);
  await settleFrames(page);
  const rows = kindGroup(page, 'sequence_title').locator('[data-edits-queue-row]');
  await expect(rows, 'read, and not reached yet').toHaveCount(0);

  // Its rows take the place of the loading line with the queue at its end: the browser must find no moment to scroll it back.
  const at = await page.evaluate(() => { queueScroller.scrollTop = queueScroller.scrollHeight; return Math.round(queueScroller.scrollTop); });
  await expect(rows.first()).toBeAttached();
  await settleFrames(page);
  expect(await page.evaluate(() => Math.round(queueScroller.scrollTop)), 'the queue stays at its end').toBe(at);
  // The kinds kept the room of their rows before the first one came: none is cut off under the held bar.
  await expect(rows.last()).toBeInViewport({ ratio: 0.9 });
  await expect(rows.last()).toContainText('applied sequence_title 8');
  const cut = await page.evaluate(() => [...document.querySelectorAll('[data-edits-queue-kind-body]')]
    .filter((body) => body.querySelector('.compact-data-table')?.getBoundingClientRect().bottom > body.getBoundingClientRect().bottom + 1)
    .map((body) => body.dataset.editsQueueKindBody));
  expect(cut, 'no kind is cut off').toEqual([]);
});

test('EQ-READS: a kind listed at another width measures its row and its column names anew, and the kinds still loading take that room', async ({ page }) => {
  await mountSlowQueue(page, { width: 1440, height: 900 }, { closed: ['spacing', 'sequence_title'] });
  await expect(kindGroup(page, 'case').locator('[data-edits-queue-row]')).toHaveCount(6);
  const measured = () => page.evaluate(() => ({ row: editsQueueRowStride, names: editsQueueTableRoom, width: editsQueueMeasuredWidth }));
  const wide = await measured();
  expect(wide.names, 'the wide table has its line of column names').toBeGreaterThan(20);
  await expect.poll(() => page.evaluate(() => editsQueue.pageReads.size), { timeout: 15_000 }).toBe(0);

  await page.setViewportSize({ width: 390, height: 844 });
  // One kind waits for its rows meanwhile.
  await page.evaluate(() => {
    const group = editsQueueGroup('sequence_title');
    const slot = document.querySelector('[data-edits-queue-kind-body="sequence_title"]');
    slot.outerHTML = buildEditsQueueKindTableHtml({ ...group });
  });
  const spacing = kindGroup(page, 'spacing');
  await spacing.locator('summary').click();
  await expect(spacing.locator('[data-edits-queue-row]')).toHaveCount(6);
  const narrow = await measured();
  expect(narrow.width).toBeLessThan(wide.width);
  const real = await spacing.evaluate((node) => {
    const [table, body] = ['.compact-data-table', '.compact-data-table-body'].map((name) => node.querySelector(name).getBoundingClientRect());
    return { names: table.height - body.height, row: node.querySelectorAll('[data-edits-queue-row]')[1].getBoundingClientRect().height };
  });
  expect(Math.abs(narrow.names - real.names), 'the column names as they are now').toBeLessThanOrEqual(1);
  expect(Math.abs(narrow.row - real.row), 'the row as it is now').toBeLessThanOrEqual(1);
  const waiting = await kindGroup(page, 'sequence_title').locator('[data-edits-queue-kind-loading]').evaluate((node) => parseFloat(node.style.minHeight));
  expect(Math.abs(waiting - (6 * narrow.row + narrow.names)), 'and the kind still loading keeps that room').toBeLessThanOrEqual(1);
});

test('Flat changes over to its stored order with the next read, and the first row on screen stays where it is', async ({ page }) => {
  await mount(page, { width: 1440, height: 900 });
  await mountFlatQueue(page, { ready: false });
  await page.locator('[data-edits-queue-view="flat"]').click();
  // Only every third change is loaded with its kind: the stored order puts many rows above the one at the top.
  await page.evaluate(() => editsQueue.lists.get('flat').reveal(editsQueueListRows('flat').find((row) => row.proposed_value === 'Song 90').id));
  await page.locator('#edits-queue-flat [data-edits-queue-row]', { hasText: /Song 90(?!\d)/ })
    .evaluate((node) => node.scrollIntoView({ block: 'center' }));
  expect(await page.evaluate(() => editsQueueListRows('flat').length)).toBe(50);
  const first = () => page.evaluate(() => {
    const row = [...document.querySelectorAll('#edits-queue-flat [data-edits-queue-row]')]
      .find((node) => node.getBoundingClientRect().bottom > editsQueueVisibleTop());
    return { id: row.dataset.editsQueueRow, top: Math.round(row.getBoundingClientRect().top) };
  });
  const before = await first();
  expect(await page.evaluate((id) => editsQueueListRows('flat').findIndex((row) => row.id === id), before.id)).toBeGreaterThan(10);

  await page.evaluate(async () => { window.flatReady = true; await loadUtilityEditsQueue(true); });
  await expect.poll(() => page.evaluate(() => editsQueueListRows('flat').length)).toBeGreaterThanOrEqual(100);
  await expect(page.locator('[data-edits-queue-flat-count]')).toHaveText('150 changes');
  expect(await first()).toEqual(before);
  // The rows around it are now the stored order's: the next album follows it.
  expect(await page.evaluate((id) => { const rows = editsQueueListRows('flat'); const at = rows.findIndex((row) => row.id === id);
    return Number(rows[at + 1].album_key.slice(6)) - Number(rows[at].album_key.slice(6)); }, before.id)).toBe(1);

  // A decision draws the list again: it stays there too.
  await page.locator('#edits-queue-flat [data-edits-queue-row]', { hasText: /Song 80(?!\d)/ }).getByRole('button', { name: 'Undo', exact: true }).click();
  await expect.poll(() => page.evaluate(() => window.sent.length)).toBe(1);
  await expect.poll(() => page.evaluate(() => editsQueue.busy)).toBeFalsy();
  expect(await first()).toEqual(before);
});

// The kinds below a long one fit under its end, so at the page's very end that end stays on screen however far the user
// scrolls down. Its next page arrives there without moving anything; one more push down lists it, and so on to its end.
for (const by of ['wheel', 'scroll bar']) {
  test(`R27: a user who only scrolls down with the ${by} comes to every row of a long kind above short ones`, async ({ page }) => {
    await mount(page, { width: 1440, height: 900 });
    await page.evaluate(async () => {
      document.querySelector('.utility-modal-dialog').style.height = '800px';
      document.querySelector('.utility-modal-body').style.height = '100%';
      const albums = (kind, count, offset = 0) => Array.from({ length: count }, (_, index) => ({
        album_key: `${kind} ${offset + index}`, album_title: `${kind} album ${offset + index}`, artist_name: 'Glass Orchard',
        rows: [{ field: 'title', disc_number: 1, track_number: 1, track_title: `song ${offset + index}`,
          current_value: `song ${offset + index}`, proposed_value: `Song ${offset + index}`, kind, state: 'applied' }] }));
      // Each next page of the long kind waits until the test lets it through.
      window.pageGates = [];
      let pagesRead = 0;
      window.fetch = async (url) => {
        const paged = /edits\/case\?/.test(url);
        if (paged) await new Promise((resolve) => window.pageGates.push(resolve));
        if (paged) pagesRead += 1;
        const body = paged ? { albums: albums('case', 50, 50 * pagesRead), next_after: pagesRead < 3 ? '["x","y"]' : null }
          : { write_count: 0, settings: {}, sections: { review: { kinds: [], pages: {} }, applied: {
            kinds: [{ kind: 'case', albums: 200, rows: 200 }, { kind: 'spacing', albums: 4, rows: 4 }],
            pages: { case: { albums: albums('case', 50), next_after: '["x","49"]' },
              spacing: { albums: albums('spacing', 4), next_after: null } } } } };
        return { ok: true, status: 200, json: async () => body };
      };
      Object.assign(editsQueue, { selected: new Set(), collapsed: new Set() });
      await loadUtilityEditsQueue(true);
      window.queueScroller = document.querySelector('#utility-problematic-detail');
    });
    const settled = () => page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    const atEnd = () => page.evaluate(() => queueScroller.scrollHeight - queueScroller.clientHeight - queueScroller.scrollTop <= 1);
    const rowsRead = () => page.evaluate(() => editsQueue.pages['applied:case'].rows.length);
    const row = (index) => page.locator(`[data-edits-queue-row^='["case ${index}"']`);
    const heading = page.locator('[data-edits-queue-kind-group="spacing"] > summary');
    const bar = (type) => page.evaluate((name) => {
      const box = queueScroller.getBoundingClientRect();
      queueScroller.dispatchEvent(new PointerEvent(name, { bubbles: true, buttons: name === 'pointerdown' ? 1 : 0,
        clientX: box.right, clientY: box.top + 20 }));
    }, type);
    const down = async () => {
      if (by === 'wheel') {
        await page.mouse.wheel(0, 1500);
      } else {
        await page.evaluate(() => { queueScroller.scrollTop = queueScroller.scrollHeight; });
      }
      await settled();
    };
    const pageArrives = async () => {
      await expect.poll(() => page.evaluate(() => window.pageGates.length), 'the next page is asked for').toBe(1);
      const before = await rowsRead();
      await page.evaluate(() => window.pageGates.shift()());
      await expect.poll(rowsRead).toBe(before + 50);
      await settled();
    };
    await page.mouse.move(700, 500);

    for (let listed = 50; listed < 200; listed += 50) {
      if (by === 'scroll bar') await bar('pointerdown');
      for (let turns = 0; turns < 40 && !await atEnd(); turns += 1) await down();
      expect(await atEnd(), 'the page is at its very end').toBe(true);
      await expect(row(listed - 1), 'and shows the last row listed').toBeInViewport();
      const place = await heading.boundingBox();
      // The bar is let go after the page arrived, and once before it.
      const letGoFirst = by === 'scroll bar' && listed === 100;
      if (letGoFirst) await bar('pointerup');
      if (letGoFirst) await settled();
      await pageArrives();
      if (!letGoFirst) {
        await expect(row(listed), 'the page that arrived waits').toHaveCount(0);
        expect((await heading.boundingBox()).y, 'and moves nothing').toBe(place.y);
        if (by === 'wheel') await page.mouse.wheel(0, 100);
        else await bar('pointerup');
      }
      await expect(row(listed), 'the push down lists it: its first row follows the last one').toBeInViewport();
    }
    for (let turns = 0; turns < 40 && !await atEnd(); turns += 1) await down();
    await expect(row(199), 'the long kind\'s last row').toBeInViewport();
    await expect(heading).toBeInViewport();
  });
}

// Kinds are listed by name, so long kinds stand above others. One the user has scrolled past asked for its next page
// while its end was still near: the page arrives above everything on screen. What is on screen stays where it is, the
// kind reads no further while it is out of view, and reads on once its end is back.
test('R27: a page arriving in a long kind the user scrolled past never moves what is on screen, and it reads no further until its end is back', async ({ page }) => {
  await mount(page, { width: 1440, height: 900 });
  await page.evaluate(async () => {
    document.querySelector('.utility-modal-dialog').style.height = '800px';
    document.querySelector('.utility-modal-body').style.height = '100%';
    const album = (kind, index) => ({ album_key: `${kind} ${index}`, album_title: `${kind} album ${index}`,
      artist_name: 'Glass Orchard', rows: [{ field: 'title', disc_number: 1, track_number: 1, track_title: `song ${index}`,
        current_value: `song ${index}`, proposed_value: `Song ${index}`, kind, state: 'applied' }] });
    const albums = (kind, count, offset = 0) => Array.from({ length: count }, (_, index) => album(kind, offset + index));
    // Each next page of the long kind waits until the test lets it through.
    window.pageGates = [];
    let pagesRead = 0;
    window.fetch = async (url) => {
      const paged = /edits\/case\?/.test(url);
      if (paged) await new Promise((resolve) => window.pageGates.push(resolve));
      if (paged) pagesRead += 1;
      const kinds = [['case', 900], ['punctuation', 30], ['small_edit', 3], ['spacing', 30]];
      const body = paged ? { albums: albums('case', 50, 50 * pagesRead), next_after: '["x","y"]' }
        : { write_count: 0, settings: {}, sections: { review: { kinds: [], pages: {} }, applied: {
          kinds: kinds.map(([kind, count]) => ({ kind, albums: count, rows: count })),
          pages: Object.fromEntries(kinds.map(([kind, count]) => [kind, { albums: albums(kind, Math.min(50, count)),
            next_after: count > 50 ? '["x","49"]' : null }])) } } };
      return { ok: true, status: 200, json: async () => body };
    };
    Object.assign(editsQueue, { selected: new Set(), collapsed: new Set() });
    await loadUtilityEditsQueue(true);
  });
  const settled = () => page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  const rowsRead = () => page.evaluate(() => editsQueue.pages['applied:case'].rows.length);
  const waiting = () => page.evaluate(() => window.pageGates.length);
  const firstRowInView = () => page.evaluate(() => {
    const below = document.querySelector('.edits-queue-controls').getBoundingClientRect().bottom + 4;
    const row = [...document.querySelectorAll('[data-edits-queue-row]')].find((item) => item.getBoundingClientRect().top >= below);
    return { id: row.getAttribute('data-edits-queue-row'), top: row.getBoundingClientRect().top };
  });
  // Scrolls until `past` rows of the kind below the long one are above the controls (negative: rows of the long kind
  // still in view), and names the first whole row in view and its place.
  const placeAt = async (past) => {
    await page.evaluate((rows) => {
      const list = document.querySelector('#edits-queue-punctuation .compact-data-table-body');
      const scroller = document.querySelector('#utility-problematic-detail');
      const pinned = document.querySelector('.edits-queue-controls').getBoundingClientRect().bottom;
      const { height } = document.querySelector('[data-edits-queue-row]').getBoundingClientRect();
      scroller.scrollTop += list.getBoundingClientRect().top + rows * height - pinned;
    }, past);
    await settled();
    return firstRowInView();
  };
  const nextPageArrives = async () => {
    const before = await rowsRead();
    await page.evaluate(() => window.pageGates.shift()());
    await expect.poll(rowsRead).toBe(before + 50);
  };

  await expect.poll(waiting, 'the long kind, its end near the screen, asks for its next page').toBe(1);
  let row = await placeAt(3);
  expect(row.id, 'the user scrolled on into the kind below').toContain('punctuation');
  expect(await rowStrayed(page, row, nextPageArrives), 'the page arrives above the screen').toBeLessThanOrEqual(1);
  expect(await rowsRead(), 'the page is listed').toBe(100);
  expect(await waiting(), 'scrolled past, the long kind reads no further').toBe(0);

  // The long kind's last row half hidden behind the controls is no row in view.
  const heading = page.locator('[data-edits-queue-kind-group="small_edit"] > summary');
  await placeAt(-6);
  await expect.poll(waiting, 'its end back in view, it reads on').toBe(1);
  await page.evaluate(() => {
    const list = document.querySelector('#edits-queue-case .compact-data-table-body');
    const scroller = document.querySelector('#utility-problematic-detail');
    scroller.scrollTop += list.getBoundingClientRect().bottom - 18 - document.querySelector('.edits-queue-controls').getBoundingClientRect().bottom;
  });
  await settled();
  row = await firstRowInView();
  expect(row.id, 'the first whole row is the kind below\'s').toContain('punctuation');
  expect(await rowStrayed(page, row, nextPageArrives), 'the page arrives just above the controls').toBeLessThanOrEqual(1);

  // A kind two places below the long one, closed and opened as a page of the long one arrives above.
  await placeAt(-6);
  await expect.poll(waiting, 'and again').toBe(1);
  row = await placeAt(20);
  await expect(heading).toBeInViewport();
  const headingTop = (await heading.boundingBox()).y;
  expect(await rowStrayed(page, row, async () => { await heading.click(); await nextPageArrives(); }),
    'a kind below closed as the page arrives').toBeLessThanOrEqual(1);
  expect(Math.abs((await heading.boundingBox()).y - headingTop), 'its heading keeps its place').toBeLessThanOrEqual(1);
  expect(await rowStrayed(page, row, () => heading.click()), 'and opened again').toBeLessThanOrEqual(1);
  expect(Math.abs((await heading.boundingBox()).y - headingTop), 'its heading still keeps its place').toBeLessThanOrEqual(1);
  expect(await waiting(), 'nothing more was asked while past').toBe(0);

  // The long kind ends on screen, the next kind's heading below it: a heading clicked while a page arrives stays
  // where it was clicked, as do the long kind's rows. The page's rows show once the long kind's end left the screen.
  await placeAt(-6);
  await expect.poll(waiting, 'its end back in view, it reads on').toBe(1);
  row = await firstRowInView();
  expect(row.id, 'the long kind still has rows in view').toContain('"case ');
  const next = page.locator('[data-edits-queue-kind-group="punctuation"] > summary');
  await expect(next).toBeInViewport();
  const nextTop = (await next.boundingBox()).y;
  const caseHeight = () => page.locator('#edits-queue-case').evaluate((table) => table.getBoundingClientRect().height);
  const height = await caseHeight();
  expect(await rowStrayed(page, row, nextPageArrives), 'a page arriving before the click: the rows on screen').toBeLessThanOrEqual(1);
  expect(Math.abs((await next.boundingBox()).y - nextTop), 'and the next kind\'s heading, about to be clicked').toBeLessThanOrEqual(1);
  await expect.poll(waiting, 'it still reads ahead').toBe(1);
  for (const step of ['closed', 'opened']) {
    expect(await rowStrayed(page, row, async () => { await next.click(); if (step === 'closed') await nextPageArrives(); }),
      `the next kind ${step}: the rows above it`).toBeLessThanOrEqual(1);
    expect(Math.abs((await next.boundingBox()).y - nextTop), `the next kind ${step}: its heading`).toBeLessThanOrEqual(1);
  }
  expect(await caseHeight(), 'the arrived rows wait').toBe(height);
  // With its end on screen it reads ahead what the next screens need, no more.
  const readSoFar = await rowsRead();
  for (let page = 0; page < 6 && await waiting(); page += 1) {
    await nextPageArrives();
    await settled();
  }
  expect(await waiting(), 'the reading ahead ends by itself').toBe(0);
  expect(await rowsRead() - readSoFar).toBeLessThanOrEqual(200);
  expect(await caseHeight(), 'and its rows still wait').toBe(height);
  await page.evaluate(() => { document.querySelector('#utility-problematic-detail').scrollTop -= window.innerHeight; });
  await expect.poll(caseHeight, 'its end off the screen, they are listed').toBeGreaterThan(height + 1000);

  // The last kind closes near the page's end, and a page arrives above the screen: the room it leaves is not used up.
  await placeAt(-6);
  await expect.poll(waiting, 'its end back in view, it reads on').toBe(1);
  const last = page.locator('[data-edits-queue-kind-group="spacing"] > summary');
  await last.evaluate((summary) => {
    const scroller = document.querySelector('#utility-problematic-detail');
    scroller.scrollTop += summary.getBoundingClientRect().top - 500;
  });
  await settled();
  row = await firstRowInView();
  const lastTop = (await last.boundingBox()).y;
  expect(await rowStrayed(page, row, async () => { await last.click(); await nextPageArrives(); }),
    'the last kind closed as a page arrives above').toBeLessThanOrEqual(1);
  expect(Math.abs((await last.boundingBox()).y - lastTop), 'and its heading').toBeLessThanOrEqual(1);
});

// Grouped and Flat are peer options: whichever is selected is solid green, as the main action button. An On/Off
// Text Switch keeps its neutral Off.
test('R6: the Edits Queue view switch shows Grouped and Flat selected in green; an On/Off switch keeps a neutral Off', async ({ page }) => {
  await mount(page);
  await showQueue(page);
  const controls = page.locator('#utility-problematic-detail .edits-queue-controls');
  const colours = (selector) => page.evaluate((target) => {
    const probe = document.createElement('button');
    probe.className = 'ui-button ui-button--primary';
    document.body.append(probe);
    const primary = getComputedStyle(probe).backgroundColor;
    probe.remove();
    return { primary, selected: getComputedStyle(document.querySelector(target)).backgroundColor };
  }, selector);
  for (const name of ['Flat', 'Grouped']) {
    await controls.getByRole('button', { name, exact: true }).click();
    await expect(controls.getByRole('button', { name, exact: true })).toHaveAttribute('aria-pressed', 'true');
    const { primary, selected } = await colours('.edits-queue-controls .ui-text-switch__option[aria-pressed="true"]');
    expect(selected, `${name} selected`).toBe(primary);
  }
  // Auto submit bulks: its switch sits right after its text, and the pair sits at the right of the controls,
  // just before Write to files, which its filter button follows as the controls' last part.
  const auto = await page.evaluate(() => {
    const button = document.getElementById('edits-queue-auto-submit');
    const text = button.querySelector('span:not([class])').getBoundingClientRect();
    const track = button.querySelector('.gallery-switch__track').getBoundingClientRect();
    const box = button.getBoundingClientRect();
    const controls = document.querySelector('.edits-queue-controls').getBoundingClientRect();
    const write = [...document.querySelectorAll('.edits-queue-controls button')]
      .find((node) => /^Write to files/.test(node.textContent.trim())).getBoundingClientRect();
    const top = document.querySelector('[data-edits-queue-top]').getBoundingClientRect();
    return { gap: track.left - text.right, slack: box.width - (track.right - text.left), sameLine: Math.abs((text.top + text.bottom) - (track.top + track.bottom)) / 2,
      toWrite: write.left - box.right, writeEnd: controls.right - write.right, afterTop: box.left - top.right };
  });
  expect(auto.gap, 'the switch follows its text closely').toBeGreaterThanOrEqual(4);
  expect(auto.gap, 'the switch follows its text closely').toBeLessThanOrEqual(12);
  expect(auto.slack, 'no stretch inside the switch').toBeLessThanOrEqual(20);
  expect(auto.sameLine, 'text and switch share a line').toBeLessThanOrEqual(2);
  expect(auto.toWrite, 'the pair sits just before Write to files').toBeGreaterThanOrEqual(0);
  expect(auto.toWrite, 'the pair sits just before Write to files').toBeLessThanOrEqual(24);
  expect(Math.abs(auto.writeEnd), 'Write to files ends the controls on the right').toBeLessThanOrEqual(1);
  // With both filter buttons the line is full: the controls' own gap is what is left between the two halves.
  expect(auto.afterTop, 'the selection actions stay on the left').toBeGreaterThanOrEqual(15);
  await page.evaluate(() => {
    const host = document.createElement('div');
    host.id = 'on-off-switch';
    host.innerHTML = ButtonComponent.renderTextSwitch({ label: 'Setting', attribute: 'data-setting', on: false });
    document.querySelector('#utility-problematic-detail').append(host);
  });
  const { primary, selected } = await colours('#on-off-switch .ui-text-switch__option--off[aria-pressed="true"]');
  expect(selected, 'an On/Off switch shows Off neutral').not.toBe(primary);
});

for (const modifier of ['Shift', 'ControlOrMeta']) {
  test(`a row selected with ${modifier} held shows its selection alone, with no frame around it; the keyboard still draws its own`, async ({ page }) => {
    await mount(page);
    await showQueue(page);
    const [first, second] = [listedRow(page, 'Copper Hills'), listedRow(page, 'Night Ferry', 'Quay Choir')];
    await holdRow(page, first);
    await second.locator('[data-cdt-column="field"]').click({ position: { x: 4, y: 8 }, modifiers: [modifier] });
    for (const row of [first, second]) {
      await expect(row).toHaveClass(/album-track-table__row--selected/);
      await expect(row).toHaveCSS('outline-style', 'none');
    }
    // Tab goes on into the row and Shift+Tab back to it: the keyboard's place shows.
    await page.keyboard.press('Tab');
    await page.keyboard.press('Shift+Tab');
    const framed = await page.evaluate(() => {
      const row = document.activeElement.closest('[data-edits-queue-row]');
      return row && getComputedStyle(row).outlineStyle !== 'none';
    });
    expect(framed, 'the keyboard\'s own frame').toBe(true);
  });
}

test('a solid button keeps its colour under the pointer and glows', async ({ page }) => {
  await mount(page);
  // The app loads the buttons' style sheet after the page's own ones (appearance-bootstrap.html); `mount` loads it first.
  await page.addStyleTag({ path: path.join(root, 'music_app/static/css/button-component.css') });
  await showQueue(page);
  const solid = page.locator('#utility-problematic-detail .ui-button--primary:not(:disabled)').filter({ visible: true });
  const count = await solid.count();
  expect(count, 'solid buttons in the queue').toBeGreaterThan(0);
  // The colour as drawn, in 0 to 255, however the style sheet names it.
  const look = (button) => button.evaluate((node) => {
    const canvas = document.createElement('canvas').getContext('2d', { willReadFrequently: true });
    canvas.fillStyle = getComputedStyle(node).backgroundColor;
    canvas.fillRect(0, 0, 1, 1);
    return { colour: [...canvas.getImageData(0, 0, 1, 1).data], shadow: getComputedStyle(node).boxShadow };
  });
  for (let index = 0; index < count; index += 1) {
    const button = solid.nth(index);
    await page.mouse.move(0, 0);
    await page.waitForTimeout(250);
    const plain = await look(button);
    await button.hover();
    await page.waitForTimeout(250);
    const under = await look(button);
    expect(under.colour[3], 'as solid as before').toBe(255);
    // A little lighter at most: 12 percent of white moves no channel further than 31.
    for (const channel of [0, 1, 2]) expect(Math.abs(under.colour[channel] - plain.colour[channel])).toBeLessThanOrEqual(31);
    expect(plain.shadow).toBe('none');
    expect(under.shadow, 'it glows').toMatch(/\b0px 0px [1-9]\d*px/);
  }
});

// Redo of an undone change, in the queue and in Problematic Files.
// Watches every row but the decided ones, in every frame and every change of the page between two, until `stop`: a row
// that is another node, or a button that is switched off or on, is reported by its text.
// `renamed`: rows of a decided row's album, drawn anew with the name it gives; their buttons stay as they are too.
async function watchOtherRows(page, decided, renamed = []) {
  await page.evaluate(([ids, named]) => {
    const table = document.querySelector('.edits-queue-tables');
    const others = [...table.querySelectorAll('[data-edits-queue-row]')].filter((row) => !ids.includes(row.dataset.editsQueueRow));
    const off = (row) => [...row.querySelectorAll('button')].map((button) => button.disabled).join();
    const before = others.map((row) => ({ row, id: row.dataset.editsQueueRow, off: off(row), html: row.querySelector('[data-cdt-column="actions"]').textContent }));
    const changed = new Set();
    let frames = 0;
    let going = true;
    const look = () => before.forEach(({ row, id, off: was, html }) => {
      const now = table.querySelector(`[data-edits-queue-row="${CSS.escape(id)}"]`);
      if (!now || (now !== row && !named.includes(id))) changed.add(`another node: ${row.textContent}`);
      else if (off(now) !== was || now.querySelector('[data-cdt-column="actions"]').textContent !== html) changed.add(`its buttons: ${row.textContent}`);
    });
    const observer = new MutationObserver((records) => records.forEach((record) => {
      const own = others.find((row) => row.contains(record.target));
      if (own && record.attributeName === 'disabled') changed.add(`its buttons: ${own.textContent}`);
      [...record.removedNodes].filter((node) => others.some((row) => !named.includes(row.dataset.editsQueueRow) && node.contains(row))).forEach((node) => changed.add(`taken off: ${node.textContent}`));
    }));
    observer.observe(document.getElementById('utility-problematic-detail'), { subtree: true, childList: true, attributes: true });
    const sample = () => { look(); frames += 1; if (going) requestAnimationFrame(sample); };
    requestAnimationFrame(sample);
    window.otherRows = () => { going = false; look(); observer.disconnect(); return { rows: others.length, frames, changed: [...changed] }; };
  }, [decided, renamed]);
  return () => page.evaluate(() => window.otherRows());
}

// The example queue in a view, its decisions answered when the test lets them go (window.answers), in their order asked.
async function showHeldQueue(page, view) {
  await mount(page);
  await showQueue(page);
  await page.evaluate(() => {
    // As a read brings them: new rows, never a row changed where it stands (a list is drawn again for new rows only).
    Object.values(editsQueue.pages).forEach((queued) => {
      queued.rows = queued.rows.map((row) => ({ ...row, mode: row.section === 'applied' ? 'auto' : 'review' }));
    });
    renderUtilityEditsQueue();
    window.toasts = [];
    window.showToast = (message) => window.toasts.push(message);
    window.answers = [];
    const counts = window.fetch;
    window.fetch = (url, options = {}) => (options.method === 'POST' ? new Promise((resolve) => {
      window.answers.push((status = 200) => resolve({ ok: status === 200, status,
        json: async () => (status === 200 ? { decided: JSON.parse(options.body).rows.length } : { detail: 'The change was refused.' }) }));
    }) : counts(url, options));
  });
  if (view === 'Flat') await page.getByRole('button', { name: 'Flat', exact: true }).click();
  await expect(page.locator('[data-edits-queue-row]')).toHaveCount(9);
}

for (const [name, viewport] of [['a phone (390 px)', { width: 390, height: 844, phone: true }],
  ['a small window (1024 px)', { width: 1024, height: 800 }], ['desktop (1440 px)', { width: 1440, height: 900 }]]) {
  test(`EQ-WRITTEN: a row's buttons alone tell its state, on one line or a phone's two, and it says what the app shows and the file holds, on ${name}`, async ({ page }, testInfo) => {
    await mount(page, viewport);
    await require('./appearanceFixture').applyFixtureAppearance(page, { palette_id: 'black', panel_index: 0 });
    await page.evaluate(() => {
      window.AlbumHavenCapabilities = { ...window.AlbumHavenCapabilities, allows: () => true };
      const row = (number, from, to, given) => {
        const made = { section: 'applied', album_key: 'ferry', album_title: 'Night Ferry', artist_name: 'Harbor Lights', field: 'title',
          disc_number: 1, track_number: number, track_title: from, current_value: from, proposed_value: to, kind: given.section ? 'track_title' : 'case',
          release_mbid: '00000000-0000-4000-8000-0000000000c2', ...given };
        return { ...made, id: editsQueueRowId(made) };
      };
      const applied = [row(1, 'lantern song', 'Lantern Song', { state: 'applied', to_write: true }),
        row(5, 'low tide', 'Low Tide', { state: 'written', undo_ref: 'tags:12' }),
        row(6, 'ferry bell', 'Ferry Bell', { state: 'undone' }),
        row(7, 'the long way over the copper hills', 'The Long Way Over the Copper Hills', { state: 'written', undo_ref: 'tags:12' })];
      // Capitals alone apply by themselves: only another title waits for its Approve.
      const review = [row(2, 'Harbour Song', 'Quiet Water', { section: 'review', state: 'pending', shown: true }),
        row(3, 'the window', 'Only at First Light', { section: 'review', state: 'pending', shown: false }),
        row(4, 'Old Mine Road', 'Copper Hills', { section: 'review', state: 'approved', to_write: true })];
      const kinds = (rows) => [{ kind: rows[0].kind, albums: 1, rows: rows.length }];
      Object.assign(editsQueue, { settings: { auto_submit_bulks: false, next_run_at: null }, writeCount: 2, selected: new Set(),
        sections: { review: kinds(review), applied: kinds(applied) }, kinds: [{ kind: 'track_title', albums: 1, rows: 3, sections: ['review'] },
          { kind: 'case', albums: 1, rows: 4, sections: ['applied'] }],
        pages: { 'review:track_title': { rows: review, nextAfter: null }, 'applied:case': { rows: applied, nextAfter: null } } });
      renderUtilityEditsQueue();
    });
    const detail = page.locator('#utility-problematic-detail');
    const rows = detail.locator('[data-edits-queue-row]');
    await expect(rows).toHaveCount(7);
    // No word stands for what a button tells.
    await expect(rows.getByText(/\b(Waiting|Approved|Written)\b/)).toHaveCount(0);
    for (const [song, label, buttons, where, approved] of [['Lantern Song', 'Applied', ['Undo'], 'App: new · File: at the next write'],
      ['Quiet Water', null, ['Approve', 'Undo'], 'App: new · File: old', false],
      ['Only at First Light', null, ['Approve', 'Undo'], 'App: old · File: old', false],
      ['Copper Hills', null, ['Approve', 'Undo'], 'App: new · File: at the next write', true],
      ['Low Tide', null, ['Undo write', 'Undo'], 'App: new · File: new'],
      ['Ferry Bell', 'Undone', ['Redo'], 'App: old · File: old'],
      ['The Long Way Over', null, ['Undo write', 'Undo'], 'App: new · File: new']]) {
      const row = rows.filter({ hasText: song }).first();
      const actions = row.locator('[data-cdt-column="actions"]');
      await expect(actions.getByRole('button')).toHaveText(buttons);
      await expect(actions.locator('.ui-status-badge')).toHaveText(label ? [label] : []);
      if (approved !== undefined) {
        const approve = actions.getByRole('button', { name: 'Approve', exact: true });
        await expect(approve).toHaveAttribute('aria-pressed', String(approved));
        await expect(approve).toHaveClass(approved ? /ui-button--primary/ : /ui-button--tonal/);
      }
      if (buttons[0] === 'Undo write') {
        await expect(actions.getByRole('button', { name: 'Undo write: this change is written to its file', exact: true })).toBeVisible();
      }
      // The label and the buttons, nothing else, inside the cell and clear of each other.
      const parts = await actions.locator('.edits-queue-row-actions > *').evaluateAll((nodes) => {
        const cell = nodes[0].closest('[data-cdt-column]').getBoundingClientRect();
        return nodes.map((node) => node.getBoundingClientRect()).map((box) => ({ middle: Math.round(box.top + box.height / 2),
          inside: box.left >= cell.left - 1 && box.right <= cell.right + 1 }));
      });
      expect(parts, song).toHaveLength(buttons.length + (label ? 1 : 0));
      expect(parts.every(({ inside }) => inside), `${song}: inside its cell`).toBe(true);
      const middles = parts.map(({ middle }) => middle).sort((one, other) => one - other);
      const lines = middles.filter((middle, index) => !index || middle - middles[index - 1] > 1).length;
      expect(lines, `${song}: lines of buttons`).toBeLessThanOrEqual(viewport.phone ? 2 : 1);
      if (viewport.phone) {
        const field = row.locator('.edits-queue-row-field').filter({ visible: true });
        await expect(field).toHaveText(`Title · ${where}`);
        expect(await field.evaluate((node) => node.getClientRects().length), 'on the field\'s one line').toBe(1);
        continue;
      }
      const change = row.locator('[data-cdt-column="change"]');
      const said = change.locator('.edits-queue-where');
      await expect(said).toHaveText(where);
      await expect(said).toBeVisible();
      // Whole, on its own line under the change.
      const room = await said.evaluate((node) => {
        const words = document.createRange();
        words.selectNodeContents(node);
        const [cell, text] = [node.closest('[data-cdt-column]'), words].map((part) => part.getBoundingClientRect());
        const [from, to] = ['.alert-label-change__from', '.alert-label'].map((part) => cell && node.parentElement.querySelector(part).getBoundingClientRect());
        return { inside: text.left >= cell.left - 1 && text.right <= cell.right + 1 && text.bottom <= cell.bottom + 1,
          under: text.top >= Math.max(from.bottom, to.bottom) - 1 };
      });
      expect(room, song).toEqual({ inside: true, under: true });
      if (!song.startsWith('The Long')) expect((await row.boundingBox()).height % 1, `${song}: a row of whole pixels`).toBeCloseTo(0, 1);
    }
    const drawn = await detail.evaluate((node) => ({ wide: node.scrollWidth, own: node.clientWidth }));
    expect(drawn.wide, 'nothing scrolls sideways').toBeLessThanOrEqual(drawn.own + 1);
    if (viewport.phone) await insideScreen(page, detail);
    await page.screenshot({ path: testInfo.outputPath(`written-rows-${viewport.width}.png`) });
  });
}

// What is on screen in each of `clips`: by line of pixels, its different colours as [red, green, blue].
async function shownColours(page, clips) {
  const picture = (await page.screenshot()).toString('base64');
  return page.evaluate(async ([held, places]) => {
    const image = await createImageBitmap(new Blob([Uint8Array.from(atob(held), (letter) => letter.charCodeAt(0))]));
    const canvas = document.createElement('canvas');
    Object.assign(canvas, { width: image.width, height: image.height });
    const drawing = canvas.getContext('2d', { willReadFrequently: true });
    drawing.drawImage(image, 0, 0);
    return places.map(({ x, y, width, height }) => Array.from({ length: height }, (_line, at) => {
      const { data } = drawing.getImageData(x, y + at, width, 1);
      const colours = new Set();
      for (let place = 0; place < data.length; place += 4) colours.add(`${data[place]},${data[place + 1]},${data[place + 2]}`);
      return [...colours].map((colour) => colour.split(',').map(Number));
    }));
  }, [picture, clips]);
}

const colourLight = (colour) => colour.map((value) => value / 255)
  .map((value) => (value <= 0.03928 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4))
  .reduce((sum, value, index) => sum + value * [0.2126, 0.7152, 0.0722][index], 0.05);
const colourContrast = (one, other) => Math.max(colourLight(one), colourLight(other)) / Math.min(colourLight(one), colourLight(other));

// By theme: the line over a row as drawn, and what it is drawn on. On a phone also the page beside the table, and the
// colours of the toolbar's free lines.
async function shownRowLines(page, view, viewport) {
  await mount(page, viewport);
  await showQueue(page);
  if (view === 'Flat') await page.getByRole('button', { name: 'Flat', exact: true }).click();
  const row = page.locator('.compact-data-table-row + [data-edits-queue-row]').first();
  await expect(row).toBeInViewport({ ratio: 1 });
  const { palettes } = require('../../music_app/static/js/appearance-palettes.js');
  const shown = {};
  for (const palette of palettes) {
    for (let panel = 0; panel < palette.panels.length; panel += 1) {
      await require('./appearanceFixture').applyFixtureAppearance(page, { palette_id: palette.id, panel_index: panel });
      const box = await row.boundingBox();
      const clips = [{ x: Math.round(box.x) + 4, y: Math.round(box.y) - 3, width: 1, height: 7 }];
      if (viewport.phone) {
        const [surface, bar] = [await page.locator('.shell-main-surface').boundingBox(), await page.locator('.edits-queue-controls').boundingBox()];
        clips.push({ x: Math.round(surface.x) + 3, y: Math.round(box.y) + 3, width: 1, height: 1 },
          { x: Math.ceil(bar.x), y: Math.ceil(bar.y), width: Math.floor(bar.width) - 1, height: Math.floor(bar.height) - 1 });
      }
      const [edge, beside, toolbar] = await shownColours(page, clips);
      const near = edge.map(([colour]) => colour);
      const ground = near[0];
      const line = near.reduce((most, colour) => (colourContrast(colour, ground) > colourContrast(most, ground) ? colour : most));
      const drawn = { line, ground, contrast: colourContrast(line, ground), lines: near.filter((colour) => String(colour) !== String(ground)).length };
      if (viewport.phone) {
        drawn.page = beside[0][0];
        drawn.toolbar = [...new Set(toolbar.filter((colours) => colours.length === 1).map(([colour]) => String(colour)))];
        drawn.dark = await page.evaluate(() => document.documentElement.getAttribute('data-appearance-mode') === 'dark');
      }
      shown[`${palette.id} ${panel}`] = drawn;
    }
  }
  return shown;
}

for (const view of ['Grouped', 'Flat']) {
  test(`EQ-WRITTEN: a phone's rows end in the wide table's line, on the page's one ground, in every theme, in the ${view} view`, async ({ page }) => {
    const wide = await shownRowLines(page, view, { width: 1440, height: 1600 });
    const phone = await shownRowLines(page, view, { width: 390, height: 1600, phone: true });
    for (const [theme, drawn] of Object.entries(phone)) {
      expect(drawn.lines, `${theme}: one thin line`).toBe(1);
      expect(drawn.contrast, `${theme}: no fainter than in the wide table`).toBeGreaterThanOrEqual(wide[theme].contrast - 0.01);
      expect(drawn.contrast, `${theme}: as dim as in the wide table`).toBeLessThanOrEqual(wide[theme].contrast * 1.35);
      expect(drawn.toolbar, `${theme}: the toolbar has the page's own ground`).toEqual([String(drawn.page)]);
      // A light theme's table lies on its card, on a phone too.
      if (drawn.dark) expect(drawn.ground, `${theme}: the table has the page's own ground`).toEqual(drawn.page);
    }
    expect(phone['black 0'].page, 'Solid Black is black').toEqual([0, 0, 0]);
    phone['black 0'].line.forEach((value, index) => expect(Math.abs(value - wide['black 0'].line[index]),
      `the wide table's colour ${wide['black 0'].line}, here ${phone['black 0'].line}`).toBeLessThanOrEqual(6));
  });
}

const listedRow = (page, ...texts) => texts.reduce((rows, hasText) => rows.filter({ hasText }), page.locator('[data-edits-queue-row]'));
const answerDecision = (page, index, status = 200) => page.evaluate(([at, code]) => window.answers[at](code), [index, status]);
// The answer, the read of the counts and what they draw.
const settleFrames = (page) => page.waitForTimeout(250);

for (const view of ['Grouped', 'Flat']) {
  for (const [action, texts, after] of [['Approve', ['Copper Hills'], 'Approve'], ['Undo', ['Quiet Water'], 'Undone'], ['Redo', ['Café Lune'], 'Applied']]) {
    test(`EQ-DECIDE: in ${view} ${action} on one row changes that row alone, in every frame`, async ({ page }) => {
      await showHeldQueue(page, view);
      const row = listedRow(page, ...texts);
      const id = await row.getAttribute('data-edits-queue-row');
      const stop = await watchOtherRows(page, [id]);

      await row.getByRole('button', { name: action, exact: true }).click();
      await expect(row.getByRole('button', { name: action, exact: true })).toBeDisabled();
      await settleFrames(page);
      await answerDecision(page, 0);
      await expect(row.locator('[data-cdt-column="actions"]')).toContainText(after);
      if (action === 'Approve') await expect(row.getByRole('button', { name: 'Approve', exact: true })).toHaveAttribute('aria-pressed', 'true');
      await expect(row.getByRole('button').first()).toBeEnabled();
      await settleFrames(page);

      const seen = await stop();
      expect(seen.rows).toBe(8);
      expect(seen.frames).toBeGreaterThan(5);
      expect(seen.changed).toEqual([]);
    });
  }

  for (const action of ['Approve', 'Undo']) {
    test(`EQ-DECIDE: in ${view} ${action} on a selection changes the selected rows alone, in every frame`, async ({ page }) => {
      await showHeldQueue(page, view);
      const [first, second] = [listedRow(page, 'Copper Hills'), page.locator(ALBUM_ARTIST_ROW)];
      const named = [listedRow(page, 'Lantern Song'), listedRow(page, 'Quay at Dusk')];
      await holdRow(page, first);
      await second.locator('[data-cdt-column="field"]').click();
      const button = page.getByRole('button', { name: `${action} selected (2)`, exact: true });
      const ids = [await first.getAttribute('data-edits-queue-row'), await second.getAttribute('data-edits-queue-row')];
      const stop = await watchOtherRows(page, ids, action === 'Approve' ? await Promise.all(named.map((row) => row.getAttribute('data-edits-queue-row'))) : []);

      await button.click();
      await expect(button).toBeDisabled();
      for (const row of [first, second]) await expect(row.getByRole('button', { name: 'Undo', exact: true })).toBeDisabled();
      await answerDecision(page, 0);
      if (action === 'Undo') for (const row of [first, second]) await expect(row.getByRole('button', { name: 'Redo', exact: true })).toBeVisible();
      else for (const row of [first, second]) await expect(row.getByRole('button', { name: 'Approve', exact: true })).toHaveAttribute('aria-pressed', 'true');
      await expect(page.getByRole('button', { name: 'Undo all', exact: true })).toBeEnabled();
      await settleFrames(page);

      // The album's other songs name the artist the app shows now.
      for (const row of named) await expect(row.locator('[data-cdt-column="artist"]')).toHaveText(action === 'Approve' ? 'Harbor Lights & Quay Choir' : 'Harbor Lights');
      const seen = await stop();
      expect(seen.rows).toBe(7);
      expect(seen.changed).toEqual([]);
    });
  }

  test(`EQ-DECIDE: in ${view} a second row is approved while the first is on its way, and a refused one goes back and says so`, async ({ page }) => {
    await showHeldQueue(page, view);
    const approve = (row) => row.getByRole('button', { name: 'Approve', exact: true });
    const [first, second] = [listedRow(page, 'Copper Hills'), listedRow(page, 'Quay at Dusk')];
    const ids = [await first.getAttribute('data-edits-queue-row'), await second.getAttribute('data-edits-queue-row')];
    const stop = await watchOtherRows(page, ids);
    await approve(first).click();
    await expect(approve(first)).toBeDisabled();
    await expect(approve(second)).toBeEnabled();
    await approve(second).click();
    await expect.poll(() => page.evaluate(() => window.answers.length)).toBe(2);

    await answerDecision(page, 1);
    await expect(approve(second)).toHaveAttribute('aria-pressed', 'true');
    await expect(approve(first)).toBeDisabled();
    await answerDecision(page, 0, 503);
    await expect(approve(first)).toBeEnabled();
    await settleFrames(page);
    await expect(approve(first)).toHaveAttribute('aria-pressed', 'false');
    await expect(approve(second)).toHaveAttribute('aria-pressed', 'true');
    expect(await page.evaluate(() => window.toasts)).toEqual(['The change was refused.']);
    expect((await stop()).changed).toEqual([]);
  });
}

test('EQ-SELECT: with a change selected, a mouse drag over the rows\' text selects them, a drag from a selected row unselects them, and no text highlights', async ({ page }) => {
  await mount(page, { width: 1440, height: 900 });
  await showQueue(page);
  const rows = page.locator('#utility-problematic-detail [data-edits-queue-row]');
  const selected = page.locator('#utility-problematic-detail [data-edits-queue-row][aria-selected="true"]');
  // On the change's own words, where a press with nothing selected would highlight text.
  const onText = async (index) => {
    const box = await rows.nth(index).locator('[data-cdt-column="change"] .alert-label-change__from').boundingBox();
    return { x: box.x + 3, y: box.y + box.height / 2 };
  };
  const drag = async (from, to) => {
    const [a, b] = [await onText(from), await onText(to)];
    await page.mouse.move(a.x, a.y);
    await page.mouse.down();
    await page.mouse.move(b.x, b.y, { steps: 8 });
    await page.mouse.up();
  };
  await holdRow(page, rows.nth(0));
  await expect(selected).toHaveCount(1);

  await drag(1, 3);
  await expect(selected).toHaveCount(4);
  await expect(undoPair(page)).toHaveText('Undo selected (4)');
  expect(await page.evaluate(() => String(document.getSelection()).trim())).toBe('');
  await drag(3, 2);
  await expect(selected).toHaveCount(2);
  await expect(rows.nth(0)).toHaveAttribute('aria-selected', 'true');
  await expect(rows.nth(1)).toHaveAttribute('aria-selected', 'true');
  expect(await page.evaluate(() => String(document.getSelection()).trim())).toBe('');
});

// A track order row beside another change of the same album.
async function showOrderedQueue(page, viewport) {
  await mount(page, viewport);
  await page.evaluate(async () => {
    const move = (n, to) => ({ kind: 'track_order', field: 'track_number', disc_number: 1, track_number: n, track_title: `Song ${n}`,
      current_value: String(n), proposed_value: String(to), mode: 'review', state: 'pending' });
    const album = { album_key: 'ferry', album_title: 'Night Ferry', artist_name: 'Harbor Lights', track_count: 9 };
    const rows = { track_order: [move(1, 2), move(2, 1)], case: [{ kind: 'case', field: 'title', disc_number: 1, track_number: 3,
      track_title: 'lantern song', current_value: 'lantern song', proposed_value: 'Lantern Song', mode: 'review', state: 'pending' }] };
    window.fetch = async () => ({ ok: true, status: 200, json: async () => ({ write_count: 0, settings: {}, sections: {
      applied: { kinds: [], pages: {} },
      review: { kinds: Object.keys(rows).map((kind) => ({ kind, albums: 1, rows: rows[kind].length })),
        pages: Object.fromEntries(Object.keys(rows).map((kind) => [kind, { next_after: null, albums: [{ ...album, rows: rows[kind] }] }])) } } }) });
    await loadUtilityEditsQueue(true);
  });
  return page.locator('[data-edits-queue-row]').filter({ has: page.locator('.edits-queue-order') });
}

for (const [name, viewport] of [['a phone (390 px)', { width: 390, height: 844, phone: true }], ['desktop', { width: 1440, height: 900 }]]) {
  test(`EQ-ORDER: on ${name} a track order shows its moves at once, as songs that change places, with nothing to open`, async ({ page }) => {
    const row = await showOrderedQueue(page, viewport);
    const order = row.locator('.edits-queue-order').filter({ visible: true });
    await expect(order).toHaveCount(1);
    await expect(order).toContainText('2 songs change places');
    const moves = order.locator('.edits-queue-order__moves > li');
    await expect(moves).toHaveText([/^\s*Song 1\s*Track 1\s*→\s*Track 2\s*$/, /^\s*Song 2\s*Track 2\s*→\s*Track 1\s*$/]);
    // Nothing opens or closes it: no summary line and no triangle.
    await expect(row.locator('.edits-queue-order summary, .edits-queue-order .utility-section-chevron')).toHaveCount(0);
    await expect(row.locator('details.edits-queue-order')).toHaveCount(0);
    await order.click();
    await expect(moves).toHaveCount(2);
    await expect(row).not.toHaveAttribute('aria-selected', 'true');
    await page.evaluate(() => { editsQueue.drawn = null; renderUtilityEditsQueue(); });
    await expect(moves, 'drawn again, the moves are still there').toHaveCount(2);
  });
}

for (const [name, viewport] of [['a phone (390 px)', { width: 390, height: 844, phone: true }], ['desktop', { width: 1440, height: 900 }]]) {
  const change = (n, state, from, to) => ({ kind: 'case', field: 'title', label: `Track ${n} title`, disc_number: 1, track_number: n,
    track_title: from, current_value: from, proposed_value: to, mode: 'auto', state });
  const rows = [change(1, 'undone', 'lantern song', 'Lantern Song'), change(2, 'applied', 'quiet water', 'Quiet Water')];

  test(`Redo stands at full strength in an undone, dimmed row and applies its change again, on ${name}`, async ({ page }) => {
    await mount(page, viewport);
    await page.evaluate(async (given) => {
      window.sent = [];
      window.fetch = async (url, options = {}) => {
        if (options.method === 'POST') {
          window.sent.push([url, JSON.parse(options.body)]);
          return { ok: true, status: 200, json: async () => ({ decided: 1 }) };
        }
        return { ok: true, status: 200, json: async () => ({ write_count: 0, settings: {}, sections: { review: { kinds: [], pages: {} },
          applied: { kinds: [{ kind: 'case', albums: 1, rows: 2 }], pages: { case: { next_after: null, albums: [{ album_key: 'ferry',
            album_title: 'Night Ferry', artist_name: 'Harbor Lights', track_count: 9, rows: given }] } } } } }) };
      };
      await loadUtilityEditsQueue(true);
    }, rows);
    const row = page.locator('[data-edits-queue-row]', { hasText: 'Lantern Song' });
    const redo = row.getByRole('button', { name: 'Redo', exact: true });
    // How strongly an element is drawn: its own opacity and that of everything around it.
    const strength = (locator) => locator.evaluate((node) => {
      let shown = 1;
      for (let at = node; at instanceof Element; at = at.parentElement) shown *= Number(getComputedStyle(at).opacity);
      return shown;
    });
    await expect(redo).toBeEnabled();
    expect(await strength(redo)).toBe(1);
    expect(await strength(row.locator('.ui-status-badge'))).toBeCloseTo(0.6);
    expect(await strength(row.locator('.alert-label').filter({ visible: true }).first()), 'the change itself').toBeCloseTo(0.6);
    expect(await strength(page.locator('[data-edits-queue-row]', { hasText: 'Quiet Water' }).locator('.ui-status-badge'))).toBe(1);

    await redo.click();

    await expect(row.locator('.ui-status-badge')).toHaveText('Applied');
    await expect(row.getByRole('button')).toHaveText(['Undo']);
    expect(await strength(row.locator('.alert-label').filter({ visible: true }).first())).toBe(1);
    const [[url, body]] = await page.evaluate(() => window.sent);
    expect([url, body.section, body.rows.map((sent) => sent.track_number)]).toEqual(['/api/musicbrainz/corrections/rows/redo', 'applied', [1]]);
  });

  // A decision draws its row at once and then asks for the counts. What the counts bring decides what is drawn then.
  const queueWith = async (page, kinds, pages) => {
    await mount(page, viewport);
    await page.evaluate(async (given) => {
      window.sent = [];
      window.later = null;
      window.fetch = async (url, options = {}) => {
        if (options.method === 'POST') {
          window.sent.push([url, JSON.parse(options.body)]);
          return { ok: true, status: 200, json: async () => ({ decided: 1 }) };
        }
        return { ok: true, status: 200, json: async () => ({ write_count: 0, settings: {}, sections: { review: { kinds: [], pages: {} },
          applied: { kinds: window.later || given.kinds, pages: given.pages } } }) };
      };
      await loadUtilityEditsQueue(true);
      window.draws = 0;
      const draw = renderUtilityEditsQueue;
      renderUtilityEditsQueue = (...args) => { window.draws += 1; return draw(...args); };
    }, { kinds, pages });
  };
  const album = (given) => ({ next_after: null, albums: [{ album_key: 'ferry', album_title: 'Night Ferry', artist_name: 'Harbor Lights', track_count: 9, rows: given }] });
  const countOf = (page, kind) => page.locator(`[data-edits-queue-kind-group="${kind}"] .album-track-table__disc-count`);

  test(`a Redo whose counts bring no other kind or row draws the queue once, and the new counts are written, on ${name}`, async ({ page }) => {
    await queueWith(page, [{ kind: 'case', albums: 1, rows: 2 }], { case: album(rows) });
    const row = page.locator('[data-edits-queue-row]', { hasText: 'Lantern Song' });
    await expect(countOf(page, 'case')).toHaveText('1 album, 2 changes');
    await page.evaluate(() => { window.later = [{ kind: 'case', albums: 1, rows: 3 }]; });

    await row.getByRole('button', { name: 'Redo', exact: true }).click();

    await expect(row.locator('.ui-status-badge')).toHaveText('Applied');
    await expect(countOf(page, 'case'), 'the counts that came after the press').toHaveText('1 album, 3 changes');
    expect(await page.evaluate(() => window.draws), 'the queue was drawn for the press alone').toBe(1);
    await expect(row.getByRole('button'), 'the pressed row is still listed, with its new button').toHaveText(['Undo']);
  });

  test(`a Redo whose counts bring another kind draws the queue again with that kind, and the pressed row stays listed, on ${name}`, async ({ page }) => {
    await queueWith(page, [{ kind: 'case', albums: 1, rows: 2 }], { case: album(rows) });
    const row = page.locator('[data-edits-queue-row]', { hasText: 'Lantern Song' });
    await page.evaluate(() => { window.later = [{ kind: 'case', albums: 1, rows: 2 }, { kind: 'accents', albums: 1, rows: 1 }]; });

    await row.getByRole('button', { name: 'Redo', exact: true }).click();

    await expect(page.locator('[data-edits-queue-kind-group="accents"]'), 'the kind the counts brought').toHaveCount(1);
    await expect(row.locator('.ui-status-badge')).toHaveText('Applied');
    await expect(row.getByRole('button')).toHaveText(['Undo']);
    expect(await page.evaluate(() => window.draws), 'drawn for the press and again for the counts').toBeGreaterThan(1);
  });

  test(`a press draws the list of its own kind and of no other kind, on ${name}`, async ({ page }) => {
    const accents = [{ ...change(3, 'applied', 'cafe', 'Café'), kind: 'accents' }];
    const kinds = [{ kind: 'case', albums: 1, rows: 2 }, { kind: 'accents', albums: 1, rows: 1 }];
    await queueWith(page, kinds, { case: album(rows), accents: album(accents) });
    await expect(page.locator('[data-edits-queue-row]')).toHaveCount(3);
    const row = page.locator('[data-edits-queue-row]', { hasText: 'Lantern Song' });
    await page.evaluate(() => {
      window.drawn = [];
      editsQueue.lists.forEach((list, kind) => {
        const render = list.render;
        list.render = (...args) => { window.drawn.push(kind); return render(...args); };
      });
    });

    await row.getByRole('button', { name: 'Redo', exact: true }).click();

    await expect(row.getByRole('button'), 'the pressed row shows its new button').toHaveText(['Undo']);
    expect([...new Set(await page.evaluate(() => window.drawn))], 'only the pressed kind\'s list was drawn').toEqual(['case']);
    await expect(page.locator('[data-edits-queue-kind-group="accents"] [data-edits-queue-row]'), 'the other kind stands as it was').toHaveCount(1);
  });

  test(`the queue left for another Settings tab comes back as it stood, and a changed row still updates, on ${name}`, async ({ page }) => {
    await queueWith(page, [{ kind: 'case', albums: 1, rows: 2 }], { case: album(rows) });
    await expect(page.locator('[data-edits-queue-row]')).toHaveCount(2);
    const seen = await page.evaluate(() => {
      const { detail } = getUtilityModalElements();
      const rowsNow = () => [...detail.querySelectorAll('[data-edits-queue-row]')];
      const before = rowsNow();
      // Scrolled down in the page's own scroller, which another tab's shorter page moves back to its top.
      const scroller = detail.parentElement;
      Object.assign(scroller.style, { display: 'block', flex: 'none', height: '60px', minHeight: '0', overflow: 'auto' });
      Object.assign(detail.style, { height: 'auto', maxHeight: 'none', overflow: 'visible' });
      scroller.scrollTop = 40;
      const texts = [];
      const write = Object.getOwnPropertyDescriptor(Element.prototype, 'innerHTML');
      // Another tab takes the page and gives it back, as the tab bar does.
      leaveEditsQueueTab();
      detail.innerHTML = '<p>Another tab</p>';
      scroller.scrollTop = 0;
      Object.defineProperty(detail, 'innerHTML', { configurable: true, get: write.get, set(html) { texts.push(String(html)); write.set.call(this, html); } });
      renderUtilityEditsQueue();
      const back = rowsNow();
      const place = scroller.scrollTop;
      // What a read brought meanwhile: the second row was undone.
      const page = editsQueue.pages['applied:case'];
      page.rows = page.rows.map((row, index) => (index ? { ...row, state: 'undone' } : row));
      mergeEditsQueueKinds();
      renderUtilityEditsQueue();
      const after = rowsNow();
      delete detail.innerHTML;
      return { kept: back.length === before.length && back.every((row, index) => row === before[index]),
        place, first: after[0] === before[0], written: texts.length, shown: document.body.contains(before[0]) };
    });
    expect(seen.kept, 'the rows on the page are the rows drawn before: none was built again').toBe(true);
    expect(seen.place, 'the queue stands where it was read').toBe(40);
    expect(seen.written, 'the page was not written anew, so no loading text showed').toBe(0);
    expect(seen.first && seen.shown, 'the unchanged row kept its node through the change of the other').toBe(true);
    await expect(page.locator('[data-edits-queue-row]').nth(1).getByRole('button'), 'the changed row shows its new button').toHaveText(['Redo']);
    await expect(page.locator('[data-edits-queue-row]').first().getByRole('button')).toHaveText(['Redo']);
  });

  test(`new counts are written once every kind's list is drawn, in the same words and order, on ${name}`, async ({ page }) => {
    const accents = [{ ...change(3, 'applied', 'cafe', 'Café'), kind: 'accents' }];
    await queueWith(page, [{ kind: 'case', albums: 1, rows: 2 }, { kind: 'accents', albums: 1, rows: 1 }], { case: album(rows), accents: album(accents) });
    await expect(page.locator('[data-edits-queue-row]')).toHaveCount(3);
    const seen = await page.evaluate(() => {
      const texts = () => [...document.querySelectorAll('[data-edits-queue-kind-group] .album-track-table__disc-count')].map((count) => count.textContent);
      const during = [];
      editsQueue.lists.forEach((list, kind) => {
        const render = list.render;
        list.render = (...args) => { during.push([kind, texts()]); return render(...args); };
      });
      const before = texts();
      // Rows read anew: a list whose rows are the same rows is not drawn again.
      Object.values(editsQueue.pages).forEach((page) => { page.rows = page.rows.map((row) => ({ ...row })); });
      editsQueue.sections.applied = editsQueue.sections.applied.map((group) => ({ ...group, rows: group.rows + 5 }));
      mergeEditsQueueKinds();
      renderUtilityEditsQueue();
      return { before, during, after: texts() };
    });
    expect([...seen.before].sort()).toEqual(['1 album, 1 change', '1 album, 2 changes']);
    expect(seen.during.map(([kind]) => kind).sort(), 'both lists were drawn').toEqual(['accents', 'case']);
    for (const [kind, texts] of seen.during) expect(texts, `while the list of ${kind} is drawn`).toEqual(seen.before);
    // The same words in the same places, with the new numbers.
    expect(seen.after).toEqual(seen.before.map((text) => (text.endsWith('2 changes') ? '1 album, 7 changes' : '1 album, 6 changes')));
  });

  test(`Problematic Files offers Redo for undone changes, and the album leaves the list, on ${name}`, async ({ page }) => {
    await mount(page, viewport);
    await page.evaluate((given) => {
      document.getElementById('utility-modal').setAttribute('data-active-tab', 'problematic-files');
      window.sent = [];
      window.toasts = [];
      window.showToast = (message) => window.toasts.push(message);
      const item = { key: 'musicbrainz-correction:ferry', entity_kind: 'musicbrainz_correction', name: 'Night Ferry',
        album_artist: 'Harbor Lights', year: 1998, problem_reasons: ['Data Correction Needed'],
        musicbrainz_correction: { album_key: 'ferry', corrections: given } };
      musicBrainzCorrectionPages.items = [item];
      Object.assign(state.utility, { activeTab: 'problematic-files', selectedProblematicKey: item.key, musicBrainzCorrectionAlbumCount: 1 });
      const detail = document.getElementById('utility-problematic-detail');
      window.renderProblematicFiles = () => {
        const [shown] = musicBrainzCorrectionListItems();
        detail.innerHTML = shown ? buildMusicBrainzCorrectionProblemDetail(shown) : '';
      };
      window.fetch = async (url, options = {}) => {
        if (options.method === 'POST') window.sent.push([url, JSON.parse(options.body)]);
        return { ok: true, status: 200, json: async () => (options.method === 'POST' ? { decided: 1 }
          : { correction: { corrections: given.map((row) => ({ ...row, state: 'applied' })) } }) };
      };
      detail.addEventListener('click', handleMusicBrainzArtistProblemEvent);
      renderProblematicFiles();
    }, rows);
    const detail = page.locator('#utility-problematic-detail');
    await expect(detail.getByRole('button', { name: /^(Redo|Approve|Go to Edits Queue)$/ })).toHaveText(['Redo']);
    await detail.getByRole('button', { name: 'Redo', exact: true }).click();

    await expect(detail).toBeEmpty();
    const { sent, toasts, left } = await page.evaluate(() => ({ sent: window.sent, toasts: window.toasts, left: state.utility.musicBrainzCorrectionAlbumCount }));
    expect([sent.length, sent[0][0], sent[0][1].rows.map((row) => row.track_number)]).toEqual([1, '/api/musicbrainz/corrections/rows/redo', [1]]);
    expect([toasts, left]).toEqual([['1 change redone.'], 0]);
  });
}

// Go to Edits Queue (a Problematic Files change): the queue opens at the change's row, reading its kind on only
// through the row's album, and the row shows whole, clear of the column header, blinking twice like a found Loose
// Track before it goes plain.
test('R7: opened at a change on a later page, the queue reads on through its album, shows its row unobscured and it blinks twice', async ({ page }) => {
  await mount(page);
  const firstCursor = '["harbor song 30","harbor-30"]';
  await page.evaluate((cursor) => {
    const album = (number) => ({ album_key: `harbor-${number}`, album_title: `Harbor Song ${number}`, artist_name: 'Harbor Lights',
      release_mbid: '00000000-0000-4000-8000-0000000000c2', discogs_release_id: null, track_count: 9,
      rows: [{ field: 'title', label: 'Track 3 title', disc_number: 1, track_number: 3, current_value: `lantern ${number}`,
        proposed_value: `Lantern ${number}`, kind: 'track_title', mode: 'review', state: 'pending', track_title: `lantern ${number}` }] });
    const numbered = (from) => Array.from({ length: 30 }, (_, index) => album(from + index));
    const json = (body) => ({ ok: true, status: 200, json: async () => body });
    window.pageReads = [];
    window.setUtilityActiveTab = (tab) => { state.utility.activeTab = tab; };
    window.openUtilityModal = () => { void loadUtilityEditsQueue(true); };
    window.fetch = async (url) => {
      if (url.startsWith('/api/musicbrainz/lookups')) return json({ batches: [] });
      if (url.startsWith('/api/musicbrainz/corrections/edits/')) {
        window.pageReads.push(url);
        // Each page follows its cursor, as the server's do: the read through the album, then the list's read-ahead.
        return url.includes('through=') ? json({ albums: numbered(31), next_after: '["harbor song 60","harbor-60"]', reached: true })
          : json({ albums: numbered(61), next_after: null });
      }
      return json({ write_count: 0, settings: { auto_submit_bulks: false, next_run_at: null }, sections: {
        review: { kinds: [{ kind: 'track_title', albums: 90, rows: 90 }],
          pages: { track_title: { albums: numbered(1), next_after: cursor } } },
        applied: { kinds: [], pages: {} } } });
    };
    openEditsQueueRow({ album_key: 'harbor-52', field: 'title', disc_number: 1, track_number: 3, current_value: 'lantern 52',
      proposed_value: 'Lantern 52', kind: 'track_title' });
  }, firstCursor);

  const row = page.locator('#utility-problematic-detail').getByRole('row').filter({ hasText: 'Harbor Song 52' });
  await expect(row).toHaveClass(/album-track-table__row--found/);
  // One read through the album; a screen near the end of what is read then reads its next page ahead, as scrolling does.
  const [through, ...ahead] = await page.evaluate(() => window.pageReads);
  expect(through).toBe(`/api/musicbrainz/corrections/edits/track_title?section=review&after=${encodeURIComponent(firstCursor)}&limit=50&through=harbor-52`);
  expect(ahead.every((url) => url === `/api/musicbrainz/corrections/edits/track_title?section=review&after=${
    encodeURIComponent('["harbor song 60","harbor-60"]')}&limit=50`)).toBe(true);
  expect(ahead.length).toBeLessThanOrEqual(1);
  // Whole and on top: inside what scrolls it, and its own top and bottom edges are under the pointer, not the header.
  const placement = await row.evaluate((node) => {
    const box = node.getBoundingClientRect();
    const scroller = findAlbumTrackTableScroller(node);
    const view = scroller ? scroller.getBoundingClientRect() : { top: 0, bottom: window.innerHeight };
    const own = (y) => node.contains(document.elementFromPoint(box.left + box.width / 2, y));
    return { scrolled: Boolean(scroller && scroller.scrollTop > 0), inside: box.top >= view.top && box.bottom <= view.bottom,
      top: own(box.top + 1), bottom: own(box.bottom - 1) };
  });
  expect(placement).toEqual({ scrolled: true, inside: true, top: true, bottom: true });
  const blink = await row.evaluate((node) => {
    const [animation] = node.getAnimations();
    const timing = animation.effect.getComputedTiming();
    return { name: animation.animationName, iterations: timing.iterations, duration: timing.duration };
  });
  expect(blink).toEqual({ name: 'album-track-table-found', iterations: 2, duration: 1200 });
  await expect(row).not.toHaveClass(/album-track-table__row--found/, { timeout: 4000 });
  await expect(page.locator('.album-track-table__row--found')).toHaveCount(0);
});

// A table that scrolls on its own (overflow: 'local') keeps scrolling inside its frame, whatever frame holds it:
// nothing passes its pane's edge, it never scrolls up and down, and a blinking row's whole blink (an inset accent
// and tint) stays inside what the table shows. A table edge (::after) is drawn only where it is not clipped.
function localTables(page) {
  return page.evaluate(() => {
    const detail = document.getElementById('utility-problematic-detail');
    const pane = detail.getBoundingClientRect();
    const contentRight = pane.right - parseFloat(getComputedStyle(detail).paddingRight);
    return { paneOverflow: detail.scrollWidth - detail.clientWidth,
      tables: [...detail.querySelectorAll('.compact-data-table[data-cdt-overflow="local"]')].map((table) => {
        const box = table.getBoundingClientRect();
        const edge = getComputedStyle(table, '::after');
        return { overflowX: getComputedStyle(table).overflowX, insidePane: box.right <= contentRight + 0.5,
          scrolls: table.scrollWidth > table.clientWidth, upAndDown: table.scrollHeight - table.clientHeight,
          edgeClipped: edge.content !== 'none' && (parseFloat(edge.right) < 0 || parseFloat(edge.bottom) < 0) };
      }) };
  });
}

// The row's blink paused at its strongest frame, and where it falls against the table's visible inside.
function blinkPlacement(row) {
  return row.evaluate((node) => {
    node.classList.add('album-track-table__row--found');
    const [animation] = node.getAnimations();
    animation.pause();
    animation.currentTime = 600;
    const table = node.closest('.compact-data-table');
    node.scrollIntoView({ block: 'center', inline: 'start' });
    table.scrollLeft = 0;
    const box = node.getBoundingClientRect();
    const frame = table.getBoundingClientRect();
    const inside = { left: frame.left + table.clientLeft, top: frame.top + table.clientTop };
    const shadow = getComputedStyle(node).boxShadow;
    const stripe = document.elementFromPoint(box.left + 1, box.top + box.height / 2);
    return { name: animation.animationName, inset: shadow !== 'none' && shadow.split(/,(?![^(]*\))/).every((part) => part.includes('inset')),
      left: box.left >= inside.left - 0.5, top: box.top >= inside.top - 0.5,
      bottom: box.bottom <= inside.top + table.clientHeight + 0.5, stripeShown: node.contains(stripe) };
  });
}

for (const width of [1024, 1280]) {
  test(`R8: at ${width} px the Edits Queue tables scroll inside their pane, nothing passes its edge, and every action stays reachable`, async ({ page }) => {
    await mount(page, { width, height: 800 });
    await showQueue(page);

    const { paneOverflow, tables } = await localTables(page);
    expect(paneOverflow).toBe(0);
    expect(tables.length).toBeGreaterThan(0);
    for (const table of tables) {
      // The queue's columns fit at both widths: its change column wraps rather than scroll the table.
      expect(table).toEqual({ overflowX: 'auto', insidePane: true, scrolls: false, upAndDown: 0, edgeClipped: false });
    }
    // Scrolled to its end, each table shows its last row's actions whole and under the pointer.
    const actions = await page.locator('#utility-problematic-detail .compact-data-table[data-cdt-overflow="local"]').evaluateAll((all) => all.map((table) => {
      table.scrollLeft = table.scrollWidth;
      const right = table.getBoundingClientRect().left + table.clientLeft + table.clientWidth;
      const rows = table.querySelectorAll('[data-edits-queue-row]');
      const buttons = [...(rows[rows.length - 1]?.querySelectorAll('button') || [])].filter((button) => button.getClientRects().length);
      return buttons.map((button) => {
        button.scrollIntoView({ block: 'center', inline: 'nearest' });
        const box = button.getBoundingClientRect();
        return box.right <= right + 0.5 && button.contains(document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2));
      });
    }));
    expect(actions.flat().length).toBeGreaterThan(0);
    expect(actions.flat().every(Boolean)).toBe(true);
  });
}

test('R8: at a 1024 px window the Edits Queue table fits with no sideways scroll, and every Undo sits whole inside its table', async ({ page }) => {
  await mount(page, { width: 1024, height: 800 });
  await showQueue(page);
  const tables = await page.locator('#utility-problematic-detail .compact-data-table[id^="edits-queue-"]').evaluateAll((all) => all.map((table) => {
    const frame = table.getBoundingClientRect();
    const left = frame.left + table.clientLeft;
    const right = left + table.clientWidth;
    const undo = [...table.querySelectorAll('[data-edits-queue-row-action="undo"]')].filter((button) => button.getClientRects().length)
      .map((button) => button.getBoundingClientRect());
    return { overflow: table.scrollWidth - table.clientWidth, undos: undo.length,
      inside: undo.every((box) => box.left >= left - 0.5 && box.right <= right + 0.5) };
  }));
  expect(tables.length).toBeGreaterThan(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);
  for (const table of tables) expect(table).toEqual({ overflow: 0, undos: table.undos, inside: true });
  expect(tables.reduce((sum, table) => sum + table.undos, 0)).toBeGreaterThan(0);
});

test('R8: at 1024 px a blinking Edits Queue row shows its whole blink inside its scrolling table', async ({ page }) => {
  await mount(page, { width: 1024, height: 800 });
  await showQueue(page, { sections: ['review'] });

  const placement = await blinkPlacement(page.locator('#utility-problematic-detail').getByRole('row').filter({ hasText: 'Lantern Sng' }));
  expect(placement).toEqual({ name: 'album-track-table-found', inset: true, left: true, top: true, bottom: true, stripeShown: true });
  expect((await localTables(page)).tables.every((table) => table.upAndDown === 0 && !table.edgeClipped)).toBe(true);
});

for (const mode of ['dark', 'light']) {
  test(`R8: at 1024 px a Problematic Files detected-problems table (${mode}) stays inside its pane and shows a focused pill's whole ring`, async ({ page }) => {
    await mount(page, { width: 1024, height: 800 });
    await page.evaluate((appearance) => {
      document.documentElement.setAttribute('data-appearance-mode', appearance);
      document.getElementById('utility-modal').setAttribute('data-active-tab', 'problematic-files');
      const path = (n) => `X:/fixture/Harbor Field/0${n} - Quay Song ${n}.flac`;
      document.getElementById('utility-problematic-detail').innerHTML = buildDetectedProblemsHtml({
        key: 'harbor-field', name: 'Harbor Field', album_artist: 'Harbor Lights', problem_reasons: [],
        tracks: [1, 2, 3].map((n) => ({ path: path(n), title: `Quay Song ${n}`, track_number: n })),
        track_problem_rows: [1, 2, 3].map((n) => ({ path: path(n), filename: `0${n} - Quay Song ${n}.flac`,
          reasons: ['Missing year', 'Missing genre'],
          ignorable_reasons: [{ reason: 'Missing year', row_key: `year-${n}` }, { reason: 'Missing genre', row_key: `genre-${n}` }],
          current_values: [{ label: 'Year', value: '' }, { label: 'Genre', value: '' }] })),
      });
    }, mode);
    const detail = page.locator('#utility-problematic-detail');
    await expect(detail.getByRole('table', { name: 'Detected problems' })).toBeVisible();

    const { paneOverflow, tables } = await localTables(page);
    expect(paneOverflow).toBe(0);
    expect(tables).toHaveLength(1);
    expect(tables[0]).toMatchObject({ overflowX: 'auto', insidePane: true, upAndDown: 0, edgeClipped: false });
    // The first and last rows' pills, focused from the keyboard: each focus ring falls inside what the table shows.
    for (const name of ['Quay Song 1', 'Quay Song 3']) {
      const ring = await detail.getByRole('row').filter({ hasText: name }).getByRole('button', { name: 'Missing year' }).evaluate((pill) => {
        pill.focus({ focusVisible: true });
        const style = getComputedStyle(pill);
        const reach = style.outlineStyle === 'none' ? 0 : Math.max(0, parseFloat(style.outlineWidth) + parseFloat(style.outlineOffset));
        const box = pill.getBoundingClientRect();
        const table = pill.closest('.compact-data-table');
        const frame = table.getBoundingClientRect();
        const left = frame.left + table.clientLeft;
        const top = frame.top + table.clientTop;
        return { focused: pill.matches(':focus-visible'), left: box.left - reach >= left - 0.5, top: box.top - reach >= top - 0.5,
          right: box.right + reach <= left + table.clientWidth + 0.5, bottom: box.bottom + reach <= top + table.clientHeight + 0.5 };
      });
      expect(ring).toEqual({ focused: true, left: true, top: true, right: true, bottom: true });
    }
  });
}

// A queue long enough to scroll, read through a stand-in server that searches as the real one does: every typed word
// must be found in the change's artist, album, song or values. `window.queueReads` records each read's query.
async function readSearchableQueue(page, { albums = 40 } = {}) {
  await page.evaluate(async (count) => {
    const places = ['Harbor', 'Meadow', 'Lantern', 'Orchard'];
    const listed = Array.from({ length: count }, (_unused, index) => {
      const place = places[index % places.length];
      const title = `${place} Song ${index + 1}`;
      return { album_key: `album-${String(index).padStart(2, '0')}`, album_title: `${place} Sessions ${index + 1}`,
        artist_name: index % 2 ? 'Glass Orchard' : 'Paper Lamps', track_count: 9, source: 'musicbrainz',
        release_mbid: '00000000-0000-4000-8000-0000000000c2',
        rows: [{ kind: 'case', field: 'title', disc_number: 1, track_number: 1, track_title: title.toLowerCase(),
          current_value: title.toLowerCase(), proposed_value: title, state: index < count / 2 ? 'pending' : 'applied' }] };
    });
    const key = (text) => String(text || '').toLowerCase().replace(/[\W_]+/g, '');
    window.queueReads = [];
    window.fetch = async (url, options = {}) => {
      const target = new URL(String(url), 'http://queue.test');
      if (target.pathname === '/api/musicbrainz/lookups') return { ok: true, status: 200, json: async () => ({ batches: [] }) };
      if (options.method === 'POST') return { ok: true, status: 200, json: async () => ({ decided: 1 }) };
      const query = target.searchParams.get('query') || '';
      window.queueReads.push(query);
      const words = query.split(/\s+/).map(key).filter(Boolean);
      const found = listed.filter((album) => {
        const names = [album.artist_name, album.album_title, album.rows[0].track_title, album.rows[0].proposed_value].map(key);
        return words.every((word) => names.some((name) => name.includes(word)));
      });
      const section = (state) => {
        const own = found.filter((album) => album.rows[0].state === state);
        return own.length ? { kinds: [{ kind: 'case', albums: own.length, rows: own.length }], pages: { case: { albums: own, next_after: null } } }
          : { kinds: [], pages: {} };
      };
      return { ok: true, status: 200, json: async () => ({ write_count: 655, writes_enabled: true, settings: { auto_submit_bulks: false, next_run_at: null },
        sections: { review: section('pending'), applied: section('applied') }, ...(query ? { partial: false } : {}) }) };
    };
    await loadUtilityEditsQueue(true);
  }, albums);
}

// What the pinned controls look like: how many lines their visible controls stand on, whether any control leaves the
// controls' box, and the names of the buttons shown.
function pinnedControls(page) {
  return page.evaluate(() => {
    const bar = document.querySelector('.edits-queue-controls');
    const box = bar.getBoundingClientRect();
    const shown = [...bar.querySelectorAll('input, button, .gallery-switch-text, [role="switch"]')]
      .filter((node) => node.getClientRects().length && getComputedStyle(node).visibility !== 'hidden');
    // Controls whose vertical centres are less than half a small button apart stand on one line.
    const centres = shown.map((node) => node.getBoundingClientRect()).map((rect) => (rect.top + rect.bottom) / 2).sort((a, b) => a - b);
    const lines = centres.reduce((all, centre) => (all.length && centre - all[all.length - 1] < 13 ? all : [...all, centre]), []);
    return { lines: lines.length, height: Math.round(box.height),
      outside: shown.filter((node) => { const rect = node.getBoundingClientRect(); return rect.left < box.left - 0.5 || rect.right > box.right + 0.5; })
        .map((node) => node.textContent.trim() || node.id),
      sideways: document.documentElement.scrollWidth - window.innerWidth,
      buttons: shown.filter((node) => node.matches('button') && node.textContent.trim()).map((node) => node.textContent.trim()) };
  });
}

const searchBox = (page) => page.getByRole('searchbox', { name: 'Search changes' });
const undoPair = (page) => page.locator('[data-edits-queue-top-action="undo"]');
// Selects the first `count` listed rows, `have` of them selected already: a hold selects the first, a click adds
// each further one.
async function selectRows(page, count, have = 0) {
  const rows = page.locator('#utility-problematic-detail [data-edits-queue-row]');
  if (!have) await holdRow(page, rows.nth(0));
  for (let index = Math.max(1, have); index < count; index += 1) {
    await rows.nth(index).locator('[data-cdt-column="field"], [data-cdt-column="summary"]').filter({ visible: true }).first().click({ position: { x: 4, y: 8 } });
  }
  await expect(undoPair(page)).toHaveText(`Undo selected (${count})`);
}

for (const [name, viewport] of VIEWPORTS) {
  const lines = viewport.phone ? 3 : 1;
  test(`D2-SEARCH: on ${name} the pinned Edits Queue controls are exactly ${lines} line${lines > 1 ? 's' : ''} with nothing, one or several changes selected, and while searching`, async ({ page }) => {
    await mount(page, viewport);
    await readSearchableQueue(page);
    const states = {};
    const record = async (state) => { states[state] = await pinnedControls(page); };

    await record('nothing selected');
    await selectRows(page, 1);
    await record('one selected');
    await selectRows(page, 3, 1);
    await record('several selected');
    await page.locator('[data-edits-queue-clear-selection]').click();
    await expect(undoPair(page)).toHaveText('Undo all');
    await searchBox(page).fill('harbor');
    await expect(page.locator('#utility-problematic-detail [data-edits-queue-row]')).toHaveCount(10);
    await record('searching');
    await selectRows(page, 1);
    await record('searching, one selected');
    await searchBox(page).fill('nothing has this name');
    await expect(page.locator('#utility-problematic-detail')).toContainText('No matching changes.');
    await record('searching, nothing found');

    for (const [state, seen] of Object.entries(states)) {
      expect(seen.lines, `${state}: lines of the pinned controls`).toBe(lines);
      expect(seen.outside, `${state}: every control inside the controls' box`).toEqual([]);
      expect(seen.sideways, `${state}: no sideways scroll`).toBeLessThanOrEqual(0);
      // The same height in every state: selecting or searching never moves the list.
      expect(seen.height, `${state}: the controls' height`).toBe(states['nothing selected'].height);
    }
    // The selection's count stands in its pair's buttons, which replace the whole queue's; its reset has a name.
    expect(states['one selected'].buttons).toEqual(expect.arrayContaining(['Approve selected (1)', 'Undo selected (1)']));
    expect(states['several selected'].buttons).toEqual(expect.arrayContaining(['Approve selected (3)', 'Undo selected (3)']));
    expect(states['several selected'].buttons).not.toEqual(expect.arrayContaining(['Approve all']));
    if (viewport.phone) {
      expect(states['several selected'].buttons, 'Clear applied is the whole queue\'s: not shown with a selection').not.toContain('Clear applied');
      expect(states['nothing selected'].buttons).toContain('Clear applied');
    }
  });

  test(`D2-SEARCH: on ${name} the scrolled queue never shows through or around the pinned controls`, async ({ page }) => {
    await mount(page, viewport);
    await readSearchableQueue(page);
    const detail = page.locator('#utility-problematic-detail');
    const firstTop = await detail.locator('.edits-queue-controls').evaluate((node) => {
      let area = node.parentElement;
      while (area !== document.documentElement && !/(auto|scroll)/.test(getComputedStyle(area).overflowY)) area = area.parentElement;
      const top = node.getBoundingClientRect().top - (area === document.documentElement ? 0 : area.getBoundingClientRect().top);
      area.scrollTop = 900;
      return top;
    });
    // Close to the panel's top: nothing but the panel's own inset above the controls.
    if (!viewport.phone) expect(firstTop, 'the controls start right under the panel\'s top inset').toBeLessThanOrEqual(14);

    await expect.poll(() => detail.locator('.edits-queue-controls').evaluate((node) => {
      let area = node.parentElement;
      while (area !== document.documentElement && !/(auto|scroll)/.test(getComputedStyle(area).overflowY)) area = area.parentElement;
      return area.scrollTop;
    })).toBeGreaterThan(600);
    const seen = await detail.locator('.edits-queue-controls').evaluate((bar, phone) => {
      let area = bar.parentElement;
      while (area !== document.documentElement && !/(auto|scroll)/.test(getComputedStyle(area).overflowY)) area = area.parentElement;
      const page = area === document.documentElement;
      const frame = page ? { left: 0, top: 0, width: window.innerWidth } : { left: area.getBoundingClientRect().left + area.clientLeft,
        top: area.getBoundingClientRect().top + area.clientTop, width: area.clientWidth };
      const box = bar.getBoundingClientRect();
      // The covered box: the controls and the strip above them, out to the scroll area's side edges (on a phone the
      // page's side padding holds no list, so the controls' own width).
      const covered = { left: phone ? box.left : frame.left, right: phone ? box.right : frame.left + frame.width, top: frame.top, bottom: box.bottom };
      const through = [];
      for (let x = covered.left + 0.5; x < covered.right; x += 3) {
        for (let y = covered.top + 0.5; y < covered.bottom; y += 2) {
          const top = document.elementFromPoint(x, y);
          if (top && !bar.contains(top)) through.push(`${top.tagName.toLowerCase()}.${top.className} at ${Math.round(x)},${Math.round(y)}`);
        }
      }
      // Queue text that lies inside the covered box: what would show without the cover.
      const under = [...document.querySelectorAll('[data-edits-queue-row], .album-track-section summary')].filter((node) => {
        const rect = node.getBoundingClientRect();
        return rect.bottom > covered.top && rect.top < covered.bottom;
      }).length;
      const cover = getComputedStyle(bar, '::before');
      const [, alpha = '1'] = cover.backgroundColor.match(/rgba\([^)]*,\s*([\d.]+)\)/) || [];
      return { pinnedAt: Math.round(box.top - frame.top), through: [...new Set(through)].slice(0, 5), under, alpha: Number(alpha),
        cover: cover.backgroundColor, image: cover.backgroundImage };
    }, Boolean(viewport.phone));
    expect(seen.under, 'queue rows lie under the pinned controls').toBeGreaterThan(0);
    expect(seen.through, 'nothing of the queue is on top anywhere in the covered box').toEqual([]);
    expect(seen.alpha, `the cover (${seen.cover}) is solid`).toBe(1);
    expect(seen.cover).not.toBe('rgba(0, 0, 0, 0)');
    expect(seen.pinnedAt, 'the controls are pinned at the scroll area\'s top, with only their inset above').toBeLessThanOrEqual(viewport.phone ? 0 : 14);
  });

  test(`D2-SEARCH: on ${name} typing lists only the matching changes with their counts, and clearing brings the queue back`, async ({ page }) => {
    await mount(page, viewport);
    await readSearchableQueue(page);
    const detail = page.locator('#utility-problematic-detail');
    const rows = detail.locator('[data-edits-queue-row]');
    const kind = detail.locator('[data-edits-queue-kind-group] > summary');
    // A long list mounts the rows near the screen: more than the ten a search finds, from the queue's first album on.
    const expectWholeQueue = async () => {
      await expect(kind).toContainText('40 albums, 40 changes');
      await expect.poll(() => rows.count()).toBeGreaterThan(10);
      await expect(rows.first()).toContainText('Harbor Sessions 1');
      await expect(rows.nth(1)).toContainText('Meadow Sessions 2');
    };
    await expectWholeQueue();
    await expect(searchBox(page)).toHaveAttribute('placeholder', 'Filter artist, album, or track');

    // Case, spacing and word order do not matter; every word must be found.
    await searchBox(page).fill('  SESSIONS   harbor ');
    await expect(rows).toHaveCount(10);
    await expect(kind).toContainText('10 albums, 10 changes');
    for (const text of await rows.allInnerTexts()) expect(text).toMatch(/Harbor Sessions/);
    await expect(searchBox(page), 'typing keeps the box and its text').toBeFocused();
    await expect(searchBox(page)).toHaveValue('  SESSIONS   harbor ');
    await expect(page.getByRole('button', { name: 'Clear search' })).toBeVisible();
    // One read after the pause in typing, not one per letter.
    expect(await page.evaluate(() => window.queueReads.filter(Boolean))).toEqual(['SESSIONS harbor']);
    // The whole queue's buttons act on the whole queue: unavailable while only a part is listed.
    for (const label of ['Approve all', 'Undo all', 'Clear applied']) await expect(detail.getByRole('button', { name: label })).toBeDisabled();
    await expect(detail.getByRole('button', { name: /^Write to files/ })).toBeDisabled();

    // Two letters search nothing yet: the whole queue stays, with no message.
    await searchBox(page).fill('ha');
    await expectWholeQueue();
    await expect(detail.locator('[data-edits-queue-partial]')).toHaveCount(0);
    await expect(detail.getByRole('button', { name: 'Approve all' })).toBeEnabled();
    expect(await page.evaluate(() => window.queueReads.filter(Boolean)), 'no read for two letters').toEqual(['SESSIONS harbor']);

    await searchBox(page).fill('harbor glass');
    await expect(detail.locator('[data-edits-queue-partial]')).toHaveCount(0);
    await expect(rows).toHaveCount(0);
    await expect(detail).toContainText('No matching changes.');
    await expect(searchBox(page)).toBeVisible();

    await page.getByRole('button', { name: 'Clear search' }).click();
    await expectWholeQueue();
    await expect(searchBox(page)).toHaveValue('');
    await expect(detail.getByRole('button', { name: 'Approve all' })).toBeEnabled();
    await expect(detail.getByRole('button', { name: /^Write to files \(655\)$/ })).toBeEnabled();
    if (viewport.phone) await insideScreen(page, detail);
  });
}

test('D2-SEARCH: at a 1180 px window the controls stay one line with several changes selected, and the search box gives way first', async ({ page }) => {
  await mount(page, { width: 1180, height: 800 });
  await readSearchableQueue(page);
  const wide = await searchBox(page).evaluate((node) => node.closest('.edits-queue-search').getBoundingClientRect().width);
  await selectRows(page, 3);
  const seen = await pinnedControls(page);
  expect(seen.lines).toBe(1);
  expect(seen.outside).toEqual([]);
  const narrow = await searchBox(page).evaluate((node) => node.closest('.edits-queue-search').getBoundingClientRect().width);
  expect(narrow).toBeLessThanOrEqual(wide);
  expect(narrow, 'the search box keeps a usable width').toBeGreaterThanOrEqual(120);
  await expect(undoPair(page)).toHaveText('Undo selected (3)');
  await expect(page.getByRole('button', { name: 'Clear selection' })).toBeVisible();
});

// The filter's queue: the server's part of it answered here from the rows by the states and kinds a read names.
async function readFilteredQueue(page, { ready = true } = {}) {
  await page.evaluate(async (statesReady) => {
    const row = (state, kind, n, title) => ({ stored: state, section: /pending|approved/.test(state) ? 'review' : 'applied', kind, field: 'title',
      disc_number: 1, track_number: n, track_title: title, current_value: title.toLowerCase(), proposed_value: title,
      mode: /pending|approved/.test(state) ? 'review' : 'auto', state: state.replace('state_', '') });
    const rows = [row('state_pending', 'track_title', 1, 'Low Tide'), row('state_pending', 'track_title', 2, 'Grey Heron'),
      row('state_approved', 'track_title', 3, 'Ferry Bell'), row('state_pending', 'spacing', 4, 'Harbour Wall'),
      row('state_applied', 'case', 5, 'Lantern Song'), row('state_undone', 'case', 6, 'Copper Hills')];
    const choices = [['pending', ['state_pending']], ['to_write', ['state_approved']], ['applied', ['state_applied']], ['written', ['state_written']],
      ['undone', ['state_undone']], ['failed', ['state_failed_approved']]].map(([key, states]) => ({ key, states, left: key === 'to_write' ? states : [] }));
    window.filterRequests = [];
    window.fetch = async (url, options = {}) => {
      const asked = new URL(String(url), 'http://queue.test');
      window.filterRequests.push([options.method || 'GET', asked.pathname + decodeURIComponent(asked.search), options.body ? JSON.parse(options.body) : null]);
      const answer = (body) => ({ ok: true, status: 200, json: async () => body });
      if (asked.pathname.endsWith('/edits/filter')) {
        const counts = Object.values(rows.reduce((held, item) => {
          const key = `${item.stored}:${item.kind}`;
          held[key] = held[key] || { state: item.stored, kind: item.kind, rows: 0, left_rows: 0 };
          held[key].rows += 1;
          return held;
        }, {}));
        return answer({ ready: statesReady, choices, counts: statesReady ? counts : [] });
      }
      if (options.method === 'POST') return answer({ run: null });
      if (!asked.pathname.endsWith('/corrections/edits')) return answer({ batches: [] });
      const named = (name) => (asked.searchParams.get(name) || '').split(',').filter(Boolean);
      const [states, kinds] = [named('states'), named('kinds')];
      const filtered = states.length + kinds.length > 0;
      const shown = rows.filter((item) => (!states.length || states.includes(item.stored)) && (!kinds.length || kinds.includes(item.kind)));
      const section = (name) => {
        const own = [...new Set(shown.filter((item) => item.section === name).map((item) => item.kind))].sort();
        const of = (kind) => shown.filter((item) => item.section === name && item.kind === kind);
        return { kinds: own.map((kind) => ({ kind, albums: filtered ? null : 1, rows: of(kind).length })),
          pages: Object.fromEntries(own.map((kind) => [kind, { next_after: null, albums: [{ album_key: 'ferry', album_title: 'Night Ferry',
            artist_name: 'Harbor Lights', track_count: 9, source: 'musicbrainz', rows: of(kind).map(({ stored, section: _own, ...item }) => item) }] }])) };
      };
      return answer({ section: 'all', write_count: 1, writes_enabled: true, states_ready: statesReady, choices,
        settings: { auto_submit_bulks: false }, sections: { review: section('review'), applied: section('applied') } });
    };
    // As the app hands them over (bootstrap-utility-event-handlers.js).
    document.addEventListener('click', (event) => { if (!event.target.closest('.utility-problem-filter-button, .utility-problem-filter-menu')) closeEditsQueueFilter(); });
    document.addEventListener('keydown', handleEditsQueueFilterKeydown);
    await loadUtilityEditsQueue(true);
  }, ready);
}
const queueRows = (page) => page.locator('#utility-problematic-detail [data-edits-queue-row]');
const filterMenu = (page) => page.getByRole('listbox', { name: 'Filters' });
const filterOption = (page, name) => filterMenu(page).getByRole('option', { name });

for (const [name, viewport] of VIEWPORTS) {
  test(`EQ-FILTER: on ${name} the filter shows only the chosen states and sections, with their numbers, and its buttons decide only those`, async ({ page }) => {
    await mount(page, viewport);
    await readFilteredQueue(page);
    await expect(queueRows(page)).toHaveCount(6);
    const controls = page.locator('.edits-queue-controls');
    const height = (await controls.boundingBox()).height;

    await page.getByRole('button', { name: 'Filters' }).click();
    await expect(filterOption(page, /^Approval needed/)).toContainText('3');
    await expect(filterOption(page, /^Undone/)).toContainText('1');
    await expect(filterOption(page, /^Track title: substantial change/)).toContainText('3');
    // The whole menu is on the screen and over the list.
    const menu = await filterMenu(page).boundingBox();
    expect(menu.x).toBeGreaterThanOrEqual(0);
    expect(menu.x + menu.width).toBeLessThanOrEqual(viewport.width);
    const last = filterOption(page, /^Undone/);
    expect(await last.evaluate((node) => { const box = node.getBoundingClientRect(); return node.contains(document.elementFromPoint(box.left + 40, box.top + box.height / 2)); })).toBe(true);

    await filterOption(page, /^Approval needed/).click();
    await expect(queueRows(page)).toHaveCount(3);
    await expect(filterMenu(page), 'a pick leaves the menu open for the next one').toBeVisible();
    await expect(filterOption(page, /^Track title: substantial change/)).toContainText('2');
    await filterOption(page, /^Track title: substantial change/).click();
    await expect(queueRows(page)).toHaveCount(2);
    await page.keyboard.press('Escape');
    await expect(filterMenu(page)).toBeHidden();
    await expect(page.getByRole('button', { name: 'Filters' })).toBeFocused();

    const detail = page.locator('#utility-problematic-detail');
    // No line over the list repeats the filter: its button's dot says one is on.
    await expect(detail.locator('[data-edits-queue-filtered]')).toHaveCount(0);
    await expect(detail.getByText('Clear filter')).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Filters' })).toHaveAttribute('data-indicator', 'dot');
    await expect(queueRows(page)).toHaveCount(2);
    await expect(detail).toContainText('Low Tide');
    await expect(detail).not.toContainText('Harbour Wall');
    expect((await controls.boundingBox()).height, 'the controls keep their lines').toBe(height);
    await page.getByRole('button', { name: 'Approve all shown' }).click();
    const sent = await page.evaluate(() => window.filterRequests.filter(([method]) => method === 'POST'));
    expect(sent).toEqual([['POST', '/api/musicbrainz/corrections/rows/approve',
      { all: true, filter: { states: ['state_pending'], left: [], kinds: ['track_title'] } }]]);

    // The filter ends where it was chosen: its two options, picked again.
    await page.getByRole('button', { name: 'Filters' }).click();
    await filterOption(page, /^Approval needed/).click();
    await filterOption(page, /^Track title: substantial change/).click();
    await page.keyboard.press('Escape');
    await expect(queueRows(page)).toHaveCount(6);
    await expect(page.getByRole('button', { name: 'Filters' })).toHaveAttribute('data-indicator', 'none');
    await expect(page.getByRole('button', { name: 'Approve all', exact: true })).toBeVisible();
  });

  test(`EQ-FILTER: on ${name} Write to files has no button of the filter beside it, with a filter on or off`, async ({ page }) => {
    await mount(page, viewport);
    await readFilteredQueue(page);
    // Its part of the controls holds the Auto submit switch and Write to files alone: the filter is chosen and ended
    // in its menu.
    const beside = () => page.locator('.edits-queue-output button').evaluateAll((buttons) => buttons
      .filter((button) => button.getClientRects().length).map((button) => button.textContent.trim().replace(/\s+/g, ' ')));
    const off = await beside();
    expect(off.filter((label) => !/^(Write to files|Auto submit bulks)/.test(label)), 'no other button stands there').toEqual([]);
    expect(off.some((label) => /^Write to files/.test(label))).toBe(true);
    await page.getByRole('button', { name: 'Filters' }).click();
    await filterOption(page, /^To be written/).click();
    await page.keyboard.press('Escape');
    await expect(queueRows(page)).toHaveCount(1);
    await expect(page.getByRole('button', { name: /^Write to files \(1\)/ })).toBeEnabled();
    expect((await beside()).map((label) => label.replace(/\(\d+\)/, '').trim())).toEqual(off.map((label) => label.replace(/\(\d+\)/, '').trim()));
    await expect(page.getByRole('button', { name: /Show only the changes to be written|Show all changes/ })).toHaveCount(0);
    // The way back: the same option of the menu.
    await page.getByRole('button', { name: 'Filters' }).click();
    await filterOption(page, /^To be written/).click();
    await expect(queueRows(page)).toHaveCount(6);
  });

  test(`EQ-FILTER: on ${name} "Selected" shows the selection alone, and a change no longer selected leaves it`, async ({ page }) => {
    await mount(page, viewport);
    await readFilteredQueue(page);
    await selectRows(page, 2);
    await page.getByRole('button', { name: 'Filters' }).click();
    await filterOption(page, /^Selected/).click();
    await expect(queueRows(page)).toHaveCount(2);
    await page.keyboard.press('Escape');
    await page.locator('[data-edits-queue-clear-selection]').click();
    await expect(queueRows(page)).toHaveCount(6);
  });
}

test('EQ-FILTER: while its numbers are being read the menu says the same as the queue does while it opens', async ({ page }) => {
  await mount(page);
  await readFilteredQueue(page);
  await page.evaluate(() => {
    const read = window.fetch;
    window.fetch = async (url, options) => {
      if (String(url).includes('/edits/filter')) await new Promise((resolve) => { window.letNumbers = resolve; });
      return read(url, options);
    };
  });
  await page.getByRole('button', { name: 'Filters' }).click();
  await expect(filterMenu(page)).toHaveText(LOADING_TEXT);
  await page.evaluate(() => window.letNumbers());
  await expect(filterMenu(page).getByRole('option').first()).toBeVisible();
  await expect(filterMenu(page)).not.toContainText('Loading');
});

test('EQ-FILTER: while the changes are still being counted the menu says so and shows no number', async ({ page }) => {
  await mount(page);
  await readFilteredQueue(page, { ready: false });
  await page.getByRole('button', { name: 'Filters' }).click();
  await expect(filterMenu(page)).toHaveText('The changes are still being counted. The filter is ready in a moment.');
  await expect(filterMenu(page).getByRole('option')).toHaveCount(0);
  await expect(queueRows(page)).toHaveCount(6);
});
