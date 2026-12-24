const { test, expect } = require('./sdk');

test('close controls retain canonical component sizing across modal surfaces', async ({ mount }) => {
  const { page, root, unmount } = await mount('ActionButton', { fixture: 'ActionButton/close-buttons', viewport: 'phone' });
  // The app's own close buttons in their own surfaces, beside a plain one. The artist sheet draws its own.
  await root.evaluate((element) => {
    const button = className => ButtonComponent.renderActionButton({ icon: 'close', ariaLabel: `Close ${className || 'reference'}`, presentation: 'bare', className });
    element.insertAdjacentHTML('beforeend', `<div id="reference">${button('')}</div>
      <div class="artist-info-overlay is-mobile-artist-dialog">${button('mobile-artist-info-close')}</div>`);
    for (const id of ['utility-modal', 'track-modal', 'image-lightbox']) document.getElementById(id).hidden = false;
  });
  const dimensions = locator => locator.evaluate(node => {
    const style = getComputedStyle(node);
    const icon = getComputedStyle(node.querySelector('svg, .action-button__icon, .album-details-header__action-icon'));
    return { width: style.width, height: style.height, padding: style.padding, radius: style.borderRadius, iconWidth: icon.width, iconHeight: icon.height };
  });
  const canonical = await dimensions(page.locator('#reference button'));
  for (const name of ['utility-modal-close', 'mobile-artist-info-close', 'image-lightbox-close', 'track-modal-close']) {
    expect(await dimensions(page.locator(`button.${name}`)), name).toEqual(canonical);
  }
  await unmount();

  const lightbox = await mount('ActionButton', { fixture: 'ActionButton/lightbox', viewport: 'phone' });
  await lightbox.page.locator('#image-lightbox').evaluate((element) => { element.hidden = false; });
  const close = lightbox.page.getByRole('button', { name: 'Close full-screen cover', exact: true });
  await expect(close).toBeVisible();
  await expect(close).toHaveCSS('outline-color', 'rgba(0, 0, 0, 0)');
  await lightbox.page.keyboard.press('Tab');
  await expect(close).toBeFocused();
  await expect(close).toHaveCSS('outline-width', '2px');
  await expect(close).toHaveCSS('outline-style', 'solid');
  await expect(close).toHaveCSS('outline-color', 'rgb(85, 199, 255)');
  await expect(close).toHaveCSS('outline-offset', '2px');
});
