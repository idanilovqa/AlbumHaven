// The gallery behind an open overlay: where it stands, and every way a user could try to scroll it.
// The browser must show its scroll bars (Playwright hides them unless --hide-scrollbars is left out).

// One finger put down at a point and pulled 200 px up, as a real touch.
export async function pullFingerUp(page, { x, y }) {
  const session = await page.context().newCDPSession(page);
  try {
    const send = (type, at) => session.send('Input.dispatchTouchEvent', { type, touchPoints: at === null ? [] : [{ x, y: at, id: 0 }] });
    await send('touchStart', y);
    for (let step = 1; step <= 10; step += 1) await send('touchMove', y - step * 20);
    await send('touchEnd', null);
  } finally { await session.detach(); }
}

// Tries each way in turn and returns those after which the gallery stood somewhere else: `{ way: pixels }`.
// A wheel, a finger and the scroll bar work at a point; the keys go to whatever has the focus, as the user's do.
export async function waysThatScrollGallery(galleryPage, { overlay = null, touch = true } = {}) {
  const { page } = galleryPage;
  const { middle, beside, barPoint } = await galleryPage.readGalleryBehind(overlay);
  const wheel = (point) => async () => {
    await page.mouse.move(point.x, point.y);
    for (let turn = 0; turn < 3; turn += 1) await page.mouse.wheel(0, 600);
  };
  const press = (key) => () => page.keyboard.press(key);
  const pull = () => pullFingerUp(page, { x: middle.x, y: middle.y + 100 });
  // Space presses a button that has the focus, and types into a field: there it is no way to scroll.
  // parity-check: allow-read-only-measurement-evaluate -- whether the focus is on a control
  const focusOnControl = await page.evaluate(() => Boolean(document.activeElement?.closest('button, a, input, select, textarea, [role="button"], [contenteditable]')));
  const ways = [
    ['wheel over the middle, past the end of what scrolls there', wheel(middle)],
    ...(beside ? [['wheel over the dark area', wheel(beside)]] : []),
    ['wheel over the gallery\'s scroll bar', wheel(barPoint)],
    ...(touch ? [['a finger pulled up', pull]] : []),
    ['Arrow Down', press('ArrowDown')], ['Page Down', press('PageDown')], ['Arrow Up', press('ArrowUp')], ['Page Up', press('PageUp')],
    ...(focusOnControl ? [] : [['Space', press('Space')]]),
    ['Home', press('Home')], ['End', press('End')],
  ];
  const moved = {};
  for (const [name, act] of ways) {
    const { top } = await galleryPage.readGalleryBehind();
    await act();
    // Nothing is to happen, so there is no change to wait for: the time a smooth scroll takes to show and end.
    await page.waitForTimeout(400);
    const by = Math.round((await galleryPage.readGalleryBehind()).top - top);
    if (by) moved[name] = by;
  }
  return moved;
}
