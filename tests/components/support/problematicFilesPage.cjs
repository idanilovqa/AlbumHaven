const fs = require('node:fs');
const path = require('node:path');

// Settings > Problematic Files for component tests: the real markup, styles and runtime modules, without the app.
const root = path.resolve(__dirname, '../../..');
const staticRoot = path.join(root, 'music_app/static');
const componentUrl = 'http://problematic-files-component.test/settings';
const navigationTreeItem = fs.readFileSync(path.join(root, 'music_app/templates/components/navigation-tree-item.html'), 'utf8');

// The Settings dialog from its template, with the two macros it calls written out.
function utilityModalMarkup() {
  const primary = fs.readFileSync(path.join(root, 'music_app/templates/partials/primary-modals.html'), 'utf8');
  const searchTemplate = fs.readFileSync(path.join(root, 'music_app/templates/partials/search-input.html'), 'utf8');
  const filterIcon = searchTemplate.slice(searchTemplate.indexOf('<svg'), searchTemplate.indexOf('</svg>') + 6);
  const searchMacro = searchTemplate.slice(searchTemplate.indexOf('{% macro search_input'), searchTemplate.lastIndexOf('{%- endmacro %}'));
  let markup = primary.slice(primary.indexOf('  <div class="utility-modal"'), primary.indexOf('  <div class="tag-editor-modal"'));
  markup = markup.replace(/{% call action_button\([^]*?{% endcall %}/,
    '<button class="action-button utility-modal-close" type="button" id="utility-modal-close" data-close-utility-modal="1" aria-label="Close utilities">x</button>');
  const filterButton = markup.slice(markup.indexOf('<button class="{{ action_class }}'), markup.indexOf('{% endcall %}'));
  const search = searchMacro.slice(searchMacro.indexOf('<div class="search-input-wrap'))
    .replace(/{% if caller is defined %}[^]*?{% endif %}/, filterButton.replace('{{ action_class }}', 'search-field-button'))
    .replace(/{% if (?:suggestions_id|choices_id|disabled)[^%]*%}[^]*?{% endif %}/g, '')
    .replace('{{ name }}', 'q').replace('{{ input_id }}', 'utility-problematic-search').replace('{{ value }}', '')
    .replace('{{ placeholder }}', 'Filter artist, album, or track').replace('{{ label }}', 'Search settings items')
    .replace(/{{ button_type }}/g, 'button').replace(/{{ button_label }}/g, 'Search');
  markup = markup.replace(/{% call\(action_class\) search_input[^]*?{% endcall %}/, search)
    .replace('{{ search_filter_icon() }}', filterIcon)
    .replace(/{#[^]*?#}\s*<template id="edits-queue-search-template">[^]*?<\/template>/, '')
    .replace('<div class="utility-modal" id="utility-modal" hidden>', '<div class="utility-modal" id="utility-modal">');
  if (/{[{%]/.test(markup)) throw new Error('The Settings markup still holds template syntax.');
  return markup;
}

// The bundle's modules in its own order, without the page's startup and its document-wide registration seam.
function runtimeModules() {
  const manifest = JSON.parse(fs.readFileSync(path.join(staticRoot, 'js/component-manifest.json'), 'utf8'));
  return manifest.bundle.modules.filter(module => !['js/runtime/bootstrap-event-handlers.js', 'js/runtime/bootstrap-init.js'].includes(module));
}

const STYLES = ['css/runtime/base-layout.css', 'css/button-component.css', 'css/navigation-tree.css', 'css/runtime/alert-components.css',
  'css/runtime/utilities.css', 'css/runtime/trigger-anchor.css', 'css/search-input.css', 'css/scrollbar.css'];
const PRE_BUNDLE = ['js/app-copy.js', 'js/button-component.js', 'js/navigation-tree.js'];

async function mountProblematicFiles(page, installServer, options) {
  const errors = [];
  page.on('pageerror', error => errors.push(`${error.message} @ ${String(error.stack).split('\n').slice(1, 3).join(' | ')}`));
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.route(componentUrl, route => route.fulfill({
    contentType: 'text/html; charset=utf-8',
    body: `<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1"></head><body>
      <div id="albums-scroll" hidden><div id="albums-spacer-top"></div><div id="artist-groups"></div><div id="albums-spacer-bottom"></div></div>
      <script id="navigation-tree-item-template" type="text/plain">${navigationTreeItem}</script>
      ${utilityModalMarkup()}</body></html>`,
  }));
  await page.goto(componentUrl);
  for (const style of STYLES) await page.addStyleTag({ path: path.join(staticRoot, style) });
  await page.evaluate(installServer, options);
  for (const script of [...PRE_BUNDLE, ...runtimeModules()]) await page.addScriptTag({ path: path.join(staticRoot, script) });
  // The registration seam (bootstrap-event-handlers.js) hands Settings clicks to this handler.
  await page.evaluate(() => document.addEventListener('click', event => { void handleUtilityBootstrapClick(event); }));
  return errors;
}

module.exports = { mountProblematicFiles };
