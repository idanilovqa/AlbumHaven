const { test, expect } = require('./sdk');

// A busy Button spins on every page that loads the component, not only inside the library document.
const hosts = ['account.html', 'admin-members.html', 'admin-account-detail.html', 'admin-server.html', 'index.html'];

test('a busy text Button spins on every page that hosts the component', async ({ mount }) => {
  for (const host of hosts) {
    const { page, root, unmount } = await mount('Button', {
      fixture: 'Button/save', page: host, browserContext: { reducedMotion: 'no-preference' },
    });
    // The server draws Save and the component's script draws Apply: both renderings of the one Button.
    await root.evaluate((element) => {
      element.insertAdjacentHTML('beforeend', window.ButtonComponent.renderButton({ label: 'Apply', variant: 'primary' }));
      for (const button of element.querySelectorAll('button')) window.ButtonComponent.setBusy(button, true);
    });
    for (const name of ['Save', 'Apply']) {
      const button = page.getByRole('button', { name });
      await expect(button).toBeVisible();
      await expect(button).toHaveAttribute('aria-busy', 'true');

      const turn = () => button.evaluate((node) => getComputedStyle(node.querySelector('.ui-button__content'), '::before').transform);
      const first = await turn();
      await page.waitForTimeout(150);
      const second = await turn();
      expect.soft(first, `${host}: the ${name} spinner is drawn and rotated`).not.toBe('none');
      expect.soft(second, `${host}: the ${name} spinner keeps turning`).not.toBe(first);
    }
    await unmount();
  }
});
