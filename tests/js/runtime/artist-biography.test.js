const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const repoRoot = path.join(__dirname, '..', '..', '..');
const ButtonComponent = require(path.join(repoRoot, 'music_app/static/js/button-component.js'));

const TEXT = { text: 'Velnar is a <folk> band.', source: 'wikipedia', title: 'Velnar', url: 'https://en.wikipedia.org/wiki/Velnar',
  language: 'en', license: 'CC BY-SA 4.0', license_url: 'https://creativecommons.org/licenses/by-sa/4.0/',
  read_at: '2026-12-22T08:00:00+00:00' };
const url = (artist) => `/api/artists/biography?artist=${encodeURIComponent(artist)}`;

function loadContext(answers) {
  const requests = [];
  const context = {
    console, ButtonComponent,
    fetch: (address) => {
      requests.push(address);
      const answer = answers[address];
      if (typeof answer === 'function') return answer();
      return Promise.resolve({ ok: answer !== undefined, json: async () => ({ biography: answer }) });
    },
  };
  context.window = context;
  vm.createContext(context);
  for (const file of ['markup-format-helpers.js', 'artist-biography.js']) {
    const name = `music_app/static/js/runtime/${file}`;
    vm.runInContext(fs.readFileSync(path.join(repoRoot, name), 'utf8'), context, { filename: name });
  }
  return { context, requests };
}

test('a stored biography is read once and shown with its source, licence and date', async () => {
  const { context, requests } = loadContext({ [url('Velnar & Co')]: TEXT });
  assert.equal(await context.loadArtistBiography('Velnar & Co'), true);
  assert.equal(await context.loadArtistBiography('Velnar & Co'), false, 'nothing new the second time');
  assert.deepEqual(requests, [url('Velnar & Co')]);
  assert.equal(context.storedArtistBiography('Velnar & Co').text, TEXT.text);
  const html = context.buildArtistBiographySourceHtml('Velnar & Co');
  assert.match(html, /href="https:\/\/en\.wikipedia\.org\/wiki\/Velnar"/);
  assert.match(html, /Velnar on Wikipedia/);
  assert.match(html, /<a class="ui-text-link ui-text-link--underlined" href="https:\/\/creativecommons\.org\/licenses\/by-sa\/4\.0\/"[^>]*>CC BY-SA 4\.0<\/a>/);
  // The service link carries an icon: the row centres it with the words beside it.
  assert.match(html, /^<p class="[^"]*\bui-external-link-list\b[^"]*"[^>]*><span>Biography:<\/span><a class="ui-external-link /);
  assert.match(html, / · read .*2026/);
  assert.equal(context.buildArtistBiographySourceHtml('Another'), '', 'another artist never gets it');
});

test('a Discogs profile names Discogs, and an unknown licence address is no link', async () => {
  const { context } = loadContext({ [url('Velnar')]: { ...TEXT, source: 'discogs', url: 'https://www.discogs.com/artist/77',
    license: 'CC0 <1.0>', license_url: 'javascript:alert(1)' } });
  await context.loadArtistBiography('Velnar');
  const html = context.buildArtistBiographySourceHtml('Velnar');
  assert.match(html, /Velnar on Discogs/);
  assert.match(html, /CC0 &lt;1\.0&gt;/);
  assert.doesNotMatch(html, /javascript:/);
  // The link is the shared component's: it renders nothing for an address that is not https.
  assert.equal(ButtonComponent.renderTextLink({ href: 'javascript:alert(1)', label: 'x' }), '');
  assert.equal(ButtonComponent.renderTextLink({ href: 'https://example.org/a', label: 'A <b>', rel: 'license' }),
    '<a class="ui-text-link ui-text-link--underlined" href="https://example.org/a" target="_blank" rel="noopener noreferrer license">A &lt;b&gt;</a>');
});

test('no biography shows nothing, and a failed read is asked again', async () => {
  const answers = { [url('Velnar')]: null };
  const { context, requests } = loadContext(answers);
  assert.equal(await context.loadArtistBiography(''), false);
  assert.equal(await context.loadArtistBiography('Velnar'), false);
  assert.equal(context.buildArtistBiographySourceHtml('Velnar'), '');
  answers[url('Other')] = () => Promise.reject(new Error('offline'));
  assert.equal(await context.loadArtistBiography('Other'), false);
  answers[url('Other')] = TEXT;
  assert.equal(await context.loadArtistBiography('Other'), true);
  assert.equal(requests.length, 3);
});

test('a late answer never replaces the artist opened after it', async () => {
  let answerFirst;
  const { context } = loadContext({
    [url('First')]: () => new Promise((resolve) => { answerFirst = () => resolve({ ok: true, json: async () => ({ biography: { ...TEXT, title: 'First' } }) }); }),
    [url('Second')]: { ...TEXT, title: 'Second' },
  });
  const first = context.loadArtistBiography('First');
  assert.equal(await context.loadArtistBiography('Second'), true);
  answerFirst();
  assert.equal(await first, false);
  assert.equal(context.storedArtistBiography('Second').title, 'Second');
  assert.equal(context.storedArtistBiography('First'), null);
});

test('opening the same panel twice in a row asks once', async () => {
  let answer;
  const { context, requests } = loadContext({
    [url('Velnar')]: () => new Promise((resolve) => { answer = () => resolve({ ok: true, json: async () => ({ biography: TEXT }) }); }),
  });
  const first = context.loadArtistBiography('Velnar');
  const second = context.loadArtistBiography('Velnar');
  answer();
  assert.deepEqual([await first, await second], [true, true]);
  assert.equal(requests.length, 1);
  assert.equal(await context.loadArtistBiography('Velnar'), false, 'stored: nothing new');
});
