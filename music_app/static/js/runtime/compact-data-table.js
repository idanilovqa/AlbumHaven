// Columns, identity and cell markup shared by a whole table and by rows appended to it later.
function compactDataTableShape(config = {}) {
  const columns = Array.isArray(config.columnsConfig) ? config.columnsConfig : [];
  const headerMode = ['visible', 'screen-reader', 'absent'].includes(config.headers)
    ? config.headers
    : 'visible';
  const mobile = ['stack', 'grouped'].includes(config.mobile) ? config.mobile : 'preserve';
  const ariaLabel = String(config.ariaLabel || '').trim();
  const fallbackIdSeed = ariaLabel || columns.map((column) => column.key || '').filter(Boolean).join('-') || 'table';
  const tableId = String(config.id || fallbackIdSeed)
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, '-')
    .replace(/^-+|-+$/g, '') || 'compact-data-table';

  const buildCell = (column, cellValue, role) => {
    const cell = role === 'cell' && cellValue && typeof cellValue === 'object'
      ? cellValue
      : { content: cellValue };
    const content = cell?.content || '';
    const actionAttribute = column.action ? ' data-cdt-action' : '';
    const visibility = mobile === 'grouped' && ['desktop', 'mobile'].includes(column.visibility)
      ? ` data-cdt-visibility="${column.visibility}"`
      : '';
    const effectiveHeaderMode = column.header || headerMode;
    const headerClass = role === 'columnheader' && effectiveHeaderMode === 'screen-reader'
      ? ' class="sr-only"'
      : '';
    const selected = role === 'cell' && cell.ariaSelected === true ? ' aria-selected="true"' : '';
    const disabled = role === 'cell' && cell.ariaDisabled === true ? ' aria-disabled="true"' : '';
    const ariaLabel = role === 'cell' && String(cell.ariaLabel || '').trim()
      ? ` aria-label="${escapeHtml(cell.ariaLabel)}"`
      : '';
    const headerId = `${tableId}-header-${String(column.key || '').trim().toLowerCase().replace(/[^a-z0-9_-]+/g, '-')}`;
    const headerIdentity = role === 'columnheader'
      ? ` id="${escapeHtml(headerId)}"`
      : '';
    const headerAssociation = role === 'cell' && effectiveHeaderMode !== 'absent' && headerMode !== 'absent'
      ? ` aria-labelledby="${escapeHtml(headerId)}"`
      : '';
    return `<div role="${role}" data-cdt-column="${escapeHtml(column.key || '')}"${visibility}${headerIdentity}${actionAttribute}${headerClass}${selected}${disabled}${ariaLabel}${headerAssociation}>${content}</div>`;
  };
  return { columns, headerMode, mobile, ariaLabel, tableId, buildCell };
}

// The body rows of a table, as buildCompactDataTable writes them; a long table appends later rows with it.
function buildCompactDataTableRowsHtml(config = {}) {
  const { columns, buildCell } = compactDataTableShape(config);
  const rows = Array.isArray(config.rows) ? config.rows : [];
  return rows.map((row) => {
    const rowClassName = String(row?.className || '')
      .split(/\s+/)
      .map((value) => value.trim())
      .filter((value) => /^[a-zA-Z0-9_-]+$/.test(value))
      .join(' ');
    const selected = row?.ariaSelected === true ? ' aria-selected="true"' : '';
    const disabled = row?.ariaDisabled === true ? ' aria-disabled="true"' : '';
    // busyLabel: the row is at work, and says so in one word drawn over it (its cells keep their size).
    const busyLabel = String(row?.busyLabel || '').trim();
    const busy = row?.ariaBusy === true || busyLabel
      ? ` aria-busy="true"${busyLabel ? ` data-cdt-busy-label="${escapeHtml(busyLabel)}"` : ''}` : '';
    const dataAttributes = Object.entries(row?.dataAttributes || {}).map(([name, value]) => {
      const normalizedName = String(name || '').trim().toLowerCase();
      return /^[a-z0-9-]+$/.test(normalizedName)
        ? ` data-${normalizedName}="${escapeHtml(value || '')}"`
        : '';
    }).join('');
    if (Object.prototype.hasOwnProperty.call(row || {}, 'fullSpanContent')) {
      const fullSpanLabel = String(row?.ariaLabel || '').trim();
      // attached: the row above's sub-line (no divider between them, indented, joined by a connector).
      const attached = row?.attached === true ? ' compact-data-table-row--attached' : '';
      return `<div role="row" class="compact-data-table-row compact-data-table-row--full-span${attached}${rowClassName ? ` ${rowClassName}` : ''}" data-cdt-row-key="${escapeHtml(row?.key || '')}"${dataAttributes}${fullSpanLabel ? ` aria-label="${escapeHtml(fullSpanLabel)}"` : ''}><div role="cell" data-cdt-full-span>${row.fullSpanContent || ''}</div></div>`;
    }
    return `<div role="row" class="compact-data-table-row${rowClassName ? ` ${rowClassName}` : ''}" data-cdt-row-key="${escapeHtml(row?.key || '')}"${dataAttributes}${selected}${disabled}${busy}>${columns.map((column) => (
      buildCell(column, row?.cells?.[column.key] || '', 'cell')
    )).join('')}</div>`;
  }).join('');
}

function buildCompactDataTable(config = {}) {
  const { columns, headerMode, mobile, ariaLabel, tableId, buildCell } = compactDataTableShape(config);
  const rows = Array.isArray(config.rows) ? config.rows : [];
  const density = config.density === 'default' ? 'default' : 'compact';
  const overflow = config.overflow === 'local' ? 'local' : 'none';
  const frame = ['outline', 'inset', 'none'].includes(config.frame) ? config.frame : 'inset';
  const gridColumns = String(config.columns || '').trim();
  const actionTrack = String(config.actionTrackWidth || '').trim();
  const styleParts = [];
  if (gridColumns) styleParts.push(`--cdt-columns: ${gridColumns}`);
  if (mobile === 'grouped' && config.mobileColumns) {
    styleParts.push(`--cdt-mobile-columns: ${String(config.mobileColumns).trim()}`);
  }
  if (actionTrack) styleParts.push(`--cdt-action-track: ${actionTrack}`);
  const style = styleParts.length ? ` style="${escapeHtml(styleParts.join('; '))}"` : '';
  const selection = config.selection === 'single' ? 'single' : 'none';
  // mobileHeaders 'hidden': a phone layout whose rows read on their own (one summary cell) keeps its headers for
  // screen readers only.
  const mobileHeaders = config.mobileHeaders === 'hidden' ? ' data-cdt-mobile-headers="hidden"' : '';

  const header = headerMode === 'absent'
    ? ''
    : `<div role="row" class="compact-data-table-header">${columns
      .map((column) => (
        column.header === 'absent'
          ? `<div data-cdt-column="${escapeHtml(column.key || '')}"${column.action ? ' data-cdt-action' : ''}${mobile === 'grouped' && ['desktop', 'mobile'].includes(column.visibility) ? ` data-cdt-visibility="${column.visibility}"` : ''} aria-hidden="true"></div>`
          : buildCell(column, escapeHtml(column.label || ''), 'columnheader')
      ))
      .join('')}</div>`;
  const body = buildCompactDataTableRowsHtml(config);
  const empty = !rows.length
    ? `<div data-cdt-empty>${config.emptyHtml || ''}</div>`
    : '';
  const helper = config.helperHtml ? `<div data-cdt-helper>${config.helperHtml}</div>` : '';
  return `<div class="compact-data-table" id="${escapeHtml(tableId)}" role="table"${ariaLabel ? ` aria-label="${escapeHtml(ariaLabel)}"` : ''} data-cdt-headers="${headerMode}" data-cdt-density="${density}" data-cdt-overflow="${overflow}" data-cdt-mobile="${mobile}" data-cdt-frame="${frame}" data-cdt-selection="${selection}"${mobileHeaders}${style}>${header}<div role="rowgroup" class="compact-data-table-body">${body}</div>${empty}${helper}</div>`;
}

function buildCompactDataTableDisclosure(config = {}) {
  const className = String(config.className || '').split(/\s+/).filter(value => /^[a-zA-Z0-9_-]+$/.test(value)).join(' ');
  const summaryClassName = String(config.summaryClassName || '').split(/\s+/).filter(value => /^[a-zA-Z0-9_-]+$/.test(value)).join(' ');
  const contentClassName = String(config.contentClassName || '').split(/\s+/).filter(value => /^[a-zA-Z0-9_-]+$/.test(value)).join(' ');
  const attributes = Object.entries(config.attributes || {}).map(([name, value]) => (
    /^[a-zA-Z][a-zA-Z0-9_-]*$/.test(name) ? ` ${name}="${escapeHtml(value)}"` : ''
  )).join('');
  // 'inline': a fold inside running content, its chevron before the name and pointing right while closed.
  const inline = config.variant === 'inline' ? ' utility-section-toggle--inline' : '';
  const summaryAttributes = Object.entries(config.summaryAttributes || {}).map(([name, value]) => (
    /^[a-zA-Z][a-zA-Z0-9_-]*$/.test(name) ? ` ${name}="${escapeHtml(value)}"` : ''
  )).join('');
  return `<details${className ? ` class="${className}"` : ''}${config.open ? ' open' : ''}${attributes}><summary class="utility-section-toggle${inline}${summaryClassName ? ` ${summaryClassName}` : ''}"${summaryAttributes}><svg class="utility-section-chevron" viewBox="0 0 16 16" width="14" height="14" fill="currentColor" aria-hidden="true"><path d="m5 4 6 4-6 4z"/></svg>${config.summaryHtml || ''}</summary><div${contentClassName ? ` class="${contentClassName}"` : ''}>${config.contentHtml || ''}</div></details>`;
}

// FactSheet: what is known of one thing (a release), a name and its value in each row, in the table's own frame and rows.
// ``facts``: [name, value as HTML]; one without a value has no row, and a sheet without rows is not drawn.
function buildFactSheetHtml({ label, facts = [], id = '' } = {}) {
  const rows = facts.filter(([, value]) => value).map(([name, value]) => ({ key: name, cells: {
    fact: `<span class="fact-sheet__name">${escapeHtml(name)}</span>`, value: `<span class="fact-sheet__value">${value}</span>`,
  } }));
  return rows.length ? `<div class="fact-sheet">${buildCompactDataTable({ id, ariaLabel: label, headers: 'absent', density: 'default', frame: 'outline',
    mobile: 'grouped', columns: '104px minmax(0,1fr)', mobileColumns: '84px minmax(0,1fr)',
    columnsConfig: [{ key: 'fact', label: 'Fact' }, { key: 'value', label: 'Value' }], rows })}</div>` : '';
}

// One choice of a single-selection table: a native radio (keyboard and form state) drawn as the app's blue
// selection check, the cover picker's mark, beside the row's label. `attributes` go on the radio.
function buildCompactDataTableChoice({ name, value, checked = false, labelHtml = '', ariaLabel = '', attributes = {} } = {}) {
  const extra = Object.entries(attributes).map(([key, attribute]) => (
    /^[a-z0-9-]+$/.test(key) ? ` ${key}="${escapeHtml(attribute ?? '')}"` : '')).join('');
  return `<label class="compact-data-table-choice"><input class="compact-data-table-choice__input" type="radio" name="${escapeHtml(name)}" value="${escapeHtml(value)}"${checked ? ' checked' : ''}${ariaLabel ? ` aria-label="${escapeHtml(ariaLabel)}"` : ''}${extra}><span class="compact-data-table-check" aria-hidden="true">&#10003;</span><span class="compact-data-table-choice__label">${labelHtml}</span></label>`;
}
