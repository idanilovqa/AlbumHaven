const { test, expect } = require('./sdk');

// The app's own headers on the phone: the Gallery instance (Home and artist pages) and the page instance (Loose
// Tracks, collections, Settings), each shown as its page shows it.
const PAGES = {
  home: { kind: 'home', title: 'Listener', summary: '' },
  artist: { kind: 'artist', title: 'Metallica', summary: '10 albums' },
  looseTracks: { kind: 'page', menu: 'mobile-page-library-button', outlet: 'non-album', title: 'Loose Tracks', summary: '18 tracks' },
  settings: { kind: 'page', menu: 'mobile-settings-button', outlet: 'utilities', title: 'Problematic Files', summary: '' },
};

function measure(page, shownPage) {
  return page.evaluate(({ kind, menu: menuId, outlet, title: heading, summary }) => {
    const main = document.getElementById('shell-main-surface');
    // Each page starts from the shell as it was served.
    window.servedMain ??= { classes: main.className, html: main.innerHTML };
    main.className = window.servedMain.classes;
    main.innerHTML = window.servedMain.html;
    let header = main.querySelector('[data-gallery-bar-instance="gallery"]');
    if (kind === 'page') {
      header = document.getElementById('mobile-page-header');
      header.hidden = false;
      document.getElementById(menuId).hidden = false;
      document.getElementById('mobile-page-title').textContent = heading;
      document.getElementById('mobile-page-summary').textContent = summary;
      const outletElement = document.getElementById('mobile-page-outlet');
      outletElement.hidden = false;
      outletElement.dataset.mobilePageKind = outlet;
      main.classList.add('has-mobile-page');
    } else {
      header.querySelector('[data-gallery-context-name]').textContent = heading;
      header.querySelector('[data-gallery-context-summary]').textContent = summary;
      if (kind === 'home') {
        const home = document.getElementById('mobile-home');
        home.hidden = false;
        home.prepend(header);
        main.classList.add('has-mobile-home');
      }
    }
    const shown = (el) => Boolean(el && !el.hidden && el.getClientRects().length && getComputedStyle(el).display !== 'none');
    const box = (el) => { const r = el.getBoundingClientRect(); return { x: r.x, y: r.y, width: r.width, height: r.height }; };
    const menu = [...header.querySelectorAll('#mobile-library-button, #mobile-page-library-button, #mobile-settings-button')].find(shown);
    const title = header.querySelector('#mobile-page-title, [data-gallery-context-name]');
    const range = document.createRange();
    range.selectNodeContents(title);
    return { menu: box(menu), menuIcon: box(menu.querySelector('svg')), textX: range.getBoundingClientRect().x };
  }, shownPage);
}

for (const width of [360, 390, 412]) {
  test(`phone GalleryBar keeps the hamburger and the main text in the same place on every page at ${width}px`, async ({ mount }) => {
    const { page } = await mount('GalleryBar', {
      fixture: 'NavigationTree/shell', viewport: { width, height: 700 },
      backend: b => b.get('/api/account/appearance/selection-accent').json({}),
    });
    const measured = {};
    for (const [name, shownPage] of Object.entries(PAGES)) measured[name] = await measure(page, shownPage);
    const reference = measured.artist;
    for (const [name, slots] of Object.entries(measured)) {
      expect(slots.menu, `${name} hamburger`).toEqual(reference.menu);
      expect(slots.menuIcon, `${name} hamburger icon`).toEqual(reference.menuIcon);
      expect(slots.textX, `${name} main text start`).toBe(reference.textX);
    }
  });
}
