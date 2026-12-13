const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const root = path.resolve(__dirname, '../../..');
const template = fs.readFileSync(path.join(root, 'music_app/templates/index.html'), 'utf8');
const runtime = fs.readFileSync(path.join(root, 'music_app/static/js/runtime/core-state-and-helpers.js'), 'utf8');
const galleryComponents = fs.readFileSync(path.join(root, 'music_app/static/js/runtime/gallery-main-components.js'), 'utf8');
const galleryCss = fs.readFileSync(path.join(root, 'music_app/static/css/gallery-main.css'), 'utf8');
const scanCss = fs.readFileSync(path.join(root, 'music_app/static/css/runtime/cover-lookup-drawer-and-related.css'), 'utf8');

const context = vm.createContext({
  window: {},
  appBootstrap: { getInitialView: () => ({}) },
  escapeHtml: value => String(value ?? ''),
});
vm.runInContext(fs.readFileSync(path.join(root, 'music_app/static/js/button-component.js'), 'utf8'), context);
context.ButtonComponent = context.window.ButtonComponent;
vm.runInContext(galleryComponents, context);
vm.runInContext(runtime, context);
const statusBarHtml = context.buildLibraryStatusBarHtml();

test('Library Status Page mounts a shared GalleryBar only while its FullPage body is active', () => {
  assert.match(template, /gallery_bar\('Gallery'[^)]*instance='gallery'/);
  assert.doesNotMatch(template, /data-gallery-bar-instance="library-(?:scan|status)"/);
  assert.match(template, /id="library-loader"[^>]*data-full-page="library-status"/);
  assert.match(statusBarHtml, /data-close-scan-page="1"[^]*Library State/);
 assert.match(statusBarHtml, /class="gallery-bar page-gallery-bar gallery-bar--scan"/);
  assert.doesNotMatch(template, /library-scan[^]*(?:state preview|simulation)/i);
});

test('status GalleryBar owns live status and real actions while the body owns phase content', () => {
  const bar = runtime.match(/function buildLibraryStatusBarHtml\(\)[^]*?^}/m)?.[0] || '';
  const body = template.match(/<section class="library-loader full-page"[^]*?<\/section>/)?.[0] || '';
  assert.match(statusBarHtml, /id="library-scan-gallery-summary"/);
  assert.match(statusBarHtml, /data-browse-scanned-library="1"/);
  assert.match(statusBarHtml, /data-cancel-library-scan="1"/);
  assert.match(body, /Discover files/);
  assert.match(body, /Read tags &amp; metadata/);
  assert.match(body, /Update cover art/);
  assert.match(body, /Refresh artist relations/);
});

test('rendering detaches and restores the GalleryBar instance and uses truthful stages', () => {
  assert.match(runtime, /function mountLibraryStatusBar\(/);
  assert.match(runtime, /galleryBar\.remove\(\)/);
  assert.match(runtime, /function unmountLibraryStatusBar\(/);
  assert.match(runtime, /insertBefore\(detachedGalleryBar, anchor\)/);
  assert.match(runtime, /coverBusy && !data.scan_in_progress \? \(data\.covers_phase === 'preparing' \? 'Preparing cover search' : 'Fetching covers'\)\s*: isRelationsOnlyRun\(data\) \? \(data\.relations_source === 'gallery' \? 'Updating the gallery' : 'Refreshing artist relations'\)\s*: 'Scanning the library'/);
  assert.match(runtime, /const stages = \['discover', 'metadata', 'covers', 'relations'\]/);
  assert.match(runtime, /item\.classList\.toggle\('is-current'/);
  assert.match(runtime, /item\.classList\.toggle\('is-complete'/);
  assert.match(runtime, /item\.classList\.toggle\('is-future'/);
});

test('inactive GalleryBar instances remain hidden', () => {
  assert.match(galleryCss, /\.gallery-bar\[hidden\]\s*\{\s*display:\s*none;\s*\}/);
});
test('status back control is quiet at rest and uses theme hover styling beside centered title text', () => {
  assert.match(statusBarHtml, /id="library-loader-back-button"[^]*<div class="gallery-bar__context">[^]*Library State[^]*id="library-scan-gallery-summary"/);
  assert.match(statusBarHtml, /action-button--bare/);
  assert.match(statusBarHtml, /aria-label="Back to previous library view"/);
  assert.match(galleryCss, /\.gallery-bar\s*\{[^}]*display:\s*flex;[^}]*align-items:\s*center;[^}]*gap:\s*16px;/s);
  assert.doesNotMatch(scanCss, /\.gallery-bar--scan \.gallery-bar__context\s*\{/);
  assert.match(scanCss, /\.gallery-bar--scan \.library-loader-back-icon\s*\{[^}]*border:\s*1px solid transparent;[^}]*background:\s*transparent;/s);
  assert.match(scanCss, /\.gallery-bar--scan \.library-loader-back-button:hover \.library-loader-back-icon\s*\{[^}]*border-color:\s*var\(--appearance-item-action-hover-border,[^}]*background:\s*var\(--appearance-item-action-hover-background,/s);
  assert.match(scanCss, /\.library-loader-back-button:focus-visible\s*\{[^}]*outline:\s*1px solid var\(--appearance-interaction-outline,/s);
});
