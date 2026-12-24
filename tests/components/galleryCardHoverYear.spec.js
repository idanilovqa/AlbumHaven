const { test, expect } = require('./sdk');

test('art-only Gallery glow centers meet the hover-frame gap endpoints', async ({ mount }) => {
  const { page, root } = await mount('GalleryCard');
  await root.evaluate((element) => {
    element.innerHTML = `<div class="album-row" style="display:grid;grid-template-columns:200px;padding:40px">${buildGalleryCardHtml({
      identity: 'card', renderKey: 'card', albumKey: 'album', title: 'Album', artist: 'Artist', year: '2009', displayMode: 'covers',
      artboxHtml: '<span class="album-artbox album-artbox--ready" style="display:block;width:200px;height:200px">Art</span>',
    })}</div>`;
  });

  const card = page.locator('.album-card');
  await card.hover();
  await expect.poll(() => card.evaluate(element => (
    getComputedStyle(element).getPropertyValue('--gallery-year-gap').trim()
  ))).toBe('34px');

  const geometry = await page.locator('.gallery-card__hover-year').evaluate(element => {
    const card = element.parentElement.getBoundingClientRect();
    const year = element.getBoundingClientRect();
    const frame = getComputedStyle(element.parentElement, '::after');
    const before = getComputedStyle(element, '::before');
    const after = getComputedStyle(element, '::after');
    const number = value => Number.parseFloat(value);
    const gap = number(getComputedStyle(element.parentElement).getPropertyValue('--gallery-year-gap'));
    // The frame is placed inside the card's own border.
    const frameTopStrokeCenter = card.top + element.parentElement.clientTop + number(frame.top) + number(frame.borderTopWidth) / 2;
    return {
      frameTopStrokeCenter,
      leftGlow: {
        x: year.right - number(before.right) - number(before.width) / 2,
        y: year.top + number(before.top) + number(before.height) / 2,
      },
      rightGlow: {
        x: year.left + number(after.left) + number(after.width) / 2,
        y: year.top + number(after.top) + number(after.height) / 2,
      },
      leftGapEndpoint: card.left + card.width / 2 - gap,
      rightGapEndpoint: card.left + card.width / 2 + gap,
    };
  });

  expect(geometry.leftGlow.x).toBeCloseTo(geometry.leftGapEndpoint, 1);
  expect(geometry.rightGlow.x).toBeCloseTo(geometry.rightGapEndpoint, 1);
  expect(geometry.leftGlow.y).toBeCloseTo(geometry.frameTopStrokeCenter, 1);
  expect(geometry.rightGlow.y).toBeCloseTo(geometry.frameTopStrokeCenter, 1);
});
