const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/runtime/release-sites.js'), 'utf8');

function load() {
  const escape = value => String(value ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/"/g, '&quot;');
  const context = vm.createContext({
    escapeHtml: escape, buildStatusBadgeHtml: ({ label }) => `<b>${label}</b>`,
    buildUtilitySectionHeading: title => `<h4>${title}</h4>`, buildHomeStatusHtml: status => `status:${status}`,
  });
  vm.runInContext(`${source}\nthis.api = { releaseSitesState, buildReleaseSitesHtml };`, context);
  return context.api;
}

const SITES = [
  { name: 'Louder', kind: 'news', url: 'https://louder.example', status: 'ok', reason: '', checked_at: '2026-12-26T10:00:00+00:00' },
  { name: 'Prog <Archives>', kind: 'news', url: 'https://prog.example', status: 'unreadable', reason: 'The site blocks apps.', checked_at: '' },
  { name: 'GEP', kind: 'shop', url: 'https://gep.example', status: 'waiting', reason: '', checked_at: '' },
];

test('a site that cannot be read is marked and says why; the others are listed apart', () => {
  const { releaseSitesState, buildReleaseSitesHtml } = load();
  releaseSitesState.sites = SITES;
  const html = buildReleaseSitesHtml();
  const [read, unread] = html.split("<h4>Can't be read (1)</h4>");
  assert.match(read, /Read every day \(1\)[\s\S]*Louder/);
  assert.doesNotMatch(read, /Can't be read/);
  assert.match(unread, /Prog &lt;Archives>[\s\S]*The site blocks apps\.[\s\S]*<b>Can't be read<\/b>/);
  assert.doesNotMatch(html, /GEP/);
});

test('shops have their own page, and a site never read says so', () => {
  const { releaseSitesState, buildReleaseSitesHtml } = load();
  Object.assign(releaseSitesState, { sites: SITES, view: 'shop' });
  assert.match(buildReleaseSitesHtml(), /GEP[\s\S]*Not read yet/);
});

test('a failed load shows the error, not an empty list', () => {
  const { releaseSitesState, buildReleaseSitesHtml } = load();
  releaseSitesState.status = 'failed';
  assert.equal(buildReleaseSitesHtml(), 'status:failed');
});
