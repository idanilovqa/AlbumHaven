// "MBID: Missing relationship": a membership Discogs lists and MusicBrainz lacks is a Problematic Files entry of its
// own. Its row names the band and the member; its detail has both artists' pages and never asks for an album.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const repoRoot = path.join(__dirname, '..', '..', '..');
const LABEL = 'MBID: Missing relationship';
const page = (digit) => `https://musicbrainz.org/artist/${digit.repeat(8)}-1111-4111-8111-${digit.repeat(12)}`;

function entry(relationship = {}) {
  return {
    key: 'missing-relationship::90:82', entity_kind: 'musicbrainz_relationship', name: 'Tide & Water',
    album_artist: 'Ada Birk', track_count: 0, track_paths: [], problem_reasons: [LABEL], detail_loaded: false,
    relationship: {
      band: { name: 'Tide & Water', musicbrainz_url: page('1'), discogs_url: 'https://www.discogs.com/artist/90' },
      member: { name: 'Ada Birk', musicbrainz_url: page('2'), discogs_url: 'https://www.discogs.com/artist/82' },
      former: false, ...relationship,
    },
  };
}

function loadContext(items, { allowed = true } = {}) {
  const requests = [];
  const context = {
    console, document: { querySelector: () => null }, window: { AlbumHavenCapabilities: { allows: () => allowed } },
    ButtonComponent: require(path.join(repoRoot, 'music_app/static/js/button-component.js')),
    state: { utility: { problematicFiles: items, problematicArtistItems: [], problematicServerSearchItems: [],
      selectedProblemFilters: [], problematicFilesComplete: true, detailLoadPromises: {} } },
    // As the real one (album-artbox.js), which escapes its label itself.
    buildAlbumArtboxHtml: ({ label }) => `<span class="artbox" aria-label="${context.escapeHtml(label)}"></span>`,
    fetch: async (url) => { requests.push(url); throw new Error('no request expected'); },
  };
  vm.createContext(context);
  for (const file of ['markup-format-helpers', 'alert-components', 'compact-data-table', 'utility-list-builders',
    'problematic-detail-builders', 'musicbrainz-contributions',
    'player-and-waveform', 'utility-loaders-and-cover-lookup']) {
    const relative = `music_app/static/js/runtime/${file}.js`;
    vm.runInContext(fs.readFileSync(path.join(repoRoot, relative), 'utf8'), context, { filename: relative });
  }
  return { context, requests };
}

test('its row names the band, with the member and the label under it', () => {
  const { context } = loadContext([entry()]);
  const options = context.getProblematicAlbumNavigationOptions(entry(), false);
  assert.equal(options.label, 'Tide & Water');
  assert.equal(options.subtitle, `Ada Birk · ${LABEL}`);
  assert.equal(options.attributes['data-problematic-album-key'], 'missing-relationship::90:82');
  assert.deepEqual([...context.getProblemReasonTypes()], [LABEL]);
});

test('its detail says what is missing, with both artists on both sites and one solid button that prepares the edit', () => {
  const { context } = loadContext([entry()]);
  const html = context.buildMissingRelationshipProblemDetail(entry());
  assert.match(html, new RegExp(`data-alert-label="warning">${LABEL}<`));
  assert.match(html, /Discogs lists Ada Birk as a member of Tide &amp; Water\. MusicBrainz has no relationship/);
  for (const href of [page('1'), page('2'), 'https://www.discogs.com/artist/90', 'https://www.discogs.com/artist/82']) {
    assert.ok(html.includes(`href="${href}"`), href);
  }
  assert.equal(html.match(/<button/g).length, 1);
  assert.match(html, /<div class="utility-detected-actions"><button[^>]*utility-detail-apply[^>]*data-contribute="relationship" data-contribute-value="90:82"[^]*Add to MusicBrainz/);
  assert.doesNotMatch(loadContext([entry()], { allowed: false }).context.buildMissingRelationshipProblemDetail(entry()), /<button/);
  assert.doesNotMatch(html, /Tide & Water|data-open-tag-editor|data-fetch-problematic-cover/);
  assert.match(context.buildMissingRelationshipProblemDetail(entry({ former: true })), /as a former member of/);
});

test('selecting it never requests an album detail', async () => {
  const item = entry();
  const { context, requests } = loadContext([item]);
  assert.equal(await context.loadProblematicAlbumDetail(item.key), item);
  assert.deepEqual(requests, []);
});
