const { test, expect } = require('./sdk');

// Owner (11-10): "can you do a dot in the middle of radio button selected state, right now only outline selected".
// Every shared RadioOption shows a filled center dot in the theme's play/accent color when selected, in light and
// dark themes, keeps the hand cursor, and takes no hover outline.
for (const theme of [{ name: 'dark', palette: 'black' }, { name: 'light', palette: 'paper' }]) {
  test(`a selected shared radio shows a filled accent dot (${theme.name} theme)`, async ({ mount }) => {
    const { page, root } = await mount('RadioOption', { fixture: 'RadioOption/pair', theme: theme.palette });
    await expect(page.locator('html')).toHaveAttribute('data-appearance-mode', theme.name);
    const play = await root.evaluate((element) => {
      const probe = document.createElement('i');
      probe.style.color = 'var(--appearance-play)';
      element.append(probe);
      const { color } = getComputedStyle(probe);
      probe.remove();
      return color;
    });
    const [selected, other] = await page.getByRole('radio').all();
    // parity-check: allow-read-only-measurement-evaluate -- read the rendered dot and ring of each radio
    const look = (radio) => radio.evaluate((input) => {
      const dot = getComputedStyle(input, '::before');
      const style = getComputedStyle(input);
      return { dotColor: dot.backgroundColor, dotScale: new DOMMatrix(dot.transform === 'none' ? undefined : dot.transform).a,
        ring: style.borderTopColor, cursor: style.cursor, outline: style.outlineStyle };
    });
    await expect.poll(async () => (await look(selected)).dotScale).toBe(1);
    expect(await look(selected)).toMatchObject({ dotColor: play, ring: play, cursor: 'pointer' });
    expect((await look(other)).dotScale).toBe(0);

    await other.hover();
    expect((await look(other)).outline).toBe('none');
    await other.click();
    await expect.poll(async () => (await look(other)).dotScale).toBe(1);
    expect((await look(selected)).dotScale).toBe(0);
    await expect(page.locator('label.ui-radio-option').first()).toHaveCSS('cursor', 'pointer');
  });
}
