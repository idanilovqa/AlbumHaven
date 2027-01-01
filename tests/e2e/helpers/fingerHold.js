// One finger as a real touch: put down at the middle of an element, kept there, lifted.

const middle = async (locator) => {
  const box = await locator.boundingBox();
  return { x: Math.round(box.x + box.width / 2), y: Math.round(box.y + box.height / 2) };
};

// Holds the finger down for `ms`; `whileDown` runs before it lifts.
export async function holdFinger(page, locator, ms, whileDown = async () => {}) {
  const point = await middle(locator);
  const session = await page.context().newCDPSession(page);
  try {
    await session.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ ...point, id: 0 }] });
    await page.waitForTimeout(ms);
    await whileDown();
    await session.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  } finally { await session.detach(); }
}

// A short tap.
export const tapFinger = (page, locator) => holdFinger(page, locator, 0);
