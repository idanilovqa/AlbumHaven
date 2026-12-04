const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { pathToFileURL } = require('node:url');

const load = () => import(pathToFileURL(path.join(__dirname, '../e2e/poms/interactionSurfaces.js')).href);
function surfaces({ barBottom = 116, outlineLeft = '-2px', ownerPresent = true, ownerVisible = true } = {}) {
  const hiddenHeader = { getBoundingClientRect: () => ({ bottom: 0 }) };
  const galleryBar = { getBoundingClientRect: () => ({ bottom: barBottom, width: 1144, height: 54 }) };
  const panel = { getBoundingClientRect: () => ({ top: 116 }) };
  const trigger = {
    closest: selector => { assert.equal(selector, '[data-gallery-bar]'); return ownerPresent ? galleryBar : null; },
    getAttribute: name => { assert.equal(name, 'aria-controls'); return 'artist-family-panel'; },
  };
  const sandbox = {
    document: {
      querySelector: selector => { assert.equal(selector, '.gallery-bar'); return hiddenHeader; },
      getElementById: id => { assert.equal(id, 'artist-family-panel'); return panel; },
    },
    getComputedStyle: (element, pseudo) => {
      if (element === galleryBar) return { display: 'flex', visibility: ownerVisible ? 'visible' : 'hidden' };
      if (element === panel) return { top: '-1px', height: '2px', backgroundImage: 'linear-gradient(black, white)' };
      if (pseudo === '::after') return { left: outlineLeft, right: '-2px' };
      if (pseudo === '::before') return { left: '0px', right: '0px' };
      return { backgroundImage: 'linear-gradient(black, white)', borderTopWidth: '2px',
        boxShadow: 'none', transitionProperty: '--trigger-anchor-cap' };
    },
  };
  const evaluate = element => callback => vm.runInNewContext(`(${callback.toString()})(element)`, { ...sandbox, element });
  return { familyPanel: { evaluate: evaluate(panel) }, familyTrigger: { evaluate: evaluate(trigger) } };
}
const closed = { closedBorderTopWidth: '2px' };

test('Family divider uses its trigger-owned GalleryBar despite a preceding hidden page header', async () => {
  const { expectSharedOutlineGeometry } = await load();
  await expectSharedOutlineGeometry(surfaces(), closed);
});

test('Family trigger requires and keeps its closed border width when opened', async () => {
  const { expectSharedOutlineGeometry } = await load();
  await assert.rejects(expectSharedOutlineGeometry(surfaces()), /closed Artist Family trigger border width/);
  await assert.rejects(expectSharedOutlineGeometry(surfaces(), { closedBorderTopWidth: '1px' }), /toBe/);
});

test('Family divider still rejects a real owner-relative offset beyond the original 1px tolerance', async () => {
  const { expectSharedOutlineGeometry } = await load();
  await assert.rejects(expectSharedOutlineGeometry(surfaces({ barBottom: 120 }), closed), /toBeLessThanOrEqual/);
});

test('Family outline still rejects a join narrower than the approved 2px', async () => {
  const { expectSharedOutlineGeometry } = await load();
  await assert.rejects(expectSharedOutlineGeometry(surfaces({ outlineLeft: '-1px' }), closed), /toEqual/);
});

test('Family divider fails closed for a missing or hidden owning GalleryBar', async () => {
  const { expectSharedOutlineGeometry } = await load();
  await assert.rejects(expectSharedOutlineGeometry(surfaces({ ownerPresent: false }), closed), /no owning GalleryBar/);
  await assert.rejects(expectSharedOutlineGeometry(surfaces({ ownerVisible: false }), closed), /toBe/);
});
