// The rating to keep: a refused Delete folder or Combine opens one dialog listing the copies as wide
// NavigationTree items, and the same request goes again with the chosen copy; Cancel sends nothing more.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const root = path.join(__dirname, '../../../music_app');
const escapeHtml = value => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;')
  .replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#39;');

function load(answer) {
  const template = fs.readFileSync(path.join(root, 'templates/components/navigation-tree-item.html'), 'utf8');
  const dialogs = [];
  const context = { escapeHtml, console, document: { getElementById: () => ({ textContent: template }) } };
  context.window = context;
  // The shared form dialog, answered by ``answer`` (the index of the copy the user picks, or null for Cancel).
  context.showAppFormDialog = async options => {
    dialogs.push(options);
    const picked = answer(dialogs.length);
    if (picked === null) return null;
    let enabled = options.submitEnabled !== false;
    const item = { getAttribute: () => String(picked) };
    const content = {
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener: (_name, handler) => handler({ target: { closest: () => item }, preventDefault() {} }),
    };
    options.onMount(content, { setSubmitEnabled: value => { enabled = value; } });
    assert.equal(enabled, true, 'picking a copy enables Keep rating');
    return options.onSubmit(content);
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(root, 'static/js/navigation-tree.js'), 'utf8'), context);
  context.NavigationTree.setItemSelected = () => {};
  context.buildUtilityAlbumArtbox = (_album, { label }) => `<span class="album-artbox">${label}</span>`;
  vm.runInContext(fs.readFileSync(path.join(root, 'static/js/runtime/rating-choice-dialog.js'), 'utf8'), context);
  return { context, dialogs };
}

const refusal = ref => ({
  status: 409,
  json: async () => ({ ok: false, error: 'rating_choice_required', ratings_ref: ref,
    message: 'These copies have different ratings. Choose the rating to keep.',
    copies: [{ ref: 'copy-0', rating: 8, album: 'Amber <Coast>', artist: 'Harbor Lights', folder: 'Amber Coast', tracks: 4 },
      { ref: 'copy-1', rating: 6, album: 'Amber <Coast>', artist: 'Harbor Lights', folder: 'Amber Coast (more)', tracks: 1 }] }),
});
// Objects made in the vm realm compare by value.
const plain = value => JSON.parse(JSON.stringify(value));
const done = { status: 200, json: async () => ({ ok: true, moved: 5 }) };

test('with multiple, each join is asked in turn and every answer goes with the next send', async () => {
  const { context } = load(() => 1);
  const sent = [];
  const replies = [refusal('rc1.1.a'), refusal('rc1.1.b'), done];
  await context.sendWithRatingChoice(async extra => { sent.push(extra); return replies.shift(); }, { multiple: true });

  assert.deepEqual(plain(sent), [{}, { rating_choice: [{ copy_ref: 'copy-1', ratings_ref: 'rc1.1.a' }] },
    { rating_choice: [{ copy_ref: 'copy-1', ratings_ref: 'rc1.1.a' }, { copy_ref: 'copy-1', ratings_ref: 'rc1.1.b' }] }]);
});

test('a refused request asks once and goes again with the chosen copy and the ratings ref', async () => {
  const { context, dialogs } = load(() => 1);
  const sent = [];
  const replies = [refusal('rc1.1.a'), done];
  const result = await context.sendWithRatingChoice(async extra => { sent.push(extra); return replies.shift(); },
    { album: { name: 'Amber Coast' } });

  assert.deepEqual(plain(sent), [{}, { rating_choice: { copy_ref: 'copy-1', ratings_ref: 'rc1.1.a' } }]);
  assert.equal(result.payload.moved, 5);
  const [dialog] = dialogs;
  assert.equal(dialog.title, 'Choose which rating to keep');
  assert.equal(dialog.submitLabel, 'Keep rating');
  assert.equal(dialog.submitEnabled, false, 'Keep rating waits for a pick');
  assert.match(dialog.contentHtml, /These copies have different ratings\. Choose the rating to keep\./);
  assert.equal((dialog.contentHtml.match(/data-rating-choice="/g) || []).length, 2);
  assert.match(dialog.contentHtml, /Amber &lt;Coast&gt;/);
  assert.doesNotMatch(dialog.contentHtml, /Amber <Coast>/);
  assert.match(dialog.contentHtml, /4 tracks/);
  assert.match(dialog.contentHtml, /1 track\b/);
  assert.match(dialog.contentHtml, /Amber Coast \(more\)/);
  assert.equal((dialog.contentHtml.match(/album-artbox">Cover of Amber Coast/g) || []).length, 2);
});

test('ratings that changed meanwhile ask again with the new ref', async () => {
  const { context, dialogs } = load(count => (count === 1 ? 0 : 1));
  const sent = [];
  const replies = [refusal('rc1.1.a'), refusal('rc1.1.b'), done];
  await context.sendWithRatingChoice(async extra => { sent.push(extra); return replies.shift(); });
  assert.equal(dialogs.length, 2);
  assert.deepEqual(plain(sent.slice(1).map(extra => extra.rating_choice)), [
    { copy_ref: 'copy-0', ratings_ref: 'rc1.1.a' }, { copy_ref: 'copy-1', ratings_ref: 'rc1.1.b' }]);
});

test('Cancel sends nothing more and reads as cancelled', async () => {
  const { context } = load(() => null);
  const sent = [];
  const replies = [refusal('rc1.1.a')];
  assert.equal(await context.sendWithRatingChoice(async extra => { sent.push(extra); return replies.shift(); }), null);
  assert.deepEqual(plain(sent), [{}]);
});

test('any other answer, a refusal for another reason included, passes straight through', async () => {
  const { context, dialogs } = load(() => 0);
  const other = { status: 409, json: async () => ({ ok: false, error: 'This copy changed.' }) };
  const result = await context.sendWithRatingChoice(async () => other);
  assert.equal(result.payload.error, 'This copy changed.');
  assert.equal(dialogs.length, 0);
});

test('an edition\'s albums each show their own cover, and one without a cover the missing-cover box', async () => {
  const { context, dialogs } = load(() => null);
  context.buildUtilityAlbumArtbox = (album, { label }) => `<span class="album-artbox" data-ref="${album.cover_ref ?? ''}">${label}</span>`;
  context.buildAlbumArtboxHtml = ({ state, label }) => `<span class="album-artbox album-artbox--${state}">${label}</span>`;
  const edition = {
    status: 409,
    json: async () => ({ ok: false, error: 'rating_choice_required', ratings_ref: 'rc1.1.e',
      copies: [{ ref: 'a', rating: 8, album: 'Tidal Atlas (CD 1)', cover_ref: 'c1' },
        { ref: 'b', rating: 6, album: 'Tidal Atlas (CD 2)', cover_ref: null }] }),
  };
  await context.sendWithRatingChoice(async () => edition, { album: { name: 'Tidal Atlas (CD 1)', cover_ref: 'c1' } });
  const html = dialogs[0].contentHtml;
  assert.match(html, /data-ref="c1">Cover of Tidal Atlas \(CD 1\)/);
  assert.match(html, /album-artbox--missing">Cover of Tidal Atlas \(CD 2\)/);
  assert.equal((html.match(/data-ref="c1"/g) || []).length, 1, 'another album\'s cover on a row');
});
