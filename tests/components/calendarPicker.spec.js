const { test, expect } = require('./sdk');

async function mountAnchoredCalendar(mount) {
  const { page } = await mount('DateRangePicker', {
    fixture: 'DateRangePicker/anchored-form', modules: ['js/runtime/browser-dialog-helpers.js'], viewport: { width: 900, height: 640 },
  });
  // Wire component inputs; production form and calendar code own interaction and cleanup.
  await page.evaluate(() => {
    let dispose;
    const anchor = document.getElementById('period');
    anchor.addEventListener('click', () => {
      showAppFormDialog({
        title: 'Date range', anchor,
        contentHtml: buildDateRangePicker({ fromDate: '2026-09-01', toDate: '2026-09-23' }),
        onMount: container => { dispose = mountDateRangePicker(container); },
        onClose: () => dispose?.(),
        onSubmit: container => {
          anchor.dataset.savedDates = JSON.stringify([...container.querySelectorAll('input')].map(input => input.value));
        },
      });
    });
  });
  return page;
}

test('calendar days remain clickable above the anchored form and Escape closes only the calendar', async ({ mount }) => {
  const page = await mountAnchoredCalendar(mount);
  const period = page.getByRole('button', { name: 'Period', exact: true });
  await period.click();
  const form = page.getByRole('dialog', { name: 'Date range', exact: true });
  const trigger = form.getByRole('button', { name: 'Choose to date', exact: true });
  await trigger.click();
  const calendar = form.getByRole('dialog', { name: 'Choose to date', exact: true });
  const day = calendar.locator('[data-calendar-date="2026-09-05"]');
  const formBounds = await form.boundingBox();
  const dayBounds = await day.boundingBox();
  expect(dayBounds.y).toBeLessThan(formBounds.y);
  await day.click();
  await expect(form.getByRole('textbox', { name: 'To date', exact: true })).toHaveValue('2026-09-05');
  await expect(trigger).toBeFocused();
  await expect(calendar).toHaveCount(0);

  await trigger.click();
  await page.keyboard.press('Escape');
  await expect(calendar).toHaveCount(0);
  await expect(form).toBeVisible();
  await expect(trigger).toBeFocused();
  await form.getByRole('button', { name: 'Apply', exact: true }).click();
  await expect(period).toHaveAttribute('data-saved-dates', '["2026-09-01","2026-09-05"]');
  await expect(form).toBeHidden();
  await expect(period).toBeFocused();
});
