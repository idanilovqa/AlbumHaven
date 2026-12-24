const { test, expect } = require('./sdk');

// ARTIST-HEADER-LABELS: on every width the artist header's labels (country and genre pills, and the album count)
// end before the header's action buttons; none runs underneath or past them and none is cut. One GalleryBar
// component renders the header on desktop and on the phone; on the phone the genre line sits beneath the name line.
const ARTISTS = {
  'long labels': {
    artist: 'Godspeed You! Black Emperor and the Extraordinarily Long Orchestra', albumCount: 112,
    artist_musicbrainz: { country: 'BA', genres: ['progressive electronic dance music', 'neoclassical dark wave', 'experimental post-industrial'] },
  },
  'many labels': {
    artist: 'Mastodon', albumCount: 9,
    artist_musicbrainz: { country: 'US', genres: ['progressive metal', 'sludge metal', 'stoner metal', 'heavy metal', 'hard rock',
      'alternative metal', 'post-metal', 'psychedelic rock', 'math rock', 'doom metal', 'groove metal', 'art rock'] },
  },
};
const VIEWPORTS = { desktop: [1440, 1000], phone: [375, 320] };

// The library page's own shell, its header filled as an artist page fills it.
async function header(mount, { width, artist }) {
  const { page, unmount } = await mount('GalleryBar', {
    fixture: 'NavigationTree/shell', modules: ['js/runtime/gallery-main-interactions.js'], viewport: { width, height: 800 }, backend: b => b.get('/api/account/appearance/selection-accent').json({}),
  });
  const seen = await page.evaluate(async (context) => {
    const frames = () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    state.view.selected_artist = context.artist;
    const bar = document.querySelector('[data-gallery-bar-instance="gallery"]');
    renderGalleryMainContext(bar, { kind: 'artist', ...context });
    // An artist page offers its family.
    bar.querySelector('[data-gallery-bar-action="artist-family"]').hidden = false;
    await frames();
    const shown = (node) => Boolean(node && !node.closest('[hidden]') && node.getClientRects().length
      && getComputedStyle(node).display !== 'none' && node.getBoundingClientRect().width > 0);
    const box = (node) => {
      const { left, right, top, bottom } = node.getBoundingClientRect();
      return { left, right, top, bottom };
    };
    const actions = bar.querySelector('.gallery-bar__actions');
    const buttons = [...actions.children].filter(shown).map(box);
    // Labels are every visible pill and the album count, wherever the component placed them.
    // A label is cut when it overflows itself or any clipping ancestor inside the header.
    const clipped = (node) => {
      const { left, right } = node.getBoundingClientRect();
      for (let parent = node.parentElement; parent && parent !== bar; parent = parent.parentElement) {
        if (getComputedStyle(parent).overflowX === 'visible' || getComputedStyle(parent).display === 'contents') continue;
        const edge = parent.getBoundingClientRect();
        if (right > edge.right + 0.5 || left < edge.left - 0.5) return true;
      }
      return node.scrollWidth > node.clientWidth + 1;
    };
    const labels = [...bar.querySelectorAll('.ui-metadata-pill, .gallery-bar__summary-count')].filter(shown).map((node) => {
      return {
        text: node.textContent.trim(), ...box(node),
        cut: clipped(node),
        line: node.closest('[data-gallery-context-mobile-summary], .gallery-bar__summary') ? 'second' : 'first',
      };
    });
    const name = bar.querySelector('[data-gallery-context-name]');
    return {
      labels,
      buttons,
      actionsLeft: Math.min(...buttons.map((item) => item.left)),
      name: box(name),
      ownerCount: bar.querySelectorAll('[data-gallery-context-mobile-summary]').length,
    };
  }, ARTISTS[artist]);
  await unmount();
  return seen;
}

for (const [profile, widths] of Object.entries(VIEWPORTS)) {
  for (const width of widths) {
    for (const artist of Object.keys(ARTISTS)) {
      test(`${profile} ${width}px: artist header ${artist} end before the buttons and are never cut`, async ({ mount }) => {
        const seen = await header(mount, { width, artist });
        expect(seen.buttons.length, 'the header actions are shown').toBeGreaterThanOrEqual(3);
        expect(seen.labels.map((label) => label.text), 'the album count is shown').toContain(`${ARTISTS[artist].albumCount} albums`);
        expect(seen.labels.some((label) => label.text !== `${ARTISTS[artist].albumCount} albums`), 'labels are shown').toBe(true);
        for (const label of seen.labels) {
          const beside = seen.buttons.some((button) => label.top < button.bottom && label.bottom > button.top);
          if (beside) expect(label.right, `"${label.text}" ends before the buttons`).toBeLessThanOrEqual(seen.actionsLeft + 0.5);
          expect(label.cut, `"${label.text}" is not cut`).toBe(false);
          for (const button of seen.buttons) {
            const overlaps = label.left < button.right && label.right > button.left && label.top < button.bottom && label.bottom > button.top;
            expect(overlaps, `"${label.text}" never runs underneath a button`).toBe(false);
          }
        }
        if (profile === 'phone') {
          for (const label of seen.labels.filter((item) => item.line === 'second')) {
            expect(label.top, `"${label.text}" sits beneath the name line`).toBeGreaterThanOrEqual(seen.name.bottom - 4);
          }
        }
        expect(seen.ownerCount, 'one GalleryBar component owns the phone line').toBe(1);
      });
    }
  }
}
