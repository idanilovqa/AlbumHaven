const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const root = path.join(__dirname, '../../../music_app/static/js');
const RECORDING = '11111111-1111-4111-8111-111111111111';
const GROUP = '22222222-2222-4222-8222-222222222222';

function loadContext() {
  const context = vm.createContext({
    console, URL, module: { exports: {} },
    musicBrainzEditionLength: (seconds) => `${Math.floor(seconds / 60)}:${String(Math.round(seconds % 60)).padStart(2, '0')}`,
    escapeHtml: (value) => String(value ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])),
  });
  context.window = context;
  for (const file of ['button-component.js', 'runtime/alert-components.js', 'runtime/compact-data-table.js',
    'runtime/album-details-components.js', 'runtime/album-research.js', 'runtime/problematic-detail-builders.js']) {
    vm.runInContext(fs.readFileSync(path.join(root, file), 'utf8'), context);
    if (file === 'button-component.js') context.ButtonComponent ||= context.module.exports;
  }
  return context;
}

const text = (html) => html.replace(/<svg[\s\S]*?<\/svg>/g, '').replace(/&#10003;/g, '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();

test('evidence chips stand under the label Evidence, and nothing is drawn without a chip', () => {
  const context = loadContext();
  const html = context.buildDetailEvidenceHtml(['All 9 lengths', ' ', 'Artist <A>', null]);
  assert.equal(text(html), 'Evidence All 9 lengths Artist &lt;A&gt;');
  assert.match(html, /^<span class="utility-detail-evidence"><span class="utility-detail-evidence__label">Evidence<\/span><span class="ui-status-badge ui-status-badge--neutral ui-status-badge--compact">All 9 lengths<\/span>/);
  assert.equal(context.buildDetailEvidenceHtml([]), '');
  assert.equal(context.buildDetailEvidenceHtml(undefined), '');
});

test('suggested links are rows to pick from, each with its evidence and its service badge, never a generic button', () => {
  const context = loadContext();
  const html = context.buildDetailSuggestedLinksHtml({ id: 'suggested', ariaLabel: 'Suggested releases', inputName: 'release', selected: GROUP, rows: [
    { value: GROUP, name: 'On <Stage>', facts: 'Harbourline · 2001', evidence: ['All 9 lengths', 'Year'], url: `https://musicbrainz.org/release-group/${GROUP}` },
    { value: '77', name: 'On Stage (reissue)', evidence: [], service: 'discogs', url: 'https://www.discogs.com/release/77' },
    { value: 'x', name: 'Elsewhere', url: 'https://example.com/release/1' }] });
  assert.match(text(html), /Suggested Evidence Actions On &lt;Stage&gt; Harbourline · 2001 Evidence All 9 lengths Year On Stage \(reissue\) Elsewhere/);
  assert.match(html, new RegExp(`<label class="compact-data-table-choice"><input class="compact-data-table-choice__input" type="radio" name="release" value="${GROUP}" checked data-detail-suggestion="${GROUP}">`));
  assert.equal((html.match(/ checked /g) || []).length, 1);
  assert.match(html, new RegExp(`ui-external-link--musicbrainz ui-external-link--icon-only" href="https://musicbrainz.org/release-group/${GROUP}"[^>]*aria-label="Open On &lt;Stage&gt; on MusicBrainz"`));
  assert.match(html, /ui-external-link--discogs ui-external-link--icon-only" href="https:\/\/www\.discogs\.com\/release\/77"/);
  // An address that is not the service's own page is never linked, and there is no button in the list.
  assert.doesNotMatch(html, /example\.com|<button|Use this/);
  assert.equal(context.buildDetailSuggestedLinksHtml({ id: 'none', ariaLabel: 'None', inputName: 'none', rows: [] }), '');
});

test('a link field names the page a pasted value opens, by kind, and shows its badge only then', () => {
  const context = loadContext();
  const url = context.detailLinkUrl;
  assert.equal(url('musicbrainz-recording', ` ${RECORDING.toUpperCase()} `), `https://musicbrainz.org/recording/${RECORDING}`);
  assert.equal(url('musicbrainz-recording', `https://beta.musicbrainz.org/recording/${RECORDING}/edit?x=1`), `https://musicbrainz.org/recording/${RECORDING}`);
  assert.equal(url('musicbrainz-recording', `https://musicbrainz.org/work/${RECORDING}`), '');
  assert.equal(url('musicbrainz-album', `https://musicbrainz.org/release/${GROUP}`), `https://musicbrainz.org/release/${GROUP}`);
  assert.equal(url('musicbrainz-album', `https://musicbrainz.org/release-group/${GROUP}#top`), `https://musicbrainz.org/release-group/${GROUP}`);
  // A bare ID does not say whether it is a release or a release group.
  assert.equal(url('musicbrainz-album', GROUP), '');
  assert.equal(url('discogs-release', 'https://www.discogs.com/ru/release/1234-On-Stage'), 'https://www.discogs.com/release/1234');
  assert.equal(url('discogs-release', 'https://www.discogs.com/artist/1234'), '');
  for (const bad of ['', 'harbour', `https://musicbrainz.org.example.com/recording/${RECORDING}`, `javascript:alert(1)//musicbrainz.org/recording/${RECORDING}`]) {
    assert.equal(url('musicbrainz-recording', bad), '', bad);
  }
  assert.equal(url('elsewhere', RECORDING), '');

  const empty = context.buildDetailLinkFieldHtml({ id: 'f', kind: 'musicbrainz-recording', label: 'Recording <URL>', attribute: 'data-my-field', helper: 'Not found', error: true });
  assert.match(empty, /<label class="musicbrainz-manual-field-label" for="f">Recording &lt;URL&gt;<\/label>/);
  assert.match(empty, /<input id="f" type="search"[^>]*placeholder="Paste an ID or a link" value="" data-my-field="1">\s*<span class="search-field-action" data-detail-link-open><\/span>/);
  assert.match(empty, /class="musicbrainz-manual-helper is-error" role="status" aria-live="polite" data-detail-link-helper>Not found</);
  const filled = context.buildDetailLinkFieldHtml({ id: 'f', kind: 'musicbrainz-recording', label: 'Recording', attribute: 'data-my-field', value: RECORDING, disabled: true });
  assert.match(filled, new RegExp(`data-my-field="1" disabled>\\s*<span class="search-field-action" data-detail-link-open><a class="ui-external-link ui-external-link--musicbrainz ui-external-link--icon-only" href="https://musicbrainz.org/recording/${RECORDING}" target="_blank"`));
  assert.throws(() => context.buildDetailLinkFieldHtml({ id: 'f', kind: 'elsewhere', label: 'x', attribute: 'data-x' }), /Unknown link kind/);
  assert.throws(() => context.buildDetailLinkFieldHtml({ id: 'f', kind: 'discogs-release', label: 'x', attribute: 'onclick' }), /Invalid link field attribute/);

  // After a paste the badge appears at the field's right; after the value stops naming a page it goes.
  const open = { innerHTML: '' };
  const field = { getAttribute: () => 'discogs-release', querySelector: () => open };
  const input = { value: 'https://www.discogs.com/release/1234', closest: () => field };
  assert.equal(context.syncDetailLinkField(input), true);
  assert.match(open.innerHTML, /^<a class="ui-external-link ui-external-link--discogs ui-external-link--icon-only" href="https:\/\/www\.discogs\.com\/release\/1234"/);
  input.value = 'https://www.discogs.com/release/';
  context.syncDetailLinkField(input);
  assert.equal(open.innerHTML, '');
  assert.equal(context.syncDetailLinkField({ value: 'x', closest: () => null }), false);
});

test('the search line offers every service one query of artist and title, in the large size', () => {
  const context = loadContext();
  const html = context.buildDetailSearchLinksHtml({ artist: ' Harbourline ', title: 'On <Stage>' });
  assert.equal(text(html), 'Search for it: MusicBrainz Discogs Google Yandex');
  assert.equal((html.match(/ui-external-link--search ui-external-link--large/g) || []).length, 4);
  assert.match(html, /href="https:\/\/musicbrainz\.org\/search\?query=Harbourline%20On%20%3CStage%3E&amp;type=release_group&amp;method=indexed"/);
  assert.match(html, /href="https:\/\/www\.google\.com\/search\?q=Harbourline%20On%20%3CStage%3E"/);
  assert.equal(text(context.buildDetailSearchLinksHtml({ title: 'Solo', services: ['discogs'] })), 'Search for it: Discogs');
  assert.equal(context.buildDetailSearchLinksHtml({ artist: ' ', title: '' }), '');
});

test('what was looked at is folded until asked for, and can be drawn open', () => {
  const context = loadContext();
  const items = [{ label: 'The release <on> MusicBrainz', detail: '9 tracks', url: `https://musicbrainz.org/release/${GROUP}` }, { label: 'Your files' }, { label: ' ' }];
  const folded = context.buildDetailLookedAtHtml(items);
  assert.match(folded, /^<details class="musicbrainz-info__more utility-detail-looked-at"><summary class="utility-section-toggle"><svg[\s\S]*?<\/svg>What was looked at \(2\)<\/summary>/);
  assert.equal(text(folded), 'What was looked at (2) The release &lt;on&gt; MusicBrainz 9 tracks Your files');
  assert.match(folded, new RegExp(`href="https://musicbrainz.org/release/${GROUP}"`));
  assert.match(context.buildDetailLookedAtHtml(items, { open: true }), /^<details class="musicbrainz-info__more utility-detail-looked-at" open>/);
  assert.equal(context.buildDetailLookedAtHtml([]), '');
});

test('a page of any other site is opened by its own badge, in a list of suggestions as its icon alone', () => {
  const context = loadContext();
  const looked = context.buildDetailLookedAtHtml([{ label: 'Harbour <pages>', url: 'https://pages.example/a' }, { label: 'Odd', url: 'http://pages.example/b' },
    { label: 'Bad', url: 'javascript:alert(1)' }]);
  assert.match(looked, /<li><a class="album-details-service-link[^>]*href="https:\/\/pages\.example\/a"[^>]*><svg[\s\S]*?Harbour &lt;pages&gt;<\/span><\/a><\/li><li><a class="ui-text-link[^>]*href="http:\/\/pages\.example\/b"[^>]*>Odd<\/a><\/li><li>Bad<\/li>/);
  const shown = context.buildDetailSuggestedLinksHtml({ id: 'pages', ariaLabel: 'Suggested web pages', rows: [
    { value: 'a', name: 'On <Stage>', service: 'web', url: 'https://pages.example/a', site: 'pages.example', evidence: ['3 of 7 lengths'] },
    { value: 'b', name: 'Odd', service: 'web', url: 'javascript:alert(1)', site: 'pages.example' }] });
  assert.match(shown, /<a class="ui-external-link ui-external-link--icon-only[^>]*href="https:\/\/pages\.example\/a"[^>]*aria-label="Open On &lt;Stage&gt; on pages\.example" title="pages\.example"><svg/);
  assert.match(shown, /data-cdt-selection="none"/);
  assert.doesNotMatch(shown, /<input|aria-selected|javascript:/, 'shown to look at: nothing to pick');
});

const rowTexts = (html) => html.match(/<div role="row" class="compact-data-table-row[\s\S]*?(?=<div role="row"|$)/g).map(text);
const marks = (html) => (html.match(/alert-label--warning/g) || []).length;

test('a compare table says each row\u2019s change in the words of the Edits Queue, and marks what differs', () => {
  const context = loadContext();
  const html = context.buildDetailCompareTableHtml({ id: 'compare', ariaLabel: 'Your tracks and MusicBrainz', finding: 'rename', rows: [
    { key: 1, position: 1, title: 'Paper Boats', remoteTitle: 'Low <Tide>', seconds: 200, remoteSeconds: 201, change: { field: 'title', old: 'Paper Boats', new: 'Low <Tide>' } },
    { key: 2, position: 2, title: 'night ferry', remoteTitle: 'Night Ferry', seconds: 250, remoteSeconds: 250, note: 'Nothing to change',
      titleAttributes: { 'data-open-thing': 2 }, titleHint: 'Song info' }] });
  assert.match(text(html), /^Same lengths in place; MusicBrainz has other titles for these tracks\. # Your track On MusicBrainz Length Proposed/);
  const [first, second] = rowTexts(html);
  assert.match(first, /1 Paper Boats Low &lt;Tide&gt; 3:20 Track title: Paper Boats \u2192 Low &lt;Tide&gt;$/);
  assert.match(second, /2 night ferry Night Ferry 4:10 Nothing to change$/);
  assert.equal(marks(html), 1, 'the title alone: lengths within two seconds agree, and so do titles that differ in case');
  assert.match(html, /data-open-thing="2"/);
  assert.match(html, /data-cdt-mobile="stack"/, 'a phone stacks it as every other table');
  assert.equal(context.buildDetailCompareTableHtml({ id: 'none', ariaLabel: 'None', rows: [] }), '');
});

test('a reorder and a rename are never mixed in one compare table', () => {
  const context = loadContext();
  const rows = [
    { key: 1, position: 3, title: 'Paper Boats', remoteTitle: 'Low Tide', seconds: 300, remoteSeconds: 200, change: { field: 'position', old: 3, new: 5 } },
    { key: 2, position: 5, title: 'Low Tide', remoteTitle: 'Paper Boats', seconds: 200, remoteSeconds: 300, change: { field: 'title', old: 'Low Tide', new: 'Paper Boats' }, note: 'Its place is unclear' }];
  const table = (finding, line) => context.buildDetailCompareTableHtml({ id: 'compare', ariaLabel: 'Tracks', finding, line, rows });
  const reorder = table('reorder');
  assert.match(text(reorder), /^The lengths show these files stand in another order than the release\./);
  assert.match(rowTexts(reorder)[0], /5:00 3:20 Position: 3 \u2192 5$/);
  assert.match(rowTexts(reorder)[1], /Its place is unclear$/);
  assert.doesNotMatch(reorder, /Track title:/);
  assert.equal(marks(reorder), 2, 'the lengths alone');
  const rename = table('rename');
  assert.match(rename, /Track title: Low Tide/);
  assert.doesNotMatch(rename, /Position:/);
  // Without a finding neither is proposed; both sides are still compared.
  const neither = table(null, 'The recording of these tracks is <not> known.');
  assert.match(text(neither), /^The recording of these tracks is &lt;not&gt; known\./);
  assert.doesNotMatch(neither, /Track title:|Position:/);
  assert.equal(marks(neither), 4);
  // Any other field names itself.
  assert.equal(context.detailChangeText({ field: 'year', label: 'Year', old: 1995, new: 1993 }), 'Year: 1995 \u2192 1993');
  assert.equal(context.detailChangeText({ field: 'year', old: 1995, new: 1993 }), '');
  assert.equal(context.detailChangeText(null, 'rename'), '');
});

test('a detail\u2019s footer keeps its quiet buttons hollow and its one solid button rightmost', () => {
  const context = loadContext();
  const html = context.buildDetailFooterHtml({ apply: { attributes: { 'data-apply': '1' } }, quiet: { label: 'Keep my titles', attributes: { 'data-keep': '1' } },
    others: [{ label: 'Go to Edits Queue', variant: 'primary' }] });
  assert.match(html, /^<div class="utility-detected-actions">/);
  assert.equal(text(html), 'Keep my titles Go to Edits Queue Apply');
  assert.equal((html.match(/ui-button--primary/g) || []).length, 1);
  assert.match(html, /ui-button--quiet[^>]*data-keep="1"/);
  assert.match(html, /<button[^>]*ui-button--primary[^>]*utility-detail-apply[^>]*data-apply="1"[^>]*>(?:(?!<button)[\s\S])*Apply/);
  assert.equal(text(context.buildDetailFooterHtml({ apply: { label: 'Add to MusicBrainz' } })), 'Add to MusicBrainz');
  assert.equal(context.buildDetailFooterHtml(), '');
});

test('a suggestion with a picture shows it before its name, and a list that is only shown has no choice in it', () => {
  const context = loadContext();
  const row = { value: 'a', name: 'Harbour Archive', facts: '1400 \u00d7 1400', evidence: ['Checked'], artHtml: '<i>art</i>' };
  const shown = context.buildDetailSuggestedLinksHtml({ id: 'covers', ariaLabel: 'Suggested cover', rows: [row] });
  assert.match(shown, /<span class="utility-detail-suggestion"><span class="utility-detail-suggestion__art"><i>art<\/i><\/span><span class="musicbrainz-identity-line"><strong>Harbour Archive</);
  assert.match(shown, /data-cdt-selection="none"/);
  assert.doesNotMatch(shown, /<input|aria-selected/);
  const picked = context.buildDetailSuggestedLinksHtml({ id: 'covers', ariaLabel: 'Suggested covers', inputName: 'cover', selected: 'a', rows: [row] });
  assert.match(picked, /type="radio" name="cover" value="a" checked[\s\S]*utility-detail-suggestion__art/);
});

test('a decision is a title and at most two whole sentences of its reason', () => {
  const context = loadContext();
  const short = context.conciseDetailReason;
  assert.equal(short('It shows a harbour. It names another album. A third remark follows.'), 'It shows a harbour. It names another album.');
  assert.equal(short('This cover looks wrong. It shows a harbour. The verdict is wrong.'), 'It shows a harbour.');
  // A full stop in an address, a number, an abbreviation or an initial ends no sentence.
  const dotted = 'The page pages.example lists Vol. 2 at 3.5 minutes by J. Marlow feat. Cedar Row. It names another title.';
  assert.equal(short(`${dotted} A third remark follows.`), dotted);
  assert.equal(short('This cover looks wrong.'), 'This cover looks wrong.', 'never empty while something was said');
  assert.equal(short(null), '');
  const html = context.buildDetailDecisionHtml({ title: 'The <cover>', reason: 'It names <b>another</b> album.' });
  assert.match(html, /on-page-alert--flat on-page-alert--compact on-page-alert--wrapped/);
  assert.match(html, /The &lt;cover&gt;<\/strong><p class="on-page-alert__message">It names &lt;b&gt;another&lt;\/b&gt; album\.<\/p>/);
  assert.doesNotMatch(context.buildDetailDecisionHtml({ title: 'Alone' }), /on-page-alert__message/);
});

test('the buttons of one finding are marked as standing in its text', () => {
  const context = loadContext();
  assert.match(context.buildDetailFooterHtml({ inText: true, apply: { label: 'Open' } }), /^<div class="utility-detected-actions utility-detected-actions--in-text">/);
  assert.match(context.buildDetailFooterHtml({ apply: { label: 'Open' } }), /^<div class="utility-detected-actions">/);
});
