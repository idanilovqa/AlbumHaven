// The phone header's title and the line under it stand in one place on every screen: Album Details' place. The screens
// are read from the app's own lists, so a screen added there without a case here fails, as does one whose text moves.
const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const { expandTemplate } = require('./templateSource.js');

const root = path.resolve(__dirname, '../../music_app');
const read = (file) => fs.readFileSync(path.join(root, file), 'utf8');
const runtime = (file) => read(`static/js/runtime/${file}`);
// The stylesheets a template links, in its order, following its includes.
const stylesheets = (template) => [...expandTemplate(template).matchAll(/<link rel="stylesheet" href="[^"]*?(css\/[\w./-]+\.css)/g)].map((link) => link[1]);

// Every stylesheet link of a template however it is written, so one the pattern above does not read fails.
const linkedStylesheets = (template) => {
  const source = expandTemplate(template);
  expect(source, `${template}: an include that was not followed`).not.toMatch(/\{%-?\s*(include|extends)\b/);
  return source.match(/<link\b[^>]*\bstylesheet\b/g).length;
};

const BUTTON = 'button ui-button ui-button--icon ui-button--medium action-button action-button--bare';
const button = (id, extra = '') => `<button type="button" class="${BUTTON} ${extra}" id="${id}" aria-label="${id}"><span class="ui-button__content action-button__content"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 6h16M4 12h16M4 18h16"/></svg></span></button>`;
const LONG = 'The Improbable Orchestra of the Seventeen Quiet Harbours and Their Friends';

// The markup of partials/gallery-bar.html: the gallery's bar, and the page bar every phone page shares.
const galleryBar = ({ kind = '', state = '', title, summary = '', mobileSummary = '', info = false, edit = '', extra = '', attributes = '', lead = 'mobile-library-button' }) => `
  <header class="gallery-bar ${state}" ${attributes} data-gallery-bar data-gallery-bar-instance="gallery" data-gallery-bar-layout="mobile-primary"${kind ? ` data-gallery-context-kind="${kind}"` : ''}>
    ${button(lead, 'mobile-bar-action')}
    <div class="gallery-bar__context"><div class="gallery-bar__title"><span data-gallery-context-name data-title>${title}</span>${info ? '<button class="gallery-info-button" type="button">i</button>' : ''}${edit}</div>
      <span class="gallery-bar__summary" data-gallery-context-summary>${summary}</span>${mobileSummary ? `<span class="gallery-bar__artist-mobile-summary" data-gallery-context-mobile-summary>${mobileSummary}</span>` : ''}</div>
    <div class="gallery-bar__actions"${kind === 'home' ? ' hidden' : ''}>${button('family', 'gallery-action-button')}${button('types', 'gallery-action-button')}</div>${extra}
  </header>`;
const gallery = (bar, classes = '') => `<main id="shell-main-surface" class="shell-main-surface ${classes}">${bar}<div id="albums-scroll" class="albums-scroll"></div></main>`;
const pageBar = ({ menu = '', back = false, cover = false, art = '', title, summary = '', settings = false, attributes = '' }) => `
  <header id="mobile-page-header" class="gallery-bar mobile-page-header" ${attributes} data-gallery-bar data-gallery-bar-instance="page" data-gallery-bar-layout="mobile-primary">
    ${menu ? button(menu, 'mobile-bar-action') : ''}${back ? button('mobile-back-button', 'mobile-bar-action page-gallery-bar__back') : ''}${art}
    ${cover ? '<img class="mobile-page-cover" id="mobile-page-cover" alt="">' : ''}
    <div class="gallery-bar__context"><h1 class="gallery-bar__title" id="mobile-page-title" data-title>${title}</h1><p class="gallery-bar__summary" id="mobile-page-summary">${summary}</p></div>
    <div class="gallery-bar__actions" id="mobile-settings-actions"${settings ? '' : ' hidden'}><div class="ui-dropdown-control ui-dropdown-control--small mobile-settings-section-control"><input id="mobile-settings-section-button" type="text" value="Sections" readonly role="combobox"></div></div>
  </header>`;
const mobilePage = (kind, bar) => `<main id="shell-main-surface" class="shell-main-surface has-mobile-page">${pageBar(bar)}<div id="mobile-page-outlet" class="mobile-page-outlet" data-mobile-page-kind="${kind}"></div></main>`;
const settingsBar = (title, summary, back, actions = '') => `<div class="settings-outlet shell-main-surface">
  <header class="gallery-bar page-gallery-bar" data-gallery-bar data-gallery-bar-instance="page" data-gallery-bar-layout="mobile-primary">
    <button type="button" class="${BUTTON} mobile-bar-action" data-settings-nav-toggle="1" aria-label="Account navigation"></button>
    <a class="action-button action-button--bare page-gallery-bar__back ${back}" href="/" aria-label="Back"></a>
    <div class="gallery-bar__context"><h1 class="gallery-bar__title" data-title>${title}</h1>${summary ? `<p class="gallery-bar__summary">${summary}</p>` : ''}</div>
    <div class="gallery-bar__actions">${actions}</div>
  </header></div>`;

// As the app draws it for someone who may review MusicBrainz corrections.
const SERIES_EDIT = require('../../music_app/static/js/button-component.js').renderActionButton({
  icon: 'edit', size: 'small', presentation: 'bare', className: 'series-kind-edit', ariaLabel: 'Change the type', attributes: { 'data-series-kind-edit': 'fixture' },
});
const ALBUM = { back: true, title: 'Gypsum Evenings', summary: 'Gypsum Quay · 2004 · 48:12' };
const ART = '<span class="custom-collection-header-art" id="mobile-page-collection-artwork"><div class="album-artbox"></div></span>';
const LOOP_ART = '<div id="mobile-loop-page-cover" class="utility-detail-cover utility-loop-sticky-cover mobile-loop-page-cover"><div class="album-artbox"></div></div>';
const LABELS = '<span>10 albums</span><span class="gallery-bar__artist-genres"><span class="gallery-bar__artist-genre">Slow Rock</span></span>';
// The tabs whose header has the section picker; the app hides it on the others.
const SECTION_PICKER_TABS = [...runtime('mobile-navigation.js').match(/function mobileUtilitySubsectionAttribute[\s\S]*?\(\{([^}]*)\}\)/)[1].matchAll(/([\w-]+)'?: '/g)].map((tab) => tab[1]);
const UTILITIES = [...runtime('mobile-navigation.js').match(/MOBILE_UTILITY_SECTIONS = Object\.freeze\(\{([\s\S]*?)\}\);/)[1].matchAll(/^ {2}'?([\w-]+)'?: \{ label: '([^']+)'/gm)];

// Every screen: the controls and the art before its title, and `taller` where it has a further row under the two lines.
const REFERENCE = 'album';
const SCREENS = {
  album: { lead: 1, html: mobilePage('album', ALBUM) },
  'album, scrolled past its cover': { lead: 1, art: 52, html: mobilePage('album', { ...ALBUM, cover: true }) },
  'album, Compact and Centered pinned bar': { lead: 1, art: 52, html: mobilePage('album', { ...ALBUM, cover: true, attributes: 'data-inline-album-layout="true" data-album-identity-in-body="false"' }) },
  'album, long title': { lead: 1, html: mobilePage('album', { ...ALBUM, title: LONG, summary: `${LONG} · 2004` }) },
  'album of an artist with a romanized name': { lead: 1, html: mobilePage('album', { ...ALBUM, summary: `${ALBUM.summary}<span class="mobile-page-romanized">(Gipsovyy Prichal)</span>` }) },
  'artist with a romanized name': { lead: 1, html: gallery(galleryBar({ kind: 'artist', title: 'Gypsum Quay', info: true, summary: '10 albums', mobileSummary: LABELS }).replace('</span><button class="gallery-info-button"', '</span><span class="gallery-artist-romanized" data-gallery-context-romanized>Gipsovyy Prichal</span><button class="gallery-info-button"')) },
  series: { lead: 1, series: true, html: gallery(galleryBar({ kind: 'series', title: 'Gypsum Tales', info: true, summary: 'Series · 5 albums' })) },
  'series with its edit icon': { lead: 1, series: true, html: gallery(galleryBar({ kind: 'series', title: 'Gypsum Tales', info: true, edit: SERIES_EDIT, summary: '5 albums' })) },
  'series, long name, with its edit icon': { lead: 1, taller: true, html: gallery(galleryBar({ kind: 'series', state: 'is-controls-below', title: LONG, info: true, edit: SERIES_EDIT, summary: '5 albums' })) },
  'series, long name': { lead: 1, taller: true, html: gallery(galleryBar({ kind: 'series', state: 'is-controls-below', title: LONG, info: true, summary: 'Series · 5 albums' })) },
  'artist without Artist Info': { lead: 1, html: gallery(galleryBar({ kind: 'artist', title: 'Gypsum Quay', summary: '10 albums', mobileSummary: LABELS })) },
  'artist, long name, without Artist Info': { lead: 1, taller: true, html: gallery(galleryBar({ kind: 'artist', state: 'is-controls-below', title: LONG, summary: '10 albums', mobileSummary: LABELS })) },
  artist: { lead: 1, kind: 'artist', html: gallery(galleryBar({ kind: 'artist', title: 'Gypsum Quay', info: true, summary: '10 albums', mobileSummary: '<span>10 albums</span>' })) },
  'artist with labels': { lead: 1, html: gallery(galleryBar({ kind: 'artist', title: 'Gypsum Quay', info: true, summary: '10 albums', mobileSummary: LABELS })) },
  'artist, long name': { lead: 1, taller: true, html: gallery(galleryBar({ kind: 'artist', state: 'is-controls-below', title: LONG, info: true, summary: '10 albums', mobileSummary: LABELS })) },
  'artist page, before it scrolls': { lead: 1, kind: 'single-artist', html: gallery(galleryBar({ kind: 'single-artist', title: 'Gypsum Quay', info: true, summary: LABELS, mobileSummary: LABELS })) },
  'artist page, long name, before it scrolls': { lead: 1, taller: true, html: gallery(galleryBar({ kind: 'single-artist', state: 'is-controls-below', title: LONG, info: true, summary: LABELS, mobileSummary: LABELS })) },
  family: { lead: 1, kind: 'family', html: gallery(galleryBar({ kind: 'family', title: 'Gypsum Quay family', summary: '6 artists · 68 albums' })) },
  'family, long name': { lead: 1, taller: true, wraps: true, html: gallery(galleryBar({ kind: 'family', state: 'is-name-wrapping', title: `${LONG} family`, summary: '6 artists · 68 albums' })) },
  'all artists and search results': { lead: 1, kind: 'gallery', html: gallery(galleryBar({ kind: 'gallery', title: 'Gallery', summary: '210 artists · 1400 albums' })) },
  'search without results': { lead: 1, html: gallery(galleryBar({ kind: 'gallery', title: 'Gallery', summary: '0 artists · 0 albums' })) },
  'gallery the server cannot be reached for': { lead: 1, html: gallery(galleryBar({ kind: 'gallery', title: 'Gallery' }).replace('data-gallery-context-summary>', 'data-gallery-context-summary hidden>')) },
  'gallery as the server first draws it': { lead: 1, html: gallery(galleryBar({ title: 'Gallery', summary: '210 artists · 1400 albums' })) },
  'gallery kept over the loader': { lead: 1, html: gallery(galleryBar({ kind: 'gallery', title: 'Gallery', summary: '210 artists · 1400 albums', attributes: 'data-kept-over-library-loader' }), 'has-library-loader') },
  Home: { lead: 1, taller: true, html: `<main id="shell-main-surface" class="shell-main-surface has-mobile-home"><section id="mobile-home" class="mobile-home">${galleryBar({ kind: 'home', title: 'Listener', extra: '<div class="gallery-bar__home-tabs"><div class="in-page-tabs" id="mobile-home-tabs"><button>Recent</button></div></div>' })}</section></main>` },
  'Library State': { lead: 1, html: `<main id="shell-main-surface" class="shell-main-surface has-library-loader"><section class="gallery-bar page-gallery-bar gallery-bar--scan" id="library-status-gallery-bar" data-gallery-bar data-gallery-bar-instance="library-status" data-gallery-bar-layout="mobile-primary">
    <button type="button" class="action-button action-button--bare gallery-action-button library-loader-back-button page-gallery-bar__back" id="library-loader-back-button"></button>
    <div class="gallery-bar__context"><div class="gallery-bar__title"><span data-title>Library State</span></div><span class="gallery-bar__summary" id="library-scan-gallery-summary">Preparing status...</span></div>
    <div class="gallery-bar__actions library-loader-actions" id="library-loader-actions"><button class="button ui-button ui-button--secondary ui-button--medium">Browse</button></div></section></main>` },
  'Discovery Center': { lead: 0, html: `<main id="shell-main-surface" class="shell-main-surface"><section class="discovery-center-page"><header class="gallery-bar page-gallery-bar" data-gallery-bar data-gallery-bar-instance="page" data-gallery-bar-layout="mobile-primary"><div class="gallery-bar__context"><h1 class="gallery-bar__title" data-title>Discovery Center</h1></div><div class="gallery-bar__actions"></div></header></section></main>` },
  'Loose Tracks from the side bar': { lead: 1, page: 'non-album', html: mobilePage('non-album', { menu: 'mobile-page-library-button', title: 'Loose Tracks', summary: '18 tracks' }) },
  'Loose Tracks of an artist': { lead: 1, html: mobilePage('non-album', { back: true, title: 'Loose Tracks', summary: 'Gypsum Quay' }) },
  'collection or playlist': { lead: 1, art: true, html: mobilePage('non-album', { menu: 'mobile-page-library-button', art: ART, title: 'Evening List', summary: '18 tracks' }) },
  'collection or playlist, scrolled past its cover': { lead: 1, art: 52, html: mobilePage('non-album', { menu: 'mobile-page-library-button', cover: true, title: 'Evening List', summary: '18 tracks' }) },
  'Cover Art Look Up': { lead: 1, page: 'cover-lookup', html: mobilePage('cover-lookup', { back: true, title: 'Cover Art Look Up', summary: 'Gypsum Evenings · Gypsum Quay' }) },
  ...Object.fromEntries(UTILITIES.map(([, tab, label]) => [`Settings, ${tab}`, { lead: 2, page: 'utilities', html: mobilePage('utilities', { menu: 'mobile-settings-button', back: true, title: label, summary: tab === 'android' ? '' : '18 entries', settings: SECTION_PICKER_TABS.includes(tab) }) }])),
  'Settings, one song in Loops': { lead: 1, art: true, html: mobilePage('utilities', { back: true, art: LOOP_ART, title: 'Quartz Song', summary: 'Gypsum Quay · Gypsum Evenings · 2004 · 3 saved loops', attributes: 'data-loop-song="true"' }) },
  'Password page': { lead: 2, template: 'account.html', html: settingsBar('Password', 'listener', 'page-gallery-bar__back--narrow-only') },
  'Users page': { lead: 2, template: 'admin-members.html', html: settingsBar('Users &amp; access', 'Library', '', '<button class="button ui-button ui-button--primary ui-button--medium">Add user</button>') },
  'user page': { lead: 2, template: 'admin-account-detail.html', html: settingsBar('Add user', '', '') },
  'Server page': { lead: 2, template: 'admin-server.html', html: settingsBar('Server', 'Settings that apply to everyone', 'page-gallery-bar__back--narrow-only') },
};
SCREENS.album.page = 'album';

// Where the text is drawn. The baseline is an empty inline-block's bottom edge beside the title's first letter.
const readHeader = () => {
  const title = [...document.querySelectorAll('[data-title]')].find((element) => element.getClientRects().length);
  const header = title.closest('[data-gallery-bar]');
  const shown = (element) => element.getClientRects().length > 0 && element.textContent.trim();
  const summary = [...header.querySelectorAll('.gallery-bar__summary, .gallery-bar__artist-mobile-summary')].find(shown);
  const run = (element) => {
    const text = document.createTreeWalker(element, NodeFilter.SHOW_TEXT).nextNode();
    const range = document.createRange(); range.setStart(text, 0); range.setEnd(text, 1);
    const letter = range.getClientRects()[0];
    const mark = document.createElement('span'); mark.style.cssText = 'display:inline-block;width:0;height:0';
    const style = getComputedStyle(text.parentElement);
    // Kept with the text in one box, also where the line is a flex row.
    const line = document.createElement('span'); text.before(line); line.append(mark, text);
    const baseline = mark.getBoundingClientRect().bottom; line.replaceWith(text);
    const round = (value) => Math.round(value * 100) / 100;
    return { top: round(letter.top), bottom: round(letter.bottom), baseline: round(baseline), left: round(letter.left), font: style.fontSize, weight: style.fontWeight, line: style.lineHeight };
  };
  return { title: run(title), summary: summary ? run(summary) : null, bottom: Math.round(header.getBoundingClientRect().bottom * 100) / 100 };
};

async function open(page, template) {
  await page.setContent(`<!doctype html><html data-client-profile="mobile"><body class="${template === 'index.html' ? '' : 'settings-page'}"><div class="${template === 'index.html' ? 'shell-layout' : 'settings-host settings-shell'}"><header class="app-bar"></header><div id="host" style="display:contents"></div></div></body></html>`);
  // One style element per link, so the cascade is the page's own.
  for (const file of stylesheets(template)) await page.addStyleTag({ content: read(`static/${file}`) });
  const loaded = await page.evaluate(() => [...document.styleSheets].filter((sheet) => sheet.cssRules.length).length);
  expect(loaded, `every stylesheet ${template} links`).toBe(linkedStylesheets(template));
}

for (const width of [360, 390, 412]) {
  for (const [name, title] of [['a short name', 'Gypsum Quay'], ['a name too long for its line', LONG]]) {
    for (const info of [true, false]) {
      test(`the text stays while an album opens from an artist with ${name}${info ? '' : ', without Artist Info,'} and while going back at ${width}px`, async ({ page }) => {
        await page.setViewportSize({ width, height: 844 });
        await open(page, 'index.html');
        const artist = galleryBar({ kind: 'artist', state: title === LONG ? 'is-controls-below' : '', title, info, summary: '10 albums', mobileSummary: LABELS });
        const album = pageBar(ALBUM).replace('<header ', '<header hidden ');
        const places = await page.evaluate(async ({ html, source }) => {
          const readFrame = new Function(`return (${source})()`);
          document.getElementById('host').innerHTML = html;
          const main = document.getElementById('shell-main-surface');
          const header = document.getElementById('mobile-page-header');
          const seen = [];
          for (const opened of [false, true, false]) {
            // As mobile-navigation.js shows and leaves an album.
            main.classList.toggle('has-mobile-page', opened); header.hidden = !opened;
            for (let frame = 0; frame < 16; frame += 1) {
              const { title: line, summary } = readFrame();
              seen.push(JSON.stringify({ opened: header.getClientRects().length > 0, title: line, summary }));
              await new Promise((resolve) => requestAnimationFrame(resolve));
            }
          }
          return [...new Set(seen)].map((place) => JSON.parse(place));
        }, { html: `<main id="shell-main-surface" class="shell-main-surface">${artist}${album}<div id="albums-scroll" class="albums-scroll"></div></main>`, source: readHeader.toString() });
        // One place on the artist page and one on the album: the same.
        expect(places.map((place) => place.opened)).toEqual([false, true]);
        expect(places[0]).toEqual({ ...places[1], opened: false });
      });
    }
  }
}

test('every screen with a phone header has a case here', () => {
  const pageKinds = [...runtime('mobile-navigation.js').match(/MOBILE_PAGE_KINDS = Object\.freeze\(\{([^}]*)\}/)[1].matchAll(/'?([\w-]+)'?: '/g)].map((kind) => kind[1]);
  const cases = Object.values(SCREENS);
  expect(new Set(cases.map((screen) => screen.page).filter(Boolean))).toEqual(new Set(pageKinds));
  const galleryKinds = [...runtime('gallery-main-state.js').matchAll(/[?:] \{ kind: '([\w-]+)'/g)].map((kind) => kind[1]);
  expect(new Set(cases.map((screen) => screen.kind).filter(Boolean))).toEqual(new Set(galleryKinds));
  expect(runtime('gallery-main-interactions.js'), 'the kinds the bar itself adds').toContain("galleryContextKind = mobileHome ? 'home' : (seriesHeader ? 'series' : context.kind);");
  expect(stylesheets('index.html'), 'also those of an included partial').toEqual(expect.arrayContaining(['css/appearance-backgrounds.css', 'css/mobile-layout.css']));
  expect(UTILITIES.length, 'the Settings sections').toBeGreaterThan(5);
  const templates = fs.readdirSync(path.join(root, 'templates')).filter((file) => file.endsWith('.html') && /\{(\{|% call) page_gallery_bar\(/.test(read(`templates/${file}`)));
  expect(cases.map((screen) => screen.template).filter(Boolean).sort()).toEqual(templates.sort());
  // The library page's own bars: Discovery Center, the page bar and the gallery's. A script draws Library State's.
  expect(read('templates/index.html').match(/gallery_bar\(/g)).toHaveLength(3);
  const drawnByScript = fs.readdirSync(path.join(root, 'static/js/runtime')).filter((file) => runtime(file).includes('data-gallery-bar-layout="mobile-primary"'));
  expect(drawnByScript).toEqual(['core-state-and-helpers.js']);
});

for (const width of [360, 390, 412, 768]) {
  test(`the title and the line under it stand where Album Details has them on every screen at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    const table = {};
    for (const template of ['index.html', ...new Set(Object.values(SCREENS).map((screen) => screen.template).filter(Boolean))]) {
      await open(page, template);
      const screens = Object.entries(SCREENS).filter(([, screen]) => (screen.template || 'index.html') === template);
      Object.assign(table, await page.evaluate(({ list, source }) => {
        const readShown = new Function(`return (${source})()`);
        const host = document.getElementById('host');
        return Object.fromEntries(list.map(([name, html]) => { host.innerHTML = html; return [name, readShown()]; }));
      }, { list: screens.map(([name, screen]) => [name, screen.html]), source: readHeader.toString() }));
    }
    if (process.env.PHONE_TITLE_TABLE) fs.writeFileSync(`${process.env.PHONE_TITLE_TABLE}-${width}.json`, JSON.stringify(table));
    const reference = table[REFERENCE];
    // Every screen is held to this one below, so the room between the two lines is every header's.
    expect(reference.summary.top - reference.title.bottom, 'the second line\'s letters start at or below the end of the title\'s').toBeGreaterThanOrEqual(0);
    const moved = {};
    for (const [name, screen] of Object.entries(SCREENS)) {
      const { title, summary, bottom } = table[name];
      // 46px for each button before the title, 48px for a page's own art and 52px for the small cover that comes in
      // on scrolling; Album Details has one button.
      const left = reference.title.left + 46 * (screen.lead - 1) + (screen.art === true ? 48 : screen.art || 0);
      const expected = { title: { ...reference.title, left }, summary: summary && { ...reference.summary, left }, bottom: reference.bottom };
      if (screen.taller) expected.bottom = bottom;
      if (screen.wraps) expected.summary = summary;
      try { expect({ title, summary, bottom }).toEqual(expected); } catch { moved[name] = { title, summary, bottom, expected }; }
      if (screen.taller) expect(bottom, name).toBeGreaterThan(reference.bottom);
    }
    expect(moved).toEqual({});
  });
}

for (const width of [360, 390, 412]) {
  test(`the small cover of a scrolled page is as tall as the two lines, and the second line ends level with it at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    await open(page, 'index.html');
    const read = (html) => page.evaluate((markup) => {
      document.getElementById('host').innerHTML = markup;
      const box = (selector) => { const own = document.querySelector(selector)?.getBoundingClientRect(); return own ? { top: own.top, bottom: own.bottom, height: own.height } : null; };
      return { header: box('#mobile-page-header'), title: box('#mobile-page-header .gallery-bar__title'), line: box('#mobile-page-header .gallery-bar__summary'), cover: box('#mobile-page-cover') };
    }, html);
    const plain = await read(SCREENS.album.html);
    for (const name of ['album, scrolled past its cover', 'collection or playlist, scrolled past its cover']) {
      const scrolled = await read(SCREENS[name].html);
      expect(scrolled.cover.top, `${name}: the cover starts with the title line`).toBe(scrolled.title.top);
      expect(scrolled.cover.bottom, `${name}: the second line ends level with the cover`).toBe(scrolled.line.bottom);
      expect({ header: scrolled.header, title: scrolled.title, line: scrolled.line }, `${name}: nothing moves when the cover comes in`).toEqual({ header: plain.header, title: plain.title, line: plain.line });
    }
  });
}

test('the menu icon and the arrow stand level with the title on every screen', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await open(page, 'index.html');
  // Library State draws its button without an icon here.
  const screens = Object.entries(SCREENS).filter(([name, screen]) => !screen.template && screen.lead && name !== 'Library State').map(([name, screen]) => [name, screen.html]);
  const off = await page.evaluate((list) => {
    const host = document.getElementById('host');
    const middles = {};
    for (const [name, html] of list) {
      host.innerHTML = html;
      const title = [...document.querySelectorAll('[data-title]')].find((element) => element.getClientRects().length);
      const text = document.createTreeWalker(title, NodeFilter.SHOW_TEXT).nextNode();
      const box = text.parentElement;
      const mark = document.createElement('span'); mark.style.cssText = 'display:inline-block;width:0;height:1ex';
      const line = document.createElement('span'); text.before(line); line.append(mark, text);
      const letters = mark.getBoundingClientRect();
      const middle = letters.top + letters.height / 2;
      line.replaceWith(text);
      const icons = [...box.closest('[data-gallery-bar]').querySelectorAll(':scope > :is(.mobile-bar-action, .page-gallery-bar__back) svg')].filter((icon) => icon.getClientRects().length);
      const far = icons.map((icon) => icon.getBoundingClientRect()).map((icon) => icon.top + icon.height / 2 - middle).filter((distance) => Math.abs(distance) > 1);
      if (!icons.length || far.length) middles[name] = far;
    }
    return middles;
  }, screens);
  expect(off).toEqual({});
});

test('the text never moves in any frame while the screens change, forth and back', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await open(page, 'index.html');
  const screens = Object.entries(SCREENS).filter(([, screen]) => !screen.template).map(([name, screen]) => [name, screen.html]);
  const seen = await page.evaluate(async ({ screens: list, source }) => {
    const readFrame = new Function(`return (${source})()`);
    const host = document.getElementById('host');
    const places = {};
    for (const [name, html] of [...list, ...[...list].reverse()]) {
      host.innerHTML = html;
      for (let frame = 0; frame < 16; frame += 1) {
        const { title } = readFrame();
        (places[`${title.top}|${title.baseline}`] ||= new Set()).add(name);
        await new Promise((resolve) => requestAnimationFrame(resolve));
      }
    }
    return Object.fromEntries(Object.entries(places).map(([place, names]) => [place, [...names]]));
  }, { screens, source: readHeader.toString() });
  expect(Object.keys(seen), JSON.stringify(seen)).toHaveLength(1);
});
