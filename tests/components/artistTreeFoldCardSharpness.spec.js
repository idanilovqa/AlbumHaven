const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

// Owner 2026-12-11: folding or unfolding the side panel must not soften the gallery covers or drop the cards'
// thin frame while the gallery follows the panel's edge. Drives the production fold toggle
// (shell-navigation-drawer.js) and the production gallery preview (virtual-artist-grid.js) on the real
// shell and card stylesheets, and reads every frame of the motion.
const repositoryRoot = path.resolve(__dirname, '../..');
const gridSource = fs.readFileSync(path.join(repositoryRoot, 'music_app/static/js/runtime/virtual-artist-grid.js'), 'utf8');
const componentUrl = 'http://artist-tree-component.test/fold-sharpness';
// A frame colour no cover or background uses, so a frame pixel is unmistakable in a screenshot.
const FRAME = [255, 0, 255];

// Artists [name, own albums, featured albums]: given primary and family artists, the gallery shows the primary
// artists, then the Family label and the family artists; otherwise every artist without a label. An optional
// cardMinWidth sets the card size (230px by default), titles names albums by key ("Artist-2"), and mode is the
// gallery view ('cards' by default, or 'covers').
const FALLBACK_ARTISTS = { fallback: [['Alpha Fixture Band', 12, 0], ['Beta Fixture Band', 12, 0]] };

async function mountShellGallery(page, artists = FALLBACK_ARTISTS) {
  await page.route(componentUrl, route => route.fulfill({
    contentType: 'text/html; charset=utf-8',
    body: `<!doctype html><html data-appearance-mode="dark"><body>
      <div class="shell-layout" id="app-shell">
        <header class="app-bar"></header>
        <aside class="sidebar shell-navigation-rail" id="shell-navigation-rail" data-shell-default-collapsed="false">
          <div id="artist-tree-expanded">
            <div class="sidebar-top shell-navigation-rail-header"><button class="shell-navigation-rail-toggle" id="artist-tree-fold-button"
              data-toggle-artist-tree-fold="1" aria-expanded="true" aria-label="Collapse Artist Tree">&lt;</button><h2>Artists</h2></div>
            <div id="sidebar-list"></div>
          </div>
          <nav class="shell-navigation-compact" id="shell-navigation-compact" aria-label="Library navigation" hidden>
            <button class="shell-navigation-compact-action" id="artist-tree-navigation-button" data-toggle-artist-tree-fold="1"
              aria-label="Artist Tree" aria-expanded="false">&gt;</button>
          </nav>
        </aside>
        <main class="shell-main-surface" id="shell-main-surface">
          <div class="albums-scroll" id="albums-scroll"><div id="albums-spacer-top"></div><div id="artist-groups"></div><div id="albums-spacer-bottom"></div></div>
        </main>
      </div>
      <div class="global-player" id="global-player"></div>
    </body></html>`,
  }));
  await page.goto(componentUrl);
  for (const stylesheet of ['runtime/base-layout.css', 'runtime/non-album-and-player.css', 'app-chrome.css', 'gallery-main.css',
    'appearance-backgrounds.css', 'button-component.css']) {
    await page.addStyleTag({ path: path.join(repositoryRoot, 'music_app/static/css', stylesheet) });
  }
  await page.addStyleTag({ content: `
    :root { --player-height: 0px; --border: rgb(${FRAME.join(',')}); --panel: #101010; }
    body { margin: 0; background: #000; }
    #shell-main-surface { grid-column: 2; grid-row: 2; min-width: 0; min-height: 0; display: flex; }
    #albums-scroll { flex: 1 1 auto; overflow: auto; overflow-anchor: none; }
    .album-card .cover { display: block; }
    .album-card .cover img { display: block; width: 100%; height: 100%; }
  ` });
  await page.evaluate(() => {
    window.escapeHtml = value => String(value).replaceAll('&', '&amp;').replaceAll('"', '&quot;').replaceAll('<', '&lt;');
    window.cssEscape = value => CSS.escape(value);
    window.usesMobilePageLayout = () => false;
    window.state = {
      gallery: { mainState: { sources: {}, hiddenAlbumTypes: [], view: 'cards' } },
      view: { selected_artist: '', query: '', surface: { active: 'albums' },
        shell_layout: { slots: { navigation_rail: { content_kind: 'artists_sidebar' } } } },
      ui: { artistsDrawerOpen: false, artistTreeFolded: false },
    };
    window.ensureGalleryMainState = () => window.state.gallery.mainState;
    window.prefetchGallerySourceTotalsForAllScopes = () => {};
    window.buildDisplayGroups = groups => groups;
    window.resolveGalleryRendererMode = () => 'cards';
    window.getGalleryArtistMusicBrainzStatus = () => ({ problem: '', state: '' });
    window.getAlbumIdentity = album => album.key;
    window.getAlbumRequestKey = album => album.key;
    window.getAlbumPathSignature = album => album.key;
    window.scheduleBrowserAnimationFrame = callback => requestAnimationFrame(callback);
    window.cancelBrowserAnimationFrame = id => cancelAnimationFrame(id);
    window.clearBrowserTimeout = id => clearTimeout(id);
    window.scheduleBrowserTimeout = (callback, delay) => setTimeout(callback, delay);
  });
  await page.addScriptTag({ path: path.join(repositoryRoot, 'music_app/static/js/button-component.js') });
  for (const script of ['view-state-helpers.js', 'gallery-album-types.js', 'gallery-main-state.js', 'gallery-main-components.js', 'shell-navigation-drawer.js']) {
    await page.addScriptTag({ path: path.join(repositoryRoot, 'music_app/static/js/runtime', script) });
  }
  await page.addScriptTag({ content: `${gridSource.slice(0, gridSource.indexOf('const virtualGrid ='))}
    var virtualGrid = new VirtualArtistGrid();` });
  await page.evaluate(({ cardMinWidth = 230, titles = {}, mode = 'cards', ...artistsByKind }) => {
    window.state.gallery.mainState.view = mode;
    for (const method of ['activateGalleryCoverImages', 'scheduleSelectedFamilyCoverPrefetch', 'primeVisibleCoverImages', 'prewarmVisibleAlbumDetails']) {
      virtualGrid[method] = () => {};
    }
    // A cover with single-pixel detail, so the saved mid-motion screenshot shows any softening at a glance.
    const canvas = Object.assign(document.createElement('canvas'), { width: 256, height: 256 });
    const context = canvas.getContext('2d');
    context.fillStyle = '#fff';
    context.fillRect(0, 0, 256, 256);
    context.fillStyle = '#000';
    for (let x = 0; x < 256; x += 2) context.fillRect(x, 0, 1, 256);
    const cover = canvas.toDataURL();
    const groups = kind => (artistsByKind[kind] || []).map(([artist, own, featured]) => ({ artist,
      albums: Array.from({ length: own + featured }, (_, index) => ({ key: `${artist}-${index}`, name: titles[`${artist}-${index}`] ?? `${artist} ${index}`,
        ...(index >= own ? { artist_relationship: 'featured' } : {}) })) }));
    virtualGrid.setGroups(groups('primary'), groups('family'), groups('fallback'), { showArtistSectionHeaders: true }, {
      mode, cardMinWidth,
      renderAlbumHtml: album => `<article class="album-card" data-gallery-card-key="${album.key}">
        <button type="button" class="cover album-card__artbox-trigger" data-open-tracklist="1" data-album-key="${album.key}"
          data-album="${escapeHtml(JSON.stringify({ name: album.name }))}"
          aria-label="Open ${album.name} tracklist"><img src="${cover}" alt=""></button>
        ${mode === 'covers' ? '' : `<div class="album-body">${album.name}</div>`}</article>`,
    });
  }, artists);
  await expect(page.locator('.album-card').first()).toBeVisible();
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
}

// Every frame of the motion: whether a visible card or its cover is transformed or promoted to its own layer.
// Either paints it at fractional device-pixel offsets, unlike the laid-out box of the settled gallery.
async function recordFoldFrames(page) {
  return page.evaluate(() => new Promise((resolve) => {
    const frames = [];
    const sample = () => {
      const preview = document.getElementById('artist-groups').hasAttribute('data-mobile-pinch-preview');
      const scroll = document.getElementById('albums-scroll').getBoundingClientRect();
      const cards = [...document.querySelectorAll('#artist-groups .album-card')].filter((card) => {
        const box = card.getBoundingClientRect();
        return box.bottom > scroll.top && box.top < scroll.bottom;
      }).map((card) => {
        const styles = [card, card.querySelector('.cover'), card.querySelector('.cover img')].map(getComputedStyle);
        return {
          key: card.getAttribute('data-gallery-card-key'),
          willChange: styles.map(style => style.willChange).join(' '),
          transform: styles.map(style => style.transform).join(' '),
        };
      });
      frames.push({ preview, cards });
    };
    let running = true;
    const tick = () => { if (!running) return; sample(); requestAnimationFrame(tick); };
    window.addEventListener('album-haven:artist-tree-settled', () => {
      requestAnimationFrame(() => { running = false; sample(); resolve(frames); });
    }, { once: true });
    toggleArtistTreeFold();
    requestAnimationFrame(tick);
  }));
}

// One screenshot row through the cards, taken while the page holds still: every card crossing it must paint its
// left and right frame with a solid FRAME pixel. A card drawn between device pixels, or from a resampled layer,
// spreads each line over two faint pixels, which is the frame the owner saw disappear.
async function paintedFrames(page, y) {
  const cards = await page.evaluate((row) => {
    const scroll = document.getElementById('albums-scroll').getBoundingClientRect();
    const crossing = [...document.querySelectorAll('#artist-groups .album-card')].map((card) => {
      const rect = card.getBoundingClientRect();
      return { key: card.getAttribute('data-gallery-card-key'), left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom };
    }).filter(rect => rect.top < row && rect.bottom > row);
    // A card on its way to another row may pass over a neighbour's edge mid-motion; only open edges are judged.
    const covered = (card, x) => crossing.some(other => other !== card && other.left - 1 <= x && other.right + 1 >= x);
    return crossing.filter(card => card.left >= scroll.left && card.right <= scroll.right
      && !covered(card, card.left) && !covered(card, card.right));
  }, y);
  const viewport = page.viewportSize();
  const scale = await page.evaluate(() => window.devicePixelRatio);
  // The screenshot is in device pixels.
  const shot = await page.screenshot({ clip: { x: 0, y, width: viewport.width, height: 1 } });
  // Decoded in the page, which reads its own PNG without a test dependency.
  const row = await page.evaluate(async (png) => {
    const bitmap = await createImageBitmap(await (await fetch(`data:image/png;base64,${png}`)).blob());
    const canvas = Object.assign(document.createElement('canvas'), { width: bitmap.width, height: 1 });
    const context = canvas.getContext('2d');
    context.drawImage(bitmap, 0, 0);
    return Array.from(context.getImageData(0, 0, bitmap.width, 1).data);
  }, shot.toString('base64'));
  const pixel = x => row.slice(x * 4, x * 4 + 3);
  const solid = x => pixel(x).every((channel, index) => Math.abs(channel - FRAME[index]) <= 24);
  // The browser snaps each edge to a device pixel next to its exact place, and at a fractional display scale a
  // 1px frame covers one and a half device pixels inward; a crisp frame has a solid pixel there.
  const inward = (x, step) => [x - step, x, x + step, x + 2 * step];
  return cards.map((card) => {
    const left = inward(Math.round(card.left * scale), 1), right = inward(Math.round(card.right * scale) - 1, -1);
    return { ...card, leftFrame: left.map(pixel), rightFrame: right.map(pixel),
      crisp: left.some(solid) && right.some(solid) };
  });
}

// Holds every running animation (the panel's edge and its content fade) so a screenshot and the DOM agree.
async function holdMotion(page, hold) {
  await page.evaluate((pause) => {
    document.getAnimations().forEach(animation => (pause ? animation.pause() : animation.play()));
    return new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  }, hold);
}

// A plain display, and the common 150% Windows display scale, where whole CSS pixels are not whole device pixels.
const CASES = [
  [1, [['collapse', 0], ['expand', 0], ['collapse', 517], ['expand', 517]]],
  [1.5, [['collapse', 517], ['expand', 517]]],
];

for (const [displayScale, cases] of CASES) test.describe(`display scale ${displayScale}`, () => {
  test.use({ deviceScaleFactor: displayScale });
  for (const [direction, scrollTop] of cases) test(`${direction} at scroll ${scrollTop} keeps every card frame crisp and every cover unscaled while the gallery follows the panel`, async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await mountShellGallery(page);
    // The owner sees each step of the motion; slow it so the frames are many and the preview is caught mid-way.
    await page.evaluate(() => { document.documentElement.dataset.compactPlayerMotion = 'slow'; });
    if (direction === 'expand') {
      await page.evaluate(() => new Promise((resolve) => {
        window.addEventListener('album-haven:artist-tree-settled', () => resolve(), { once: true });
        toggleArtistTreeFold();
      }));
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    }
    await page.locator('#albums-scroll').evaluate((scroll, top) => { scroll.scrollTop = top; }, scrollTop);
    await page.evaluate(() => new Promise(resolve => setTimeout(() => requestAnimationFrame(resolve), 300)));
    // A line through the covers of the first fully shown card row.
    const band = await page.evaluate(() => {
      const top = document.getElementById('albums-scroll').getBoundingClientRect().top;
      const card = [...document.querySelectorAll('#artist-groups .album-card')]
        .find(element => element.getBoundingClientRect().top >= top);
      return Math.round(card.getBoundingClientRect().top + 100);
    });
    const atRest = await paintedFrames(page, band);
    expect(atRest.length).toBeGreaterThan(1);
    expect(atRest.filter(card => !card.crisp)).toEqual([]);

    const recording = recordFoldFrames(page);
    // Mid-motion, the frames must stay as solid as at rest.
    await page.waitForTimeout(500);
    await holdMotion(page, true);
    const previewShown = () => page.locator('#artist-groups').getAttribute('data-mobile-pinch-preview');
    expect(await previewShown()).toBe('true');
    const midMotion = await paintedFrames(page, band);
    await page.screenshot({ path: test.info().outputPath(`${direction}-mid-motion.png`) });
    expect(await previewShown(), 'the capture ran past the motion').toBe('true');
    await holdMotion(page, false);
    const frames = await recording;

    const previewFrames = frames.filter(frame => frame.preview);
    expect(previewFrames.length).toBeGreaterThan(5);
    for (const frame of previewFrames) {
      for (const card of frame.cards) {
        expect(card.willChange, `card ${card.key} is promoted to its own layer`).not.toMatch(/transform/);
        expect(card.transform, `card ${card.key} or its cover is transformed`).toBe('none none none');
      }
    }
    expect(midMotion.length).toBeGreaterThan(1);
    expect(midMotion.filter(card => !card.crisp)).toEqual([]);
  });
});

// Owner 2026-12-11: while the side panel folds or unfolds, the gallery's labels and headers keep the places they have
// in the settled gallery. The Featured On label kept its indent, the Family label kept its distance to the first
// family artist's header, and each header and label kept its distance to the cards under it; only the settled
// reflow at the end may move them. The geometry is read relative to the gallery itself, so the moving panel edge
// does not count.
const FAMILY_ARTISTS = {
  primary: [['10cc', 4, 3]],
  family: [["Spock's Beard", 8, 0], ['Neal Morse', 8, 0]],
};

// The settled-layout facts every frame must keep: the left edge of each header, label and row start, and the
// width-independent distances between a label or header and what follows it.
function readIndentAndSpacing() {
  const gallery = document.getElementById('artist-groups').getBoundingClientRect();
  const scroll = document.getElementById('albums-scroll').getBoundingClientRect();
  const shown = element => element && (box => box.width > 0 && box.top >= scroll.top && box.bottom <= scroll.bottom)(element.getBoundingClientRect());
  const box = element => element.getBoundingClientRect();
  const left = element => Math.round((box(element).left - gallery.left) * 100) / 100;
  const gap = (from, to) => (shown(from) && shown(to) ? Math.round((box(to).top - box(from).top) * 100) / 100 : null);
  const header = artist => document.querySelector(`#artist-groups .family-artist-header[data-scroll-artist="${CSS.escape(artist)}"]`);
  const card = key => document.querySelector(`#artist-groups .album-card[data-gallery-card-key="${CSS.escape(key)}"]`);
  const visible = selector => [...document.querySelectorAll(`#artist-groups ${selector}`)].filter(shown);
  const featured = visible('.artist-subsection-label')[0] || null;
  const divider = visible('.gallery-divider')[0] || null;
  const cards = visible('.album-card');
  return {
    preview: document.getElementById('artist-groups').hasAttribute('data-mobile-pinch-preview'),
    left: {
      header: visible('.family-artist-header').map(left),
      featuredLabel: featured ? [left(featured)] : [],
      familyLabel: divider ? [left(divider)] : [],
      firstCard: cards.length ? [Math.min(...cards.map(left))] : [],
    },
    // Each visible card's top edge in the gallery's viewport, by key.
    tops: Object.fromEntries(cards.map(element => [element.dataset.galleryCardKey, Math.round((box(element).top - scroll.top) * 100) / 100])),
    // The visible card rows, top to bottom: each card's body (its height beyond its square cover), and whether the
    // row holds the two-line title.
    rows: Object.values(cards.reduce((rows, element) => {
      const top = Math.round(box(element).top * 2) / 2;
      (rows[top] ||= { top, bodies: [], twoLines: false }).bodies.push(Math.round((box(element).height - box(element).width) * 100) / 100);
      if (element.dataset.galleryCardKey === 'Hans Zimmer-1') rows[top].twoLines = true;
      return rows;
    }, {})).sort((first, second) => first.top - second.top),
    // Where the Family label sits in the gallery's viewport.
    familyLabelTop: divider ? Math.round((box(divider).top - scroll.top) * 100) / 100 : null,
    gap: {
      familyLabelToHeader: gap(divider, header("Spock's Beard")),
      headerToCards: gap(header('10cc'), card('10cc-0')) ?? gap(header("Spock's Beard"), card("Spock's Beard-0"))
        ?? gap(header('Hans Zimmer'), card('Hans Zimmer-0')),
      featuredLabelToCards: gap(featured, card('10cc-4')),
    },
  };
}

// Folds or unfolds the panel and reads every frame of the motion, the frame after it included. Mid-motion, it saves
// a picture of the gallery for the record.
async function recordMotion(page, picture) {
  const frames = page.evaluate(source => new Promise((resolve) => {
    const read = new Function(`return (${source})()`);
    const samples = [];
    let running = true;
    const tick = () => { if (!running) return; samples.push(read()); requestAnimationFrame(tick); };
    window.addEventListener('album-haven:artist-tree-settled', () => {
      requestAnimationFrame(() => { running = false; samples.push(read()); resolve(samples); });
    }, { once: true });
    toggleArtistTreeFold();
    requestAnimationFrame(tick);
  }), readIndentAndSpacing.toString());
  await page.waitForTimeout(500);
  await holdMotion(page, true);
  expect(await page.locator('#artist-groups').getAttribute('data-mobile-pinch-preview')).toBe('true');
  await page.locator('#albums-scroll').screenshot({ path: test.info().outputPath(picture) });
  await holdMotion(page, false);
  const recorded = await frames;
  expect(recorded.filter(frame => frame.preview).length).toBeGreaterThan(5);
  expect(recorded[recorded.length - 1].preview).toBe(false);
  return recorded;
}

// Every preview frame keeps the settled left edges and distances (0.5px), taken from `settled` or, for what was
// off screen there, from the gallery settled after the motion. Returns the distances that were on screen.
function expectSettledFrames(recorded, settled) {
  const final = recorded[recorded.length - 1];
  const seen = new Set();
  for (const [index, frame] of recorded.filter(sample => sample.preview).entries()) {
    for (const [name, lefts] of Object.entries(frame.left)) {
      const settledLeft = settled.left[name][0] ?? final.left[name][0];
      for (const value of lefts) {
        expect(Math.abs(value - settledLeft), `frame ${index}: ${name} left ${value}, settled ${settledLeft}`).toBeLessThanOrEqual(0.5);
      }
    }
    for (const [name, value] of Object.entries(frame.gap)) {
      if (value === null) continue;
      seen.add(name);
      const settledGap = settled.gap[name] ?? final.gap[name];
      expect(Math.abs(value - settledGap), `frame ${index}: ${name} ${value}, settled ${settledGap}`).toBeLessThanOrEqual(0.5);
    }
  }
  return seen;
}

for (const [direction, scrolled] of [['collapse', false], ['expand', false], ['collapse', true], ['expand', true]]) {
  test(`${direction} ${scrolled ? 'scrolled to the Family label' : 'at the top'} keeps every header, label and card at its settled indent and spacing on every frame`, async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await mountShellGallery(page, FAMILY_ARTISTS);
    await page.evaluate(() => { document.documentElement.dataset.compactPlayerMotion = 'slow'; });
    if (direction === 'expand') {
      await page.evaluate(() => new Promise((resolve) => {
        window.addEventListener('album-haven:artist-tree-settled', () => resolve(), { once: true });
        toggleArtistTreeFold();
      }));
    }
    // Scrolled: the Family label a third of the way down, with the first family artist under it.
    await page.locator('#albums-scroll').evaluate((scroll, toFamily) => {
      const divider = document.querySelector('#artist-groups .gallery-divider');
      scroll.scrollTop = toFamily
        ? Math.round(divider.getBoundingClientRect().top - scroll.getBoundingClientRect().top + scroll.scrollTop - 250) : 0;
    }, scrolled);
    await page.evaluate(() => new Promise(resolve => setTimeout(() => requestAnimationFrame(resolve), 300)));
    const settled = await page.evaluate(readIndentAndSpacing);
    const exercised = scrolled ? ['familyLabelToHeader', 'headerToCards'] : ['headerToCards', 'featuredLabelToCards'];
    for (const name of exercised) expect(settled.gap[name], `settled ${name}`).not.toBeNull();
    expect(settled.left.header.length).toBeGreaterThan(0);

    const recorded = await recordMotion(page, `${direction}-${scrolled ? 'family' : 'top'}-mid-motion.png`);
    const seen = expectSettledFrames(recorded, settled);
    for (const name of exercised) expect(seen.has(name), `${name} was never on screen during the motion`).toBe(true);
    // The settled gallery after the motion keeps the same indent and spacing as before it.
    const final = recorded[recorded.length - 1];
    for (const name of exercised) expect(Math.abs(final.gap[name] - settled.gap[name]), `final ${name}`).toBeLessThanOrEqual(0.5);
  });
}

// Owner 2026-12-11: a family view without primary artists starts with the Family label. Its top margin stays above it
// in the settled gallery, and the preview keeps it there on every frame of fold and unfold. Then a Family label that
// is not mounted when the motion starts, far enough below the viewport, rises into view as the gallery widens from
// one column to two; the preview reads its height from a label it renders for the purpose, and that label keeps its
// settled distance to the family artist under it.
test('a family view that starts with the Family label, and a Family label off screen when the motion starts, keep their settled place, indent and spacing on every frame of fold and unfold', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await mountShellGallery(page, { family: [["Spock's Beard", 8, 0], ['Neal Morse', 8, 0]] });
  await page.evaluate(() => { document.documentElement.dataset.compactPlayerMotion = 'slow'; });
  await page.evaluate(() => new Promise(resolve => setTimeout(() => requestAnimationFrame(resolve), 300)));
  const settled = await page.evaluate(readIndentAndSpacing);
  expect(settled.familyLabelTop, 'the Family label starts the gallery').not.toBeNull();
  for (const name of ['familyLabelToHeader', 'headerToCards']) expect(settled.gap[name], `settled ${name}`).not.toBeNull();
  for (const direction of ['collapse', 'expand']) {
    const recorded = await recordMotion(page, `${direction}-first-label-mid-motion.png`);
    const seen = expectSettledFrames(recorded, settled);
    expect([...seen].sort()).toEqual(['familyLabelToHeader', 'headerToCards']);
    for (const [index, frame] of recorded.entries()) {
      expect(Math.abs(frame.familyLabelTop - settled.familyLabelTop),
        `${direction} frame ${index}: Family label top ${frame.familyLabelTop}, settled ${settled.familyLabelTop}`).toBeLessThanOrEqual(0.5);
    }
  }

  // One-column cards that become two. The last primary card sits at the top of the viewport, so the Family label
  // under its row starts more than the overscan below the viewport, and the gallery mounts no extra section past
  // the overscan. Widening to two columns lifts the label into view.
  await mountShellGallery(page, { cardMinWidth: 600, primary: [['10cc', 3, 0]], family: [["Spock's Beard", 2, 0]] });
  await page.evaluate(() => { document.documentElement.dataset.compactPlayerMotion = 'slow'; virtualGrid.bufferSectionsOverride = 0; });
  const settle = () => page.evaluate(() => new Promise(resolve => setTimeout(() => requestAnimationFrame(resolve), 300)));
  const scrollLastCardToTop = () => page.locator('#albums-scroll').evaluate((scroll) => {
    const card = document.querySelector('#artist-groups .album-card[data-gallery-card-key="10cc-2"]');
    const label = virtualGrid.sections.find(section => section.kind === 'label');
    scroll.scrollTop = card ? Math.round(card.getBoundingClientRect().top - scroll.getBoundingClientRect().top + scroll.scrollTop - 10)
      : Math.round(label.top - 1200);
    return Boolean(card);
  });
  if (!await scrollLastCardToTop()) { await settle(); expect(await scrollLastCardToTop()).toBe(true); }
  await settle();
  expect(await page.locator('#artist-groups .gallery-divider').count(), 'the Family label is not mounted').toBe(0);
  const offScreen = await page.evaluate(readIndentAndSpacing);
  const recorded = await recordMotion(page, 'collapse-unmounted-label-mid-motion.png');
  // The distance a settled Family label keeps to the artist under it, from the first part.
  const seen = expectSettledFrames(recorded, { ...offScreen, gap: { ...offScreen.gap, familyLabelToHeader: settled.gap.familyLabelToHeader } });
  expect(seen.has('familyLabelToHeader'), 'the Family label never came on screen during the motion').toBe(true);
});

// Owner 2026-12-11: the settled gallery gives every card in a row the height of the row's tallest card, here the
// card whose title takes two lines. While the side panel folds and unfolds, every card in a row keeps that settled
// row height, and the artist header keeps its settled distance to the first row; nothing shrinks and then jumps back.
test('collapse and expand keep every card in a row at the settled row height and the artist header at its settled distance from the first row on every frame', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await mountShellGallery(page, {
    fallback: [['Hans Zimmer', 14, 0], ['Lisa Gerrard', 6, 0]],
    titles: { 'Hans Zimmer-1': 'The Lion King (Expanded Score) Original Motion Picture Soundtrack' },
  });
  await page.evaluate(() => { document.documentElement.dataset.compactPlayerMotion = 'slow'; });
  await page.evaluate(() => new Promise(resolve => setTimeout(() => requestAnimationFrame(resolve), 300)));
  const settled = await page.evaluate(readIndentAndSpacing);
  expect(settled.gap.headerToCards, 'the artist header and its first row are on screen').not.toBeNull();
  // The settled rows: every card in a row as tall as the row, the two-line row taller than the others. A card is as
  // wide as its cover is tall, so its body (height beyond the cover) is what a row's tallest title sets.
  const spread = row => Math.max(...row.bodies) - Math.min(...row.bodies);
  for (const row of settled.rows) expect(spread(row), `settled row at ${row.top}`).toBeLessThanOrEqual(0.5);
  const twoLineBody = settled.rows.find(row => row.twoLines).bodies[0];
  const oneLineBody = settled.rows.find(row => !row.twoLines).bodies[0];
  expect(twoLineBody - oneLineBody, 'the two-line title makes its row taller').toBeGreaterThan(5);
  for (const direction of ['collapse', 'expand']) {
    const recorded = await recordMotion(page, `${direction}-row-height-mid-motion.png`);
    const seen = expectSettledFrames(recorded, settled);
    expect(seen.has('headerToCards'), 'the artist header and its first row stayed on screen').toBe(true);
    for (const [index, frame] of recorded.entries()) {
      for (const row of frame.rows) {
        const where = `${direction} frame ${index}: row at ${row.top} has bodies ${row.bodies.join(', ')}`;
        // Cards side by side are equally tall, and none is shorter than a one-line row or taller than the two-line
        // row. The two-line title's row is the two-line height; any other row of cards that share it is one-line.
        // A lone card moving between a one-line and the two-line row may be between the two.
        expect(spread(row), where).toBeLessThanOrEqual(0.5);
        for (const body of row.bodies) {
          expect(body, where).toBeGreaterThanOrEqual(oneLineBody - 0.5);
          expect(body, where).toBeLessThanOrEqual(twoLineBody + 0.5);
        }
        if (row.twoLines) expect(Math.abs(row.bodies[0] - twoLineBody), where).toBeLessThanOrEqual(0.5);
        else if (row.bodies.length > 1) expect(Math.abs(row.bodies[0] - oneLineBody), where).toBeLessThanOrEqual(0.5);
      }
    }
  }
});

// Owner 2026-12-11 (Sandbox1): while the side panel folds or unfolds, the cards must not shift a pixel or two up and
// back. Every card's top edge stays where it is or moves one way, toward where the settled gallery puts it, on every
// frame from the gallery at rest before the motion to the gallery settled after it, and the last frame of the motion
// is the settled gallery.
test('collapse and expand move every card top one way toward its settled place, and the last frame of the motion is the settled gallery', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await mountShellGallery(page, {
    fallback: [['Hans Zimmer', 14, 0], ['Lisa Gerrard', 9, 0], ['Brian Eno', 9, 0]],
    titles: { 'Hans Zimmer-1': 'The Lion King (Expanded Score) Original Motion Picture Soundtrack' },
  });
  await page.evaluate(() => { document.documentElement.dataset.compactPlayerMotion = 'slow'; });
  const rest = () => page.evaluate(() => new Promise(resolve => setTimeout(() => requestAnimationFrame(resolve), 300)));
  for (const scrollTop of [0, 517]) {
    await page.locator('#albums-scroll').evaluate((scroll, top) => { scroll.scrollTop = top; }, scrollTop);
    await rest();
    for (const direction of ['collapse', 'expand']) {
      const before = await page.evaluate(readIndentAndSpacing);
      const recorded = await recordMotion(page, `${direction}-${scrollTop}-still-mid-motion.png`);
      const final = recorded[recorded.length - 1];
      const frames = [before, ...recorded];
      for (const key of Object.keys(final.tops)) {
        const tops = frames.map(frame => frame.tops[key]).filter(top => top !== undefined);
        const down = tops[tops.length - 1] >= tops[0];
        let extreme = tops[0];
        for (const [index, top] of tops.entries()) {
          const back = down ? extreme - top : top - extreme;
          expect(back, `${direction} at scroll ${scrollTop}: card ${key} moved ${back}px against its way ${down ? 'down' : 'up'} at its sample ${index} (${tops.join(', ')})`).toBeLessThanOrEqual(0.5);
          extreme = down ? Math.max(extreme, top) : Math.min(extreme, top);
        }
      }
      const last = recorded.filter(frame => frame.preview).at(-1);
      for (const [key, top] of Object.entries(last.tops)) {
        if (final.tops[key] === undefined) continue;
        expect(Math.abs(top - final.tops[key]), `${direction} at scroll ${scrollTop}: card ${key} on the last frame of the motion is at ${top}, settled at ${final.tops[key]}`).toBeLessThanOrEqual(0.5);
      }
      await rest();
    }
  }
});

// Owner 2026-12-11 (Sandbox1): "1px vertical shift is there when collapsing/expanding side panel". Found on the real
// app in a scrolled No info (covers) gallery at 125% display scale: the collapse moves the anchored cover, the top
// one on screen, up into the row above, and the panel's edge stopped before the gallery had drawn its final layout,
// so the settled gallery moved every other cover by up to 2px at once; and each motion left a growing sub-pixel
// offset on the gallery. Through two folds and unfolds: on the last frame of each motion every row's covers share
// one top, as they do after it, every cover is where the settled gallery puts it (0.5px), and the gallery carries no
// sub-pixel offset once it settles. A busy page drops frames: each motion here loses its frames from 90% of the
// panel's way to past its end, so the edge settles well before the gallery has drawn its final layout.
test.describe('at 125% display scale', () => {
  test.use({ deviceScaleFactor: 1.25 });

  test('a scrolled covers gallery whose anchored cover moves up a row ends each fold and unfold on its settled rows, with no sub-pixel offset left', async ({ page }) => {
    await page.setViewportSize({ width: 1645, height: 845 });
    await mountShellGallery(page, { mode: 'covers', cardMinWidth: 240, fallback: [['Neal Morse', 40, 0]] });
    await page.evaluate(() => { document.documentElement.dataset.compactPlayerMotion = 'slow'; });
    const rest = () => page.evaluate(() => new Promise(resolve => setTimeout(() => {
      let frames = 10;
      const tick = () => (--frames ? requestAnimationFrame(tick) : resolve());
      requestAnimationFrame(tick);
    }, 300)));
    // The second row's first cover 3px above the top of the gallery: the cover the motion keeps still.
    await page.locator('#albums-scroll').evaluate((scroll) => {
      const tops = [...new Set([...scroll.querySelectorAll('.album-card')].map(card => card.offsetTop))].sort((a, b) => a - b);
      scroll.scrollTop = tops[1] + 3;
    });
    await rest();
    const geometry = () => page.evaluate(() => ({
      scrollTop: document.getElementById('albums-scroll').scrollTop,
      translate: getComputedStyle(document.getElementById('artist-groups')).translate,
    }));
    for (const round of [1, 2]) {
      for (const direction of ['collapse', 'expand']) {
        const label = `${direction} ${round}`;
        const before = await geometry();
        await page.evaluate(() => {
          const width = () => Number.parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--compact-rail-width'));
          const from = width();
          const watch = () => {
            if (Math.abs(width() - from) < 0.9 * 256) return requestAnimationFrame(watch);
            for (const end = performance.now() + 700; performance.now() < end;);
          };
          requestAnimationFrame(watch);
        });
        const recorded = await recordMotion(page, `covers-${direction}-${round}-rows-mid-motion.png`);
        await rest();
        const settled = await page.evaluate(readIndentAndSpacing);
        const after = await geometry();
        // The case: the anchored cover changed rows, which the scroll offset made up for.
        if (label === 'collapse 1') expect(Math.abs(after.scrollTop - before.scrollTop), `${label}: the anchored cover moves rows`).toBeGreaterThan(100);
        const last = recorded.filter(frame => frame.preview).at(-1);
        const rows = new Map();
        for (const [key, top] of Object.entries(settled.tops)) {
          const row = Math.round(top);
          rows.set(row, [...(rows.get(row) || []), key]);
        }
        for (const [row, keys] of rows) {
          const lastTops = keys.map(key => last.tops[key]).filter(top => top !== undefined);
          const settledTops = keys.map(key => settled.tops[key]);
          expect(Math.max(...lastTops) - Math.min(...lastTops), `${label}: the covers of the row at ${row} on the last frame of the motion (${lastTops.join(', ')})`).toBeLessThanOrEqual(0.5);
          expect(Math.max(...settledTops) - Math.min(...settledTops), `${label}: the covers of the row at ${row} settled (${settledTops.join(', ')})`).toBeLessThanOrEqual(0.5);
          for (const key of keys) {
            if (last.tops[key] === undefined) continue;
            expect(Math.abs(last.tops[key] - settled.tops[key]), `${label}: cover ${key} on the last frame of the motion at ${last.tops[key]}, settled at ${settled.tops[key]}`).toBeLessThanOrEqual(0.5);
          }
        }
        expect(after.translate, `${label}: the gallery's offset once it settles`).toBe('none');
      }
    }
  });
});

// Owner 2026-12-12 (Sandbox1, video and console log): in a gallery scrolled far down, every card moved up 2px when
// the side panel started to fold or unfold and back down once it settled. The fold preview held the anchored card
// still from the gallery's own box, 2px away from where its cards are laid out. Here the gallery's box sits 2px
// above its cards. Through two folds and unfolds, the top card on screen, the one the motion keeps still, stays
// within 0.5px of where it was before the click on every frame, until a second after the gallery settles.
test('a gallery scrolled far down keeps its top card still from the click until a second after the fold settles', async ({ page }) => {
  await page.setViewportSize({ width: 1920, height: 911 });
  await mountShellGallery(page, { fallback: [['Hans Zimmer', 42, 0]] });
  await page.addStyleTag({ content: '#artist-groups { border-top: 2px solid transparent; }' });
  await page.evaluate(() => { document.documentElement.dataset.compactPlayerMotion = 'slow'; });
  // Far down the gallery, a row's covers 3px above its top: that row's first card is the one the motion keeps still.
  await page.locator('#albums-scroll').evaluate((scroll) => { scroll.scrollTop = scroll.scrollHeight - scroll.clientHeight - 300; });
  await page.waitForTimeout(500);
  await page.locator('#albums-scroll').evaluate((scroll) => {
    const top = card => Math.round(card.getBoundingClientRect().top - scroll.getBoundingClientRect().top + scroll.scrollTop);
    scroll.scrollTop = Math.min(...[...scroll.querySelectorAll('.album-card')].map(top).filter(value => value >= scroll.scrollTop)) + 3;
  });
  expect(await page.locator('#albums-scroll').evaluate(scroll => scroll.scrollTop)).toBeGreaterThan(1000);
  await page.waitForTimeout(500);
  // The first card of the top row on screen when the folds start; cards further along it may wrap to another row.
  // Folds in a row keep that card still (owner 2026-12-12: folding back returns the gallery to where it was), so
  // it stays the card held still through every fold, whichever card a fold leaves first in the top row.
  const key = await page.locator('#albums-scroll').evaluate((scroll) => {
    const box = card => card.getBoundingClientRect();
    return [...scroll.querySelectorAll('.album-card')].filter(card => box(card).bottom > scroll.getBoundingClientRect().top + 1)
      .sort((a, b) => box(a).top - box(b).top || box(a).left - box(b).left)[0].dataset.galleryCardKey;
  });
  for (const label of ['collapse 1', 'expand 1', 'collapse 2', 'expand 2']) {
    const tops = await page.evaluate(cardKey => new Promise((resolve) => {
      const scroll = document.getElementById('albums-scroll');
      const read = () => {
        const card = document.querySelector(`[data-gallery-card-key="${cardKey}"]`);
        return card ? Math.round((card.getBoundingClientRect().top - scroll.getBoundingClientRect().top) * 100) / 100 : null;
      };
      const samples = [read()];
      let until = Infinity;
      const tick = () => {
        samples.push(read());
        if (performance.now() < until) requestAnimationFrame(tick);
        else resolve(samples);
      };
      window.addEventListener('album-haven:artist-tree-settled', () => { until = performance.now() + 1000; }, { once: true });
      toggleArtistTreeFold();
      samples.push(read());
      requestAnimationFrame(tick);
    }), key);
    expect(tops.length, `${label}: frames recorded`).toBeGreaterThan(20);
    for (const [index, top] of tops.entries()) {
      expect(top, `${label}: the top card at frame ${index}`).not.toBeNull();
      expect(Math.abs(top - tops[0]), `${label}: the top card at frame ${index} is at ${top}, before the click at ${tops[0]}`).toBeLessThanOrEqual(0.5);
    }
  }
});

// Owner 2026-12-12 (Sandbox1, second console log): the 2px move came back on a short search result, 41 albums at
// 1920x911, scrolled to 122px from the end of the gallery. Near the end, the scroll range the fold preview draws in
// is not the settled gallery's. Through two folds and unfolds, the top card on screen stays within 0.5px of where it
// was before the click on every frame, until a second after the gallery settles.
test('a gallery scrolled near its end keeps its top card still from the click until a second after the fold settles', async ({ page }) => {
  await page.setViewportSize({ width: 1920, height: 911 });
  await mountShellGallery(page, { fallback: [['Hans Zimmer', 41, 0]] });
  await page.evaluate(() => { document.documentElement.dataset.compactPlayerMotion = 'slow'; });
  await page.locator('#albums-scroll').evaluate((scroll) => { scroll.scrollTop = scroll.scrollHeight - scroll.clientHeight - 120; });
  await page.waitForTimeout(500);
  const start = await page.locator('#albums-scroll').evaluate(scroll => ({
    scrollTop: scroll.scrollTop, maxScrollTop: scroll.scrollHeight - scroll.clientHeight, columns: virtualGrid.columns,
  }));
  expect(start.maxScrollTop - start.scrollTop, `scrolled near the end: ${JSON.stringify(start)}`).toBeLessThanOrEqual(122);
  // The first card of the top row on screen when the folds start; cards further along it may wrap to another row.
  // Folds in a row keep that card still (owner 2026-12-12: folding back returns the gallery to where it was), so
  // it stays the card held still through every fold, whichever card a fold leaves first in the top row.
  const key = await page.locator('#albums-scroll').evaluate((scroll) => {
    const box = card => card.getBoundingClientRect();
    return [...scroll.querySelectorAll('.album-card')].filter(card => box(card).bottom > scroll.getBoundingClientRect().top + 1)
      .sort((a, b) => box(a).top - box(b).top || box(a).left - box(b).left)[0].dataset.galleryCardKey;
  });
  for (const label of ['collapse 1', 'expand 1', 'collapse 2', 'expand 2']) {
    const frames = await page.evaluate(cardKey => new Promise((resolve) => {
      const scroll = document.getElementById('albums-scroll');
      const read = () => {
        const card = document.querySelector(`[data-gallery-card-key="${cardKey}"]`);
        return {
          top: card ? Math.round((card.getBoundingClientRect().top - scroll.getBoundingClientRect().top) * 100) / 100 : null,
          scrollTop: scroll.scrollTop, maxScrollTop: scroll.scrollHeight - scroll.clientHeight,
          phase: virtualGrid._scrollAnchorVisualPhase, preview: Boolean(virtualGrid._pinchPreview),
        };
      };
      const samples = [read()];
      let until = Infinity;
      const tick = () => {
        samples.push(read());
        if (performance.now() < until) requestAnimationFrame(tick);
        else resolve(samples);
      };
      window.addEventListener('album-haven:artist-tree-settled', () => { until = performance.now() + 1000; }, { once: true });
      toggleArtistTreeFold();
      samples.push(read());
      requestAnimationFrame(tick);
    }), key);
    const tops = frames.map(frame => frame.top);
    expect(tops.length, `${label}: frames recorded`).toBeGreaterThan(20);
    for (const [index, top] of tops.entries()) {
      expect(top, `${label}: the top card at frame ${index}`).not.toBeNull();
      expect(Math.abs(top - tops[0]), `${label}: the top card at frame ${index} is at ${top}, before the click at ${tops[0]}; ${JSON.stringify(frames[index])}, first ${JSON.stringify(frames[0])}`).toBeLessThanOrEqual(0.5);
    }
  }
});

// Owner 2026-12-12 (Sandbox1, console log on 2aea6f6db): the 2px move at the click and back at the settle came back.
// The anchored card measured 2px from where the preview drew it, so the preview took a scroll offset 2px past the
// settled one. A fold takes its first frame from the settled gallery instead of a measurement: here the cards
// measure 2px off while the preview lays them out, and the top card on screen still stays within 0.5px of where it
// was before the click on every frame, until a second after the gallery settles.
test('a fold starts from the settled scroll offset, whatever its cards measure from, and keeps the top card still from the click until a second after the fold settles', async ({ page }) => {
  await page.setViewportSize({ width: 1920, height: 911 });
  await mountShellGallery(page, { fallback: [['Hans Zimmer', 42, 0]] });
  // While the preview lays its cards out, before its first frame, they measure 2px below where they are drawn.
  await page.addStyleTag({ content: '#artist-groups:not([data-mobile-pinch-preview]) .album-card[style*="position: absolute"] { translate: 0 2px; }' });
  await page.evaluate(() => { document.documentElement.dataset.compactPlayerMotion = 'slow'; });
  // Far down the gallery, a row's covers 3px above its top: that row's first card is the one the motion keeps still.
  await page.locator('#albums-scroll').evaluate((scroll) => { scroll.scrollTop = scroll.scrollHeight - scroll.clientHeight - 300; });
  await page.waitForTimeout(500);
  await page.locator('#albums-scroll').evaluate((scroll) => {
    const top = card => Math.round(card.getBoundingClientRect().top - scroll.getBoundingClientRect().top + scroll.scrollTop);
    scroll.scrollTop = Math.min(...[...scroll.querySelectorAll('.album-card')].map(top).filter(value => value >= scroll.scrollTop)) + 3;
  });
  expect(await page.locator('#albums-scroll').evaluate(scroll => scroll.scrollTop)).toBeGreaterThan(1000);
  await page.waitForTimeout(500);
  // The first card of the top row on screen when the folds start; cards further along it may wrap to another row.
  // Folds in a row keep that card still (owner 2026-12-12: folding back returns the gallery to where it was), so
  // it stays the card held still through every fold, whichever card a fold leaves first in the top row.
  const key = await page.locator('#albums-scroll').evaluate((scroll) => {
    const box = card => card.getBoundingClientRect();
    return [...scroll.querySelectorAll('.album-card')].filter(card => box(card).bottom > scroll.getBoundingClientRect().top + 1)
      .sort((a, b) => box(a).top - box(b).top || box(a).left - box(b).left)[0].dataset.galleryCardKey;
  });
  for (const label of ['collapse 1', 'expand 1', 'collapse 2', 'expand 2']) {
    const tops = await page.evaluate(cardKey => new Promise((resolve) => {
      const scroll = document.getElementById('albums-scroll');
      const read = () => {
        const card = document.querySelector(`[data-gallery-card-key="${cardKey}"]`);
        return card ? Math.round((card.getBoundingClientRect().top - scroll.getBoundingClientRect().top) * 100) / 100 : null;
      };
      const samples = [read()];
      let until = Infinity;
      const tick = () => {
        samples.push(read());
        if (performance.now() < until) requestAnimationFrame(tick);
        else resolve(samples);
      };
      window.addEventListener('album-haven:artist-tree-settled', () => { until = performance.now() + 1000; }, { once: true });
      toggleArtistTreeFold();
      // Frame 1 is the click's own task; frame 2, read after the fold's first animation frame, is the first painted.
      samples.push(read());
      requestAnimationFrame(tick);
    }), key);
    expect(tops.length, `${label}: frames recorded`).toBeGreaterThan(20);
    for (const [index, top] of tops.entries()) {
      expect(top, `${label}: the top card at frame ${index}`).not.toBeNull();
      expect(Math.abs(top - tops[0]), `${label}: the top card at frame ${index} is at ${top}, before the click at ${tops[0]}`).toBeLessThanOrEqual(0.5);
    }
  }
});

// Owner 2026-12-12 (Sandbox1, 4f8287cf2, screen recording): "When I collapse/expand in a sequence on a scrolled
// down gallery I end up at the top of the gallery with time. This shoud not happen. I should stay where I am". In the
// recording each collapse/expand pair moved a 6- and 7-column Hans Zimmer gallery up a row: every fold kept the first
// card of the top row still, but in the other column count that card sits further along a row that starts earlier,
// so the next fold kept an earlier card still. Through twelve collapse/expand pairs in a row, waiting for each fold to
// settle or folding back before it does, the gallery comes back to the same top card at the same pixel each time.
async function topCardOnScreen(page) {
  return page.locator('#albums-scroll').evaluate((scroll) => {
    const box = card => card.getBoundingClientRect();
    const top = scroll.getBoundingClientRect().top;
    const card = [...scroll.querySelectorAll('.album-card')].filter(element => box(element).bottom > top + 1)
      .sort((a, b) => box(a).top - box(b).top || box(a).left - box(b).left)[0];
    return { key: card.dataset.galleryCardKey, top: Math.round((box(card).top - top) * 100) / 100, scrollTop: scroll.scrollTop };
  });
}

// Toggles the panel, toggles it back `foldBackAfterMs` later (or a moment after the first fold settles), and
// resolves a moment after the gallery settles from the second toggle.
async function foldAndUnfold(page, foldBackAfterMs) {
  await page.evaluate(foldBackAfter => new Promise((resolve) => {
    const settled = () => new Promise(done => window.addEventListener('album-haven:artist-tree-settled', done, { once: true }));
    const pause = ms => new Promise(done => setTimeout(done, ms));
    const folded = settled();
    toggleArtistTreeFold();
    (foldBackAfter === null ? folded.then(() => pause(300)) : pause(foldBackAfter)).then(() => {
      const unfolded = settled();
      toggleArtistTreeFold();
      return unfolded;
    }).then(() => pause(300)).then(resolve);
  }), foldBackAfterMs);
}

for (const [position, fromEnd] of [['far down', 2400], ['near its end', 120]]) {
  for (const [timing, foldBackAfterMs] of [['after each fold settles', null], ['before each fold settles', 200]]) {
    test(`a gallery scrolled ${position} keeps its top card at the same pixel through twelve collapse and expand pairs folded back ${timing}`, async ({ page }) => {
      test.setTimeout(90_000);
      await page.setViewportSize({ width: 1920, height: 911 });
      await mountShellGallery(page, { fallback: [['Hans Zimmer', 120, 0]] });
      await page.locator('#albums-scroll').evaluate((scroll, distance) => {
        scroll.scrollTop = scroll.scrollHeight - scroll.clientHeight - distance;
      }, fromEnd);
      await page.waitForTimeout(500);
      if (fromEnd > 300) {
        // A row's covers 3px above the top of the viewport, as in the recording.
        await page.locator('#albums-scroll').evaluate((scroll) => {
          const top = card => Math.round(card.getBoundingClientRect().top - scroll.getBoundingClientRect().top + scroll.scrollTop);
          scroll.scrollTop = Math.min(...[...scroll.querySelectorAll('.album-card')].map(top).filter(value => value >= scroll.scrollTop)) + 3;
        });
        await page.waitForTimeout(500);
      }
      const start = await topCardOnScreen(page);
      expect(start.scrollTop, `scrolled ${position}: ${JSON.stringify(start)}`).toBeGreaterThan(1000);
      const columns = await page.evaluate(() => virtualGrid.columns);
      for (let pair = 1; pair <= 12; pair += 1) {
        await foldAndUnfold(page, foldBackAfterMs);
        const now = await topCardOnScreen(page);
        expect(await page.evaluate(() => virtualGrid.columns), `pair ${pair}: the unfolded column count`).toBe(columns);
        expect(now.key, `pair ${pair}: the top card, before the first pair ${JSON.stringify(start)}, now ${JSON.stringify(now)}`).toBe(start.key);
        expect(now.top, `pair ${pair}: the top card's place, before the first pair ${JSON.stringify(start)}, now ${JSON.stringify(now)}`).toBe(start.top);
      }
    });
  }
}

// FTC-PLAYBACK-SEEK-001: every frame of the rail's motion restyled the whole page, the Artist Tree included.
test('a frame of the view rail hiding restyles no more of the page with 1400 artists in the tree than with 40', async ({ page, browser }) => {
  await page.setViewportSize({ width: 1440, height: 960 });
  await mountShellGallery(page);
  const restyledPerPass = async (artists) => {
    await page.evaluate((count) => {
      setDesktopLibraryModeRailVisible(true);
      document.getElementById('sidebar-list').innerHTML = Array.from({ length: count },
        (_, index) => `<a class="sidebar-item" href="#"><span>Artist ${index}</span><span>${index}</span></a>`).join('');
      return Promise.all(document.documentElement.getAnimations().map(animation => animation.finished));
    }, artists);
    await browser.startTracing(page, { categories: ['disabled-by-default-devtools.timeline', 'devtools.timeline'] });
    await page.evaluate(() => new Promise((resolve) => {
      window.addEventListener('album-haven:artist-tree-settled', resolve, { once: true });
      setDesktopLibraryModeRailVisibleAndRefit(false);
    }));
    const { traceEvents } = JSON.parse((await browser.stopTracing()).toString());
    const passes = traceEvents.filter(event => event.name === 'UpdateLayoutTree' && event.args?.elementCount > 0)
      .map(event => event.args.elementCount).sort((a, b) => a - b);
    expect(passes.length, 'the motion restyled the page').toBeGreaterThan(3);
    return passes[Math.floor(passes.length / 2)];
  };
  const small = await restyledPerPass(40);
  const large = await restyledPerPass(1400);
  expect(large - small, `elements restyled in a typical pass: ${small} with 40 artists, ${large} with 1400`).toBeLessThanOrEqual(20);
});
