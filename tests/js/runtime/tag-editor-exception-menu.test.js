const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const root = path.join(__dirname, '..', '..', '..');
const helperPath = path.join(root, 'music_app', 'static', 'js', 'runtime', 'utility-loaders-and-cover-lookup.js');
const helperSource = fs.readFileSync(helperPath, 'utf8');

function loadHelpers() {
  const context = {
    escapeHtml(value) {
      return String(value)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
    },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  return context;
}

test('exception editor uses a predefined-only anchored listbox without a text caret', () => {
  const template = fs.readFileSync(
    path.join(root, 'music_app', 'templates', 'partials', 'primary-modals.html'),
    'utf8',
  );
  const componentCss = fs.readFileSync(
    path.join(root, 'music_app', 'static', 'css', 'button-component.css'),
    'utf8',
  );

  assert.match(template, /data-tag-editor-exception-anchor/);
  assert.match(template, /class="ui-dropdown-control"/);
  assert.match(template, /data-tag-field="exception_type"[^>]+role="combobox"[^>]+readonly[^>]+placeholder="None"/);
  assert.match(template, /aria-controls="tag-editor-exception-menu"/);
  assert.match(template, /id="tag-editor-exception-menu"[^>]+role="listbox"[^>]+hidden/);
  assert.doesNotMatch(template, /<datalist id="tag-editor-exception-types"/);
  assert.match(
    componentCss,
    /\.ui-dropdown-control::after\s*\{[^}]*top:\s*50%[^}]*width:\s*5px[^}]*height:\s*5px[^}]*border-right:\s*1\.5px solid var\(--muted,[^}]*transform:\s*translateY\(-70%\) rotate\(45deg\)/s,
  );
  assert.match(
    componentCss,
    /\.ui-dropdown-control\s*\{[^}]*cursor:\s*pointer/s,
    'the shared dropdown envelope owns the pointer cursor under its chevron',
  );
  assert.match(
    componentCss,
    /\.ui-dropdown-control\s*>\s*input\[readonly\]:not\(:disabled\)\s*\{[^}]*cursor:\s*pointer[^}]*caret-color:\s*transparent/s,
    'readonly dropdowns remain clickable without displaying a text caret',
  );
});

test('exception dropdown activation toggles the same menu for pointer and keyboard use', () => {
  const context = loadHelpers();
  const input = {
    expanded: 'false',
    getAttribute(name) { return name === 'aria-expanded' ? this.expanded : ''; },
  };
  let opens = 0;
  let closes = 0;
  context.openTagEditorExceptionMenu = () => { opens += 1; return true; };
  context.closeTagEditorExceptionMenu = () => { closes += 1; };

  assert.equal(context.toggleTagEditorExceptionMenu(input), true);
  assert.equal(opens, 1);
  assert.equal(closes, 0);

  input.expanded = 'true';
  assert.equal(context.toggleTagEditorExceptionMenu(input), false);
  assert.equal(opens, 1);
  assert.equal(closes, 1);
});

test('custom collection name is hidden at the form boundary unless selected', () => {
  const template = fs.readFileSync(
    path.join(root, 'music_app', 'templates', 'partials', 'primary-modals.html'),
    'utf8',
  );
  const css = fs.readFileSync(
    path.join(root, 'music_app', 'static', 'css', 'runtime', 'utilities.css'),
    'utf8',
  );
  assert.match(css, /\.tag-editor-form\s+label\[hidden\]\s*\{\s*display:\s*none/);
  assert.match(css, /label\[data-custom-collection-name-field\]\[hidden\]\s*\{[^}]*display:\s*flex[^}]*visibility:\s*hidden/s);
  assert.match(css, /\.tag-editor-exception-menu\s*\{[^}]*position:\s*fixed/s);
  assert.doesNotMatch(css, /\.tag-editor-exception-field::after/);
  assert.match(css, /#tag-editor-modal \.tag-editor-exception-field input[^}]*padding-right:\s*34px/s);
  assert.match(css, /#tag-editor-modal \.tag-editor-exception-field input:focus\s*\{[^}]*transition:\s*none/s);
  assert.match(css, /\.tag-editor-exception-menu\s+\[role="option"\]\[aria-selected="true"\]\s*\{[^}]*color:\s*var\(--text\)/s);
  assert.doesNotMatch(css, /\.tag-editor-exception-menu\s+\[role="option"\]\[aria-selected="true"\]\s*\{[^}]*--accent/s);

  const context = loadHelpers();
  assert.equal(context.isCustomCollectionException(''), false);
  assert.equal(context.isCustomCollectionException('Interview'), false);
  assert.equal(context.isCustomCollectionException('Custom Collection'), true);
  assert.equal(context.isCustomCollectionException('custom collection'), false);

  const editionIndex = template.indexOf('data-tag-field="edition"');
  const ratingIndex = template.indexOf('data-tag-field="album_rating"');
  const exceptionIndex = template.indexOf('data-tag-field="exception_type"');
  const collectionIndex = template.indexOf('data-tag-field="custom_collection_name"');
  assert.ok(editionIndex < exceptionIndex);
  assert.ok(ratingIndex < exceptionIndex);
  assert.ok(exceptionIndex < collectionIndex);
});

test('exception menu flips above the fixed footer without changing form flow', () => {
  const context = loadHelpers();
  const layout = context.getTagEditorExceptionMenuLayout(
    { top: 520, bottom: 558, left: 865, width: 274 },
    115,
    { top: 108, bottom: 644 },
    1440,
    720,
  );

  assert.equal(layout.placement, 'above');
  assert.equal(layout.top, 406);
  assert.equal(layout.left, 865);
  assert.equal(layout.width, 274);
  assert.equal(layout.maxHeight, 115);
  assert.equal(layout.scrolling, false);
});

test('exception menu reports scrolling only when the full list cannot fit', () => {
  const context = loadHelpers();
  const fullFit = context.getTagEditorExceptionMenuLayout(
    { top: 120, bottom: 158, left: 40, width: 274 },
    115,
    { top: 20, bottom: 640 },
    1024,
    720,
  );
  const constrained = context.getTagEditorExceptionMenuLayout(
    { top: 270, bottom: 308, left: 40, width: 274 },
    300,
    { top: 200, bottom: 380 },
    1024,
    720,
  );

  assert.equal(fullFit.placement, 'below');
  assert.equal(fullFit.maxHeight, 115);
  assert.equal(fullFit.scrolling, false);
  assert.equal(constrained.maxHeight < 300, true);
  assert.equal(constrained.scrolling, true);
});

test('exception menu measurement includes its border box when it is taller than scroll height', () => {
  const context = loadHelpers();
  const menu = {
    scrollHeight: 115,
    getBoundingClientRect() { return { height: 117 }; },
  };

  assert.equal(context.getTagEditorExceptionMenuHeight(menu), 117);
});

test('missing tag artwork reuses the shared missing-album mark instead of text', () => {
  assert.match(helperSource, /tag-editor-artwork-placeholder[^`]+\$\{buildMissingAlbumMarkHtml\(\)\}/s);
  assert.doesNotMatch(helperSource, /tag-editor-artwork-placeholder">No artwork/);
});

test('exception listbox renders every library-scoped choice as a selectable option', () => {
  const context = loadHelpers();
  const html = context.buildTagEditorExceptionOptionsHtml([
    'Interview',
    'Custom Collection',
    'Archive & outtake',
  ], 'Custom Collection');

  assert.match(html, /role="option"/);
  assert.match(html, /aria-selected="false"[^>]+data-tag-editor-exception-option="">None<\/button>/);
  assert.match(html, /data-tag-editor-exception-option="Custom Collection"/);
  assert.match(html, /aria-selected="true"[^>]+data-tag-editor-exception-option="Custom Collection"/);
  assert.match(html, /Archive &amp; outtake/);
});

test('selecting None preserves an empty exception value and reports the change', async () => {
  const context = loadHelpers();
  context.state = { tagEditor: { tracks: [], values: {} } };
  context.getSelectedTagEditorPaths = () => [];
  const inputEvents = [];
  const input = {
    value: 'Interview',
    dispatchEvent(event) { inputEvents.push(event.type); },
  };
  let closeOptions = null;
  context.Event = class Event {
    constructor(type) { this.type = type; }
  };
  context.getTagEditorElements = () => ({
    form: {
      querySelector(selector) {
        return selector === '[data-tag-field="exception_type"]' ? input : null;
      },
    },
  });
  context.closeTagEditorExceptionMenu = (options) => { closeOptions = options; };

  await context.selectTagEditorExceptionOption('');

  assert.equal(input.value, '');
  assert.deepEqual(inputEvents, ['input']);
  assert.equal(closeOptions?.restoreFocus, true);
});

test('tag editor rendering keeps None visible for an empty exception', () => {
  assert.match(
    helperSource,
    /input\.placeholder\s*=\s*displayValue\.mixed\s*\?\s*'Mixed values'\s*:\s*\(field === 'exception_type' \? 'None' : ''\)/,
  );
});

test('exception listbox supports selection, dismissal, and keyboard navigation', () => {
  const handlers = fs.readFileSync(
    path.join(root, 'music_app', 'static', 'js', 'runtime', 'bootstrap-utility-event-handlers.js'),
    'utf8',
  );

  assert.match(handlers, /selectTagEditorExceptionOption\(exceptionOption\.getAttribute/);
  assert.match(handlers, /\['ArrowDown', 'ArrowUp', 'Home', 'End'\]/);
  assert.match(handlers, /event\.key === 'Escape'.*closeTagEditorExceptionMenu/s);
  assert.match(handlers, /!event\.target\.closest\('\[data-tag-editor-exception-anchor\]'\).*closeTagEditorExceptionMenu/s);
});


function ruleEditor({ album = '', exception = '', accept }) {
  const context = loadHelpers();
  const path = '/music/broadcast/tender-buttons/01.flac';
  const fields = {
    album: { value: album, focus() {} },
    exception_type: { value: exception, focus() {}, dispatchEvent(event) { context.dispatched.push(event.type); } },
  };
  context.dispatched = [];
  context.confirms = [];
  context.Event = class Event { constructor(type) { this.type = type; } };
  context.state = { tagEditor: { tracks: [{ path }], values: { [path]: { album, exception_type: exception } } } };
  context.getSelectedTagEditorPaths = () => [path];
  context.getTagEditorElements = () => ({
    form: { querySelector: (selector) => fields[selector.match(/data-tag-field="([^"]+)"/)?.[1]] || null },
  });
  context.closeTagEditorExceptionMenu = () => {};
  context.syncTagEditorCollectionFields = () => true;
  context.syncTagEditorPendingChanges = () => ({});
  context.showAppConfirmDialog = async (options) => { context.confirms.push(options.title); return accept; };
  return { context, path, fields };
}

test('owner rule: an exception chosen for a track with an Album tag asks, and Yes clears the Album tag', async () => {
  const { context, path, fields } = ruleEditor({ album: 'Tender Buttons', accept: true });
  await context.selectTagEditorExceptionOption('Interview');
  assert.deepEqual(context.confirms, ['Clear the Album tag?']);
  assert.equal(context.state.tagEditor.values[path].album, '');
  assert.equal(fields.album.value, '');
  assert.equal(fields.exception_type.value, 'Interview');
  assert.deepEqual(context.dispatched, ['input']);
});

test('owner rule: declining the Album clear changes nothing', async () => {
  const { context, path, fields } = ruleEditor({ album: 'Tender Buttons', accept: false });
  await context.selectTagEditorExceptionOption('Interview');
  assert.deepEqual(context.confirms, ['Clear the Album tag?']);
  assert.equal(context.state.tagEditor.values[path].album, 'Tender Buttons');
  assert.equal(fields.exception_type.value, '');
  assert.deepEqual(context.dispatched, []);
});

test('owner rule: an exception for a track without an Album tag asks nothing', async () => {
  const { context, fields } = ruleEditor({ accept: false });
  await context.selectTagEditorExceptionOption('Interview');
  assert.deepEqual(context.confirms, []);
  assert.equal(fields.exception_type.value, 'Interview');
});

test('owner rule: an Album committed on an exception track asks, Yes removes the exception, No restores the Album', async () => {
  const accepted = ruleEditor({ exception: 'Non-album rarity', accept: true });
  accepted.context.state.tagEditor.albumBeforeEdit = { [accepted.path]: '' };
  accepted.context.state.tagEditor.values[accepted.path].album = 'Haha Sound';
  accepted.fields.album.value = 'Haha Sound';
  assert.equal(await accepted.context.confirmTagEditorAlbumChange(accepted.fields.album), true);
  assert.deepEqual(accepted.context.confirms, ['Remove the exception?']);
  assert.equal(accepted.context.state.tagEditor.values[accepted.path].exception_type, '');
  assert.equal(accepted.fields.exception_type.value, '');

  const declined = ruleEditor({ exception: 'Non-album rarity', accept: false });
  declined.context.state.tagEditor.albumBeforeEdit = { [declined.path]: '' };
  declined.context.state.tagEditor.values[declined.path].album = 'Haha Sound';
  declined.fields.album.value = 'Haha Sound';
  assert.equal(await declined.context.confirmTagEditorAlbumChange(declined.fields.album), false);
  assert.equal(declined.context.state.tagEditor.values[declined.path].album, '');
  assert.equal(declined.fields.album.value, '');
  assert.equal(declined.context.state.tagEditor.values[declined.path].exception_type, 'Non-album rarity');
});
