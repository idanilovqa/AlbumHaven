// Every panel the app opens at a trigger, on one page whose side bar folds by the app's own CSS. A panel's `owner` is
// the function that hands its placing to the shared follower (runtime/trigger-anchor.js), `places` the one that sets
// its position; anchoredPanelsFollow.spec.js compares both with the scripts, so a new panel has to be added here.
const fs = require('node:fs');
const path = require('node:path');
const { parse } = require('acorn');

const repositoryRoot = path.join(__dirname, '..', '..');
const scriptRoot = path.join(repositoryRoot, 'music_app/static/js');
const GALLERY = 'runtime/gallery-main-interactions.js';

// `side`: the edge of the panel that keeps its distance from its trigger (`beside`, where that is not the trigger).
// `fixedByFold`: the side bar does not move this trigger. `joined`: the outline runs on from the trigger.
// `closesOnResize`: its page closes it when the window changes its size.
const ANCHORED_PANELS = [
  { name: 'search suggestions', trigger: '#search-form .search-field-control', panel: '#recent-search-popover', side: 'left',
    sameWidth: true, open: () => openRecentSearchPopover(),
    owner: `${GALLERY}#positionSearchSuggestionsSurface`, places: `${GALLERY}#placeSearchSuggestionsSurface` },
  { name: 'Sources', trigger: '#gallery-sources-button', panel: '#gallery-sources-menu', side: 'right', joined: true,
    open: () => openGalleryMainSurface('sources', document.getElementById('gallery-sources-button'), document.getElementById('gallery-sources-menu')),
    owner: `${GALLERY}#positionGalleryAnchoredSurface`, places: `${GALLERY}#placeGalleryAnchoredSurface` },
  { name: 'Album types', trigger: '#types', panel: '#gallery-album-types-menu', side: 'right', joined: true,
    open: () => openGalleryMainSurface('album-types', document.getElementById('types'), document.getElementById('gallery-album-types-menu')),
    owner: `${GALLERY}#positionGalleryAnchoredSurface`, places: `${GALLERY}#placeGalleryAnchoredSurface` },
  { name: 'Artist Info', trigger: '#info', panel: '.artist-info-overlay', side: 'left', beside: '[data-gallery-bar-instance="gallery"]', joined: true,
    open: () => openGalleryMainSurface('artist:Quillmere', document.getElementById('info'), document.querySelector('.artist-info-overlay'), 'left'),
    owner: `${GALLERY}#positionGalleryAnchoredSurface`, places: `${GALLERY}#placeGalleryAnchoredSurface` },
  { name: 'Artist Family', trigger: '#family', panel: '.artist-family-panel', side: null, fixedByFold: true, joined: true,
    open: () => openGalleryMainSurface('artist-family', document.getElementById('family'), document.querySelector('.artist-family-panel')),
    owner: `${GALLERY}#positionArtistFamilyPanelEnvelope`, places: `${GALLERY}#placeArtistFamilyPanelEnvelope` },
  { name: 'account menu', trigger: '#account [data-account-menu-trigger]', panel: '#account [data-account-menu]', side: 'right',
    fixedByFold: true, joined: true, open: () => document.querySelector('#account [data-account-menu-trigger]').click(),
    owner: 'runtime/account-menu.js#position' },
  { name: 'member "..." menu', trigger: '[data-member-menu-trigger]', panel: '[data-member-menu]', side: 'right', joined: true, closesOnResize: true,
    open: () => document.querySelector('[data-member-menu-trigger]').click(),
    owner: 'runtime/account-menu.js#position', places: 'admin-members.js#positionMenu' },
  { name: 'genre "..." list', trigger: '[data-metadata-pill-more]', panel: '.ui-metadata-pill-popover', side: 'left',
    open: () => openMetadataPillPopover(document.querySelector('[data-metadata-pill-more]'), 'pinned'),
    owner: 'runtime/gallery-main-components.js#openMetadataPillPopover', places: 'runtime/gallery-main-components.js#fitMetadataPillPopover' },
  // A card's counted genre lists every genre in the top layer, which its card cannot clip: the same owner hands it to
  // the shared follower, with a placer of its own for that layer.
  { name: 'card genre list', trigger: '[data-counted-pills] [data-metadata-pill-counted]', panel: '[data-counted-pills] .ui-metadata-pill-popover', side: 'left',
    open: () => openMetadataPillPopover(document.querySelector('[data-counted-pills] [data-metadata-pill-counted]'), 'pinned'),
    owner: 'runtime/gallery-main-components.js#openMetadataPillPopover', places: 'runtime/gallery-main-components.js#placeMetadataPillLayer' },
  { name: 'dialog opened at a button', trigger: '#period', panel: '#app-form-modal .confirm-modal-dialog', side: 'right', joined: true,
    open: () => { showAppFormDialog({ title: 'Date range', anchor: document.getElementById('period'), contentHtml: '<p>From</p>' }); },
    owner: 'runtime/browser-dialog-helpers.js#showAppFormDialog', places: 'runtime/browser-dialog-helpers.js#place' },
  { name: 'period picker', trigger: '[data-calendar-trigger="fromDate"]', panel: '.calendar-picker', side: 'left', joined: true,
    open: () => document.querySelector('[data-calendar-trigger="fromDate"]').click(),
    owner: 'runtime/date-range-picker.js#render', places: 'runtime/date-range-picker.js#place' },
  { name: 'loop settings', trigger: '[data-loop-speed-value-button]', panel: '[data-loop-speed-menu]', side: 'right', joined: true,
    open: () => toggleUtilityLoopSettingMenu('fixture', 'speed'),
    owner: 'runtime/utility-loop-playback.js#positionUtilityLoopSpeedMenu', places: 'runtime/utility-loop-playback.js#placeUtilityLoopSpeedMenu' },
  { name: 'Problematic Files filter', trigger: '#problem-filter', panel: '#problem-menu', side: 'right', joined: true,
    open: () => renderProblemFilterControls({ problemFilterButton: document.getElementById('problem-filter'),
      problemFilterMenu: document.getElementById('problem-menu') }),
    owner: 'runtime/utility-list-builders.js#renderProblemFilterControls' },
  { name: 'Edits Queue filter', trigger: '[data-edits-queue-filter-toggle]', panel: '[data-edits-queue-filter-menu]', side: 'right', joined: true,
    open: () => openEditsQueueFilter(),
    owner: 'runtime/edits-queue-filter.js#renderEditsQueueFilter' },
  { name: 'settings choice list', trigger: '#choice', panel: '.settings-foobar-format-menu', side: 'left', joined: true,
    open: () => openUtilityChoiceDropdown(document.getElementById('choice'), { formats: ['One', 'Two'], selected: 'One', label: 'Choice', onSelect() {} }),
    owner: 'runtime/library-settings.js#openUtilityChoiceDropdown', places: 'runtime/library-settings.js#place' },
  { name: 'Edit Tags exception list', trigger: '#exception', panel: '#tag-editor-exception-menu', side: 'left', sameWidth: true,
    open: () => openTagEditorExceptionMenu(),
    owner: 'runtime/utility-loaders-and-cover-lookup.js#openTagEditorExceptionMenu', places: 'runtime/utility-loaders-and-cover-lookup.js#positionTagEditorExceptionMenu' },
  { name: 'hover label', trigger: '#cut', panel: '.hover-label', side: 'left',
    open: () => document.getElementById('cut').focus(),
    owner: 'runtime/hover-label.js#revealHoverLabel', places: 'runtime/hover-label.js#placeHoverLabel' },
];

// What sets a position by script and is no panel at a trigger.
const NOT_AT_A_TRIGGER = {
  'runtime/modal-and-overlay-helpers.js#placePointerMenu': 'a right-click menu, at the pointer',
  'runtime/modal-and-overlay-helpers.js#refitPointerMenu': 'a right-click menu, at the pointer',
  'runtime/modal-and-overlay-helpers.js#positionGalleryFocusGlow': 'the frame around a focused card',
  'runtime/album-details-components.js#animateAlbumDetailsCoverShuffle': 'a cover in its animation',
  'runtime/loop-range-controls.js#render': 'a handle on its track',
  'runtime/problematic-files-virtual-list.js#spaceRows': 'the room above and below the rows of a long list',
  'runtime/virtual-artist-grid.js#<top-level>': 'the gallery cards in the fold',
  'runtime/gallery-card-component.js#probeGalleryGenrePills': 'genres measured out of sight',
  'runtime/gallery-main-interactions.js#openGalleryMainSurface': 'the phone drawer, under the app bar',
  'runtime/gallery-main-interactions.js#positionGalleryFamilyPanel': 'the closed Artist Family panel, under the gallery bar',
};

const POSITIONS = ['left', 'top', 'right', 'inset', 'cssText'];
const read = file => fs.readFileSync(path.join(scriptRoot, file), 'utf8');
const scripts = (folder = '') => fs.readdirSync(path.join(scriptRoot, folder), { withFileTypes: true }).flatMap((entry) => {
  const name = path.posix.join(folder, entry.name);
  if (entry.isDirectory()) return entry.name === 'vendor' ? [] : scripts(name);
  return entry.name.endsWith('.js') && !entry.name.includes('bundle') ? [name] : [];
});

// Every place in the scripts that hands a panel to the shared follower, and every one that sets a panel's position.
function findPanelOwners() {
  const found = { owners: new Set(), places: new Set() };
  for (const file of scripts()) {
    if (file === 'runtime/trigger-anchor.js') continue;
    const visit = (node, name) => {
      if (!node || typeof node !== 'object') return;
      if (Array.isArray(node)) { node.forEach(child => visit(child, name)); return; }
      let inside = name;
      if (node.type === 'FunctionDeclaration') inside = node.id.name;
      if (node.type === 'VariableDeclarator' && /Function/.test(node.init?.type || '')) inside = node.id.name;
      if (node.type === 'CallExpression' && ['syncTriggerAnchor', 'followTrigger'].includes(node.callee.name)) {
        found.owners.add(`${file}#${inside}`);
      }
      const target = node.type === 'AssignmentExpression' && node.left;
      if (target && target.type === 'MemberExpression' && POSITIONS.includes(target.property.name)
          && target.object.type === 'MemberExpression' && target.object.property.name === 'style') found.places.add(`${file}#${inside}`);
      if (node.type === 'CallExpression' && node.callee.property?.name === 'setProperty' && POSITIONS.includes(node.arguments[0]?.value)) {
        found.places.add(`${file}#${inside}`);
      }
      for (const [key, child] of Object.entries(node)) if (key !== 'type' && child && typeof child === 'object') visit(child, inside);
    };
    visit(parse(read(file), { ecmaVersion: 'latest', sourceType: 'script', allowReturnOutsideFunction: true }).body, '<top-level>');
  }
  return found;
}

const STYLES = ['runtime/base-layout.css', 'runtime/account-menu.css', 'dialog-component.css', 'runtime/utilities.css',
  'runtime/non-album-and-player.css', 'runtime/hover-label.css', 'app-chrome.css', 'gallery-main.css', 'runtime/trigger-anchor.css',
  'appearance-backgrounds.css', 'button-component.css', 'date-range-picker.css', 'search-input.css'];
const SCRIPTS = ['button-component.js', 'runtime/trigger-anchor.js', 'runtime/gallery-main-components.js', GALLERY,
  'runtime/bootstrap-gallery-event-handlers.js', 'runtime/date-range-picker.js', 'runtime/browser-dialog-helpers.js', 'runtime/account-menu.js',
  'runtime/library-settings.js', 'runtime/utility-loop-playback.js', 'runtime/utility-list-builders.js', 'runtime/edits-queue-filter.js',
  'runtime/utility-loaders-and-cover-lookup.js', 'runtime/hover-label.js'];

function pageBody() {
  const template = file => fs.readFileSync(path.join(repositoryRoot, 'music_app/templates/partials', file), 'utf8');
  const dialog = template('app-form-modal.html').replace(/{%[^]*?%}|{{[^]*?}}/g, '');
  const button = (id, label, more = '') => `<button id="${id}" class="action-button" type="button" ${more}>${label}</button>`;
  return `<div id="notice" style="height:0"></div>
  <div class="layout shell-layout" id="app-shell">
    <div class="app-bar"><div></div>
      <form class="toolbar-left" id="search-form"><div class="search-input-wrap search-field"><div class="search-field-control ui-input-action">
        <input type="search" id="search-input" aria-expanded="false"></div>
        <div class="recent-search-popover" id="recent-search-popover" role="listbox" hidden></div></div></form>
      <div class="toolbar-right" id="account" data-account-menu-component style="position:relative">
        ${button('account-trigger', 'A', 'data-account-menu-trigger aria-expanded="false"')}
        <div class="account-menu" data-account-menu role="menu" hidden><button class="account-menu-item" role="menuitem">Settings</button></div></div>
    </div>
    <aside class="shell-navigation-rail" id="rail"></aside>
    <main class="shell-main-surface">
      <!-- As on the real page, the phone's page header comes first and is hidden on a wide window. -->
      <header class="gallery-bar mobile-page-header" id="mobile-page-header" data-gallery-bar data-gallery-bar-instance="page" hidden></header>
      <div class="gallery-bar" data-gallery-bar data-gallery-bar-instance="gallery">
        <button id="info" class="action-button" data-artist-info-trigger data-artist="Quillmere">i</button>
        ${button('gallery-sources-button', 'S')}${button('types', 'T')}${button('family', 'F')}</div>
      <div id="albums-scroll"><div id="row" style="display:flex;gap:16px;align-items:flex-start;padding:12px 0">
        <div data-pills style="width:150px"></div>
        <div data-admin-roster><div class="member-actions" data-account-menu-component>
          ${button('member', '...', 'data-account-menu-trigger data-member-menu-trigger="7" aria-expanded="false"')}
          <div class="gallery-anchored-menu member-actions-menu" role="menu" hidden data-account-menu data-member-menu="7"><button role="menuitem">Edit</button></div></div></div>
        ${button('choice', 'Choice')}
        <div class="utility-problem-filter" style="width:140px;padding-right:3px;display:flex;justify-content:flex-end">${button('problem-filter', 'P')}
          <div id="problem-menu" class="utility-problem-filter-menu" hidden></div></div>
        <form id="tag-editor-form"><div class="ui-dropdown-control" id="exception" style="width:120px"><input data-tag-field="exception_type" aria-expanded="false" readonly>
          <div class="tag-editor-exception-menu" id="tag-editor-exception-menu" role="listbox" hidden></div></div></form>
        <span id="cut" tabindex="0" data-hover-label style="width:60px;overflow:hidden;white-space:nowrap">A label cut off by its box</span>
        <div class="utility-loop-entry" style="width:90px">${button('speed', '1x', 'data-loop-speed-value-button="fixture"')}
          <div class="utility-loop-speed-menu" data-loop-speed-menu="fixture" hidden>${['0.5x', '1x', '2x'].map(speed => `<button aria-checked="${speed === '1x'}">${speed}</button>`).join('')}</div></div>
        ${button('period', 'Period')}
        <div class="utility-problem-filter" id="queue-search" style="width:180px;padding-right:3px;display:flex;justify-content:flex-end">
          ${button('queue-filter', 'Q', 'data-edits-queue-filter-toggle="1"')}
          <div class="utility-problem-filter-menu" data-edits-queue-filter-menu role="listbox" hidden></div></div>
      </div><div id="dates" style="width:420px"></div><div data-counted-pills style="width:150px"></div></div>
    </main>
  </div>
  <div class="gallery-anchored-menu" id="gallery-sources-menu" data-trigger-anchor-context="chrome" hidden><button>Library</button></div>
  <div class="gallery-anchored-menu" id="gallery-album-types-menu" data-trigger-anchor-context="content" hidden><button>Studio</button></div>
  <aside class="artist-info-overlay" role="dialog" hidden><header><h2>Quillmere</h2></header><div class="artist-info-overlay__body">Text</div></aside>
  <aside class="artist-family-panel" data-artist-family-panel hidden><div>Family</div></aside>
  ${dialog}`;
}

async function mountAnchoredPanels(page) {
  await page.setViewportSize({ width: 1500, height: 900 });
  await page.route('http://anchored-panels.test/', route => route.fulfill({ contentType: 'text/html; charset=utf-8',
    body: `<!doctype html><html data-appearance-mode="dark"><body style="margin:0">${pageBody()}</body></html>` }));
  await page.goto('http://anchored-panels.test/');
  for (const file of STYLES) await page.addStyleTag({ path: path.join(repositoryRoot, 'music_app/static/css', file) });
  await page.addStyleTag({ content: `:root { --player-height: 0px; --app-bar-height: 56px; }
    .gallery-bar { display: flex; gap: 40px; } #row > * { flex: none; } #rail { min-width: 0; }
    @keyframes fixture-spinner { to { rotate: 1turn; } } .fixture-spinner { animation: fixture-spinner 1s linear infinite; }` });
  await page.evaluate(() => {
    window.frameRequests = 0;
    const request = window.requestAnimationFrame.bind(window);
    window.requestAnimationFrame = (callback) => { window.frameRequests += 1; return request(callback); };
    window.sampleFrame = request;
    window.layoutReads = 0;
    const box = Element.prototype.getBoundingClientRect;
    Element.prototype.getBoundingClientRect = function () { window.layoutReads += 1; return box.call(this); };
    window.readBox = element => box.call(element);
    window.escapeHtml = value => String(value).replaceAll('&', '&amp;').replaceAll('"', '&quot;').replaceAll('<', '&lt;');
    window.cssEscape = value => CSS.escape(value);
    window.state = { ui: { recentSearchesLoaded: true, recentSearchQueries: ['harbour glass', 'copper tide'] }, view: { selected_artist: 'Quillmere', query: '' },
      utility: { problematicAlbums: [], problematicFilesComplete: true, completeProblemReasonTypes: ['Missing year'], selectedProblemFilters: [], problemDropdownOpen: true } };
    // What the Edits Queue's filter takes from the queue (musicbrainz-corrections.js) and from the server.
    window.editsQueue = { query: '', filter: { states: [], kinds: [] }, onlySelected: false, selected: new Set(),
      searchBox: document.getElementById('queue-search') };
    window.MUSICBRAINZ_CORRECTION_KINDS = { spacing: 'Spacing only' };
    window.editsQueueUnsavedSaves = window.editsQueueUnsavedRows = window.editsQueueSelectedRows = window.editsQueueSelectedRests = () => [];
    window.editsQueueRestChanges = () => 0;
    window.EDITS_QUEUE_LOADING_TEXT = 'Loading the Edits Queue\u2026';
    window.readEditsQueueJson = async () => ({ ready: true, choices: [{ key: 'pending', states: ['state_pending'], left: [] }],
      counts: [{ kind: 'spacing', state: 'state_pending', rows: 3, left_rows: 0 }] });
    window.usesMobilePageLayout = () => false;
    window.getTagEditorElements = () => ({ form: document.getElementById('tag-editor-form') });
    window.hydrateDeferredNonAlbumTracksForAlbumTypes = () => {};
    window.updateUtilityLoopAudioRate = () => {};
  });
  for (const file of SCRIPTS) await page.addScriptTag({ path: path.join(scriptRoot, file) });
  await page.evaluate(() => {
    window.hydrateDeferredNonAlbumTracksForAlbumTypes = () => {};
    window.updateUtilityLoopAudioRate = () => {};
    attachAccountMenu(document.getElementById('account'));
    document.querySelector('[data-pills]').innerHTML = buildMetadataPillListHtml(['Folk', 'Drone', 'Ambient', 'Choral', 'Jazz', 'Dub'], {});
    // A card's genre line as its fit leaves it: one counted pill that lists every genre.
    const genres = ['Folk', 'Drone', 'Ambient', 'Choral', 'Jazz', 'Dub'];
    const counted = document.createElement('div');
    counted.className = 'ui-metadata-pill-list';
    Object.assign(counted.dataset, { metadataPillList: '', metadataPillFit: 'count', metadataPillValues: JSON.stringify(genres) });
    counted.innerHTML = metadataPillHtml(genres[0], 'gold', 'compact', { rest: genres.length - 1, opens: true, total: genres.length });
    document.querySelector('[data-counted-pills]').append(counted);
    document.getElementById('dates').innerHTML = buildDateRangePicker({ fromDate: '2026-09-01', toDate: '2026-09-23' });
    mountDateRangePicker(document.getElementById('dates'));
  });
  await page.addScriptTag({ path: path.join(scriptRoot, 'admin-members.js') });
}

module.exports = { ANCHORED_PANELS, NOT_AT_A_TRIGGER, findPanelOwners, mountAnchoredPanels };
