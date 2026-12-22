import { expect, test } from '../support/baseFixtures.js';
import { SharedSpinners } from '../poms/sharedSpinners.js';

const SHARED = { shared: true, animation: 'ui-spinner-spin', timing: 'linear', iterations: 'infinite', roundness: '999px' };

// Owner (SHARED-SPINNER, BUSY-SPINNER): every waiting surface draws the one shared spinner component; no
// page-local spinner remains in the production shell.
test('FTC-SHARED-SPINNER-001 every spinner the library shell mounts is the shared spinner', {
  tag: '@area:settings',
}, async ({ page, galleryActions, stepLogger }) => {
  const spinners = new SharedSpinners(page);
  await stepLogger.step('library', async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    const mounted = await spinners.readAll();
    expect(mounted.map(spinner => spinner.classes), 'the library shell mounts its loader, status, repair and lightbox spinners')
      .toEqual(expect.arrayContaining(['library-loader-spinner', 'status-spinner', 'repair-progress-spinner',
        'image-lightbox-loading-spinner'].map(name => expect.stringContaining(name))));
    for (const spinner of mounted) expect(spinner, `library: ${spinner.classes}`).toMatchObject(SHARED);
  });
});
