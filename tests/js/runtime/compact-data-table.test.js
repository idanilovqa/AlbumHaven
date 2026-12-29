const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const rendererPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'compact-data-table.js',
);
const componentCssPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'css',
  'runtime',
  'compact-data-table.css',
);
const utilitiesCssPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'css',
  'runtime',
  'utilities.css',
);

function loadRenderer() {
  assert.equal(
    fs.existsSync(rendererPath),
    true,
    'the approved reusable CompactDataTable renderer must be a production runtime module',
  );
  const context = {
    escapeHtml(value) {
      return String(value ?? '')
        .replaceAll('&', '&amp;')
        .replaceAll('<', '&lt;')
        .replaceAll('>', '&gt;')
        .replaceAll('"', '&quot;');
    },
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(rendererPath, 'utf8'), context, { filename: rendererPath });
  assert.equal(typeof context.buildCompactDataTable, 'function');
  return context.buildCompactDataTable;
}

test('buildCompactDataTable renders deterministic accessible structure without domain policy', () => {
  const buildCompactDataTable = loadRenderer();
  const config = {
    ariaLabel: 'Problem exclusions',
    columns: 'minmax(220px,.42fr) minmax(300px,.58fr) 88px',
    headers: 'visible',
    density: 'compact',
    overflow: 'local',
    mobile: 'stack',
    frame: 'outline',
    actionTrackWidth: '88px',
    columnsConfig: [
      { key: 'target', label: 'Filename' },
      { key: 'reason', label: 'Reason' },
      { key: 'action', label: 'Actions', header: 'screen-reader', action: true },
    ],
    rows: [
      {
        key: 'opaque-row-2',
        ariaSelected: true,
        cells: {
          target: '<strong>Second.flac</strong>',
          reason: '<span>Missing year</span>',
          action: '<button type="button">Revert rule</button>',
        },
      },
      {
        key: 'opaque-row-1',
        cells: {
          target: '<strong>First.flac</strong>',
          reason: '<span>Missing artist</span>',
          action: '',
        },
      },
    ],
  };

  const first = buildCompactDataTable(config);
  const second = buildCompactDataTable(config);
  assert.equal(first, second);
  assert.match(first, /role="table"/);
  assert.match(first, /aria-label="Problem exclusions"/);
  assert.match(first, /data-cdt-headers="visible"/);
  assert.match(first, /data-cdt-density="compact"/);
  assert.match(first, /data-cdt-overflow="local"/);
  assert.match(first, /data-cdt-mobile="stack"/);
  assert.match(first, /data-cdt-frame="outline"/);
  assert.match(first, /--cdt-action-track:\s*88px/);
  assert.match(first, /role="columnheader"[^>]*>Filename</);
  assert.match(first, /role="columnheader"[^>]*>Reason</);
  assert.match(first, /role="columnheader"[^>]*class="[^"]*sr-only/);
  assert.equal((first.match(/role="row"/g) || []).length, 3);
  assert.equal((first.match(/role="cell"/g) || []).length, 6);
  assert.ok(first.indexOf('opaque-row-2') < first.indexOf('opaque-row-1'));
  assert.match(first, /data-cdt-row-key="opaque-row-2"[^>]*aria-selected="true"/);
  assert.match(first, /data-cdt-column="reason"/);
  assert.match(first, /data-cdt-action/);
  assert.doesNotMatch(first, /repairSelections|ignored_rows|Exclude the problem|fetch\(/);
});

test('buildCompactDataTable supports screen-reader and absent headers plus preserve mode', () => {
  const buildCompactDataTable = loadRenderer();
  const baseConfig = {
    columns: '1fr 1fr',
    density: 'default',
    overflow: 'local',
    mobile: 'preserve',
    frame: 'inset',
    columnsConfig: [
      { key: 'filename', label: 'Filename' },
      { key: 'reason', label: 'Reason' },
    ],
    rows: [{ key: 'row-a', cells: { filename: 'A.flac', reason: 'Missing year' } }],
  };
  const screenReader = buildCompactDataTable({ ...baseConfig, headers: 'screen-reader' });
  const absent = buildCompactDataTable({ ...baseConfig, headers: 'absent' });

  assert.match(screenReader, /data-cdt-headers="screen-reader"/);
  assert.equal((screenReader.match(/role="columnheader"/g) || []).length, 2);
  assert.equal((screenReader.match(/class="[^"]*sr-only/g) || []).length, 2);
  assert.match(screenReader, /data-cdt-mobile="preserve"/);
  assert.match(screenReader, /data-cdt-frame="inset"/);
  assert.doesNotMatch(absent, /role="columnheader"/);
  assert.doesNotMatch(absent, />Filename<|>Reason</);
});

test('buildCompactDataTable supports an absent header per column without removing its body cell', () => {
  const buildCompactDataTable = loadRenderer();
  const html = buildCompactDataTable({
    headers: 'visible',
    columnsConfig: [
      { key: 'filename', label: 'Filename' },
      { key: 'reason', label: 'Reason' },
      { key: 'action', label: 'Actions', header: 'absent', action: true },
    ],
    rows: [{
      key: 'row-a',
      cells: {
        filename: 'A.flac',
        reason: 'Missing year',
        action: '<button type="button">Revert rule</button>',
      },
    }],
  });

  assert.equal((html.match(/role="columnheader"/g) || []).length, 2);
  assert.doesNotMatch(html, />Actions</);
  assert.match(html, /role="cell"[^>]*data-cdt-column="action"[^>]*data-cdt-action/);
  assert.match(html, />Revert rule</);
});

test('mobile stack keeps semantic header associations without adding visible mobile labels', () => {
  const buildCompactDataTable = loadRenderer();
  const html = buildCompactDataTable({
    id: 'rules-file-exclusions',
    headers: 'visible',
    mobile: 'stack',
    columnsConfig: [
      { key: 'target', label: 'Filename' },
      { key: 'reason', label: 'Reason' },
      { key: 'action', label: 'Actions', header: 'screen-reader', action: true },
    ],
    rows: [{
      key: 'file-rule-a',
      cells: {
        target: '<strong>A.flac</strong>',
        reason: '<span>Missing year</span>',
        action: '<button type="button">Revert rule</button>',
      },
    }],
  });
  const css = fs.readFileSync(componentCssPath, 'utf8');

  for (const column of ['target', 'reason', 'action']) {
    assert.match(
      html,
      new RegExp(`role="columnheader"[^>]*data-cdt-column="${column}"[^>]*id="rules-file-exclusions-header-${column}"`),
      `${column} must keep a stable header identity even when the mobile header row is visually omitted`,
    );
    assert.match(
      html,
      new RegExp(`role="cell"[^>]*data-cdt-column="${column}"[^>]*aria-labelledby="rules-file-exclusions-header-${column}"`),
      `${column} cells must retain an explicit accessible header association in mobile stack mode`,
    );
  }
  const mobileHeaderRule = css.match(
    /\.compact-data-table\[data-cdt-mobile="stack"\] \.compact-data-table-header[^{]*\{([^}]*)\}/s,
  )?.[1] || '';
  assert.doesNotMatch(
    mobileHeaderRule,
    /(?:display:\s*none|visibility:\s*hidden)/,
    'mobile headers must remain in the accessibility tree',
  );
  assert.match(mobileHeaderRule, /position:\s*absolute/);
  assert.match(mobileHeaderRule, /width:\s*1px/);
  assert.match(mobileHeaderRule, /height:\s*1px/);
  assert.match(
    mobileHeaderRule,
    /(?:clip:\s*rect\(0(?:px)?\s*,?\s*0(?:px)?\s*,?\s*0(?:px)?\s*,?\s*0(?:px)?\)|clip-path:\s*inset\(50%\))/,
    'mobile headers must use a standard visually-hidden clipping technique',
  );
  assert.doesNotMatch(
    css,
    /data-cdt-mobile="stack"[^{}]*(?:::before|::after)[^{}]*content:\s*(?:attr\(|['"](?:Filename|Reason|Actions))/s,
    'mobile stack must not inject visible per-cell labels that the approved artifact omits',
  );
});

test('an absent middle header keeps its grid slot so later headers remain aligned', () => {
  const buildCompactDataTable = loadRenderer();
  const html = buildCompactDataTable({
    id: 'mixed-header-table',
    headers: 'visible',
    columnsConfig: [
      { key: 'target', label: 'Filename' },
      { key: 'reason', label: 'Reason', header: 'absent' },
      { key: 'action', label: 'Actions', header: 'screen-reader', action: true },
    ],
    rows: [{
      key: 'row-a',
      cells: {
        target: 'A.flac',
        reason: 'Missing year',
        action: '<button type="button">Revert rule</button>',
      },
    }],
  });
  const headerMarkup = html.match(/<div role="row" class="compact-data-table-header">([\s\S]*?)<\/div><div role="rowgroup"/)?.[1] || '';

  assert.equal((headerMarkup.match(/data-cdt-column=/g) || []).length, 3);
  assert.equal((headerMarkup.match(/role="columnheader"/g) || []).length, 2);
  assert.match(
    headerMarkup,
    /data-cdt-column="target"[\s\S]*data-cdt-column="reason"[^>]*aria-hidden="true"[\s\S]*data-cdt-column="action"/,
    'the absent middle header must render a non-semantic placeholder in its original grid track',
  );
  assert.doesNotMatch(headerMarkup, />Reason</);
  assert.match(headerMarkup, /data-cdt-column="action"[^>]*>Actions</);
});

test('buildCompactDataTable preserves frame none and reflects cell accessibility state', () => {
  const buildCompactDataTable = loadRenderer();
  const html = buildCompactDataTable({
    frame: 'none',
    columnsConfig: [{ key: 'problem', label: 'Problem' }],
    rows: [{
      key: 'album-problem',
      cells: {
        problem: {
          content: '<button type="button">Missing cover art</button>',
          ariaSelected: true,
          ariaDisabled: true,
          ariaLabel: 'Missing cover art problem',
        },
      },
    }],
  });

  assert.match(html, /data-cdt-frame="none"/);
  assert.match(
    html,
    /role="cell"[^>]*data-cdt-column="problem"[^>]*aria-selected="true"[^>]*aria-disabled="true"[^>]*aria-label="Missing cover art problem"/,
  );
  assert.match(html, /<button type="button">Missing cover art<\/button>/);
  assert.doesNotMatch(html, /\[object Object\]/);
});

test('a row at work is marked busy with its one word, drawn over it by the stylesheet; other rows are untouched', () => {
  const buildCompactDataTable = loadRenderer();
  const html = buildCompactDataTable({
    columnsConfig: [{ key: 'change', label: 'Change' }],
    rows: [{ key: 'saving', busyLabel: 'Saving <now>', cells: { change: 'one' } }, { key: 'plain', cells: { change: 'two' } }],
  });

  assert.match(html, /data-cdt-row-key="saving" aria-busy="true" data-cdt-busy-label="Saving &lt;now&gt;"/);
  assert.match(html, /data-cdt-row-key="plain">/);
  const css = fs.readFileSync(componentCssPath, 'utf8');
  const [, over] = css.match(/\.compact-data-table-row\[data-cdt-busy-label\]::after \{([^}]*)\}/);
  assert.match(over, /content: attr\(data-cdt-busy-label\);\s*position: absolute;\s*inset: 0;/);
});

test('buildCompactDataTable renders configured empty and helper output', () => {
  const buildCompactDataTable = loadRenderer();
  const empty = buildCompactDataTable({
    columnsConfig: [{ key: 'filename', label: 'Filename' }],
    rows: [],
    emptyHtml: '<p>No track-level problems remain.</p>',
    helperHtml: '<p>Problems excluded here become Rules.</p>',
  });
  const populated = buildCompactDataTable({
    columnsConfig: [{ key: 'filename', label: 'Filename' }],
    rows: [{ key: 'row-a', cells: { filename: 'A.flac' } }],
    emptyHtml: '<p>No track-level problems remain.</p>',
    helperHtml: '<p>Problems excluded here become Rules.</p>',
  });

  assert.match(empty, /data-cdt-empty[^]*No track-level problems remain\./);
  assert.match(empty, /data-cdt-helper[^]*Problems excluded here become Rules\./);
  assert.doesNotMatch(populated, /data-cdt-empty|No track-level problems remain\./);
  assert.match(populated, /data-cdt-helper[^]*Problems excluded here become Rules\./);
});

test('CompactDataTable is markup and layout only without global listeners or selection mutation', () => {
  const source = fs.readFileSync(rendererPath, 'utf8');
  assert.doesNotMatch(source, /document\s*\.\s*addEventListener/);
  assert.doesNotMatch(source, /\b(?:setRowSelected|clearSelection)\b/);
  assert.doesNotMatch(source, /compact-table-select|new\s+CustomEvent/);
  assert.doesNotMatch(
    source,
    /repairSelections|ignored_rows|Exclude the problem|problem-exclusion/,
  );
});

test('buildCompactDataTable creates its automatic empty-state region for zero rows', () => {
  const buildCompactDataTable = loadRenderer();
  const html = buildCompactDataTable({
    ariaLabel: 'Empty table',
    columnsConfig: [{ key: 'filename', label: 'Filename' }],
    rows: [],
  });

  assert.match(html, /data-cdt-empty/);
});

test('local overflow has one structural owner in the shared component', () => {
  const componentCss = fs.readFileSync(componentCssPath, 'utf8');
  const utilitiesCss = fs.readFileSync(utilitiesCssPath, 'utf8');

  assert.match(
    componentCss,
    /\.compact-data-table\[data-cdt-overflow="local"\]\s*\{[^}]*overflow-x:\s*auto/s,
  );
  assert.doesNotMatch(
    utilitiesCss,
    /\.utility-track-problem-table\s*\{[^}]*overflow-x:\s*auto/s,
    'the domain wrapper must not become a second horizontal-scroll owner',
  );
  assert.match(
    utilitiesCss,
    /\.utility-track-problem-table \.compact-data-table\s*\{[^}]*--cdt-mobile-min-width:\s*560px/s,
  );
  assert.doesNotMatch(
    utilitiesCss,
    /\.utility-track-problem-table \.compact-data-table\s*\{[^}]*(?:^|[^-])min-width:\s*560px/ms,
    'the scroll-owner root must stay contained instead of expanding itself to 560px',
  );
  assert.match(
    componentCss,
    /@media[^{}]*\{[^]*data-cdt-mobile="preserve"[^]*\.compact-data-table-(?:header|row)[^}]*min-width:\s*var\(--cdt-mobile-min-width/s,
    'mobile preserve applies the configured minimum to the inner grid while the table root owns overflow',
  );
  assert.doesNotMatch(
    utilitiesCss,
    /(?:html|body|#utility-problematic-detail)\s*\{[^}]*min-width:\s*560px/s,
    'the approved 560px mobile minimum belongs to the locally scrolling table only',
  );
});

test('Problematic Files album and track groups keep the approved separate outer frames and inset spacing', () => {
  const css = fs.readFileSync(utilitiesCssPath, 'utf8');
  const approvedOuterFrame = (selector) => new RegExp(
    `${selector}\\s*\\{[^}]*border:\\s*1px solid rgba\\(148,\\s*163,\\s*184,\\s*0\\.18\\)`
      + `[^}]*border-radius:\\s*12px[^}]*background:\\s*transparent`,
    's',
  );

  assert.match(css, approvedOuterFrame('\\.utility-album-problem-list'));
  assert.match(css, approvedOuterFrame('\\.utility-track-problem-table'));
  assert.match(
    css,
    /\.utility-track-problem-table\s*\{[^}]*padding:\s*12px/s,
    'the inset track table starts 12px inside its outer frame on desktop',
  );
  assert.match(
    css,
    /@media\s*\(max-width:[^)]+\)\s*\{[^]*?\.utility-track-problem-table\s*\{[^}]*padding:\s*10px/s,
    'the inset track table starts 10px inside its outer frame on mobile',
  );
});

test('standalone framed tables use the themed surface and approved structural palette', () => {
  const css = fs.readFileSync(componentCssPath, 'utf8');

  assert.match(
    css,
    /\.compact-data-table\[data-cdt-frame="outline"\]\s*\{[^}]*border:\s*1px solid rgba\(148,\s*163,\s*184,\s*0\.18\)[^}]*background:\s*var\(--appearance-table-surface,/s,
  );
  assert.match(
    css,
    /\.compact-data-table\[data-cdt-frame="outline"\] \.compact-data-table-header\s*\{[^}]*border-bottom:\s*1px solid rgba\(148,\s*163,\s*184,\s*0\.18\)/s,
  );
  assert.match(
    css,
    /\.compact-data-table\[data-cdt-frame="inset"\] \.compact-data-table-header\s*\{[^}]*border-bottom:\s*1px solid rgba\(148,\s*163,\s*184,\s*0\.12\)/s,
  );
  assert.match(
    css,
    /\.compact-data-table-row \+ \.compact-data-table-row\s*\{[^}]*color-mix\([^;]*65%[^;]*transparent\)/s,
  );
  assert.doesNotMatch(
    css,
    /\.compact-data-table-header\s*\{[^}]*background:/s,
    'the approved standalone table has no separate header fill',
  );
});

test('compact table keeps approved compact row geometry', () => {
  const css = fs.readFileSync(componentCssPath, 'utf8');

  assert.match(
    css,
    /\.compact-data-table\s*\{[^}]*--cdt-row-min-height:\s*34px[^}]*--cdt-row-padding:\s*7px 12px[^}]*--cdt-gap:\s*12px/s,
    'default table geometry must retain the approved reusable component tokens',
  );
  assert.match(
    css,
    /\.compact-data-table\[data-cdt-density="compact"\]\s*\{[^}]*--cdt-row-min-height:\s*29px[^}]*--cdt-row-padding:\s*5px 10px[^}]*--cdt-gap:\s*8px/s,
    'compact rows must use the approved 29px minimum, 5px/10px padding, and 8px gap',
  );
  assert.match(
    css,
    /\.compact-data-table-header,\s*\.compact-data-table-row\s*\{[^}]*gap:\s*var\(--cdt-gap\)[^}]*min-height:\s*var\(--cdt-row-min-height\)[^}]*padding:\s*var\(--cdt-row-padding\)/s,
  );
});

test('compact table keeps approved title-case headers with normal spacing', () => {
  const css = fs.readFileSync(componentCssPath, 'utf8');
  const headerRule = css.match(/\.compact-data-table \[role="columnheader"\]\s*\{([^}]*)\}/s);

  assert.ok(headerRule, 'the shared component must define its column-header typography');
  assert.doesNotMatch(headerRule[1], /text-transform:\s*uppercase/);
  assert.doesNotMatch(headerRule[1], /letter-spacing:\s*0\.08em/);
});

test('problematic mutation spinner stops animating for reduced motion while retaining its ring', () => {
  // The shared spinner draws it (its overlay look); reduced motion stops the animation and keeps the border.
  const shared = fs.readFileSync(path.join(path.dirname(utilitiesCssPath), 'base-layout.css'), 'utf8');
  const renderers = fs.readFileSync(
    path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'utility-renderers-and-actions.js'),
    'utf8',
  );

  assert.match(renderers, /ui-spinner ui-spinner--overlay problematic-mutation-spinner/);
  assert.match(shared, /\.ui-spinner\s*\{[^}]*border:\s*var\(--ui-spinner-stroke, 3px\) solid/s);
  assert.match(shared, /\.ui-spinner--overlay\s*\{[^}]*--ui-spinner-size:\s*26px/s);
  assert.match(shared, /@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{[^}]*\.ui-spinner\s*\{[^}]*animation:\s*none/s);
});

test('a grouped table whose rows read on their own keeps its headers for screen readers only on phones', () => {
  const buildCompactDataTable = loadRenderer();
  const config = { mobile: 'grouped', columnsConfig: [{ key: 'name', label: 'Name', visibility: 'desktop' },
    { key: 'summary', label: 'Change', visibility: 'mobile' }], rows: [{ key: 'one', cells: { name: 'A', summary: 'A' } }] };
  assert.match(String(buildCompactDataTable({ ...config, mobileHeaders: 'hidden' })), /data-cdt-mobile-headers="hidden"/);
  assert.doesNotMatch(String(buildCompactDataTable(config)), /data-cdt-mobile-headers/);
  const css = fs.readFileSync(componentCssPath, 'utf8');
  const at = css.indexOf('[data-cdt-mobile-headers="hidden"] .compact-data-table-header');
  const rule = css.slice(at).match(/\{([^}]*)\}/)?.[1] || '';
  assert.match(rule, /position:\s*absolute/);
  assert.match(rule, /clip:\s*rect\(0, 0, 0, 0\)/);
  assert.doesNotMatch(rule, /display:\s*none/, 'still in the accessibility tree');
  assert.equal(css.slice(0, at).match(/@media ([^{]+)\{[^@]*$/)?.[1], '(max-width: 720px) ', 'on phones only');
});

test('a grouped table hides a desktop-only absent header cell on phones like its body cells', () => {
  // Owner FIX-TABLE-02: on mobile Loose Tracks "Length" wrapped under "#" because this placeholder took a cell.
  const buildCompactDataTable = loadRenderer();
  const html = buildCompactDataTable({
    mobile: 'grouped',
    columnsConfig: [
      { key: 'number', label: '#' },
      { key: 'problem', label: 'Problem', header: 'absent', action: true, visibility: 'desktop' },
      { key: 'duration', label: 'Length', action: true },
    ],
    rows: [{ key: 'one', cells: { number: '1', problem: '', duration: '3:00' } }],
  });
  assert.match(String(html), /<div data-cdt-column="problem" data-cdt-action data-cdt-visibility="desktop" aria-hidden="true"><\/div>/);
});

test('in mobile stack mode the action cell spans the stacked rows, so its divider runs the full row height', () => {
  const css = fs.readFileSync(path.join(__dirname, '../../../music_app/static/css/runtime/compact-data-table.css'), 'utf8');
  const actionRule = css.match(
    /\.compact-data-table\[data-cdt-mobile="stack"\] \[data-cdt-action\]\s*\{([^}]*)\}/s,
  )?.[1] || '';
  assert.match(actionRule, /grid-row:\s*1\s*\/\s*span 2/, 'the action cell must cover the identity and the evidence line');
  assert.match(actionRule, /align-self:\s*stretch/);
});

test('a full-span row attached to the row above renders as its sub-line: no divider, indented, with a connector', () => {
  const buildCompactDataTable = loadRenderer();
  const html = buildCompactDataTable({
    ariaLabel: 'Changes',
    columnsConfig: [{ key: 'track', label: 'Track' }],
    rows: [
      { key: 'track-7', cells: { track: '7 · Lantern Song' } },
      { key: 'track-7:move', fullSpanContent: '<span>Sub-line</span>', attached: true },
      { key: 'track-8', fullSpanContent: '<span>Detached</span>' },
    ],
  });
  assert.match(html, /class="compact-data-table-row compact-data-table-row--full-span compact-data-table-row--attached" data-cdt-row-key="track-7:move"/);
  assert.doesNotMatch(html, /data-cdt-row-key="track-8"[^>]*--attached|--attached[^>]*data-cdt-row-key="track-8"/);
  const css = fs.readFileSync(componentCssPath, 'utf8');
  // The divider rule is overridden for the attached row, which is indented and draws its connector itself.
  assert.match(css, /\.compact-data-table-row \+ \.compact-data-table-row--attached\s*\{[^}]*border-top:\s*0/);
  assert.match(css, /\.compact-data-table-row--attached \[data-cdt-full-span\]\s*\{[^}]*padding-inline-start:\s*var\(--cdt-attached-indent/);
  assert.match(css, /\.compact-data-table-row--attached::before\s*\{[^}]*border-inline-start:[^}]*border-block-end:/);
  // Equal specificity: the attached rules must come after the divider and cell padding rules they override.
  const attachedAt = css.indexOf('.compact-data-table-row + .compact-data-table-row--attached');
  assert.ok(attachedAt > css.indexOf('.compact-data-table-row + .compact-data-table-row {'), 'after the divider rule');
  assert.ok(attachedAt > css.indexOf('.compact-data-table [role="cell"] {'), 'after the cell padding rule');
});
