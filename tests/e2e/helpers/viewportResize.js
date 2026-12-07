// setViewportSize returns once the new size applies; the page sees it in its next frame, where the resize event,
// the media-query change listeners and the callbacks they schedule for that frame run. Menus that close on resize
// and the desktop/phone layout switch happen there, so the next step acts on the layout the user would see.
export async function resizeViewport(page, size) {
  await page.setViewportSize(size);
  // parity-check: allow-read-only-measurement-evaluate -- wait two frames so the page has handled its resize
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
}
