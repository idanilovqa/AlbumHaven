// One search as the page itself times it: from Enter in the search field to the first frame in which the searched
// artist's gallery is on screen. The test's own work (its reads, its scrolling, its memory samples) is not in it.
import { readVisibleGalleryCoverReadiness } from '../actions/galleryActions.js';

// Runs in the page. Between Enter and the app's applied view a frame costs two reads of the app's state; only then
// is the gallery itself read. A clock the test runs over the same search holds those reads, so they are counted and
// timed (galleryReads, galleryReadMs).
export function armSearchShownGalleryClock({ searchInputSelector, gallerySelectors }, galleryShown) {
  const clock = { submittedAt: null, shownAt: null, galleryReads: 0, galleryReadMs: 0, stopped: false };
  const applied = () => typeof state !== 'undefined' && !state.ui?.pendingViewTransition
    && String(state.view?.query || '').trim() === gallerySelectors.shownQuery
    && String(state.view?.selected_artist || '').trim() === gallerySelectors.shownArtist;
  const look = () => {
    if (clock.stopped) return;
    if (applied()) {
      clock.galleryReads += 1;
      const readAt = performance.now();
      const shown = galleryShown(gallerySelectors);
      const now = performance.now();
      clock.galleryReadMs += now - readAt;
      if (shown) {
        clock.shownAt = now;
        return;
      }
    }
    requestAnimationFrame(look);
  };
  const submitted = (event) => {
    if (event.key !== 'Enter' || !event.target?.matches?.(searchInputSelector)) return;
    removeEventListener('keydown', submitted, true);
    clock.submittedAt = event.timeStamp;
    requestAnimationFrame(look);
  };
  addEventListener('keydown', submitted, true);
  window.albumHavenSearchShownClock = {
    finish() {
      clock.stopped = true;
      removeEventListener('keydown', submitted, true);
      const { submittedAt, shownAt, galleryReads, galleryReadMs } = clock;
      return { submittedAt, shownAt, galleryReads, galleryReadMs };
    },
  };
}

// Arm it before the search. `finish` gives the time in ms and what its reads took, and throws when the page
// never saw Enter or the gallery.
export async function startSearchShownGalleryClock(page, { artist, query, galleryPage, searchToolbar }) {
  const args = {
    searchInputSelector: searchToolbar.inputSelector,
    // The condition of waitForSelectedArtistGallery with requireShownGallery.
    gallerySelectors: {
      albumCardSelector: galleryPage.albumCard.cardSelector,
      coverImageSelector: galleryPage.albumCard.coverImageWithinCardSelector,
      coverPlaceholderSelector: galleryPage.albumCard.coverPlaceholderWithinCardSelector,
      emptyArtboxSelector: galleryPage.albumCard.emptyArtboxWithinCardSelector,
      titleSelector: galleryPage.albumCard.titleButtonSelector,
      galleryScrollSelector: galleryPage.galleryScrollSelector,
      artistHeadingSelector: galleryPage.artistHeadingSelector,
      requireVisible: true,
      shownArtist: artist,
      shownQuery: query,
    },
  };
  // parity-check: allow-read-only-measurement-evaluate -- listens to Enter and reads the page's state; changes nothing in the app
  await page.evaluate(`(${armSearchShownGalleryClock})(${JSON.stringify(args)}, ${readVisibleGalleryCoverReadiness})`);
  return {
    async finish() {
      // parity-check: allow-read-only-measurement-evaluate -- reads the finished stamps
      const clock = await page.evaluate(() => window.albumHavenSearchShownClock.finish());
      if (clock.submittedAt === null || clock.shownAt === null) {
        throw new Error(`The page's clock of the search "${query}" did not end: ${JSON.stringify(clock)}`);
      }
      return { shownMs: clock.shownAt - clock.submittedAt, galleryReads: clock.galleryReads, galleryReadMs: clock.galleryReadMs };
    },
  };
}
