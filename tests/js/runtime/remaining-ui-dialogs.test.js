const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const root = path.resolve(__dirname, '../../..');
const read = (relativePath) => fs.readFileSync(path.join(root, relativePath), 'utf8');

test('remaining UI confirmations stay compact and Appearance offers explicit safe and destructive actions', () => {
  const css = read('music_app/static/css/dialog-component.css');
  const markup = read('music_app/templates/partials/confirm-modals.html');
  const bridge = read('music_app/static/js/runtime/appearance-backgrounds-bridge.js');

  assert.match(css, /\.confirm-modal-dialog\s*\{[^}]*width:\s*min\(440px,\s*calc\(100vw - 32px\)\)[^}]*padding:\s*20px/s);
  assert.doesNotMatch(css, /\.confirm-modal-(?:title|text|actions)\s*\{[^}]*(?:border-top|border-bottom)/s);
  assert.match(markup, /id="app-confirm-modal"[^]*role="dialog"[^]*aria-modal="true"/);
  assert.match(bridge, /cancelLabel:\s*'Keep editing'/);
  assert.match(bridge, /acceptLabel:\s*'Discard changes'/);
  assert.match(bridge, /danger:\s*true/);
});

test('Edit Tags header uses the shared modal close action', () => {
  const markup = read('music_app/templates/partials/primary-modals.html');
  const modalStart = markup.indexOf('<div class="tag-editor-modal"');
  const modal = markup.slice(modalStart, markup.indexOf('<div class="track-modal"', modalStart));
  const close = modal.match(/{% call action_button\('Close tag editor'[^]*?{% endcall %}/)?.[0] || '';

  assert.match(close, /class_name='tag-editor-close'/);
  assert.match(close, /attributes=\{'data-close-tag-editor': '1'\}/);
  assert.match(close, /<svg class="ui-icon action-button__icon" viewBox="0 0 20 20" aria-hidden="true">/);
  assert.match(close, /<path d="m5 5 10 10M15 5 5 15"/);
  assert.doesNotMatch(modal, /<button class="icon-button tag-editor-close"/);
  assert.doesNotMatch(modal, />x<\/button>/);
});

test('alerts wrap adjacent actions and lightbox closure restores focus without closing its parent', () => {
  const alertCss = read('music_app/static/css/runtime/alert-components.css');
  const lightbox = read('music_app/static/js/runtime/track-modal-lightbox-helpers.js');

  assert.match(alertCss, /\.on-page-alert__actions\s*\{[^}]*display:\s*flex[^}]*flex-wrap:\s*wrap/s);
  assert.match(lightbox, /let imageLightboxReturnFocus = null/);
  const closeLightbox = lightbox.match(/function closeImageLightbox\(\)[^]*?\n\}/)?.[0] || '';
  assert.match(closeLightbox, /const returnFocus = imageLightboxReturnFocus[^]*let focusTarget = returnFocus\?\.isConnected \? returnFocus : null/);
  assert.match(closeLightbox, /'data-open-lightbox', 'data-cover-lookup-open-lightbox'[^]*if \(replacements\.length === 1\) \[focusTarget\] = replacements/);
  assert.match(closeLightbox, /focusTarget\?\.focus\?\.\(\)/);
  assert.doesNotMatch(closeLightbox, /closeCoverLookupModal\s*\(/);
});

test('Cover Look Up puts one full-search action in the footer without redundant helper text', () => {
  const markup = read('music_app/templates/partials/primary-modals.html');
  const modalStart = markup.indexOf('<div class="cover-lookup-modal"');
  const modal = markup.slice(modalStart, markup.indexOf('<div class="non-album-modal"', modalStart));
  const footerStart = modal.indexOf('cover-lookup-modal-actions');
  const footer = modal.slice(footerStart);

  assert.ok(modal.indexOf('cover-lookup-search-action') > footerStart);
  assert.ok(footerStart > modal.indexOf('cover-lookup-modal-body'));
  assert.equal((modal.match(/id="cover-lookup-find-better-button"/g) || []).length, 1);
  assert.doesNotMatch(modal.slice(0, footerStart), /Find Better Art|cover-lookup-search-action/);
  assert.doesNotMatch(modal, /Find better cover art|Search for higher-quality artwork/);
  assert.doesNotMatch(footer, /aria-describedby="cover-lookup-search-hint"/);
  assert.doesNotMatch(footer, /id="cover-lookup-search-hint"/);
});

test('Cover Look Up keeps search and save actions on one desktop footer row', () => {
  const css = read('music_app/static/css/runtime/cover-lookup-modal.css');

  assert.match(css, /\.cover-lookup-modal-actions\s*\{[^}]*flex-wrap:\s*nowrap[^}]*align-items:\s*flex-start/s);
  assert.match(css, /\.cover-lookup-modal-status\s*\{[^}]*min-width:\s*0/s);
});

test('Album Details supplies mock-approved cover actions to AlbumArtbox', () => {
  const renderer = read('music_app/static/js/runtime/tag-editor-and-optimistic-updates.js');
  const css = read('music_app/static/css/runtime/track-modal-and-lightbox.css');

  assert.match(
    renderer,
    /ButtonComponent\.renderActionButton\(\{[\s\S]*icon: 'search'[\s\S]*data-open-track-modal-cover-lookup[\s\S]*ButtonComponent\.renderActionButton\(\{[\s\S]*icon: 'bolt'[\s\S]*data-track-modal-fast-cover-fetch[\s\S]*renderAlbumArtbox\(\{[\s\S]*overlayHtml: coverToolsHtml/,
  );
  assert.match(css, /\.track-modal-body\s*\{[^}]*grid-template-columns:\s*minmax\(228px,\s*288px\) minmax\(0,\s*1fr\)/s);
  assert.match(css, /\.track-modal-dialog:has\([^}]*editorial_canvas[^}]*\)\s*\{[^}]*grid-template-columns:\s*minmax\(228px,\s*288px\) minmax\(0,\s*1fr\)/s);
  assert.match(css, /\.track-modal-cover-shell\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\)[^}]*position:\s*relative/s);
  assert.doesNotMatch(css, /\.track-modal-cover-shell\s*\{[^}]*38px/s);
  assert.match(css, /@media \(min-width:\s*721px\)[\s\S]*\.track-modal-cover-shell\s*\{[^}]*width:\s*auto[^}]*height:\s*min\(calc\(100% - 36px\),\s*100cqw\)[^}]*aspect-ratio:\s*1/s);
  assert.doesNotMatch(css, /@media \(min-width:\s*721px\)[\s\S]*\.track-modal-cover-shell\s*\{[^}]*height:\s*100%/s);
  assert.doesNotMatch(renderer, /<div class="track-modal-cover-tools">/);
});

test('failed notification retry and clear remain separate actions that do not activate the card', () => {
  const drawer = read('music_app/static/js/runtime/cover-lookup-modal-and-drawer.js');
  const handlers = read('music_app/static/js/runtime/bootstrap-utility-event-handlers.js');

  assert.match(drawer, /status === 'failed'[^]*data-retry-cover-lookup-task/);
  assert.match(drawer, /data-clear-cover-lookup-task/);
  for (const source of [handlers.replace(/\r\n/g, '\n'), handlers.replace(/\r?\n/g, '\r\n')]) {
    const retryHandler = source.match(/const retryCoverLookupTaskButton[^]*?\r?\n\s*}\r?\n\r?\n/)?.[0] || '';
    assert.match(retryHandler, /event\.stopPropagation\(\)/);
    assert.match(retryHandler, /startCoverLookupForAlbum\(task\.album_payload, \{ backgroundOnly: true, taskId \}\)/);
  }
});

test('cover lookup notifications use self-contained cards, state labels, and shared compact actions', () => {
  const markup = read('music_app/templates/index.html');
  const drawer = read('music_app/static/js/runtime/cover-lookup-modal-and-drawer.js');
  const css = read('music_app/static/css/runtime/cover-lookup-drawer-and-related.css');

 const clear = markup.match(/{% call action_button\('Clear completed cover art lookups'[^]*?{% endcall %}/)?.[0] || '';
 const close = markup.match(/{% call action_button\('Close cover art lookups'[^]*?{% endcall %}/)?.[0] || '';
 assert.match(clear, /class_name='cover-lookup-drawer-clear'/);
 assert.match(clear, /id='cover-lookup-drawer-clear'/);
 assert.match(clear, /disabled=true/);
  assert.match(clear, /<svg class="ui-icon action-button__icon" viewBox="0 0 20 20" aria-hidden="true">/);
  assert.match(clear, /<path d="m12 3-3 7m-3 0 6 2-2 5H3l3-7Zm0 3-1 3m4-2-1 3"/);
 assert.match(close, /class_name='cover-lookup-drawer-close'/);
 assert.match(close, /action-button__icon/);
 assert.match(close, /m5 5 10 10M15 5 5 15/);
  assert.doesNotMatch(clear, /<span>Clear finished<\/span>/);
 assert.ok(markup.indexOf("id='cover-lookup-drawer-clear'") < markup.indexOf('data-close-cover-lookup-drawer'));
  // One card component for every notification kind; the cover lookup passes its state.
  assert.match(drawer, /cover-lookup-task-card \$\{stateClass\}/);
  assert.match(drawer, /buildNotificationTaskCardHtml\(\{\s*kind: looksWrong \? 'wrong_cover' : 'cover',\s*stateClass: taskStateClass,[^]*?subject: albumTitle,\s*byline: albumByline,/);
  assert.doesNotMatch(drawer, /cover-lookup-task-card navigation-tree-item/);
  assert.match(drawer, /taskStateClass = artChosen[^]*'is-completed'[^]*status === 'failed'[^]*'is-failed'[^]*'is-running'[^]*'is-completed'/s);
  assert.match(drawer, /cover-lookup-task-status-label \$\{stateClass\}/);
  assert.match(drawer, /ButtonComponent\.renderActionButton\(\{\s*icon: 'refresh',[^]*?ariaLabel: 'Retry lookup',[^]*?className: 'cover-lookup-task-retry'/);
  assert.doesNotMatch(drawer, /data-retry-cover-lookup-task="[^]*>Retry<\/button>/);
  assert.match(drawer, /ButtonComponent\.renderActionButton\(\{\s*icon: 'delete',\s*semantic: 'destructive',[^]*?className: 'cover-lookup-task-clear',[^]*?'data-clear-cover-lookup-task': task.id/);
  assert.doesNotMatch(css, /\.cover-lookup-task-clear(?::hover)?\s*\{/);
  assert.doesNotMatch(drawer, /cover-lookup-task-clear[^]*clear-notifications-icon/s);
  assert.doesNotMatch(css, /\.cover-lookup-task-card::before/);
  assert.match(css, /\.cover-lookup-drawer-button\.has-active-lookups\s*\{[^}]*border-color:\s*var\(--appearance-line,\s*var\(--border\)\)/s);
  assert.doesNotMatch(css, /\.cover-lookup-drawer-button\.has-active-lookups\s*\{[^}]*border-color:[^;}]*appearance-accent/s);
  assert.match(css, /\.cover-lookup-drawer-badge\s*\{[^}]*background:\s*var\(--appearance-info,\s*#64a8ff\)/s);
  assert.match(css, /\.cover-lookup-task-card:hover[^}]*background:\s*var\(--appearance-item-hover/s);
  assert.match(css, /\.cover-lookup-task-card\s*\{[^}]*height:\s*86px[^}]*border-color:\s*var\(--appearance-line/s);
  assert.match(css, /\.cover-lookup-drawer-body\s*\{[^}]*flex:\s*1 1 auto[^}]*min-height:\s*0[^}]*overflow-y:\s*auto/s);
  assert.match(css, /\.cover-lookup-task-open:hover[^}]*background:\s*transparent/s);
  assert.match(css, /\.cover-lookup-task-card\.is-running[^]*\.cover-lookup-task-progress span[^}]*var\(--appearance-info/s);
  assert.match(css, /\.cover-lookup-task-card\.is-completed[^]*\.cover-lookup-task-progress span[^}]*var\(--appearance-success/s);
  assert.match(css, /\.cover-lookup-task-card\.is-failed[^]*\.cover-lookup-task-progress span[^}]*var\(--appearance-error/s);
});
