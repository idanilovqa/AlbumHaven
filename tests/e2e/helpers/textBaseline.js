// Text baselines without touching the application DOM. The app page only reports each text run's
// content-area top and computed font; a scratch page in the same browser lays out a static zero-size
// baseline probe beside the same text in the same font, and the probe's offset from that text's top is
// the font ascent the app's own layout used.

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (character) => `&#${character.charCodeAt(0)};`);
}

/** Returns `top + ascent` for each `{ top, font, text }` run read from the app page. */
export async function resolveTextBaselines(page, runs) {
  const scratch = await page.context().newPage();
  try {
    const ascents = new Map();
    for (const { font, text } of runs) {
      const key = JSON.stringify([font, text]);
      if (ascents.has(key)) continue;
      await scratch.setContent(
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        + `<div style="font:${escapeHtml(font)};white-space:pre;-webkit-text-size-adjust:100%">`
        + `<span data-testid="text">${escapeHtml(text)}</span>`
        + '<span data-testid="probe" style="display:inline-block;width:0;height:0;vertical-align:baseline"></span></div>',
      );
      const textBox = await scratch.getByTestId('text').boundingBox();
      const probeBox = await scratch.getByTestId('probe').boundingBox();
      ascents.set(key, probeBox.y + probeBox.height - textBox.y);
    }
    return runs.map(({ top, font, text }) => top + ascents.get(JSON.stringify([font, text])));
  } finally {
    await scratch.close();
  }
}
