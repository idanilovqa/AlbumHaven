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
    ButtonComponent: { renderActionButton: () => '' },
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

function loadWithPage() {
  const requests = [];
  const answers = [];
  const opened = [];
  const listeners = {};
  const escape = value => String(value ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/"/g, '&quot;');
  const context = vm.createContext({
    escapeHtml: escape, buildStatusBadgeHtml: ({ label }) => `<b>${label}</b>`,
    buildUtilitySectionHeading: title => `<h4>${title}</h4>`, buildHomeStatusHtml: status => `status:${status}`,
    ButtonComponent: {
      renderActionButton: ({ ariaLabel, attributes }) => `<button aria-label="${ariaLabel}" ${Object.entries(attributes || {}).map(([name, value]) => `${name}="${value}"`).join(' ')}></button>`,
      renderButton: ({ label }) => `<button type="submit">${label}</button>`,
    },
    state: { utility: { activeTab: '' } }, showToast: (...toast) => opened.push(['toast', ...toast]),
    refreshHomeAfterSiteChange: () => opened.push(['home']), refreshHomeAfterGenreChange: () => opened.push(['releases']),
    openFloatingWindow: config => opened.push(['window', config]),
    document: { addEventListener: (type, listener) => { listeners[type] = listener; } },
    fetchHomeJson: async (url, options = {}) => {
      requests.push([options.method || 'GET', url, options.body ? JSON.parse(options.body) : undefined]);
      const answer = answers.shift();
      if (answer instanceof Error) throw answer;
      return answer || { ok: true };
    },
  });
  vm.runInContext(`${source}\nthis.api = { releaseSitesState, buildReleaseSitesHtml, switchReleaseSite, switchReleaseGenre, submitAddReleaseSite, removeReleaseSite, initReleaseSites };`, context);
  return { ...context.api, requests, answers, opened, listeners };
}

function element(attributes = {}) {
  return { attributes: { ...attributes }, getAttribute(name) { return this.attributes[name] ?? null; }, setAttribute(name, value) { this.attributes[name] = String(value); } };
}

const OWN = { key: 'site:7', id: 7, own: true, enabled: true, name: 'A Blog', kind: 'news', url: 'https://blog.example/', status: 'ok', reason: '', checked_at: '2026-12-27T10:00:00+00:00' };

test('each site has its switch, a member\'s own sites come first and can be removed, and an unreadable one cannot be switched', () => {
  const { releaseSitesState, buildReleaseSitesHtml } = loadWithPage();
  releaseSitesState.sites = [
    OWN, { ...SITES[0], key: 'feed:Louder', own: false, enabled: false }, { ...SITES[1], key: '', own: false, enabled: false },
  ];
  const html = buildReleaseSitesHtml();
  assert.ok(html.indexOf('Added by you (1)') < html.indexOf('Read every day (1)'));
  assert.match(html, /aria-label="Add a site" data-add-release-site="1"/);
  assert.match(html, /aria-label="Remove A Blog" data-remove-release-site="7"/);
  assert.match(html, /role="switch" aria-checked="true" aria-label="Read A Blog" data-release-site-switch="site:7"/);
  assert.match(html, /role="switch" aria-checked="false" aria-label="Read Louder" data-release-site-switch="feed:Louder"/);
  assert.match(html, /aria-label="Read Prog &lt;Archives>" disabled/);
  assert.equal((html.match(/data-remove-release-site/g) || []).length, 1);
});

test('a switch asks the server for this one site, and goes back when the server refuses', async () => {
  const { releaseSitesState, switchReleaseSite, requests, answers, opened } = loadWithPage();
  releaseSitesState.sites = [{ ...OWN }];
  const toggle = element({ 'aria-checked': 'true', 'data-release-site-switch': 'site:7' });
  await switchReleaseSite(toggle);
  assert.deepEqual(requests, [['PUT', '/home/release-sources/switch', { key: 'site:7', enabled: false }]]);
  assert.equal(toggle.getAttribute('aria-checked'), 'false');
  assert.equal(releaseSitesState.sites[0].enabled, false);
  assert.deepEqual(opened, [['home']]);
  answers.push(new Error('site_not_found'));
  await switchReleaseSite(toggle);
  assert.equal(toggle.getAttribute('aria-checked'), 'false');
  assert.equal(opened[1][0], 'toast');
});

test('the genres are switches: one asks the server for itself alone, and New and Upcoming follow', async () => {
  const { releaseSitesState, buildReleaseSitesHtml, switchReleaseGenre, requests, answers, opened } = loadWithPage();
  Object.assign(releaseSitesState, { view: 'genres', sites: [], genres: [{ name: 'Prog', chosen: true }, { name: 'Jazz', chosen: false }] });
  const html = buildReleaseSitesHtml();
  assert.match(html, /aria-checked="true" aria-label="Prog" data-release-genre-switch="Prog"/);
  assert.match(html, /aria-checked="false" aria-label="Jazz" data-release-genre-switch="Jazz"/);
  const toggle = element({ 'aria-checked': 'false', 'data-release-genre-switch': 'Jazz' });
  await switchReleaseGenre(toggle);
  assert.deepEqual(requests, [['PUT', '/home/release-genres', { genre: 'Jazz', chosen: true }]]);
  assert.equal(releaseSitesState.genres[1].chosen, true);
  assert.deepEqual(opened, [['releases']]);
  answers.push(new Error('releases_unavailable'));
  await switchReleaseGenre(toggle);
  assert.equal(toggle.getAttribute('aria-checked'), 'true');
  assert.equal(opened[1][0], 'toast');
});

function form(address) {
  const field = { value: address };
  const submit = { disabled: false };
  const message = { textContent: '', hidden: true, refused: false, classList: { toggle(name, on) { if (name === 'is-refused') message.refused = on; } } };
  return { field, submit, message, isConnected: true, querySelector: selector => (selector.startsWith('input') ? field : selector.startsWith('button') ? submit : message) };
}

test('adding a site says whether it could be read, and what was wrong with an address', async () => {
  const { submitAddReleaseSite, requests, answers, opened } = loadWithPage();
  const empty = form('  ');
  await submitAddReleaseSite(empty);
  assert.equal(empty.message.textContent, 'Enter a web address.');
  assert.equal(empty.message.refused, true, 'why it was refused stands in red');
  assert.equal(requests.length, 0);

  answers.push({ ok: true, site: { ...OWN } });
  const good = form(' blog.example ');
  await submitAddReleaseSite(good);
  assert.deepEqual(requests, [['POST', '/home/release-sites', { address: 'blog.example' }]]);
  assert.equal(good.message.textContent, 'Added: A Blog.');
  assert.equal(good.message.refused, false);
  assert.equal(good.field.value, '');
  assert.equal(good.submit.disabled, false);
  assert.deepEqual(opened, [['home']]);

  answers.push({ ok: true, site: { ...OWN, status: 'unreadable', reason: 'The site blocks apps.' } });
  const blocked = form('https://blocked.example');
  await submitAddReleaseSite(blocked);
  assert.equal(blocked.message.textContent, "Added, but it can't be read: the site blocks apps. It is listed in Settings.");
  assert.equal(blocked.field.value, 'https://blocked.example');

  answers.push(new Error('site_already_listed'));
  const listed = form('https://louder.example');
  await submitAddReleaseSite(listed);
  assert.equal(listed.message.textContent, 'This site is already in the list.');
  assert.equal(listed.message.refused, true);
  answers.push(new Error('Request failed (503)'));
  await submitAddReleaseSite(listed);
  assert.equal(listed.message.textContent, 'Album Haven could not add the site.');
});

test('the plus icon opens one small window with a labelled address field', () => {
  const { initReleaseSites, listeners, opened } = loadWithPage();
  initReleaseSites();
  const button = {};
  listeners.click({ target: { closest: selector => (selector === '[data-add-release-site]' ? button : null) } });
  const [kind, config] = opened[0];
  assert.equal(kind, 'window');
  assert.equal(config.title, 'Add a site');
  assert.equal(config.anchor, button);
  assert.match(config.bodyHtml, /<label for="add-release-site-address">Address of a news, review or shop site<\/label>/);
  assert.equal((config.bodyHtml.match(/<input /g) || []).length, 1);
});
