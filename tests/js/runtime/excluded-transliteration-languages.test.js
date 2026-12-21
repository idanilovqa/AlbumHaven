// Settings "Exclude languages" (D2 row 21): the Album page lists the languages whose Latin forms are
// hidden. The choice is staged with the rest of the page, saved with it, and applied as one root attribute
// that every surface reads.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { createController, applyTheme } = require('../../../music_app/static/js/appearance-backgrounds.js');

const repo = path.resolve(__dirname, '../../..');
const initial = () => ({ main_surface_color: null, panel_background_color: null, palette_id: null, panel_index: 0, player_override: null });
const rootStub = () => {
  const attrs = {};
  return { attrs, style: { setProperty() {}, removeProperty() {} }, getAttribute: (name) => attrs[name] ?? null,
    setAttribute: (name, value) => { attrs[name] = String(value); }, removeAttribute: (name) => { delete attrs[name]; } };
};

test('excluded languages are staged, cancelable, and saved with the album page', async () => {
  const applied = [], requests = [];
  const editor = createController({ initial: initial(), apply: (value) => applied.push(value), request: async (method, value) => {
    requests.push(value);
    return { ...value, revision: 1, player_recent_sets: [] };
  } });
  editor.setActiveSection('album-page');
  assert.deepEqual(editor.getState().draft.excluded_transliteration_languages, []);
  editor.setTransliterationLanguageExcluded('kor', true);
  editor.setTransliterationLanguageExcluded('jpn', true);
  assert.deepEqual(editor.getState().draft.excluded_transliteration_languages, ['jpn', 'kor'], 'kept in the list order');
  assert.equal(editor.getState().dirty, true);
  editor.cancel();
  assert.deepEqual(editor.getState().draft.excluded_transliteration_languages, []);
  editor.setTransliterationLanguageExcluded('jpn', true);
  editor.setTransliterationLanguageExcluded('zho', true);
  editor.setTransliterationLanguageExcluded('jpn', false);
  assert.equal(await editor.save(), true);
  assert.deepEqual(requests[0].excluded_transliteration_languages, ['zho']);
  assert.deepEqual(applied[0].excluded_transliteration_languages, ['zho']);
  assert.throws(() => editor.setTransliterationLanguageExcluded('rus', true), TypeError);
  assert.throws(() => editor.setTransliterationLanguageExcluded('jpn', 'yes'), TypeError);
});

test('saved exclusions reach the document as one space-separated root attribute', () => {
  const root = rootStub();
  applyTheme({ ...initial(), excluded_transliteration_languages: ['jpn', 'kor'] }, root);
  assert.equal(root.attrs['data-excluded-latin-languages'], 'jpn kor');
  applyTheme({ ...initial(), excluded_transliteration_languages: [] }, root);
  assert.equal(root.attrs['data-excluded-latin-languages'], '');
});

test('the Album page offers a Transliteration panel: our button, a menu of switches, and removable grey pills', () => {
  const source = fs.readFileSync(path.join(repo, 'music_app/static/js/appearance-backgrounds.js'), 'utf8');
  assert.match(source, /<h4 id="appearance-transliteration-title">Transliteration<\/h4>/);
  assert.match(source, /ButtonComponent\.renderButton\(\{ label: 'Choose languages'/);
  assert.match(source, /data-account-menu-component/);
  assert.match(source, /ButtonComponent\.renderSwitch\(/);
  assert.match(source, /ButtonComponent\.renderRemovablePill\(/);
  // One chip-input section: the chosen languages' pills sit under the control in the same block, with no
  // second "Excluded languages:" row and no placeholder text when none is chosen.
  assert.match(source, /<div class="appearance-album-motion appearance-transliteration-picker"><strong>Exclude languages<\/strong>[^]*?data-account-menu-component[^]*?<span class="appearance-transliteration-pills" data-latin-language-pills><\/span><\/div>/);
  assert.doesNotMatch(source, /Excluded languages:/);
  assert.doesNotMatch(source, /join\(''\) \|\| '<span class="background-help">None<\/span>'/);
  // Russian is never a choice: Cyrillic titles get no Latin form.
  assert.doesNotMatch(source, /'Russian'|"Russian"/);
});

const loadButtonComponent = () => {
  const context = { window: {}, document: undefined };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(repo, 'music_app/static/js/button-component.js'), 'utf8'), context);
  return context.window.ButtonComponent || context.ButtonComponent;
};

test('the gallery switch markup has one owner: ButtonComponent.renderSwitch', () => {
  const ButtonComponent = loadButtonComponent();
  const html = ButtonComponent.renderSwitch({ id: 'x', label: 'Japanese & "kana"', checked: true, attributes: { 'data-latin-language-switch': 'jpn' } });
  assert.equal(html, '<button class="gallery-switch" id="x" type="button" role="switch" aria-checked="true" data-latin-language-switch="jpn">\n'
    + '    <span>Japanese &amp; &quot;kana&quot;</span><span class="gallery-switch__track" aria-hidden="true"><span class="gallery-switch__knob"></span></span>\n  </button>');
  const runtime = fs.readFileSync(path.join(repo, 'music_app/static/js/runtime/gallery-main-components.js'), 'utf8');
  assert.match(runtime, /function buildGallerySwitchHtml\(config = \{\}\) \{\r?\n  return ButtonComponent\.renderSwitch\(config\);\r?\n\}/);
});

test('a removable metadata pill is the shared pill with a labelled x', () => {
  const ButtonComponent = loadButtonComponent();
  assert.equal(ButtonComponent.renderRemovablePill({ label: 'Japanese', attributes: { 'data-latin-language-remove': 'jpn' } }),
    '<span class="ui-metadata-pill ui-metadata-pill--removable">Japanese<button type="button" class="ui-metadata-pill__remove" aria-label="Remove Japanese" data-latin-language-remove="jpn">×</button></span>');
  const css = fs.readFileSync(path.join(repo, 'music_app/static/css/button-component.css'), 'utf8');
  assert.match(css, /\.ui-metadata-pill--removable \{/);
  assert.match(css, /\.ui-metadata-pill__remove \{/);
});

test('an excluded language hides its Latin forms where they are drawn', () => {
  const context = { document: { documentElement: { getAttribute: (name) => (name === 'data-excluded-latin-languages' ? 'jpn kor' : null) } } };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(repo, 'music_app/static/js/runtime/render-markup-helpers.js'), 'utf8'), context);
  vm.runInContext(`setRomanizedArtistNames({ '早見 航': 'Jon Hayami', '唐朝': 'Tang Dynasty' }, { '早見 航': 'jpn', '唐朝': 'zho' });`, context);
  assert.equal(vm.runInContext(`romanizedArtistName('早見 航')`, context), '');
  assert.equal(vm.runInContext(`romanizedArtistLabel('唐朝')`, context), '(Tang Dynasty)');
  assert.equal(vm.runInContext(`latinFormShown('jpn')`, context), false);
  assert.equal(vm.runInContext(`latinFormShown('zho')`, context), true);
  assert.equal(vm.runInContext(`latinFormShown('')`, context), true, 'a form with no language is shown');
});

test('the tracklist and cards carry each Latin form\'s language and drop an excluded one', () => {
  const read = (file) => fs.readFileSync(path.join(repo, 'music_app/static/js/runtime', file), 'utf8').replace(/\r\n/g, '\n');
  assert.match(read('album-track-table.js'), /data-latin-language="\$\{escapeHtml\(track\.titleTransliterationLanguage \|\| ''\)\}"/);
  assert.match(read('tag-editor-and-optimistic-updates.js'), /latinFormShown\(trackRow\?\.title_transliteration_language\)/);
  assert.match(read('virtual-artist-grid.js'), /titleLatin: galleryLatinFormShown\(album\?\.title_latin_language\) \? album\?\.title_latin : ''/);
  assert.match(read('gallery-main-components.js'), /setRomanizedArtistNames\(names, payload\?\.languages\)/);
  const css = fs.readFileSync(path.join(repo, 'music_app/static/css/runtime/album-track-table.css'), 'utf8');
  for (const code of ['jpn', 'zho', 'kor', 'ell', 'ara', 'heb', 'tha', 'other']) {
    assert.match(css, new RegExp(`:root\\[data-excluded-latin-languages~="${code}"\\] \\.album-track-table__transliteration\\[data-latin-language="${code}"\\]`));
  }
});
