// The facts below an album's tracks: one order, Release across the full width, then trivia as a closed section of its
// own; names one per line under the name of their line.
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const staticRoot = path.resolve(__dirname, '../../music_app/static');
const FACTS = {
  lineup: [{ name: 'Tomas Vale', roles: 'vocals, acoustic guitar', on: '' }, { name: 'Petr Sand', roles: 'drums', on: '' }],
  guests: Array.from({ length: 11 }, (_value, index) => ({ name: `Guest ${index + 1}`, roles: 'violin', on: 'track 3' })),
  credits: [{ label: 'Music by', names: ['Tomas Vale', 'Ines Korda (track 5)'] },
    { label: 'Produced by', names: Array.from({ length: 10 }, (_value, index) => `Producer ${index + 1}`) },
    { label: 'Recorded at', names: ['Millpond Studio, Bergen'] }],
  release: [{ label: 'Released', names: ['12 March 2004'] }, { text: 'Germany · CD' }, { text: '© 2004 Tidewater Records · TWR 021' }],
  did_you_know: [{ text: 'The bell was recorded in the harbour.', provider: 'web', url: 'https://pages.example/a', name: 'pages.example' }],
};
const ORDER = Object.keys(FACTS);
const LONG_HOST = 'a-very-long-name-of-a-small-music-site.archive.pages.example';
const told = (text, page, name) => ({ text, provider: 'web', url: `https://${page}`, name });
const TOLD = [told('The bell was recorded in the harbour.', 'en.wikipedia.org/wiki/A', 'Wikipedia'),
  told('The band wrote the last song in one evening and recorded it the next day; it is the only one on the record that was played live in the studio by all five of them at once, with no part added later.', 'pages.example/a', 'pages.example'),
  told('The cover was drawn twice.', 'pages.example/a', 'pages.example'),
  told('The title was found in a letter.', `${LONG_HOST}/1`, LONG_HOST), told('Song 3 is older than the band.', 'pages.example/b', 'pages.example')];

async function openAlbum(page, { width, listWidth }) {
  await page.setViewportSize({ width, height: 900 });
  await page.setContent(`<html data-appearance-palette="solid-black"><body style="--text:#eee;--muted:#999;--border:#456;margin:0">
    <div id="track-modal"><div id="track-modal-cover"></div>
    <div><div id="track-modal-list" style="width:${listWidth}px"><table><tr><td>Track</td></tr></table></div><div id="footer" hidden></div></div></div></body></html>`);
  await page.addScriptTag({ content: 'window.escapeHtml = (v) => String(v ?? "").replace(/[&<>"]/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;","\\"":"&quot;"}[c]));' });
  for (const file of ['button-component.js', 'runtime/gallery-main-components.js', 'runtime/alert-components.js',
    'runtime/compact-data-table.js', 'runtime/album-track-table.js', 'runtime/album-details-components.js']) await page.addScriptTag({ path: path.join(staticRoot, 'js', file) });
  // alert-components.css is the sheet every page loads: the document's own rules, such as no tap highlight, are in it.
  for (const file of ['appearance-backgrounds.css', 'mobile-layout.css', 'button-component.css', 'runtime/alert-components.css', 'runtime/non-album-and-player.css', 'runtime/utilities.css',
    'runtime/album-track-table.css', 'runtime/album-details-components.css']) await page.addStyleTag({ path: path.join(staticRoot, 'css', file) });
}

const show = (page, facts, mobile = false) => page.evaluate(([given, phone]) => syncAlbumDetailsFacts({ key: 'a', facts: given },
  { list: document.getElementById('track-modal-list'), mobile: phone }), [facts, mobile]);
const boxes = (page) => page.locator('[data-album-details-fact]').evaluateAll((nodes) => nodes.map((node) => {
  const { left, right, top, bottom } = node.getBoundingClientRect();
  return { key: node.dataset.albumDetailsFact, left, right, top, bottom, clipped: node.scrollWidth > node.clientWidth };
}));

test('web: two columns below the tracks, then Release and Did you know across the full width whichever facts are missing', async ({ page }) => {
  await openAlbum(page, { width: 1440, listWidth: 640 });
  for (let mix = 1; mix < 2 ** ORDER.length; mix += 1) {
    const wanted = ORDER.filter((_key, index) => mix & (1 << index));
    await show(page, Object.fromEntries(wanted.map((key) => [key, FACTS[key]])));
    const found = await boxes(page);
    expect(found.map((box) => box.key)).toEqual(wanted);
    const track = await page.locator('table').boundingBox();
    for (const box of found) {
      expect(box.top).toBeGreaterThanOrEqual(track.y + track.height);
      expect(box.clipped).toBe(false);
    }
    const wide = found.filter((box) => ['release', 'did_you_know'].includes(box.key));
    for (const [index, box] of wide.entries()) {
      expect(box.right - box.left).toBeGreaterThan(600);
      for (const above of found.slice(0, found.length - wide.length + index)) expect(above.bottom).toBeLessThanOrEqual(box.top - 12);
    }
  }
  await expect(page.locator('#track-modal-cover')).toBeEmpty();
  await show(page, {});
  await expect(page.locator('.album-details-facts')).toHaveCount(0);
});

test('phone: one column that ends the page with Did you know', async ({ page }) => {
  await openAlbum(page, { width: 390, listWidth: 390 });
  await show(page, FACTS, true);
  const found = await boxes(page);
  expect(found.map((box) => box.key)).toEqual(ORDER);
  found.slice(1).forEach((box, index) => expect(box.top).toBeGreaterThanOrEqual(found[index].bottom));
  expect(found.every((box) => box.right <= 390 && !box.clipped)).toBe(true);
  expect(await page.locator('.album-details-facts').evaluate((node) => node === node.parentElement.lastElementChild)).toBe(true);
});

for (const [device, width, mobile] of [['web', 1440, false], ['phone', 390, true]]) {
  test(`${device}: role and name stand in two columns down the section, names one per line`, async ({ page }) => {
    await openAlbum(page, { width, listWidth: mobile ? 390 : 640 });
    await show(page, FACTS, mobile);
    const box = (locator) => locator.evaluate((node) => { const range = document.createRange(); range.selectNodeContents(node); const { left, right, top, bottom } = range.getBoundingClientRect(); return { left, right, top, bottom }; });
    const credits = page.locator('[data-album-details-fact="credits"]');
    const music = await box(credits.getByText('Music by', { exact: true }));
    const produced = await box(credits.getByText('Produced by', { exact: true }));
    const first = await box(credits.getByText('Tomas Vale', { exact: true }));
    const second = await box(credits.getByText('Ines Korda (track 5)', { exact: true }));
    const producer = await box(credits.getByText('Producer 1', { exact: true }));
    expect(produced.left).toBeCloseTo(music.left, 0);
    expect(first.left).toBeGreaterThan(Math.max(music.right, produced.right) + 6);
    for (const name of [second, producer]) expect(name.left).toBeCloseTo(first.left, 0);
    expect(Math.abs(first.top - music.top)).toBeLessThan(3);
    expect(second.top).toBeGreaterThanOrEqual(first.bottom - 1);
    const lineup = page.locator('[data-album-details-fact="lineup"]');
    await expect(lineup.locator('.section-split-label')).toHaveText('Lineup');
    const who = await box(lineup.getByText('Tomas Vale', { exact: true }));
    const plays = await box(lineup.getByText('vocals, acoustic guitar', { exact: true }));
    const other = await box(lineup.getByText('drums', { exact: true }));
    expect(plays.left).toBeGreaterThan(who.right + 6);
    expect(other.left).toBeCloseTo(plays.left, 0);
    expect(Math.abs(plays.top - who.top)).toBeLessThan(3);
    await expect(lineup).not.toContainText(' – ');
    const released = await box(page.locator('[data-album-details-fact="release"]').getByText('12 March 2004', { exact: true }));
    const rights = await box(page.getByText('© 2004 Tidewater Records · TWR 021', { exact: true }));
    expect(released.left).toBeGreaterThan(rights.left + 8);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
  });

  test(`${device}: one thin line parts each row from the next, none stands between the names of a role or after the last row`, async ({ page }) => {
    await openAlbum(page, { width, listWidth: mobile ? 390 : 640 });
    await show(page, FACTS, mobile);
    // Every line drawn in a section: where it is, and from where to where it runs.
    const drawn = (key) => page.locator(`[data-album-details-fact="${key}"]`).evaluate((section) => {
      const lines = {};
      for (const node of section.querySelectorAll('*')) {
        const { left, right, top, bottom, height } = node.getBoundingClientRect();
        const style = getComputedStyle(node);
        for (const [side, y] of [['Top', top], ['Bottom', bottom]]) {
          if (!height || style[`border${side}Style`] === 'none' || parseFloat(style[`border${side}Width`]) === 0) continue;
          const at = lines[Math.round(y)] ||= { y, left, right };
          Object.assign(at, { left: Math.min(at.left, left), right: Math.max(at.right, right), width: style[`border${side}Width`] });
        }
      }
      const pairs = section.querySelector('.album-details-facts__pairs').getBoundingClientRect();
      const starts = [...section.querySelectorAll('.album-details-facts__left, .album-details-facts__wide')]
        .map((node) => node.getBoundingClientRect()).filter((box) => box.height).map((box) => box.top);
      return { lines: Object.values(lines).sort((a, b) => a.y - b.y), starts, left: pairs.left, right: pairs.right };
    });
    const parted = async () => {
      for (const key of ['lineup', 'guests', 'credits', 'release']) {
        const { lines, starts, left, right } = await drawn(key);
        expect(lines.length, key).toBe(starts.length - 1);
        lines.forEach((line, index) => {
          expect(line.y).toBeCloseTo(starts[index + 1], 0);
          expect(line.width).toBe('1px');
          expect(line.left).toBeCloseTo(left, 0);
          expect(line.right).toBeCloseTo(right, 0);
        });
      }
    };
    await parted();
    const more = page.getByRole('button', { name: 'more', exact: true });
    while (await more.count()) await more.first().click();
    await parted();
  });

  test(`${device}: a long list's names stand whole beside their role, whose name is level with the first`, async ({ page }) => {
    await openAlbum(page, { width, listWidth: mobile ? 390 : 640 });
    const long = 'A Producer With A Very Long Name That Has To Wrap On A Phone Screen';
    const unbroken = 'Wolfeschlegelsteinhausenbergerdorffvoralternwaren';
    const names = [...FACTS.credits[1].names, long, unbroken];
    await show(page, { ...FACTS, credits: [FACTS.credits[0], { label: 'Produced by', names }, { label: 'Engineered by', names: ['Lena Frost'] }] }, mobile);
    const credits = page.locator('[data-album-details-fact="credits"]');
    await credits.getByRole('button', { name: 'more', exact: true }).click();
    const seen = await credits.evaluate((section) => {
      const box = (node) => { const range = document.createRange(); range.selectNodeContents(node); const { left, right, top, bottom } = range.getBoundingClientRect(); return { left, right, top, bottom }; };
      const role = [...section.querySelectorAll('.album-details-facts__left')].find((node) => node.textContent === 'Produced by');
      const { left, right } = section.getBoundingClientRect();
      return { left, right, role: box(role), names: [...role.nextElementSibling.querySelectorAll('.album-details-series__link')].map((node) => ({ text: node.textContent, ...box(node) })) };
    });
    expect(seen.names.map((name) => name.text)).toEqual(names);
    for (const [index, name] of seen.names.entries()) {
      expect(name.left).toBeCloseTo(seen.names[0].left, 0);
      expect(name.right, name.text).toBeLessThanOrEqual(Math.min(seen.right, width) + 0.5);
      if (index) expect(name.top).toBeGreaterThanOrEqual(seen.names[index - 1].bottom - 1);
    }
    // The names begin in the section's left half: they are not pushed to its end.
    expect(seen.names[0].left).toBeLessThan((seen.left + seen.right) / 2);
    expect(Math.abs(seen.role.top - seen.names[0].top)).toBeLessThan(3);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
  });

  test(`${device}: "more" shows the rest in place and goes, "less" at its end folds it again, by mouse and keyboard`, async ({ page }) => {
    await openAlbum(page, { width, listWidth: mobile ? 390 : 640 });
    await show(page, FACTS, mobile);
    for (const [section, hidden, last] of [['guests', 'Guest 9', 'Guest 11'], ['credits', 'Producer 9', 'Producer 10']]) {
      const list = page.locator(`[data-album-details-fact="${section}"]`);
      const more = list.getByRole('button', { name: 'more', exact: true });
      const less = list.getByRole('button', { name: 'less', exact: true });
      await expect(more).toHaveText('more');
      await expect(more).toHaveClass(/\bui-text-link\b/);
      await expect(list.locator('details')).toHaveCount(0);
      await expect(list.getByText(hidden, { exact: true })).toBeHidden();
      await expect(less).toBeHidden();
      await more.click();
      await expect(list.getByText(hidden, { exact: true })).toBeVisible();
      await expect(more).toBeHidden();
      await expect(less).toBeVisible();
      await expect(less).toBeFocused();
      const end = await list.getByText(last, { exact: true }).boundingBox();
      expect((await less.boundingBox()).y).toBeGreaterThanOrEqual(end.y + end.height - 1);
      await page.keyboard.press('Enter');
      await expect(list.getByText(hidden, { exact: true })).toBeHidden();
      await expect(more).toBeFocused();
      await page.keyboard.press('Space');
      await expect(list.getByText(last, { exact: true })).toBeVisible();
    }
    // Drawn again with the same facts: what was opened stays open.
    await show(page, FACTS, mobile);
    await expect(page.getByText('Guest 11', { exact: true })).toBeVisible();
  });

  test(`${device}: Did you know is the last block, left-aligned under the tables' section header, its arrow before the name`, async ({ page }) => {
    await openAlbum(page, { width, listWidth: mobile ? 390 : 640 });
    await show(page, FACTS, mobile);
    const section = page.locator('details[data-album-details-fact="did_you_know"]');
    await expect(section).toHaveClass(/album-track-table__disc--collapsible/);
    expect(await section.evaluate((node) => node === node.parentElement.lastElementChild && !node.open)).toBe(true);
    const summary = section.locator('summary');
    await expect(summary).toHaveAttribute('aria-expanded', 'false');
    const placed = await summary.evaluate((node) => {
      const title = node.querySelector('.album-track-table__disc-title').getBoundingClientRect();
      const row = node.getBoundingClientRect();
      const block = node.closest('.album-details-facts').getBoundingClientRect();
      return { arrow: getComputedStyle(node, '::before').content, arrowRoom: title.left - row.left, fromEdge: row.left - block.left, width: row.width, blockWidth: block.width };
    });
    expect(placed.arrow).not.toBe('none');
    expect(placed.arrowRoom).toBeGreaterThan(8);
    expect(placed.arrowRoom).toBeLessThan(24);
    expect(placed.fromEdge).toBeLessThan(16);
    expect(placed.width).toBeGreaterThan(placed.blockWidth * 0.9);
    await summary.click();
    await expect(summary).toHaveAttribute('aria-expanded', 'true');
    const note = page.getByText('The bell was recorded in the harbour.');
    await expect(note).toBeVisible();
    const text = await note.evaluate((node) => ({ left: node.getBoundingClientRect().left, size: parseFloat(getComputedStyle(node).fontSize) }));
    const lineup = await page.locator('[data-album-details-fact="lineup"] .album-details-series__link').first().evaluate((node) => parseFloat(getComputedStyle(node).fontSize));
    expect(text.size).toBeGreaterThan(lineup);
    expect(text.left - (await section.boundingBox()).x).toBeLessThan(16);
  });
}

for (const [version, width, mobile] of [['beside its fact on the web', 1440, false], ['below its fact on a phone', 390, true]]) {
  test(`Did you know, the source ${version}: a line between two facts, whole texts, one edge, and a source a finger or the keyboard reaches`, async ({ page }) => {
    await openAlbum(page, { width, listWidth: mobile ? 390 : 640 });
    const beside = !mobile;
    await show(page, { ...FACTS, did_you_know: TOLD }, mobile);
    const section = page.locator('[data-album-details-fact="did_you_know"]');
    await section.locator('summary').click();
    const seen = await section.evaluate((node) => {
      const words = (part) => { const range = document.createRange(); range.selectNodeContents(part); const { left, right, top, bottom } = range.getBoundingClientRect(); return { left, right, top, bottom }; };
      const lined = (part) => getComputedStyle(part).borderTopStyle === 'solid' && getComputedStyle(part).borderTopWidth === '1px';
      const row = document.querySelector('[data-album-details-fact="credits"] .album-details-facts__left');
      const release = document.querySelector('[data-album-details-fact="release"]');
      return {
        facts: [...node.querySelectorAll('.album-details-facts__trivia-text')].map((fact) => ({ text: fact.textContent, ...words(fact), clipped: fact.scrollWidth > fact.clientWidth,
          line: lined(fact) || (fact === fact.parentElement.firstElementChild && lined(fact.parentElement)), size: parseFloat(getComputedStyle(fact).fontSize), colour: getComputedStyle(fact).color })),
        sources: [...node.querySelectorAll('.album-details-service-link')].map((link) => { const label = link.querySelector('.album-details-service-link__label'); const icon = link.querySelector('.album-details-service-link__icon').getBoundingClientRect(); const style = getComputedStyle(link);
          return { text: label.textContent, ...words(label), clipped: label.scrollWidth > label.clientWidth + 1, icon: (icon.top + icon.bottom) / 2, line: parseFloat(style.lineHeight), size: parseFloat(style.fontSize), weight: style.fontWeight, colour: style.color }; }),
        title: words(node.querySelector('.album-track-table__disc-title')).left, release: words(release.querySelector('.album-details-facts__left')).left, row: words(row).left,
        end: [...node.querySelectorAll('.album-details-facts__trivia, .album-details-facts__told')].some((part) => getComputedStyle(part).borderBottomStyle !== 'none'),
        right: node.getBoundingClientRect().right,
      };
    });
    expect(seen.facts.map((fact) => fact.text)).toEqual(TOLD.map((fact) => fact.text));
    expect(seen.facts.map((fact) => fact.line)).toEqual([false, true, true, true, true]);
    expect(seen.end).toBe(false);
    expect(seen.sources.map((source) => source.text)).toEqual(['Wikipedia', 'pages.example', LONG_HOST, 'pages.example']);
    for (const part of [...seen.facts, ...seen.sources]) {
      expect(part.clipped, part.text).toBe(false);
      expect(part.right, part.text).toBeLessThanOrEqual(Math.min(seen.right, width) + 0.5);
    }
    for (const fact of seen.facts) expect(fact.left).toBeCloseTo(seen.title, 0);
    expect(seen.title).toBeCloseTo(seen.release, 0);
    if (mobile) expect(seen.title).toBeCloseTo(seen.row, 0);
    [0, 2, 3, 4].forEach((fact, index) => {
      const source = seen.sources[index];
      const above = seen.facts[fact];
      if (beside) {
        expect(source.left).toBeGreaterThan(above.right);
        expect(Math.abs(source.top - above.top)).toBeLessThan(6);
        expect(source.icon).toBeLessThan(above.bottom);
      } else expect(source.top).toBeGreaterThanOrEqual(above.bottom);
      expect(Math.abs(source.icon - (source.top + source.line / 2))).toBeLessThan(3);
      expect(source.size).toBeLessThan(above.size);
      expect(source.weight).toBe('400');
      expect(source.colour).not.toBe(above.colour);
    });
    const link = section.getByRole('link', { name: 'Wikipedia' });
    await link.focus();
    await expect(link).toBeFocused();
    await expect(link).toHaveAttribute('href', 'https://en.wikipedia.org/wiki/A');
    const box = await link.boundingBox();
    if (mobile) {
      const reached = await link.evaluate((node) => { const { left, right, top, bottom } = node.getBoundingClientRect(); const middle = (left + right) / 2; const level = (top + bottom) / 2;
        return [[middle, level - 21], [middle, level + 21], [left - 6, level], [right + 6, level]].map(([x, y]) => document.elementFromPoint(x, y)?.closest('a') === node); });
      expect(reached).toEqual([true, true, true, true]);
      expect(box.width).toBeGreaterThan(44);
    }
    await link.hover();
    await expect(link).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
  });
}

test('phone: nothing tappable in the block shows the browser\'s tap highlight', async ({ page }) => {
  await openAlbum(page, { width: 390, listWidth: 390 });
  await show(page, FACTS, true);
  const seen = await page.locator('.album-details-facts :is(button, a, summary, details, [tabindex])').evaluateAll((nodes) => nodes.map((node) => [
    node.tagName.toLowerCase(), getComputedStyle(node).getPropertyValue('-webkit-tap-highlight-color')]));
  expect(new Set(seen.map(([kind]) => kind))).toEqual(new Set(['button', 'a', 'summary', 'details']));
  expect(seen.filter(([, colour]) => colour !== 'rgba(0, 0, 0, 0)')).toEqual([]);
});

test('the folds open by mouse and keyboard and stay open when the tracks are drawn again', async ({ page }) => {
  await openAlbum(page, { width: 1440, listWidth: 640 });
  await show(page, FACTS);
  const note = page.getByText('The bell was recorded in the harbour.');
  const know = page.locator('summary', { hasText: 'Did you know' });
  await expect(note).toBeHidden();
  await know.click();
  await expect(note).toBeVisible();
  await expect(page.getByRole('link', { name: 'pages.example' })).toHaveAttribute('href', 'https://pages.example/a');
  await know.press('Enter');
  await expect(note).toBeHidden();
  await know.press('Space');
  await expect(note).toBeVisible();
  await page.evaluate(() => { document.getElementById('track-modal-list').innerHTML = '<table><tr><td>Track</td></tr></table>'; });
  await show(page, FACTS);
  await expect(note).toBeVisible();
  await expect(page.locator('.album-details-facts')).toHaveCount(1);
  await know.focus();
  await show(page, FACTS);
  await expect(know).toBeFocused();
});
