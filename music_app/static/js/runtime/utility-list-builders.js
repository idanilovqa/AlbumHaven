function buildUtilityLogHistoryListItem(item, selected) {
  return window.NavigationTree.renderItem({ action: true, variant: 'panel', key: String(item.id), selected,
    label: item.action || 'Activity', subtitle: [item.artist, item.album, item.title].filter(Boolean).join(' · ') || item.source || '',
    year: formatLogHistoryTimestamp(item.timestamp), attributes: { 'data-utility-log-history-id': String(item.id) } });
}

function buildUtilityLogHistoryDetail(item) {
  return buildConsoleLog(item ? [item] : []);
}

function getSelectedUtilityLoop() {
  return (state.utility.loops || []).find((item) => String(item.id || '') === String(state.utility.selectedLoopId || '')) || null;
}

function getSelectedUtilityLoopGroup() {
  const groups = groupUtilityLoops(state.utility.loops || []);
  const selectedGroupKey = String(state.utility.selectedLoopGroupKey || '');
  if (selectedGroupKey) {
    const direct = groups.find((group) => String(group?.key || '') === selectedGroupKey);
    if (direct) return direct;
  }
  const selectedLoop = getSelectedUtilityLoop();
  const selectedKey = selectedLoop ? buildUtilityLoopGroupKey(selectedLoop) : '';
  return groups.find((group) => String(group?.key || '') === selectedKey) || null;
}

function getFilteredUtilityLoops() {
  const query = String(state.utility.loopsSearchQuery || '').trim().toLocaleLowerCase();
  const loops = state.utility.loops || [];
  return query ? loops.filter(loop => [loop.name, loop.title, loop.artist, loop.album]
    .some(value => String(value || '').toLocaleLowerCase().includes(query))) : loops;
}

function buildUtilityLoopMoveActions(loop) {
  if (!canReorderUtilityLoop(loop)) return '';
  return `<span class="utility-loop-reorder-actions" role="group" aria-label="Reorder ${escapeHtml(loop.name || 'Saved loop')}">${['up', 'down'].map(direction => window.ButtonComponent.renderButton({
    label: `Move ${direction}`, size: 'small', ariaLabel: `Move ${loop.name || 'Saved loop'} ${direction}`,
    attributes: { 'data-move-utility-loop': loop.id, 'data-loop-move-direction': direction },
  })).join('')}</span>`;
}

function buildUtilityLoopEntry(loop) {
  const mediaSrc = `/loops/media/${encodeURIComponent(loop.id || '')}`;
  const loopId = escapeHtml(loop.id || '');
  const repeatEnabled = Boolean(state.utility.loopRepeatEnabled) && String(state.utility.selectedLoopId || '') === String(loop.id || '');
  return `
    <section class="utility-loop-entry ${repeatEnabled ? 'is-active' : ''}" data-utility-loop-entry="${escapeHtml(loop.id || '')}" data-loop-song-key="${escapeHtml(buildUtilityLoopGroupKey(loop))}" draggable="${canReorderUtilityLoop(loop)}">
      ${buildUtilityLoopMoveActions(loop)}
      <div class="utility-loop-heading">
        <span class="utility-loop-drag-handle" aria-hidden="true">⋮⋮</span>
        <h3 class="utility-detail-title">${escapeHtml(loop.name || 'Saved loop')}</h3>
        <span class="utility-loop-original-times"><span>Original timestamps</span><strong>${loop.original_start_seconds != null && loop.original_end_seconds != null ? `${formatLoopTime(loop.original_start_seconds, true)} – ${formatLoopTime(loop.original_end_seconds, true)}` : 'Unavailable'}</strong></span>
        ${state.utility.allowedActions?.['library.loops.delete'] === true ? window.ButtonComponent.renderActionButton({ icon: 'delete', semantic: 'destructive', ariaLabel: `Delete ${loop.name || 'Saved loop'}`, title: `Delete ${loop.name || 'Saved loop'}`, className: 'utility-loop-remove', attributes: { 'data-delete-saved-loop': loop.id || '' } }) : ''}
      </div>
      <div class="utility-loop-shell" data-utility-loop-shell="${escapeHtml(loop.id || '')}">
        <audio class="utility-loop-audio" data-loop-audio="${escapeHtml(loop.id || '')}" data-original-src="${mediaSrc}" data-loop-duration="${Math.max(0, Number(loop.duration_seconds) || 0)}" src="${mediaSrc}" preload="none"></audio>
        ${renderPlaybackControlCluster({
          variant: 'saved-loop',
          ownerId: `saved-loop-${String(loop.id || '')}`,
          loopId: String(loop.id || ''),
        })}
        <div class="utility-loop-main" data-saved-loop-main-surface="${loopId}">
          <div class="utility-loop-player-top-row" data-loop-player-top-row>
            <div class="utility-loop-control utility-loop-pitch-control" data-loop-pitch-control="${loopId}" data-loop-pitch-controls="${loopId}" aria-label="Pitch shift">
              <button type="button" data-loop-pitch-step="-1" aria-label="Lower pitch">-</button>
              <span data-loop-pitch-value>0 pst</span>
              <button type="button" data-loop-pitch-step="1" aria-label="Raise pitch">+</button>
            </div>
            <div class="utility-loop-time" data-loop-time="${loopId}">0:00 / 0:00</div>
          </div>
          <div class="utility-loop-timeline-wrap">
            <canvas class="utility-loop-stereo-waveform" data-loop-stereo-waveform="${loopId}" aria-hidden="true" hidden></canvas>
            <input class="utility-loop-timeline" type="range" data-loop-timeline="${escapeHtml(loop.id || '')}" min="0" max="100" step="0.01" value="0" aria-label="Playback position">
            <div class="loop-range-surface" data-loop-range-owner="saved-loop-${loopId}" data-loop-range-surface hidden>
              <canvas class="utility-saved-loop-waveform" data-loop-range-waveform aria-hidden="true"></canvas>
              <div class="loop-range-selection"></div>
              <button class="loop-range-handle is-start" type="button" role="slider" data-loop-range-handle="start" aria-label="Loop start"></button>
              <button class="loop-range-handle is-end" type="button" role="slider" data-loop-range-handle="end" aria-label="Loop end"></button>
            </div>
          </div>
        </div>
        <button class="utility-loop-repeat ${repeatEnabled ? 'is-active' : ''}" type="button" data-toggle-loop-repeat="${escapeHtml(loop.id || '')}" aria-pressed="${repeatEnabled ? 'true' : 'false'}" aria-label="${repeatEnabled ? 'Disable repeat' : 'Enable repeat'}" title="${repeatEnabled ? 'Disable repeat' : 'Enable repeat'}">&#8635;</button>
        ${window.ButtonComponent.renderButton({ label: 'Pitch 0', size: 'small', className: 'utility-loop-pitch-button', ariaLabel: 'Pitch shift', attributes: { 'data-loop-pitch-value-button': loop.id || '', 'aria-haspopup': 'menu', 'aria-expanded': 'false' } })}
        <div class="utility-loop-speed-menu utility-loop-pitch-menu" data-loop-pitch-menu="${loopId}" role="menu" aria-label="Pitch shift" hidden>
          ${Array.from({ length: 25 }, (_, index) => index - 12).map(value => `<button type="button" role="menuitemradio" aria-checked="${value === 0}" data-loop-pitch-option="${value}">${value === 0 ? 'Original pitch' : `${value > 0 ? '+' : ''}${value} semitones`}</button>`).join('')}
        </div>
        <div class="utility-loop-speed-control" data-loop-speed-control="${escapeHtml(loop.id || '')}" aria-label="Playback speed">
          <button class="utility-loop-speed-step" type="button" data-loop-speed-step="-0.05" aria-label="Decrease speed">-</button>
          <button class="utility-loop-speed-value" type="button" data-loop-speed-value-button="${escapeHtml(loop.id || '')}" aria-label="Playback speed" aria-haspopup="menu" aria-expanded="false">1x</button>
          <button class="utility-loop-speed-step" type="button" data-loop-speed-step="0.05" aria-label="Increase speed">+</button>
          <div class="utility-loop-speed-menu" data-loop-speed-menu="${escapeHtml(loop.id || '')}" hidden>
            <button type="button" data-loop-speed-option="0.25">0.25x</button>
            <button type="button" data-loop-speed-option="0.50">0.5x</button>
            <button type="button" data-loop-speed-option="0.75">0.75x</button>
            <button type="button" data-loop-speed-option="1.00">1x</button>
            <button type="button" data-loop-speed-option="1.25">1.25x</button>
            <button type="button" data-loop-speed-option="1.50">1.5x</button>
            <button type="button" data-loop-speed-option="1.75">1.75x</button>
            <button type="button" data-loop-speed-option="2.00">2x</button>
          </div>
        </div>
      </div>
    </section>
  `;
}

function buildUtilityLoopDetail(loopGroup, selectedLoop = null) {
  const group = loopGroup;
  if (!group || !Array.isArray(group.loops) || !group.loops.length) {
    return '<div class="utility-empty-state">Select a saved song to inspect its loops.</div>';
  }
  const representative = group.representativeLoop || group.loops[0];
  const coverHtml = buildUtilityAlbumArtbox(representative, {
    label: `Artwork for ${representative.title || representative.name || 'loop'}`, interactive: true,
  });
  const loopsToRender = group.loops;
  const headerTitle = representative.title || representative.name || 'Saved loops';
  const artistLine = representative.artist || '';
  const albumLine = representative.album || '';
  const yearLine = representative.year ? String(representative.year) : '';
  return `
    <div class="utility-loop-detail utility-loop-group-detail">
      <div class="utility-loop-detail-header">
        <div class="utility-detail-cover utility-loop-sticky-cover">${coverHtml}</div>
        <div class="utility-loop-group-summary">
          <div>
            <h3 class="utility-detail-title">${escapeHtml(headerTitle)}</h3>
            <div class="utility-detail-meta">${escapeHtml(artistLine || 'Unknown artist')}</div>
            <div class="utility-detail-meta">${escapeHtml(albumLine || 'Unknown album')}</div>
            ${yearLine ? `<div class="utility-detail-meta">${escapeHtml(yearLine)}</div>` : ''}
          </div>
          <div class="utility-detail-meta">${escapeHtml(`${group.loops.length} saved loop${group.loops.length === 1 ? '' : 's'}`)}</div>
        </div>
      </div>
      <div class="utility-loop-group-main">
        <div class="utility-loop-entry-list" data-loop-panel-song="${escapeHtml(group.key || '')}">${loopsToRender.map((loop) => buildUtilityLoopEntry(loop)).join('')}</div>
      </div>
    </div>
  `;
}

function buildUtilityAppearanceListItem(key, title, subtitle, selected) {
  return `
    <button class="utility-list-item ${selected ? 'is-active' : ''}" type="button" data-utility-appearance-key="${escapeHtml(key)}">
      <span class="utility-list-item-title">${escapeHtml(title)}</span>
      <span class="utility-list-item-meta">${escapeHtml(subtitle)}</span>
    </button>
  `;
}

function buildUtilityAppearanceDetail() {
  return `
    <div class="utility-rule-detail">
      <div data-appearance-seekbar-editor></div>
    </div>
  `;
}

function buildUtilityIntegrationListItem(item, selected) {
  return window.NavigationTree.renderItem({
    action: true, variant: 'panel', key: String(item?.key || ''), selected,
    label: item?.title || 'Integration',
    attributes: { 'data-utility-integration-key': String(item?.key || '') },
  });
}

function buildLastfmTimeZoneOptions(selectedTimeZone) {
  const selected = String(selectedTimeZone || '').trim();
  const detectedTimeZone = getDetectedBrowserTimeZone();
  const supported = new Set(getSupportedBrowserTimeZones());
  if (detectedTimeZone) supported.add(detectedTimeZone);
  if (selected) supported.add(selected);
  return Array.from(supported)
    .sort((left, right) => left.localeCompare(right, undefined, { sensitivity: 'base' }))
    .map((timeZone) => `<option value="${escapeHtml(timeZone)}" ${timeZone === selected ? 'selected' : ''}>${escapeHtml(timeZone)}</option>`)
    .join('');
}

// A settings section heading: the PF section title followed by the gallery divider line.
function buildUtilitySectionHeading(title, id = '') {
  return `<h4 class="utility-section-heading"${id ? ` id="${escapeHtml(id)}"` : ''}><span class="utility-detail-section-title">${escapeHtml(title)}</span><span class="gallery-divider__line" aria-hidden="true"></span></h4>`;
}

// A subsection label under a section heading, in the gallery's release-type group style.
function buildUtilitySubsectionLabel(title, id = '') {
  return `<h5 class="subsection-label"${id ? ` id="${escapeHtml(id)}"` : ''}><span>${escapeHtml(title)}</span></h5>`;
}

// The numbers of the Scrobbling page as it shows them, for its render and for a read that replaces only them.
function describeLastfmNumbers(item) {
  const scrobbleState = state.utility.lastfmScrobbles || {};
  const summary = scrobbleState.summary;
  const statistics = summary?.playback_statistics ?? item.playback_statistics;
  const count = key => (statistics && Number.isFinite(Number(statistics[key])) ? String(statistics[key]) : 'Unavailable');
  const seconds = statistics ? Number(statistics.total_listening_seconds) : NaN;
  const minutes = Math.floor(seconds / 60), hours = Math.floor(minutes / 60);
  const pending = summary?.pending ?? item.pending_scrobble_count ?? 0;
  return {
    fullPlays: count('full_plays'),
    partialPlays: count('partial_plays'),
    listeningTime: Number.isFinite(seconds) && seconds >= 0
      ? `${hours ? `${hours} ${hours === 1 ? 'hour' : 'hours'} ` : ''}${minutes % 60} ${minutes % 60 === 1 ? 'minute' : 'minutes'}` : 'Unavailable',
    scrobbled: `Scrobbled: ${summary?.scrobbled ?? item.listen_history_count ?? 0}`,
    pending: `Pending: ${pending}`,
    submitDisabled: Boolean(scrobbleState.submitting) || Number(pending) <= 0 || summary?.can_submit !== true,
  };
}

function buildUtilityIntegrationDetail(item) {
  const button = options => window.ButtonComponent.renderButton(options);
  if (item?.key === 'library') return buildUtilityLibrarySettingsDetail(item);
  if (item?.key === 'local_playlist_import') {
    return `<div class="utility-rule-detail">${buildUtilitySectionHeading('Import Local Playlist')}<div class="settings-integration-actions">${button({ label: 'Import', disabled: true, attributes: { 'data-local-playlist-import': '1' } })}</div></div>`;
  }
  if (item?.key === 'foobar') {
    const format = state.utility.foobarFormat || 'Playback Statistics XML';
    return `<div class="utility-rule-detail">
      <section class="library-settings-section">${buildUtilitySectionHeading('Foobar2000')}<label class="lastfm-inline-field"><span>SQLite database</span><input class="utility-search-input" type="text" placeholder="SQLite database path" disabled aria-describedby="foobar-unavailable"></label>
      <div class="settings-integration-actions">${button({ label: 'Save', variant: 'primary', disabled: true })}</div></section>
      <section class="library-settings-section">${buildUtilitySectionHeading('Import playback history')}<div class="settings-integration-actions">
      ${button({ label: format, attributes: { 'data-foobar-format-trigger': '1', 'aria-haspopup': 'menu', 'aria-expanded': 'false' } })}
      ${button({ label: 'Import', disabled: true, attributes: { 'data-foobar-import': '1' } })}</div>
      <p id="foobar-unavailable">Import is unavailable in this build. Setup instructions and export references are available.</p>
      <div class="settings-integration-actions">${button({ label: 'Read setup instructions', attributes: { 'data-foobar-help': '1' } })}</div></section></div>`;
  }
  if (!item || item.key !== 'lastfm') return '<div class="utility-empty-state">Select an integration.</div>';
  const draft = state.utility.integrationDrafts?.lastfm || {};
  const enabled = item.api_configured && !item.connected;
  const scrobbleState = state.utility.lastfmScrobbles || {};
  const summary = scrobbleState.summary;
  const numbers = describeLastfmNumbers(item);
  const tooOld = Number(summary?.too_old) || 0;
  const lastfmTotal = formatLastfmTotal(scrobbleState);
  const scrobbleStatus = item.connected ? `<div class="lastfm-scrobble-status" aria-label="Last.fm scrobble status">
      <p data-lastfm-scrobbled>${escapeHtml(numbers.scrobbled)}</p>
      <p data-lastfm-total>LastFM Total: ${escapeHtml(lastfmTotal)}</p>
      <p data-lastfm-pending>${escapeHtml(numbers.pending)}</p>
      ${tooOld ? `<p data-lastfm-too-old>Too old for Last.fm: ${escapeHtml(String(tooOld))}. Listened more than 14 days ago; Last.fm no longer accepts it</p>` : ''}
    </div>` : '';
  const submitScrobbles = item.connected ? `<div class="settings-lastfm-submit-action">${button({
    label: scrobbleState.submitting ? 'Submitting...' : 'Submit',
    disabled: numbers.submitDisabled,
    attributes: { 'data-submit-lastfm-scrobbles': '1' },
  })}</div>` : '';
  return `<div class="utility-rule-detail">
    <section class="library-settings-section">${buildUtilitySectionHeading('Scrobbling')}
    <p class="settings-lastfm-identity">Last.FM
      ${item.connected ? '<span class="settings-connected-status"><span aria-hidden="true">&#10003;</span><span>Connected</span></span>' : ''}</p>
    ${scrobbleStatus}
    <form class="lastfm-integration-form" data-lastfm-integration-form="1"><div class="lastfm-credentials-grid">
      <label class="lastfm-inline-field"><span>Username</span><input class="utility-search-input" type="text" value="${escapeHtml(draft.username || item.username || '')}" data-lastfm-field="username" autocomplete="username" placeholder="Username or email" ${enabled ? '' : 'disabled'}></label>
      <label class="lastfm-inline-field"><span>Password</span><input class="utility-search-input" type="password" value="${escapeHtml(draft.password || '')}" data-lastfm-field="password" autocomplete="current-password" placeholder="${item.connected ? 'Disconnect to reconnect' : 'Password'}" ${enabled ? '' : 'disabled'}></label></div>
      <div class="settings-integration-actions">${button({ label: 'Connect Last.FM', type: 'submit', disabled: !enabled, attributes: { 'data-save-lastfm-integration': '1' } })}
      ${button({ label: 'Disconnect', disabled: !item.connected, attributes: { 'data-disconnect-lastfm-integration': '1' } })}</div></form>
      ${!item.api_configured ? '<p class="utility-rule-album-meta">Last.FM connection is unavailable on this server.</p>' : ''}</section>
      <section class="library-settings-section settings-playback-statistics">${buildUtilitySectionHeading('Playback statistics')}<dl><div><dt>Full plays</dt><dd>${escapeHtml(numbers.fullPlays)}</dd></div><div><dt>Partial plays</dt><dd>${escapeHtml(numbers.partialPlays)}</dd></div><div><dt>Total listening time</dt><dd>${escapeHtml(numbers.listeningTime)}</dd></div></dl></section>
      ${submitScrobbles}</div>`;
}

// The last known Last.fm total stays on screen while a fresher one is fetched.
function formatLastfmTotal(scrobbleState) {
  const total = scrobbleState?.summary?.lastfm_total ?? scrobbleState?.rememberedTotal;
  if (total != null) return String(total);
  return scrobbleState?.loading || scrobbleState?.refreshingTotal ? 'Loading...' : 'Unavailable';
}

function matchesUtilityRuleSearch(item) {
  const query = String(state.utility.rulesSearchQuery || '').trim().toLocaleLowerCase();
  if (!query) return true;
  return [item?.name, item?.artist, item?.album_artist, item?.album, item?.title,
    item?.filename, item?.year, item?.edition, item?.problem_reason, item?.reason]
    .filter(value => value !== null && value !== undefined)
    .join(' ').toLocaleLowerCase().includes(query);
}

function buildVersionExceptionRuleDetail(rule) {
  const albums = (Array.isArray(rule?.albums) ? rule.albums : []).filter(matchesUtilityRuleSearch);
  const table = albums.length ? buildUtilityCompactTable({
    id: 'version-exceptions', ariaLabel: 'Version exceptions',
    columns: 'minmax(220px,1fr) minmax(180px,1fr) 110px',
    columnsConfig: [{ key: 'target', label: 'Artist / Album' }, { key: 'effect', label: 'Rule' }, { key: 'action', label: 'Actions', header: 'screen-reader', action: true }],
    headers: 'visible', density: 'compact', overflow: 'local', mobile: 'stack', frame: 'outline', actionTrackWidth: '110px',
    rows: albums.map(album => ({ key: album.key, cells: {
      target: `<span class="utility-rule-target">${buildUtilityAlbumArtbox(album, { label: `Artwork for ${album.name || 'album'}` })}<span><span class="utility-rule-album-title" title="${escapeHtml(album.name || album.key || 'Unknown album')}">${escapeHtml(album.name || album.key || 'Unknown album')}</span><span class="utility-rule-album-meta">${escapeHtml([album.album_artist, album.year].filter(Boolean).join(' · '))}</span></span></span>`,
      effect: escapeHtml(album.edition ? `Edition: ${album.edition}` : 'Excluded from album version tabs'),
      action: ButtonComponent.renderButton({ label: 'Revert rule', className: 'utility-rule-revert', attributes: { 'data-revert-version-exception': album.key || '' } }),
    } })),
  }) : `<p class="utility-detail-meta">${rule?.albums?.length ? 'No version exceptions match your search.' : 'No version exceptions yet.'}</p>`;
  return `<div class="utility-rule-detail"><h3 class="utility-rule-title">${escapeHtml(rule?.title || 'Version exceptions')}</h3><p class="utility-rule-description">${escapeHtml(rule?.description || 'Albums listed here are not counted as versions of another album with the same title.')}</p>${table}</div>`;
}
function buildUtilityCompactTable(config) {
  if (typeof buildCompactDataTable !== 'function') {
    throw new Error('CompactDataTable is not registered.');
  }
  return buildCompactDataTable(config);
}

// The Ignore and Unignore changes the library could not apply after a publication held them back: never
// left showing as pending, they are reported here until the same rule is changed again (6.5, 11-24).
// Owner-approved wording (11-24): one alert per way it failed.
const FAILED_PROBLEM_IGNORE_EXPLANATIONS = {
  error: 'The library could not save it.',
  stuck: 'It was still waiting after the library finished updating.',
};

function problemIgnoreTargetName(item) {
  if (item?.scope === 'album') return String(item.album || item.missing_name || item.row_key || '').trim();
  return String(item?.filename || item?.missing_name || item?.row_key || '').trim();
}

function buildFailedProblemIgnoresAlert() {
  const failed = Array.isArray(state.utility.failedIgnoredRepairs) ? state.utility.failedIgnoredRepairs : [];
  return Object.entries(FAILED_PROBLEM_IGNORE_EXPLANATIONS).map(([kind, explanation]) => {
    const items = failed.filter((item) => (item?.failure_kind === 'stuck' ? 'stuck' : 'error') === kind);
    if (!items.length) return '';
    const named = items.map((item) => `${problemIgnoreTargetName(item)}: ${String(item.problem_reason || '').trim()}.`);
    return buildOnPageAlertHtml({
      severity: 'error',
      title: items.length === 1 ? 'This change wasn\'t applied' : `${items.length} changes weren't applied`,
      message: `${named.join(' ')} ${explanation} Change it again to try once more.`,
    });
  }).join('');
}

// Owner (11-24): a rule whose album or file is no longer in the library, in the Revert rule button's own words.
function buildProblemIgnoreTargetGoneAlert(item) {
  if (item?.target_missing !== true) return '';
  return buildSmallAlertHtml({
    severity: 'warning',
    message: `${problemIgnoreTargetName(item)} is no longer in your library. This rule applies to nothing. Revert rule?`,
  });
}

function buildProblemIgnoresRuleDetail(rule) {
  const albumItems = (Array.isArray(rule?.album_items) ? rule.album_items : []).filter(matchesUtilityRuleSearch);
  const fileItems = (Array.isArray(rule?.file_items) ? rule.file_items : []).filter(matchesUtilityRuleSearch);
  if (Array.isArray(rule?.album_items) || Array.isArray(rule?.file_items)) {
    const columns = 'minmax(220px,.42fr) minmax(180px,.58fr) 88px';
    const columnsConfig = (targetLabel) => [
      { key: 'target', label: targetLabel },
      { key: 'reason', label: 'Reason' },
      { key: 'action', label: 'Actions', header: 'screen-reader', action: true },
    ];
    const table = (items, targetLabel, ariaLabel, id, scope) => buildUtilityCompactTable({
      id,
      ariaLabel,
      columns,
      columnsConfig: columnsConfig(targetLabel),
      headers: 'visible',
      density: 'compact',
      overflow: 'local',
      mobile: 'stack',
      frame: 'outline',
      actionTrackWidth: '88px',
      rows: items.map((item) => {
        const albumDisplay = [item.artist, item.album || item.title, item.year]
          .map((value) => String(value || '').trim())
          .filter(Boolean)
          .join(' - ');
        // Owner (12-03): a rule whose album or file left the library shows as inactive; Revert rule stays enabled.
        const inactive = item?.target_missing === true;
        return {
          key: String(item.row_key || ''),
          ariaBusy: Boolean(item.pending),
          cells: {
            target: { ariaDisabled: inactive, content: `<div class="utility-rule-album-title">${escapeHtml(
              scope === 'album' ? (albumDisplay || 'Unknown album') : (item.filename || 'Unknown file'),
            )}</div>${scope === 'file' && item.album ? `<div class="utility-rule-album-meta">${escapeHtml(item.album)}</div>` : ''}${buildProblemIgnoreTargetGoneAlert(item)}` },
            reason: { ariaDisabled: inactive, content: `<span class="utility-track-problem-chip utility-rule-problem-chip">${escapeHtml(item.problem_reason || item.reason || '')}</span>` },
            action: `<button class="button utility-rule-revert" type="button" data-revert-problem-ignore="${escapeHtml(item.row_key || '')}" ${item.pending ? 'aria-busy="true" disabled' : ''}>Revert rule</button>`,
          },
        };
      }),
    });
    return `
      <div class="utility-rule-detail utility-problem-exclusions-detail">
        <h3 class="utility-rule-title">${escapeHtml(rule?.title || 'Problem exclusions')}</h3>
        <p class="utility-rule-description">${escapeHtml(rule?.description || 'Album or file problems excluded from Problematic Files.')}</p>
        ${buildFailedProblemIgnoresAlert()}
        ${!albumItems.length && !fileItems.length ? `<p class="utility-detail-meta">${rule.album_items?.length || rule.file_items?.length ? 'No problem exclusions match your search.' : 'No problem exclusions yet.'}</p>` : ''}
        ${albumItems.length ? `<section class="utility-problem-exclusion-group">
          <h4 class="utility-detail-section-title">ALBUM EXCLUSIONS</h4>
          ${table(albumItems, 'Artist / Album', 'Album exclusions', 'problem-exclusions-album', 'album')}
        </section>` : ''}
        ${fileItems.length ? `<section class="utility-problem-exclusion-group">
          <h4 class="utility-detail-section-title">FILE EXCLUSIONS</h4>
          ${table(fileItems, 'Filename', 'File exclusions', 'problem-exclusions-file', 'file')}
        </section>` : ''}
      </div>
    `;
  }
  const items = (Array.isArray(rule?.items) ? rule.items : []).filter(matchesUtilityRuleSearch);
  const groups = groupProblemIgnoreItems(items);
  const rows = groups.length
    ? groups.map((group) => {
      const content = `
        <div class="utility-rule-album-list">
          ${group.items.map((item) => {
            const title = item.filename || item.row_key || 'Unknown file';
            const reason = String(item.problem_reason || '').trim();
            return `
              <div class="utility-rule-album-row utility-rule-problem-row">
                <div class="utility-rule-album-main">
                  <div class="utility-rule-album-title">${escapeHtml(title)}</div>
                  ${reason ? `<div class="utility-rule-problem-labels"><span class="utility-track-problem-chip utility-rule-problem-chip">${escapeHtml(reason)}</span></div>` : ''}
                </div>
                <button class="button utility-rule-revert" type="button" data-revert-problem-ignore="${escapeHtml(item.row_key || '')}" ${item.pending ? 'aria-busy="true" disabled' : ''}>Revert rule</button>
              </div>
            `;
          }).join('')}
        </div>
      `;
      return buildUtilityCollapsibleSection(
        `rule-problem-ignore:${group.key}`,
        getProblemIgnoreGroupTitle(group),
        content,
      );
    }).join('')
    : '<div class="utility-empty-state">No album or file problems are currently excluded.</div>';
  return `
    <div class="utility-rule-detail">
      <h3 class="utility-rule-title">${escapeHtml(rule?.title || 'Problem exclusions')}</h3>
      <p class="utility-rule-description">${escapeHtml(rule?.description || 'Album or file problems excluded from Problematic Files.')}</p>
      ${buildFailedProblemIgnoresAlert()}
      <div class="utility-rule-album-list">${rows}</div>
    </div>
  `;
}

function buildUtilityRuleDetail(rule) {
  if (!rule) {
    return '<div class="utility-empty-state">Select a rule to inspect where it is applied.</div>';
  }
  if (rule.key === 'version-exceptions') {
    return buildVersionExceptionRuleDetail(rule);
  }
  if (rule.key === 'problem-ignores') {
    return buildProblemIgnoresRuleDetail(rule);
  }
  return '<div class="utility-empty-state">No detail view is available for this rule yet.</div>';
}

function openAlbumOnDiscogs(album) {
  if (!album) {
    showRepairAlert('No album selected for Discogs search.', 'error');
    return;
  }
  // Owner 2026-11-16: a known Discogs artist opens its page; only an unknown one falls back to a search.
  window.open(album.musicbrainz_artist?.discogs_url || buildDiscogsSearchUrl(album), '_blank', 'noopener,noreferrer');
}

function buildMusicBrainzReleaseSearchUrl(album) {
  // Owner 2026-11-16: a certain MusicBrainz artist opens its page; only an unknown one falls back to a search.
  if (album?.musicbrainz_artist?.musicbrainz_url) return album.musicbrainz_artist.musicbrainz_url;
  const query = [album?.album_artist, album?.name, album?.year]
    .map(value => String(value ?? '').trim()).filter(Boolean).join(' ');
  return `https://musicbrainz.org/search?query=${encodeURIComponent(query)}&type=release&method=indexed`;
}

// A detail's Discogs and MusicBrainz buttons, drawn once, in its header: each opens the page a finding of the
// detail names (the album's release on MusicBrainz, the edition Discogs lists), else, with `search`, a search for the album.
function buildDetailServiceLinksHtml(album, { search = false } = {}) {
  const release = [album?.musicbrainz_edition_gaps, album?.musicbrainz_edition_mapping, album?.musicbrainz_copied_lengths,
    album?.musicbrainz_tracks_to_combine, album?.musicbrainz_one_file].map((finding) => finding?.musicbrainz_url).find(Boolean);
  const page = (service, href) => (href
    ? ButtonComponent.renderExternalServiceLink({ service, variant: 'icon', subject: 'this edition', href }) : '');
  return [
    page('musicbrainz', release)
      || (search ? ButtonComponent.renderActionButton({ ariaLabel: 'Find on MusicBrainz', title: 'Find on MusicBrainz', presentation: 'bare', className: 'ui-external-link--musicbrainz', iconClass: 'ui-external-link__icon', attributes: { 'data-open-musicbrainz-url': buildMusicBrainzReleaseSearchUrl(album) } }) : ''),
    page('discogs', album?.musicbrainz_edition_missing?.discogs_url)
      || (search ? ButtonComponent.renderActionButton({ ariaLabel: 'Find on Discogs', title: 'Find on Discogs', presentation: 'bare', className: 'ui-external-link--discogs', iconClass: 'ui-external-link__icon', attributes: { 'data-find-on-discogs': '1' } }) : ''),
  ].join('');
}

function buildUtilityCollapsibleSection(sectionKey, title, contentHtml) {
  const collapsed = Boolean(state.utility.collapsedSections?.[sectionKey]);
  const cardClass = String(sectionKey || '').startsWith('rule-problem-ignore:') ? ' utility-detail-section-card' : '';
  return `
    <div class="utility-detail-section${cardClass} ${collapsed ? 'is-collapsed' : ''}">
      <button class="utility-section-toggle" type="button" data-utility-section-toggle="${escapeHtml(sectionKey)}" aria-expanded="${collapsed ? 'false' : 'true'}">
        <span class="utility-section-chevron" aria-hidden="true">›</span>
        <span class="utility-detail-section-title">${escapeHtml(title)}</span>
      </button>
      <div class="utility-section-content" ${collapsed ? 'hidden' : ''}>
        ${contentHtml}
      </div>
    </div>
  `;
}

// Problem labels sit under the entry's info block; sectionsHtml (its copies and album
// folders) follows them, before Detected problems.
function buildDetectedProblemsHtml(album, musicBrainzHtml = '', sectionsHtml = '') {
  const albumMissing = String(album?.inventory_status || '').trim().toLowerCase() === 'missing';
  if (albumMissing) {
    const canRemove = Boolean(album?.allowed_actions?.['library.inventory.manage']);
    return `
      <div class="sr-only" data-problem-exclusion-status role="status" tabindex="-1"></div>
      <div class="utility-album-problem-list">
        <div class="utility-problem-level-heading"><span>ALBUM-LEVEL PROBLEMS</span></div>
        <div class="utility-album-problem-content">
          ${buildAlertLabelHtml({ severity: 'error', message: 'Files missing' })}
        </div>
      </div>
      ${sectionsHtml}
      <div class="utility-detail-alert">${buildMissingAlbumDetailsHtml({
        canRemove,
        albumKey: album.key,
        canRescan: false,
        reason: album.missing_reason,
      })}</div>
      ${musicBrainzHtml}
    `;
  }
  const rows = (Array.isArray(album?.track_problem_rows) ? album.track_problem_rows : []).map(row => ({ ...row }));
  const proposals = getVisibleProblemSuggestions(album);
  proposals.forEach(proposal => {
    if (!rows.some(row => row.path === proposal.path)) rows.push({ path: proposal.path, filename: getTrackFileName(proposal), reasons: [], ignorable_reasons: [] });
  });
  // A mixed track list names each foreign song in its own row (the songs come with the entry's labels).
  (Array.isArray(album?.mixed_track_list?.songs) ? album.mixed_track_list.songs : []).forEach(song => {
    const row = rows.find(item => item.path === song.path);
    if (row) row.reasons = [...(row.reasons || []), MIXED_TRACK_LIST_LABEL];
    else rows.push({ path: song.path, filename: String(song.path || '').split(/[\\/]/).pop(), reasons: [MIXED_TRACK_LIST_LABEL], ignorable_reasons: [] });
  });
  // A mixed folder lists its other albums' tracks after this entry's, each with its own problems and values.
  (Array.isArray(album?.folder_neighbor_rows) ? album.folder_neighbor_rows : [])
    .forEach(row => rows.push({ ...row, folderNeighbor: true }));
  // Problem filters narrow the list only; an open entry always shows every problem it has (owner, 2026-11-24).
  const coverReasons = new Set(['Missing cover art', 'Poor art quality']);
  // The tag display toggle switches every repaired value: original mode shows each value as the file holds it,
  // converted mode the repaired value beside it, "original → converted" (owner, 2026-12-01).
  const showConverted = !album?.has_encoding_repairs || state.utility.showRepairedDisplay;
  const repairFor = (path, field) => (Array.isArray(album?.repair_preview_rows) ? album.repair_preview_rows : [])
    .find(repair => repair?.path === path && repair?.field === field) || null;
  const albumRows = Array.isArray(album?.album_problem_rows) ? album.album_problem_rows
    : (album.problem_reasons || []).map(reason => ({ reason, row_key: '' }));
  const albumProblems = albumRows.map(item => {
    const matching = getIgnorableProblemRows(album).filter(row => normalizeProblemFilterReason(row.reason) === normalizeProblemFilterReason(item.reason));
    const keys = matching.map(row => String(row.row_key || '')).filter(Boolean);
    return buildAlertLabelHtml({
      severity: musicBrainzLabelSeverity(item.reason), message: item.reason === 'Missing year' ? 'Missing year' : item.display_reason || item.reason, interactive: true,
      pressed: keys.length > 0 && keys.every(key => state.utility.problemExclusionSelections?.[key]),
      disabled: !keys.length,
      className: 'utility-problem-exclusion-pill',
      attributes: { 'data-album-problem-type': normalizeProblemFilterReason(item.reason), 'data-problem-exclusion-reason': item.reason },
    });
  }).join('') + buildMusicBrainzLabelRowHtml(album, albumRows.map(item => item.reason));
  const tableRows = rows.map((row, rowIndex) => {
    const track = row.folderNeighbor
      ? { title: row.track_title, track_number: row.track_number, artist: row.album_title }
      : displayedRepairedTrack(album, row.path, showConverted);
    const reasons = (row.reasons || []).filter(reason => !coverReasons.has(reason));
    const suggestions = row.folderNeighbor ? [] : proposals.filter(proposal => proposal.path === row.path);
    const neighborSuggestions = row.folderNeighbor && Array.isArray(row.suggested_edits) ? row.suggested_edits : [];
    if (!reasons.length && !suggestions.length) return null;
    return {
      key: String(row.path || ''), dataAttributes: {
        'problematic-track-path': String(row.path || ''),
        ...(row.folderNeighbor ? { 'problematic-folder-neighbor': String(row.album_key || '') } : {}),
      },
      cells: {
        filename: `<span class="utility-track-problem-file" data-problematic-track-path="${escapeHtml(row.path || '')}">${highlightProblematicTrackLabel(formatProblematicTrackLabel(track, row), state.utility.searchQuery)}</span><span class="utility-detail-meta">${escapeHtml([track.artist, row.file_type].filter(Boolean).join(' · '))}</span>`,
        reason: `<span class="utility-track-problem-labels">${reasons.map(reason => {
          const match = (row.ignorable_reasons || []).find(item => item.reason === reason);
          const rowKey = String(match?.row_key || '');
          return buildAlertLabelHtml({
            severity: 'error', message: reason, interactive: true, pressed: Boolean(state.utility.problemExclusionSelections?.[rowKey]),
            disabled: !rowKey, className: 'utility-problem-exclusion-pill',
            attributes: { 'data-problem-exclusion-scope': 'file', 'data-problem-exclusion-row-key': rowKey,
              'data-problem-exclusion-reason': normalizeProblemFilterReason(reason), 'data-problem-exclusion-row-index': rowIndex },
          });
        }).join('')}</span>`,
        // What is wrong with a file nothing can be played from, in the server's own sentence.
        suggested: (row.problem_sentence ? `<span class="utility-detail-meta" data-problem-sentence>${escapeHtml(row.problem_sentence)}</span>` : '') + (suggestions.length ? `<span class="utility-suggestion-labels">${suggestions.map(proposal => buildAlertLabelHtml({
          severity: 'info', message: formatProblemSuggestionLabel(proposal, {
            original: !showConverted && Boolean(repairFor(proposal.path, proposal.field)),
          }), wrap: true, interactive: true,
          pressed: Boolean(state.utility.proposalSelections?.[proposal.id]),
          disabled: !album.allowed_actions?.['library.files.edit_tags'] || Boolean(state.utility.proposalApplyBusy),
          className: 'utility-problem-suggestion', attributes: { 'data-problem-suggestion-id': proposal.id, 'data-label-intent': 'proposal' },
        })).join('')}</span>` : neighborSuggestions.length
          ? `<span class="utility-suggestion-labels">${neighborSuggestions.map(proposal => buildAlertLabelHtml({
            severity: 'info', message: formatProblemSuggestionLabel(proposal), wrap: true,
          })).join('')}</span>`
          : !row.folderNeighbor && reasons.includes('Duplicate files') && buildDuplicateOtherCopiesHtml(album, row)
          || buildProblemCurrentValuesHtml(row.folderNeighbor ? row.current_values : (row.current_values || []).map(item => {
            const repair = repairFor(row.path, item?.field);
            return repair && showConverted ? { ...item, value: `${repair.original} → ${repair.repaired}` } : item;
          }))),
      },
    };
  }).filter(Boolean);
  const table = tableRows.length ? buildUtilityCompactTable({
    id: 'problematic-track-problems', ariaLabel: 'Detected problems',
    columns: 'minmax(180px,1fr) minmax(160px,1fr) minmax(180px,1.2fr)',
    columnsConfig: [{ key: 'filename', label: 'Track / file' }, { key: 'reason', label: 'Problems' }, { key: 'suggested', label: 'Current Value -> Suggested Value' }],
    headers: 'visible', density: 'compact', overflow: 'local', mobile: 'stack', frame: 'outline', rows: tableRows,
  }) : '';
  const separateCandidate = album?.separate_release_candidate;
  const separateKey = String(separateCandidate?.key || '');
  const separateSelected = Boolean(separateKey && state.utility.separateReleaseSelections?.[separateKey]);
  const separateActions = separateKey ? `<label class="utility-separate-release-choice ${separateSelected ? 'is-active' : ''}">
      <input type="checkbox" data-separate-release-key="${escapeHtml(separateKey)}" ${separateSelected ? 'checked' : ''}>
      <span>Separate releases</span><small>${escapeHtml((separateCandidate.years || []).join(' / '))}</small></label>
    ${ButtonComponent.renderButton({ label: 'Apply separate releases', variant: 'primary', className: 'utility-detail-apply', disabled: !separateSelected || !album.allowed_actions?.['library.rules.manage'], attributes: { 'data-open-separate-release-confirm': '1' } })}` : '';
  const selected = Object.values(state.utility.proposalSelections || {}).some(Boolean);
  return `<div class="sr-only" data-problem-exclusion-status role="status" tabindex="-1"></div>
    <div class="utility-album-problem-labels">${albumProblems}</div>
    ${sectionsHtml}
    ${table || musicBrainzHtml ? '<h4 class="utility-detail-section-title">Detected problems</h4>' : ''}
    ${table ? `<div class="utility-detected-table">${table}</div>` : ''}
    ${musicBrainzHtml}
    ${albumProblems || tableRows.length || separateActions || getIgnoredRepairRowKeys().length ? `<div class="utility-detected-actions">
      ${separateActions}
      ${ButtonComponent.renderButton({ label: 'Create Exception', variant: 'primary', className: 'utility-exception-action', disabled: !getIgnoredRepairRowKeys().length || !album.allowed_actions?.['library.rules.manage'], attributes: { 'data-open-exclusion-confirm': '1' } })}
      ${tableRows.length ? ButtonComponent.renderButton({ label: 'Apply', variant: 'primary', className: 'utility-detail-apply', disabled: !selected || !album.allowed_actions?.['library.files.edit_tags'] || !getApplicableProblemSuggestions().length || Boolean(state.utility.proposalApplyBusy), attributes: { 'data-apply-problem-suggestions': '1' } }) : ''}
    </div>` : ''}`;
}

// A Duplicate files row names its song's other copies: the same disc, track number and title
// in another copy of the Duplicate copies table, each a text link that opens that copy.
function buildDuplicateOtherCopiesHtml(album, row, idPrefix = 'problematic-duplicate-review') {
  const copies = Array.isArray(album?.duplicate_copy_review) ? album.duplicate_copy_review : [];
  const tracksOf = copy => (Array.isArray(copy?.tracks) ? copy.tracks : []);
  const fileName = String(row?.filename || '');
  const own = copies.flatMap(copy => tracksOf(copy).map(track => ({ copy, track })))
    .find(({ track }) => (track.path && track.path === row?.path) || (!track.path && track.file_name === fileName));
  if (!own || own.track.track_number == null) return '';
  const songKey = track => [track.disc_number || 1, track.track_number, String(track.title || '').trim().toLocaleLowerCase()].join('|');
  const key = songKey(own.track);
  const links = copies.filter(copy => copy !== own.copy).flatMap(copy => tracksOf(copy)
    .filter(track => track.track_number != null && songKey(track) === key)
    .slice(0, 1)
    .map(track => `<span class="duplicate-copy-link"><button class="ui-text-link" type="button" data-open-duplicate-copy="${escapeHtml(`${idPrefix}-${copies.indexOf(copy) + 1}`)}">Copy ${escapeHtml(copy.copy_number)}</button><span class="utility-detail-meta">${escapeHtml([copy.album_title || copy.folder_name, `${track.track_number}. ${track.title || track.file_name || ''}`].filter(Boolean).join(' · '))}</span></span>`));
  return links.length ? `<span class="duplicate-copy-links" data-duplicate-other-copies>Same song in ${links.join('')}</span>` : '';
}

// `options` lists other folder sets in the same tables (an album's folders, for Combine): their copies, the
// section title, each copy's label, whether a copy may be deleted, and actions above the tables.
function buildDuplicateCopyReviewHtml(album, idPrefix = 'problematic-duplicate-review', {
  copies: listed = album?.duplicate_copy_review, title = 'Duplicate copies',
  labelOf = copy => `Copy ${copy.copy_number}`, deletable = true, actionsHtml = '',
} = {}) {
  const copies = Array.isArray(listed) ? listed : [];
  if (copies.length < 2) return '';
  const canDelete = deletable && album?.allowed_actions?.['library.inventory.manage'] === true
    && album?.allowed_actions?.['library.covers.delete'] === true;
  const lengthLabel = (seconds) => {
    if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds < 0) return 'Unknown';
    const total = Math.round(seconds);
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor(total / 60) % 60;
    const remainder = String(total % 60).padStart(2, '0');
    return hours ? `${hours}:${String(minutes).padStart(2, '0')}:${remainder}` : `${minutes}:${remainder}`;
  };
  const meta = (value) => `<span class="duplicate-copy-review__meta">${escapeHtml(value)}</span>`;
  const columnsConfig = [
    { key: 'number', label: '#' }, { key: 'track', label: 'Track / file' },
    { key: 'artist', label: 'Artist' }, { key: 'year', label: 'Year' },
    { key: 'format', label: 'Format' }, { key: 'quality', label: 'Quality' },
    { key: 'length', label: 'Length' },
  ].map(column => ({ ...column, visibility: 'desktop' })).concat([
    { key: 'mobile-track', label: 'Track / file', visibility: 'mobile' },
    { key: 'mobile-technical', label: 'Technical / length', visibility: 'mobile' },
  ]);
  const content = copies.map((copy, copyIndex) => {
    const copyLabel = labelOf(copy);
    const deleteButton = canDelete && copy.copy_ref
      ? ButtonComponent.renderActionButton({
        icon: 'delete',
        semantic: 'destructive',
        ariaLabel: `Permanently delete ${copyLabel} folder`,
        title: `Permanently delete ${copyLabel} folder`,
        className: 'duplicate-copy-review__delete',
        attributes: {
          'data-delete-duplicate-copy': String(copy.copy_number),
          'data-copy-ref': String(copy.copy_ref),
          'data-copy-label': copyLabel,
        },
      }) : '';
    const id = `${idPrefix}-${copyIndex + 1}`;
    const tracks = Array.isArray(copy.tracks) ? copy.tracks : [];
    const table = buildUtilityCompactTable({
      id: `${id}-tracks`, ariaLabel: `${copyLabel} files`,
      headers: 'visible', density: 'compact', frame: 'none', overflow: 'none',
      mobile: 'grouped', mobileColumns: 'minmax(0,1.4fr) minmax(0,1fr)',
      columns: '32px minmax(0,1.5fr) minmax(0,1fr) 44px 54px minmax(0,1.2fr) 54px',
      columnsConfig,
      rows: tracks.map((track, index) => {
        const number = track.track_number ?? '—';
        const position = `${track.disc_number ? `${track.disc_number}.` : ''}${number}`;
        const title = track.title || track.file_name || 'Unknown track';
        const file = track.path || track.file_name || 'Unknown file';
        const artist = track.artist || 'Unknown';
        const year = track.year ?? 'Unknown';
        const format = track.format || 'Unknown';
        const bitDepth = track.bit_depth == null && ['MP3', 'AAC', 'OGG', 'OPUS', 'M4A'].includes(String(format).toUpperCase())
          ? 'Not applicable' : track.bit_depth == null ? 'Unknown' : `${track.bit_depth}-bit`;
        const quality = [
          `Codec: ${track.codec || 'Unknown'}`,
          `Bitrate: ${track.bitrate == null ? 'Unknown' : `${track.bitrate / 1000} kbps`}`,
          `Sample rate: ${track.sample_rate == null ? 'Unknown' : `${track.sample_rate / 1000} kHz`}`,
          `Bit depth: ${bitDepth}`,
        ].map(meta).join('');
        const length = lengthLabel(track.duration_seconds);
        const trackHtml = `<span class="duplicate-copy-review__track-title">${escapeHtml(title)}</span><span class="duplicate-copy-review__meta duplicate-copy-review__path">${escapeHtml(file)}</span>`;
        return { key: String(index + 1), cells: {
          number: escapeHtml(position), track: trackHtml,
          artist: escapeHtml(artist), year: escapeHtml(year), format: escapeHtml(format),
          quality, length: escapeHtml(length),
          'mobile-track': `<span>${escapeHtml(`${position} · ${title}`)}</span>${meta(`${artist} · ${year}`)}${meta(file)}`,
          'mobile-technical': `<span>${escapeHtml(format)}</span>${quality}${meta(`Length: ${length}`)}`,
        } };
      }),
      emptyHtml: 'No track details available.',
    });
    // Native disclosure owns keyboard and open state. New payload markup starts
    // collapsed; CSS-only resize keeps the mounted disclosure intact.
    return buildCompactDataTableDisclosure({
      className: 'duplicate-copy-review__copy',
      summaryClassName: 'duplicate-copy-review__heading',
      contentClassName: 'duplicate-copy-review__content',
      attributes: {
        ...(copy.copy_ref ? { 'data-copy-ref': copy.copy_ref } : {}),
      },
      summaryAttributes: { id },
      summaryHtml: `<span class="duplicate-copy-review__summary"><span><strong>${escapeHtml(copyLabel)}</strong>${copy.album_title ? ` · ${escapeHtml(copy.album_title)}` : ''} · ${escapeHtml(copy.track_count)} ${copy.track_count === 1 ? 'track' : 'tracks'} · ${escapeHtml(lengthLabel(copy.total_duration_seconds))}</span>${meta(copy.folder_path || copy.folder_name || 'Unknown folder')}</span>${deleteButton}`,
      contentHtml: table,
    });
  }).join('');
  return `<section class="utility-detail-section duplicate-copy-review"><h4 class="utility-detail-section-title">${escapeHtml(title)}</h4>${actionsHtml}${content}</section>`;
}

// One album in several album folders lists each folder like a copy. Combine, above the tables, folds them to
// one choosable row per folder; the chosen folder keeps the album and the others' music files move into it.
// The albums of one edition list every one of their folders the same way, each with its disc, under
// "Albums of this edition". The phone app moves no files, so it lists the folders without Combine.
function buildAlbumFolderReviewHtml(album) {
  const folders = Array.isArray(album?.folder_review) ? album.folder_review : [];
  if (folders.length < 2) return '';
  const albumKey = String(album?.key || '');
  const editionReview = album?.folder_review_edition === true;
  const title = editionReview ? 'Albums of this edition' : 'Album folders';
  const movesFiles = !(typeof isAndroidShell === 'function' && isAndroidShell());
  const combine = movesFiles && state.utility.albumCombine?.albumKey === albumKey ? state.utility.albumCombine : null;
  const labelOf = folder => (editionReview && folder.disc_number
    ? `Folder ${folder.copy_number} · Disc ${folder.disc_number}` : `Folder ${folder.copy_number}`);
  const canCombine = album?.allowed_actions?.['library.files.move'] === true
    && album?.allowed_actions?.['library.files.edit_tags'] === true;
  const actions = (...buttons) => `<div class="utility-detected-actions">${buttons.join('')}</div>`;
  if (!combine) {
    return buildDuplicateCopyReviewHtml(album, 'problematic-folder-review', {
      copies: folders, title, labelOf, deletable: false,
      actionsHtml: movesFiles ? actions(ButtonComponent.renderButton({ label: 'Combine', variant: 'primary', disabled: !canCombine || Boolean(state.utility.albumCombinePending), attributes: { 'data-album-combine-start': '1' } })) : '',
    });
  }
  const table = buildUtilityCompactTable({
    id: 'problematic-folder-combine', ariaLabel: 'Choose the folder to keep',
    headers: 'visible', density: 'compact', frame: 'outline', overflow: 'none', selection: 'single',
    columns: 'minmax(0,1fr)', columnsConfig: [{ key: 'folder', label: 'Choose the folder to keep' }],
    rows: folders.map(folder => {
      const ref = String(folder.copy_ref || '');
      const count = Number(folder.track_count || 0);
      return { key: ref || String(folder.copy_number), ariaSelected: Boolean(ref) && combine.keepRef === ref, cells: {
        folder: buildCompactDataTableChoice({
          name: 'album-combine-keep', value: ref, checked: Boolean(ref) && combine.keepRef === ref,
          ariaLabel: `Keep ${labelOf(folder)}`, attributes: { 'data-album-combine-keep': ref },
          labelHtml: `<span><strong>${escapeHtml(labelOf(folder))}</strong> · ${escapeHtml(count)} ${count === 1 ? 'track' : 'tracks'}</span><span class="duplicate-copy-review__meta">${escapeHtml(folder.folder_path || folder.folder_name || 'Unknown folder')}</span>`,
        }),
      } };
    }),
  });
  return `<section class="utility-detail-section duplicate-copy-review" data-album-combine><h4 class="utility-detail-section-title">${escapeHtml(title)}</h4>${actions(
    ButtonComponent.renderButton({ label: 'Combine into this folder', variant: 'primary', disabled: !combine.keepRef || Boolean(state.utility.albumCombinePending), attributes: { 'data-album-combine-confirm': '1' } }),
    ButtonComponent.renderButton({ label: 'Cancel', variant: 'secondary', attributes: { 'data-album-combine-cancel': '1' } }),
  )}${table}</section>`;
}

// Open In File Explorer for the selected entry (an album, or a CUE sheet without album).
function buildProblematicOpenFolderButtonHtml(disabled) {
  return ButtonComponent.renderActionButton({ ariaLabel: 'Open In File Explorer', title: 'Open In File Explorer', presentation: 'bare', className: 'track-modal-folder album-details-header__action', iconClass: 'album-details-header__action-icon album-details-header__action-icon--folder', disabled, attributes: { 'data-open-problematic-album-folder': '1' } });
}
// Folders reach only path readers: the server sends them to no one else (owner, 2026-11-25).
function buildProblematicFolderMeta(kind, folders, singular, plural) {
  const values = Array.isArray(folders) ? folders.map(folder => String(folder || '')).filter(Boolean) : [];
  if (!values.length) return '';
  return `<div class="utility-detail-meta" data-problematic-detail-folders="${kind}"><span class="utility-detail-meta-label">${escapeHtml(values.length === 1 ? singular : plural)}:</span>${
    values.map(folder => `<span class="utility-detail-meta-value" data-problematic-detail-folder>${escapeHtml(folder)}</span>`).join('')}</div>`;
}
// A row without a suggested edit shows the current tag values its problems concern (owner, 2026-11-25).
function buildProblemCurrentValuesHtml(values) {
  const parts = (Array.isArray(values) ? values : [])
    .map(item => `${item?.label}: ${item?.value === null || item?.value === undefined || item?.value === '' ? 'missing' : item.value}`);
  return parts.length ? `<span class="utility-detail-meta" data-problem-current-values>${escapeHtml(parts.join(', '))}</span>` : '';
}
function buildProblematicAlbumDetail(album) {
  if (!album) {
    if (state.utility.duplicateCopyRemovalPending) {
      return `<div class="utility-empty-state utility-duplicate-removal-pending" role="status" aria-live="polite">
        <div class="ui-spinner" aria-hidden="true"></div>
        <div>A copy of this album is going to be deleted. You can browse other entries.</div>
      </div>`;
    }
    return '<div class="utility-empty-state">Select an album to inspect its problematic tags.</div>';
  }
  const reasons = Array.isArray(album.problem_reasons) ? album.problem_reasons : [];
  const showRepairedDisplay = !album.has_encoding_repairs || state.utility.showRepairedDisplay;
  const displayName = getProblematicAlbumDisplayValue(album, 'album', showRepairedDisplay) || 'Unknown Album';
  const displayArtist = problematicDetailArtist(album, showRepairedDisplay);
  const fileTypes = getProblematicAlbumFileTypes(album);
  const fileTypeText = fileTypes.length ? fileTypes.join(', ') : 'Unknown';
  const hasCoverProblemReason = reasons.includes('Missing cover art') || reasons.includes('Poor art quality');
  const coverSrc = buildAlbumDisplayCoverUrl(album);
  const moveActions = getAvailableAlbumMoveActions(album);
  const moveActionsHtml = moveActions.length
    ? `
      <div class="utility-rule-album-list">
        ${moveActions.map((actionConfig) => `
          <div class="utility-rule-album-row">
            <div class="utility-rule-album-main">
              <div class="utility-rule-album-title">${escapeHtml(getAlbumMoveActionLabel(actionConfig))}</div>
              <div class="utility-rule-album-meta">${escapeHtml(actionConfig.destinationPath || `Server-planned ${actionConfig.targetLabel} destination`)}</div>
            </div>
            <button
              class="button utility-detail-move"
              type="button"
              data-move-problematic-album="${escapeHtml(actionConfig.action)}"
            >${escapeHtml(getAlbumMoveActionLabel(actionConfig))}</button>
          </div>
        `).join('')}
      </div>
    `
    : '';
  const cover = buildUtilityAlbumArtbox(album, {
    label: `Album cover for ${displayName}`,
    interactive: true,
    source: coverSrc,
    deferPreview: true,
  });
  return `
    ${buildUtilityAlbumDetailHeaderHtml({ cover, title: displayName, artist: displayArtist, year: album.year, meta: `
        <div class="utility-detail-meta">Tracks: ${Array.isArray(album.tracks) ? album.tracks.length : 0}</div>
        ${album.edition ? `<div class="utility-detail-meta">Edition: ${escapeHtml(album.edition)}</div>` : ''}
        <div class="utility-detail-meta">File types: ${escapeHtml(fileTypeText)}</div>
        ${buildProblematicFolderMeta('album', album.album_folders, 'Path', 'Paths')}
        ${album.has_encoding_repairs ? `
          <button class="utility-repair-toggle ${showRepairedDisplay ? 'is-active' : ''}" type="button" data-toggle-problematic-display-repair="1" aria-pressed="${showRepairedDisplay ? 'true' : 'false'}">
            ${showRepairedDisplay ? 'Displaying: converted tags' : 'Displaying: original tags'}
          </button>
        ` : ''}`, actions: `
        <div class="utility-detail-service-actions">
          ${buildDetailServiceLinksHtml(album, { search: true })}
        </div>
        <div class="utility-detail-context-actions">
          ${buildProblematicOpenFolderButtonHtml(!album.allowed_actions?.['library.files.open_location'])}
          ${hasCoverProblemReason ? ButtonComponent.renderActionButton({ ariaLabel: 'Fetch cover', title: 'Fetch cover', icon: 'cover', presentation: 'bare', className: 'album-details-header__action', disabled: !album.allowed_actions?.['library.covers.fetch'], attributes: { 'data-fetch-problematic-cover': '1' } }) : ''}
          ${ButtonComponent.renderActionButton({ ariaLabel: 'Edit Tags', title: 'Edit Tags', presentation: 'bare', className: 'track-modal-edit-tags album-details-header__action', iconClass: 'album-details-header__action-icon album-details-header__action-icon--edit', disabled: !album.allowed_actions?.['library.files.edit_tags'], attributes: { 'data-open-tag-editor': '1' } })}
        </div>` })}
    ${moveActionsHtml ? buildUtilityCollapsibleSection('moves', 'Move Album', moveActionsHtml) : ''}
    ${buildDetectedProblemsHtml(album, buildMusicBrainzAlbumSectionsHtml(album),
    buildDuplicateCopyReviewHtml(album) + buildAlbumFolderReviewHtml(album))}
    ${album.musicbrainz_correction ? buildMusicBrainzCorrectionHtml(album) : ''}
  `;
}

// The header every album detail of Problematic Files starts with: the cover, the album's name as the link that opens
// Album Details, its artist and its year. `meta` holds the detail's further lines, `actions` its header buttons.
// ``opens`` false names an entry that has nothing to open: its name is plain text.
function buildUtilityAlbumDetailHeaderHtml({ cover, title, artist, year, meta = '', actions = '', opens = true }) {
  return `<div class="utility-detail-header">
      <div class="utility-detail-cover">${cover}</div>
      <div class="utility-detail-summary">
        <h3 class="utility-detail-title">${opens ? `<button class="ui-text-link" type="button" data-open-problematic-album-details="1">${escapeHtml(title)}</button>` : escapeHtml(title)}</h3>
        <div class="utility-detail-meta">${escapeHtml(artist)}</div>
        <div class="utility-detail-meta">Year: ${escapeHtml(year ?? 'Unknown')}</div>
        ${meta}
      </div>
      ${actions ? `<div class="utility-detail-header-actions">${actions}</div>` : ''}
    </div>`;
}

// The album a detail's name opens in Album Details: an item listed by a MusicBrainz label or a correction alone is
// no album of the list's own, so it opens by its album's key.
function problematicAlbumDetailsTarget(item) {
  const albumKey = String(item?.musicbrainz_album_key || item?.musicbrainz_correction?.album_key || '');
  const listedByKey = albumKey && (isMusicBrainzAlbumProblem(item) || item?.entity_kind === 'musicbrainz_correction');
  return listedByKey ? { album_key: albumKey, key: albumKey, title: item.name || '', preview_only: true, tracks: [] } : item;
}

function getSelectedProblematicAlbum() {
  return findProblematicItemByKey(state.utility.selectedProblematicKey);
}

function getAlbumTrackPaths(album) {
  const explicitTrackPaths = Array.isArray(album?.track_paths) ? album.track_paths : [];
  if (explicitTrackPaths.length) {
    return new Set(explicitTrackPaths.map((path) => String(path || '')).filter(Boolean));
  }
  return new Set((Array.isArray(album?.tracks) ? album.tracks : [])
    .map((track) => String(track.path || ''))
    .filter(Boolean));
}

function albumsHaveExactTrackMembership(left, right) {
  const leftPaths = getAlbumTrackPaths(left);
  const rightPaths = getAlbumTrackPaths(right);
  return (
    leftPaths.size > 0
    && leftPaths.size === rightPaths.size
    && Array.from(leftPaths).every((path) => rightPaths.has(path))
  );
}

function finalizedAlbumsPreserveOriginalMembership(originalAlbum, finalizedAlbums) {
  if (!originalAlbum || !Array.isArray(finalizedAlbums)) return false;
  return finalizedAlbums.some(
    (album) => albumsHaveExactTrackMembership(originalAlbum, album),
  );
}

function finalizedAlbumsCoverExpectedTrackPaths(originalAlbum, optimisticAlbums, finalizedAlbums) {
  const expectedAlbums = Array.isArray(optimisticAlbums) && optimisticAlbums.length
    ? optimisticAlbums
    : [originalAlbum].filter(Boolean);
  const expectedPaths = new Set();
  expectedAlbums.forEach((album) => {
    getAlbumTrackPaths(album).forEach((path) => expectedPaths.add(path));
  });
  if (!expectedPaths.size || !Array.isArray(finalizedAlbums)) return false;
  const finalizedPaths = new Set();
  finalizedAlbums.forEach((album) => {
    getAlbumTrackPaths(album).forEach((path) => finalizedPaths.add(path));
  });
  return Array.from(expectedPaths).every((path) => finalizedPaths.has(path));
}

function albumsShareTrackPath(left, rightPaths) {
  if (!rightPaths?.size) return false;
  return Array.from(getAlbumTrackPaths(left))
    .some((path) => rightPaths.has(path));
}

function findAlbumByTrackPaths(albums, trackPaths) {
  if (!trackPaths?.size) return null;
  return (albums || []).find((album) => albumsShareTrackPath(album, trackPaths)) || null;
}

function findVisibleAlbumByTrackPaths(trackPaths) {
  if (!trackPaths?.size) return null;
  const matches = flattenVisibleAlbums()
    .filter((album) => albumsShareTrackPath(album, trackPaths));
  const isValidDisplayRating = (value) => {
    const rating = Number(value);
    return Number.isInteger(rating) && rating >= 1 && rating <= 10;
  };
  const preferenceRatingMatch = matches.find((album) => (
    isValidDisplayRating(album?.album_preference?.rating)
  ));
  const legacyRatingMatch = matches.find((album) => (
    isValidDisplayRating(album?.album_rating)
  ));
  const preferenceDataMatch = matches.find((album) => {
    const preference = album?.album_preference;
    return Boolean(
      preference
      && typeof preference === 'object'
      && !Array.isArray(preference)
      && Object.values(preference).some((value) => value != null && value !== ''),
    );
  });
  const selectedMatch = preferenceRatingMatch
    || legacyRatingMatch
    || preferenceDataMatch
    || matches[0]
    || null;
  if (!selectedMatch) return null;
  const coveredMatch = matches.reduce(
    (album, fallbackAlbum) => preserveMissingAlbumCoverFields(album, fallbackAlbum),
    selectedMatch,
  );
  return VISIBLE_ALBUM_COVER_FIELDS.some((field) => (
    coveredMatch[field] !== selectedMatch[field]
  )) ? coveredMatch : selectedMatch;
}

function findVisibleAlbumByTrackPath(trackPath) {
  const targetPath = String(trackPath || '');
  if (!targetPath) return null;
  return flattenVisibleAlbums().find((album) => (
    Array.isArray(album?.tracks) && album.tracks.some((track) => String(track.path || '') === targetPath)
  )) || null;
}

// Tagged tracks read "NN. Title"; without title and number tags the file name
// (which normally carries the number) identifies the track instead.
// The track as the detail shows it: its title as the file holds it in original mode, repaired in converted mode.
function displayedRepairedTrack(album, path, showConverted) {
  const track = (album?.tracks || []).find(item => item.path === path) || {};
  const titleRepair = (Array.isArray(album?.repair_preview_rows) ? album.repair_preview_rows : [])
    .find(repair => repair?.path === path && repair?.field === 'title');
  if (!titleRepair) return track;
  return { ...track, title: showConverted ? (titleRepair.repaired || track.title) : titleRepair.original };
}

function formatProblematicTrackLabel(track = {}, row = {}) {
  const title = String(track.title || '').trim();
  const number = Number.parseInt(track.track_number ?? row.track_number, 10);
  if (title && Number.isInteger(number) && number > 0) return `${String(number).padStart(2, '0')}. ${title}`;
  return String(getTrackFileName(row) || title || 'Unknown file');
}

function highlightProblematicTrackLabel(label, query) {
  const text = String(label || '');
  const needle = String(query || '').trim();
  if (!needle) return escapeHtml(text);
  const index = text.toLocaleLowerCase().indexOf(needle.toLocaleLowerCase());
  if (index < 0) return escapeHtml(text);
  return `${escapeHtml(text.slice(0, index))}<mark class="utility-track-search-match">${escapeHtml(text.slice(index, index + needle.length))}</mark>${escapeHtml(text.slice(index + needle.length))}`;
}

function resolveActiveQueueAlbumSnapshot(trackPath) {
  const targetPath = String(trackPath || '');
  const queue = state.player?.playbackQueue;
  const albumSnapshot = queue?.albumSnapshot;
  if (!targetPath || !albumSnapshot || typeof albumSnapshot !== 'object') return null;

  const queueAlbumRef = String(queue.albumRef || '').trim();
  const snapshotRequestKey = typeof getAlbumRequestKey === 'function'
    ? String(getAlbumRequestKey(albumSnapshot) || '').trim()
    : '';
  const snapshotLegacyIdentity = typeof getAlbumIdentity === 'function'
    ? String(getAlbumIdentity(albumSnapshot) || '').trim()
    : '';
  if (
    !queueAlbumRef
    || (queueAlbumRef !== snapshotRequestKey && queueAlbumRef !== snapshotLegacyIdentity)
  ) return null;

  const queueHasTrack = Array.isArray(queue.tracks)
    && queue.tracks.some((track) => String(track?.path || '') === targetPath);
  if (!queueHasTrack || !getAlbumTrackPaths(albumSnapshot).has(targetPath)) return null;
  return albumSnapshot;
}

function resolveAlbumForPlayerTrack(track) {
  const targetPath = String(track?.path || '');
  const targetAlbum = String(track?.album || '').trim();
  const targetArtist = String(track?.artist || '').trim();
  const targetAlbumArtist = String(track?.albumArtist || track?.artist || '').trim();

  const candidateSources = [
    flattenVisibleAlbums(),
    Array.isArray(state.modalReleases) ? state.modalReleases : [],
    Array.isArray(state.utility.problematicFiles) ? state.utility.problematicFiles : [],
  ];

  for (const source of candidateSources) {
    const exactTrackMatch = (source || []).find((album) => (
      Array.isArray(album?.tracks) && album.tracks.some((item) => String(item.path || '') === targetPath)
    ));
    if (exactTrackMatch) return exactTrackMatch;
  }

  const activeQueueAlbum = resolveActiveQueueAlbumSnapshot(targetPath);
  if (activeQueueAlbum) return activeQueueAlbum;

  const normalizedAlbum = targetAlbum.toLowerCase();
  const normalizedArtists = new Set([targetArtist, targetAlbumArtist].map((value) => value.toLowerCase()).filter(Boolean));
  if (!normalizedAlbum || !normalizedArtists.size) return null;

  for (const source of candidateSources) {
    const albumMatch = (source || []).find((album) => {
      const albumName = String(album?.name || album?.album || '').trim().toLowerCase();
      const albumArtist = String(album?.album_artist || album?.artist || '').trim().toLowerCase();
      return albumName === normalizedAlbum && normalizedArtists.has(albumArtist);
    });
    if (albumMatch) return albumMatch;
  }
  return null;
}

// The player's album opens on the first tap: from the albums this page already holds, else from
// the server by the playing file. A miss says why instead of doing nothing.
// The player's art and album link return to where the current track lives: its album, or the Loose Tracks it
// was played from (owner SMALL-18).
async function openPlayerTrackAlbum(track, modalOptions = {}) {
  const local = resolveAlbumForPlayerTrack(track);
  if (local) {
    openTrackModal(local, modalOptions);
    return true;
  }
  if (track?.looseTracksOrigin && typeof openNonAlbumModal === 'function') {
    openNonAlbumModal({ libraryWide: track.looseTracksOrigin.libraryWide === true });
    return true;
  }
  const path = String(track?.path || '');
  if (!path) return false;
  const trackId = String(track?.trackId || '');
  const query = trackId ? `track=${encodeURIComponent(trackId)}` : `track_path=${encodeURIComponent(path)}`;
  let message = "The playing album couldn't be opened. Try again.";
  try {
    const response = await fetchRetryingPendingProjection(`/album-details?${query}`, {
      headers: { Accept: 'application/json' },
    });
    const payload = await response.json().catch(() => null);
    if (response.ok && payload?.ok && payload.album) {
      // A track that changed meanwhile opens nothing rather than the previous album.
      if (String(state.player.current?.path || '') !== path) return false;
      if (typeof applyArtistLabels === 'function') applyArtistLabels(payload.artist_labels);
      openTrackModal(payload.album, modalOptions);
      return true;
    }
    if (payload?.error) message = payload.error;
  } catch (_error) {
    // The fallback message covers a failed request.
  }
  showToast(message, 'error', 3600);
  return false;
}

function getUpdatedAlbumForTrackPaths(updatedAlbums, trackPaths) {
  const candidates = Array.isArray(updatedAlbums) ? updatedAlbums : [];
  return findAlbumByTrackPaths(candidates, trackPaths);
}

function getAlbumPathSignature(album) {
  return Array.from(getAlbumTrackPaths(album)).sort().join('|');
}

const VISIBLE_ALBUM_COVER_FIELDS = [
  'cover_ref',
  'cover_preview_url',
  'remote_cover_url',
  'remote_cover_thumbnail_url',
  'remote_cover_source',
  'remote_cover_source_label',
  'remote_cover_album_url',
  'remote_cover_width',
  'remote_cover_height',
];

function preserveMissingAlbumCoverFields(album, fallbackAlbum) {
  const preservedAlbum = { ...album };
  VISIBLE_ALBUM_COVER_FIELDS.forEach((field) => {
    if ((album?.[field] == null || album[field] === '') && fallbackAlbum?.[field] != null) {
      preservedAlbum[field] = fallbackAlbum[field];
    }
  });
  return preservedAlbum;
}

function collectVisibleAlbumsUnique() {
  const sources = [state.view.primary_artist_groups, state.view.family_artist_groups, state.view.artist_groups];
  const albumIndexBySignature = new Map();
  const albumIndexByRuntimeAlias = new Map();
  const albums = [];
  sources.forEach((groups) => {
    (groups || []).forEach((group) => {
      (group.albums || []).forEach((album) => {
        const runtimeAliases = getAlbumRuntimeIdentityAliases(album);
        const signature = getAlbumPathSignature(album) || `${album?.key || ''}::${album?.name || ''}::${album?.album_artist || ''}`;
        const duplicateIndex = Array.from(runtimeAliases)
          .map((alias) => albumIndexByRuntimeAlias.get(alias))
          .find((index) => index != null) ?? albumIndexBySignature.get(signature);
        if (duplicateIndex != null) {
          albums[duplicateIndex] = preserveMissingAlbumCoverFields(albums[duplicateIndex], album);
          return;
        }
        if (!signature) return;
        const albumIndex = albums.length;
        albumIndexBySignature.set(signature, albumIndex);
        runtimeAliases.forEach((alias) => albumIndexByRuntimeAlias.set(alias, albumIndex));
        albums.push(album);
      });
    });
  });
  return albums;
}

function getAlbumRuntimeIdentityAliases(album) {
  return new Set([
    album?.key,
    album?.album_ref,
    album?.request_key,
    album?.identity_key,
    typeof getAlbumRequestKey === 'function' ? getAlbumRequestKey(album) : '',
    typeof getAlbumIdentity === 'function' ? getAlbumIdentity(album) : '',
  ].map((value) => String(value || '').trim()).filter(Boolean));
}

let tagEditViewMutationGeneration = 0;
const tagEditViewMutationResourceClaims = new Map();
const settledTagEditViewMutations = new Set();

function claimTagEditViewMutation(album, editedTrackPaths = [], updates = {}) {
  if (Object.values(updates || {}).some((edits) => (
    edits && typeof edits === 'object' && Object.keys(edits).length > 0
  ))) {
    state.ui = state.ui || {};
    state.ui.tagEditOptimisticMutationRevision = Number(
      state.ui.tagEditOptimisticMutationRevision || 0,
    ) + 1;
  }
  tagEditViewMutationGeneration += 1;
  const generation = tagEditViewMutationGeneration;
  const resourceKeys = new Set();
  getAlbumRuntimeIdentityAliases(album).forEach((alias) => {
    resourceKeys.add(`album:${alias.toLocaleLowerCase()}`);
  });
  const sourceRelease = {
    albumArtist: String(album?.album_artist || album?.artist || '').trim().toLocaleLowerCase(),
    albumName: String(album?.name || album?.album || '').trim().toLocaleLowerCase(),
    edition: String(album?.edition || '').trim().toLocaleLowerCase(),
    year: String(album?.year ?? '').trim().toLocaleLowerCase(),
  };
  const addReleaseResource = (release) => {
    if (!release.albumArtist || !release.albumName) return;
    resourceKeys.add(
      `release:${release.albumArtist}::${release.albumName}::${release.edition}::${release.year}`,
    );
  };
  addReleaseResource(sourceRelease);
  Object.values(updates || {}).forEach((edits) => {
    if (!edits || typeof edits !== 'object') return;
    addReleaseResource({
      albumArtist: Object.prototype.hasOwnProperty.call(edits, 'album_artist')
        ? String(edits.album_artist || '').trim().toLocaleLowerCase()
        : sourceRelease.albumArtist,
      albumName: Object.prototype.hasOwnProperty.call(edits, 'album')
        ? String(edits.album || '').trim().toLocaleLowerCase()
        : sourceRelease.albumName,
      edition: Object.prototype.hasOwnProperty.call(edits, 'edition')
        ? String(edits.edition || '').trim().toLocaleLowerCase()
        : sourceRelease.edition,
      year: Object.prototype.hasOwnProperty.call(edits, 'year')
        ? String(edits.year ?? '').trim().toLocaleLowerCase()
        : sourceRelease.year,
    });
  });
  [
    ...getAlbumTrackPaths(album),
    ...(Array.isArray(editedTrackPaths) ? editedTrackPaths : []),
  ].forEach((path) => {
    const normalizedPath = String(path || '').trim().toLocaleLowerCase();
    if (normalizedPath) resourceKeys.add(`path:${normalizedPath}`);
  });
  resourceKeys.forEach((resourceKey) => {
    const claims = tagEditViewMutationResourceClaims.get(resourceKey) || [];
    claims.push(generation);
    tagEditViewMutationResourceClaims.set(resourceKey, claims);
  });
  return {
    generation,
    resourceKeys: Array.from(resourceKeys),
  };
}

function tagEditViewMutationStillOwnsResources(claim) {
  const generation = Number(claim?.generation || 0);
  const resourceKeys = Array.isArray(claim?.resourceKeys) ? claim.resourceKeys : [];
  if (!generation || !resourceKeys.length) return true;
  return resourceKeys.every(
    (resourceKey) => {
      const claims = tagEditViewMutationResourceClaims.get(String(resourceKey || '')) || [];
      return claims[claims.length - 1] === generation;
    },
  );
}

function hasPendingTagEditViewMutations() {
  return Array.from(tagEditViewMutationResourceClaims.values()).some(
    (claims) => claims.some((generation) => !settledTagEditViewMutations.has(generation)),
  );
}

function pruneSettledTagEditViewMutationClaims() {
  tagEditViewMutationResourceClaims.forEach((claims, resourceKey) => {
    while (claims.length > 1 && settledTagEditViewMutations.has(claims[0])) {
      claims.shift();
    }
    if (claims.length && claims.every((value) => settledTagEditViewMutations.has(value))) {
      tagEditViewMutationResourceClaims.delete(resourceKey);
    }
  });
  const retainedGenerations = new Set(
    Array.from(tagEditViewMutationResourceClaims.values()).flat(),
  );
  settledTagEditViewMutations.forEach((value) => {
    if (!retainedGenerations.has(value)) settledTagEditViewMutations.delete(value);
  });
}

function settleTagEditViewMutation(claim) {
  const generation = Number(claim?.generation || 0);
  if (!generation) return;
  settledTagEditViewMutations.add(generation);
  pruneSettledTagEditViewMutationClaims();
}

function releaseFailedTagEditViewMutation(claim) {
  const generation = Number(claim?.generation || 0);
  if (!generation) return;
  tagEditViewMutationResourceClaims.forEach((claims, resourceKey) => {
    const remainingClaims = claims.filter((value) => value !== generation);
    if (remainingClaims.length) {
      tagEditViewMutationResourceClaims.set(resourceKey, remainingClaims);
    } else {
      tagEditViewMutationResourceClaims.delete(resourceKey);
    }
  });
  settledTagEditViewMutations.delete(generation);
  pruneSettledTagEditViewMutationClaims();
}

function albumsShareRuntimeIdentityAlias(left, right) {
  const leftAliases = getAlbumRuntimeIdentityAliases(left);
  if (!leftAliases.size) return false;
  return Array.from(getAlbumRuntimeIdentityAliases(right))
    .some((alias) => leftAliases.has(alias));
}

function albumLogicalReleaseBaseMatches(left, right) {
  const normalize = (value) => String(value ?? '').trim().toLocaleLowerCase();
  const leftArtist = normalize(left?.album_artist || left?.artist);
  const rightArtist = normalize(right?.album_artist || right?.artist);
  const leftName = normalize(left?.name || left?.album);
  const rightName = normalize(right?.name || right?.album);
  if (!leftArtist || !rightArtist || !leftName || !rightName) return false;
  return leftArtist === rightArtist
    && leftName === rightName
    && normalize(left?.year) === normalize(right?.year);
}

function albumsHaveCompatibleLogicalEdition(candidate, visibleAlbum) {
  const candidateEdition = String(candidate?.edition || '').trim().toLocaleLowerCase();
  const visibleEdition = String(visibleAlbum?.edition || '').trim().toLocaleLowerCase();
  if (!candidateEdition) return true;
  return Boolean(visibleEdition) && candidateEdition === visibleEdition;
}

function albumsShareLogicalReleaseIdentity(left, right) {
  return albumLogicalReleaseBaseMatches(left, right)
    && albumsHaveCompatibleLogicalEdition(left, right)
    && albumsHaveCompatibleLogicalEdition(right, left);
}

function formatCanonicalAlbumDuration(seconds) {
  const totalSeconds = Math.max(0, Math.floor(Number(seconds) || 0));
  const totalMinutes = Math.floor(totalSeconds / 60);
  const hours = Math.floor(totalMinutes / 60);
  const minutes = totalMinutes % 60;
  if (hours) return `${hours}h ${minutes}m`;
  return `${totalMinutes}m ${String(totalSeconds % 60).padStart(2, '0')}s`;
}

function albumIsDemonstrablyFullyHydrated(album) {
  const tracks = Array.isArray(album?.tracks) ? album.tracks : [];
  if (album?.preview_only === true || !tracks.length) return false;
  const declaredTrackCount = Number(album?.track_count_preview);
  if (
    Number.isFinite(declaredTrackCount)
    && declaredTrackCount > 0
    && declaredTrackCount !== tracks.length
  ) return false;
  const declaredMembershipPaths = Array.isArray(album?.track_paths)
    ? new Set(album.track_paths.map((path) => String(path || '')).filter(Boolean))
    : new Set();
  if (!declaredMembershipPaths.size) return true;
  if (declaredMembershipPaths.size !== tracks.length) return false;
  return tracks.every((track) => declaredMembershipPaths.has(String(track?.path || '')));
}

function mergeVisibleAlbumWithOptimisticCandidate(visibleAlbum, candidate, options = {}) {
  const visibleMembershipPaths = getAlbumTrackPaths(visibleAlbum);
  const candidateMembershipPaths = getAlbumTrackPaths(candidate);
  const replaceCompactMembership = (
    options.replaceCompactMembership === true
    && visibleAlbum?.preview_only === true
    && albumIsDemonstrablyFullyHydrated(candidate)
  );
  const tracks = [];
  const trackIndexesByPath = new Map();
  const appendTrack = (track, incoming = false) => {
    const path = String(track?.path || '');
    if (path && trackIndexesByPath.has(path)) {
      if (incoming) tracks[trackIndexesByPath.get(path)] = track;
      return;
    }
    if (path) trackIndexesByPath.set(path, tracks.length);
    tracks.push(track);
  };
  if (!replaceCompactMembership) {
    (Array.isArray(visibleAlbum?.tracks) ? visibleAlbum.tracks : [])
      .forEach((track) => appendTrack(track));
  }
  (Array.isArray(candidate?.tracks) ? candidate.tracks : [])
    .forEach((track) => appendTrack(track, true));

  const mergedAlbum = {
    ...candidate,
    ...visibleAlbum,
    tracks,
  };
  let compactDurationSeconds = null;
  if (replaceCompactMembership) {
    mergedAlbum.preview_only = false;
    mergedAlbum.track_paths = Array.from(candidateMembershipPaths);
    mergedAlbum.track_count_preview = tracks.length;
  } else if (visibleAlbum?.preview_only === true) {
    const mergedMembershipPaths = new Set([
      ...visibleMembershipPaths,
      ...candidateMembershipPaths,
    ]);
    const visibleDeclaredTrackCount = Number(visibleAlbum?.track_count_preview);
    const candidateAddsDistinctMembership = Array.from(candidateMembershipPaths)
      .filter((path) => !visibleMembershipPaths.has(path)).length;
    mergedAlbum.preview_only = true;
    // A compact card knows only some tracks: its own duration plus the tracks this edit adds.
    const visibleDeclaredDuration = Number(visibleAlbum?.total_duration_seconds);
    if (Number.isFinite(visibleDeclaredDuration) && visibleDeclaredDuration > 0) {
      const addedDuration = (Array.isArray(candidate?.tracks) ? candidate.tracks : [])
        .filter((track) => !visibleMembershipPaths.has(String(track?.path || '')))
        .reduce((sum, track) => sum + Math.max(0, Number(track?.duration_seconds || 0) || 0), 0);
      compactDurationSeconds = visibleDeclaredDuration + addedDuration;
    }
    if (mergedMembershipPaths.size) {
      mergedAlbum.track_paths = Array.from(mergedMembershipPaths);
      mergedAlbum.track_count_preview = Math.max(
        mergedMembershipPaths.size,
        Number.isFinite(visibleDeclaredTrackCount)
          ? visibleDeclaredTrackCount + candidateAddsDistinctMembership
          : 0,
      );
    }
  }
  if (compactDurationSeconds !== null) {
    mergedAlbum.total_duration_seconds = compactDurationSeconds;
    mergedAlbum.total_duration_display = formatCanonicalAlbumDuration(compactDurationSeconds);
  }
  const shouldRecomputeDuration = compactDurationSeconds === null && (tracks.some((track) => Number(track?.duration_seconds || 0) > 0)
    || Object.prototype.hasOwnProperty.call(visibleAlbum || {}, 'total_duration_seconds')
    || Object.prototype.hasOwnProperty.call(candidate || {}, 'total_duration_seconds'));
  if (shouldRecomputeDuration) {
    const totalDurationSeconds = tracks.reduce(
      (sum, track) => {
        const duration = Number(track?.duration_seconds || 0);
        return sum + (Number.isFinite(duration) ? Math.max(0, duration) : 0);
      },
      0,
    );
    mergedAlbum.total_duration_seconds = totalDurationSeconds;
    mergedAlbum.total_duration_display = formatCanonicalAlbumDuration(totalDurationSeconds);
  }
  if (visibleAlbum?.preview_only !== true && tracks.length) {
    if (Object.prototype.hasOwnProperty.call(visibleAlbum || {}, 'track_count_preview')
        || Object.prototype.hasOwnProperty.call(candidate || {}, 'track_count_preview')) {
      mergedAlbum.track_count_preview = tracks.length;
    }
    // A complete merge is its tracks: a membership copied from either side (the moved tracks only, or
    // the destination before the merge) made Album Details trim the merged album back to it.
    if (Array.isArray(mergedAlbum.track_paths)) {
      mergedAlbum.track_paths = tracks.map((track) => String(track?.path || '')).filter(Boolean);
    }
  }
  return mergedAlbum;
}

function preserveVisibleAlbumRuntimeIdentity(visibleAlbum, candidate) {
  let reconciledAlbum = {
    ...visibleAlbum,
    ...candidate,
  };
  ['key', 'album_ref', 'request_key', 'identity_key'].forEach((field) => {
    const stableValue = String(visibleAlbum?.[field] || '').trim();
    if (stableValue) reconciledAlbum[field] = visibleAlbum[field];
  });
  reconciledAlbum = preserveMissingAlbumCoverFields(reconciledAlbum, visibleAlbum);
  return reconciledAlbum;
}

function coalesceUniqueVisibleLogicalAlbumCandidates(
  candidates,
  visibleAlbums,
  originalAlbum = null,
) {
  return (candidates || []).map((candidate) => {
    const logicalMatches = (visibleAlbums || []).filter((visibleAlbum) => (
      albumLogicalReleaseBaseMatches(candidate, visibleAlbum)
      && albumsHaveCompatibleLogicalEdition(candidate, visibleAlbum)
    ));
    const runtimeMatches = logicalMatches.filter((logicalMatch) => (
      albumsShareRuntimeIdentityAlias(logicalMatch, candidate)
    ));
    const effectiveMatches = runtimeMatches.length ? runtimeMatches : logicalMatches;
    if (effectiveMatches.length !== 1) return candidate;
    const logicalMatch = effectiveMatches[0];
    if (
      originalAlbum
      && logicalMatch?.preview_only === true
      && albumIsDemonstrablyFullyHydrated(candidate)
      && albumsShareLogicalReleaseIdentity(candidate, originalAlbum)
    ) {
      return preserveVisibleAlbumRuntimeIdentity(logicalMatch, candidate);
    }
    if (albumsShareTrackPath(logicalMatch, getAlbumTrackPaths(candidate))) {
      if (
        originalAlbum
        && !albumsShareLogicalReleaseIdentity(candidate, originalAlbum)
      ) {
        return mergeVisibleAlbumWithOptimisticCandidate(logicalMatch, candidate);
      }
      return preserveVisibleAlbumRuntimeIdentity(logicalMatch, candidate);
    }
    if (albumsShareRuntimeIdentityAlias(logicalMatch, candidate)) {
      const visibleTrackPaths = getAlbumTrackPaths(logicalMatch);
      const candidateTrackPaths = getAlbumTrackPaths(candidate);
      const visibleDeclaredTrackCount = Number(logicalMatch?.track_count_preview);
      const previewHasNoDeclaredMembership = (
        logicalMatch?.preview_only === true
        && !visibleTrackPaths.size
        && !(
          Number.isFinite(visibleDeclaredTrackCount)
          && visibleDeclaredTrackCount > 0
        )
      );
      if (
        (!visibleTrackPaths.size || !candidateTrackPaths.size)
        && (
          logicalMatch?.preview_only !== true
          || previewHasNoDeclaredMembership
        )
      ) return candidate;
    }
    return mergeVisibleAlbumWithOptimisticCandidate(logicalMatch, candidate);
  });
}

function enrichChangedLogicalReleaseFromHydratedAlbumIndex(candidate, originalAlbum) {
  if (
    !candidate
    || !originalAlbum
    || albumsShareLogicalReleaseIdentity(candidate, originalAlbum)
  ) {
    return candidate;
  }
  const hydratedMatches = new Set();
  const collectHydratedMatch = (album) => {
    if (
      album
      && album !== candidate
      && album?.preview_only !== true
      && getAlbumTrackPaths(album).size
      && albumsShareLogicalReleaseIdentity(candidate, album)
    ) {
      hydratedMatches.add(album);
    }
  };
  getAlbumRuntimeIdentityAliases(candidate).forEach((alias) => {
    if (typeof getCachedHydratedTrackModalAlbum === 'function') {
      collectHydratedMatch(getCachedHydratedTrackModalAlbum(alias));
    }
    if (typeof state.gallery?.albumIndex?.get === 'function') {
      collectHydratedMatch(state.gallery.albumIndex.get(alias));
    }
  });
  if (hydratedMatches.size !== 1) return candidate;
  const enrichedAlbum = mergeVisibleAlbumWithOptimisticCandidate(
    Array.from(hydratedMatches)[0],
    candidate,
  );
  enrichedAlbum.tracks = orderAlbumTracks(enrichedAlbum.tracks);
  if (Object.prototype.hasOwnProperty.call(enrichedAlbum, 'track_count_preview')) {
    enrichedAlbum.track_count_preview = enrichedAlbum.tracks.length;
  }
  return enrichedAlbum;
}

function enrichFinalizedAlbumsWithCanonicalVisibleProjections(
  finalizedAlbums,
  visibleAlbums,
  options = {},
) {
  const coalescedAlbums = coalesceUniqueVisibleLogicalAlbumCandidates(
    finalizedAlbums,
    visibleAlbums,
  );
  return coalescedAlbums.map((coalescedAlbum, index) => {
    const finalizedAlbum = finalizedAlbums[index];
    const canonicalMatches = (visibleAlbums || []).filter((visibleAlbum) => (
      albumLogicalReleaseBaseMatches(finalizedAlbum, visibleAlbum)
      && albumsHaveCompatibleLogicalEdition(finalizedAlbum, visibleAlbum)
      && (
        albumsShareTrackPath(visibleAlbum, getAlbumTrackPaths(finalizedAlbum))
        || albumsShareRuntimeIdentityAlias(finalizedAlbum, visibleAlbum)
      )
    ));
    if (canonicalMatches.length !== 1) return coalescedAlbum;
    const canonicalCompactAlbum = canonicalMatches[0];
    const finalizedAlbumCanReplaceCompactMembership = (
      canonicalCompactAlbum?.preview_only === true
      && albumIsDemonstrablyFullyHydrated(finalizedAlbum)
    );
    const callerAllowsCompactMembershipReplacement = (
      typeof options.replaceCompactMembership === 'function'
        ? options.replaceCompactMembership(finalizedAlbum, canonicalCompactAlbum) === true
        : !Object.prototype.hasOwnProperty.call(options, 'replaceCompactMembership')
          || options.replaceCompactMembership === true
    );
    const enrichedAlbum = mergeVisibleAlbumWithOptimisticCandidate(
      canonicalCompactAlbum,
      finalizedAlbum,
      {
        replaceCompactMembership: (
          finalizedAlbumCanReplaceCompactMembership
          && callerAllowsCompactMembershipReplacement
        ),
      },
    );
    if (Array.isArray(finalizedAlbum?.tracks) && finalizedAlbum.tracks.length) {
      enrichedAlbum.preview_only = false;
    }
    return enrichedAlbum;
  });
}

function enrichFinalizedAlbumsWithOptimisticModalTracks(finalizedAlbums, optimisticAlbums) {
  return (finalizedAlbums || []).map((finalizedAlbum) => {
    if (Array.isArray(finalizedAlbum?.tracks) && finalizedAlbum.tracks.length) {
      return finalizedAlbum;
    }
    const matchingOptimisticAlbums = (optimisticAlbums || []).filter((optimisticAlbum) => (
      albumsShareLogicalReleaseIdentity(finalizedAlbum, optimisticAlbum)
      && Array.isArray(optimisticAlbum?.tracks)
      && optimisticAlbum.tracks.length
    ));
    if (matchingOptimisticAlbums.length !== 1) return finalizedAlbum;
    const finalizedPaths = getAlbumTrackPaths(finalizedAlbum);
    const optimisticAlbum = matchingOptimisticAlbums[0];
    const optimisticTracks = Array.isArray(optimisticAlbum?.tracks)
      ? optimisticAlbum.tracks
      : [];
    const declaredTrackCount = Number(optimisticAlbum?.track_count_preview);
    const declaredMembershipSize = getAlbumTrackPaths(optimisticAlbum).size;
    const optimisticAlbumIsFullyHydrated = (
      optimisticAlbum?.preview_only !== true
      && (!Number.isFinite(declaredTrackCount) || declaredTrackCount <= optimisticTracks.length)
      && (!declaredMembershipSize || declaredMembershipSize <= optimisticTracks.length)
    );
    if (!optimisticAlbumIsFullyHydrated) return finalizedAlbum;
    const hydratedTracks = optimisticAlbum.tracks.filter((track) => (
      !finalizedPaths.size || finalizedPaths.has(String(track?.path || ''))
    ));
    if (!hydratedTracks.length) return finalizedAlbum;
    return {
      ...mergeVisibleAlbumWithOptimisticCandidate(
        finalizedAlbum,
        { ...optimisticAlbum, tracks: hydratedTracks },
      ),
      preview_only: false,
    };
  });
}

function compareAlbumsWithinGalleryGroup(left, right) {
  const yearCompare = Number(left?.year ?? 9999) - Number(right?.year ?? 9999);
  if (yearCompare) return yearCompare;
  const nameCompare = String(left?.name || '').localeCompare(String(right?.name || ''), undefined, { sensitivity: 'base' });
  if (nameCompare) return nameCompare;
  return String(left?.edition || '').localeCompare(String(right?.edition || ''), undefined, { sensitivity: 'base' });
}

function groupAlbumsForCurrentView(albums) {
  const buckets = new Map();
  (albums || []).forEach((album) => {
    const artist = String(album?.album_artist || '').trim() || 'Unknown Artist';
    if (!buckets.has(artist)) {
      buckets.set(artist, {
        artist,
        artist_display: artist,
        albums: [],
      });
    }
    buckets.get(artist).albums.push(album);
  });
  return Array.from(buckets.values())
    .map((group) => ({
      ...group,
      albums: (group.albums || []).slice().sort(compareAlbumsWithinGalleryGroup),
    }))
    .sort((left, right) => String(left.artist || '').localeCompare(String(right.artist || ''), undefined, { sensitivity: 'base' }));
}

function resolveSelectedArtistFamilyDisplayModeForRuntimeView(view = state.view || {}) {
  return String(
    view?.selected_artist_family_display_mode
      ?? view?.artist_page?.family_display_mode
      ?? 'grouped',
  ).trim().toLowerCase() === 'chronological' ? 'chronological' : 'grouped';
}

function buildSelectedArtistChronologicalGroupsForRuntime(primaryGroups, familyGroups) {
  const seenAlbumKeys = new Set();
  const sortAlbums = (left, right) => {
    const normalizeReleaseDate = (album) => {
      const releaseDate = String(album?.release_date || '').trim();
      if (!releaseDate) return '';
      const parts = releaseDate.split('-');
      if (!parts.length || parts.length > 3 || parts.some((part) => !/^\d+$/.test(part))) {
        return '';
      }
      const year = parts[0].padStart(4, '0');
      const month = (parts[1] || '99').padStart(2, '0');
      const day = (parts[2] || '99').padStart(2, '0');
      return `${year}-${month}-${day}`;
    };
    const normalizeYear = (album) => {
      if (album?.year === null || album?.year === undefined || album?.year === '') return 9999;
      const year = Number(album.year);
      return Number.isInteger(year) ? year : 9999;
    };
    const leftYear = normalizeYear(left);
    const rightYear = normalizeYear(right);
    const leftReleaseKey = normalizeReleaseDate(left) || `${String(leftYear).padStart(4, '0')}-99-99`;
    const rightReleaseKey = normalizeReleaseDate(right) || `${String(rightYear).padStart(4, '0')}-99-99`;
    if (leftReleaseKey !== rightReleaseKey) return leftReleaseKey.localeCompare(rightReleaseKey);
    if (leftYear !== rightYear) return leftYear - rightYear;
    const nameCompare = String(left?.name || '').localeCompare(String(right?.name || ''), undefined, { sensitivity: 'base' });
    if (nameCompare) return nameCompare;
    return String(left?.key || '').localeCompare(String(right?.key || ''), undefined, { sensitivity: 'base' });
  };
  const albums = [...(Array.isArray(primaryGroups) ? primaryGroups : []), ...(Array.isArray(familyGroups) ? familyGroups : [])]
    .flatMap((group) => (Array.isArray(group?.albums) ? group.albums : []))
    .filter((album) => {
      const albumKey = String(album?.key || '').trim();
      if (!albumKey) return true;
      if (seenAlbumKeys.has(albumKey)) return false;
      seenAlbumKeys.add(albumKey);
      return true;
    })
    .sort(sortAlbums);
  if (!albums.length) return [];
  return [{
    artist: 'Chronological',
    artist_display: 'Chronological',
    albums,
  }];
}

function replaceAlbumsInGroupsByTrackPath(groups, updatedAlbums) {
  if (!Array.isArray(groups) || !Array.isArray(updatedAlbums) || !updatedAlbums.length) return groups;
  return groups.map((group) => ({
    ...group,
    albums: (group.albums || []).map((album) => {
      const updatedAlbum = getUpdatedAlbumForTrackPaths(updatedAlbums, getAlbumTrackPaths(album));
      return updatedAlbum || album;
    }),
  }));
}

function patchVisibleAlbumsByTrackPath(updatedAlbums) {
  const candidates = Array.isArray(updatedAlbums) ? updatedAlbums.filter(Boolean) : [];
  if (!candidates.length) return;
  mergeViewPayload({
    artist_groups: replaceAlbumsInGroupsByTrackPath(state.view.artist_groups, candidates),
    primary_artist_groups: replaceAlbumsInGroupsByTrackPath(state.view.primary_artist_groups, candidates),
    family_artist_groups: replaceAlbumsInGroupsByTrackPath(state.view.family_artist_groups, candidates),
  }, { trackSidebarReveal: false });
}

function preserveDocumentScrollPosition(callback) {
  if (typeof callback !== 'function') return;
  const scrollEl = document.scrollingElement || document.documentElement || document.body;
  const galleryScrollEl = document.getElementById('albums-scroll');
  const viewportScroll = getViewportScrollPosition();
  const left = Number(scrollEl?.scrollLeft || viewportScroll.x || 0);
  const top = Number(scrollEl?.scrollTop || viewportScroll.y || 0);
  const galleryLeft = Number(galleryScrollEl?.scrollLeft || 0);
  const galleryTop = Number(galleryScrollEl?.scrollTop || 0);
  const restore = () => {
    if (scrollEl) {
      scrollEl.scrollLeft = left;
      scrollEl.scrollTop = top;
    }
    if (galleryScrollEl) {
      galleryScrollEl.scrollLeft = galleryLeft;
      galleryScrollEl.scrollTop = galleryTop;
    }
    window.scrollTo(left, top);
  };
  callback();
  restore();
  scheduleBrowserAnimationFrame(restore);
}

function albumMatchesRuntimeReplacementIdentity(album, replacementIdentityAliases) {
  if (!replacementIdentityAliases?.size) return false;
  return [
    album?.key,
    album?.album_ref,
    typeof getAlbumRequestKey === 'function' ? getAlbumRequestKey(album) : '',
    typeof getAlbumIdentity === 'function' ? getAlbumIdentity(album) : '',
  ].some((value) => replacementIdentityAliases.has(String(value || '').trim()));
}

function patchAlbumGroupsPreservingMembership(
  groups,
  candidates,
  originalAlbum,
  removalPaths,
  replacementIdentityAliases,
  allowUnmatchedFallback = false,
  allowArbitraryGroupFallback = allowUnmatchedFallback,
) {
  if (!Array.isArray(groups)) return [];
  const originalPaths = getAlbumTrackPaths(originalAlbum);
  const placementsByGroup = new Map();
  const placeCandidate = (candidate) => {
    let placement = null;
    const findPlacement = (predicate) => {
      for (let groupIndex = 0; groupIndex < groups.length; groupIndex += 1) {
        const albums = Array.isArray(groups[groupIndex]?.albums)
          ? groups[groupIndex].albums
          : [];
        const albumIndex = albums.findIndex(predicate);
        if (albumIndex >= 0) return { groupIndex, albumIndex };
      }
      return null;
    };
    placement = findPlacement((album) => (
      albumsShareRuntimeIdentityAlias(album, candidate)
      || albumsShareLogicalReleaseIdentity(album, candidate)
    ));
    if (!placement) {
      const logicalPlacements = [];
      groups.forEach((group, groupIndex) => {
        const albums = Array.isArray(group?.albums) ? group.albums : [];
        albums.forEach((album, albumIndex) => {
          if (
            albumLogicalReleaseBaseMatches(candidate, album)
            && albumsHaveCompatibleLogicalEdition(candidate, album)
          ) {
            logicalPlacements.push({ groupIndex, albumIndex });
          }
        });
      });
      if (logicalPlacements.length === 1) [placement] = logicalPlacements;
    }
    if (!placement) {
      const candidatePaths = getAlbumTrackPaths(candidate);
      placement = findPlacement((album) => albumsShareTrackPath(album, candidatePaths));
    }
    if (!placement && originalAlbum) {
      placement = findPlacement((album) => (
        albumsShareRuntimeIdentityAlias(album, originalAlbum)
        || albumsShareLogicalReleaseIdentity(album, originalAlbum)
        || albumsShareTrackPath(album, originalPaths)
      ));
    }
    if (!placement && allowUnmatchedFallback) {
      const candidateArtist = String(candidate?.album_artist || '').trim();
      const groupIndex = groups.findIndex(
        (group) => String(group?.artist || '').trim() === candidateArtist,
      );
      if (groupIndex >= 0) {
        placement = {
          groupIndex,
          albumIndex: (groups[groupIndex]?.albums || []).length,
        };
      }
    }
    if (!placement && allowArbitraryGroupFallback && groups.length) {
      placement = {
        groupIndex: 0,
        albumIndex: (groups[0]?.albums || []).length,
      };
    }
    if (!placement) return;
    const groupPlacements = placementsByGroup.get(placement.groupIndex) || new Map();
    const slot = groupPlacements.get(placement.albumIndex) || [];
    slot.push(candidate);
    groupPlacements.set(placement.albumIndex, slot);
    placementsByGroup.set(placement.groupIndex, groupPlacements);
  };
  (candidates || []).forEach(placeCandidate);
  return groups.map((group, groupIndex) => {
    const albums = Array.isArray(group?.albums) ? group.albums : [];
    const candidatesByIndex = placementsByGroup.get(groupIndex) || new Map();
    const nextAlbums = [];
    albums.forEach((album, index) => {
      const replacements = candidatesByIndex.get(index);
      if (replacements?.length) {
        nextAlbums.push(...replacements.slice().sort(compareAlbumsWithinGalleryGroup));
      }
      const removeAlbum = Boolean(replacements?.length)
        || albumsShareTrackPath(album, removalPaths)
        || albumMatchesRuntimeReplacementIdentity(album, replacementIdentityAliases);
      if (!removeAlbum) nextAlbums.push(album);
    });
    const trailingReplacements = candidatesByIndex.get(albums.length);
    if (trailingReplacements?.length) {
      nextAlbums.push(...trailingReplacements.slice().sort(compareAlbumsWithinGalleryGroup));
    }
    nextAlbums.sort(compareAlbumsWithinGalleryGroup);
    return {
      ...group,
      artist_display: String(group?.artist_display || group?.artist || ''),
      albums: nextAlbums,
    };
  }).filter((group) => group.albums.length);
}

function getExplicitAlbumArtistEditByPath(tagEdits) {
  const editsByPath = new Map();
  if (!tagEdits || typeof tagEdits !== 'object' || Array.isArray(tagEdits)) {
    return editsByPath;
  }
  Object.entries(tagEdits).forEach(([path, edits]) => {
    if (
      !edits
      || typeof edits !== 'object'
      || !Object.prototype.hasOwnProperty.call(edits, 'album_artist')
    ) {
      return;
    }
    editsByPath.set(
      String(path || ''),
      String(edits.album_artist || '').trim() || 'Unknown Artist',
    );
  });
  return editsByPath;
}

function getCandidateExplicitAlbumArtist(candidate, explicitAlbumArtistByPath) {
  const candidatePaths = getAlbumTrackPaths(candidate);
  for (const [path, albumArtist] of explicitAlbumArtistByPath.entries()) {
    if (candidatePaths.has(path)) return albumArtist;
  }
  return null;
}

function appendMigratedAlbumsToSemanticGroups(groups, migrations, allowArtist) {
  const nextGroups = (Array.isArray(groups) ? groups : []).map((group) => ({
    ...group,
    albums: Array.isArray(group?.albums) ? group.albums.slice() : [],
  }));
  migrations.forEach(({ album, artist }) => {
    if (typeof allowArtist === 'function' && !allowArtist(artist)) return;
    let group = nextGroups.find(
      (candidate) => String(candidate?.artist || '').trim() === artist,
    );
    if (!group) {
      group = {
        artist,
        artist_display: artist,
        albums: [],
      };
      // The gallery lists artists by name: the new artist's section takes its place among them, as the artist
      // tree's does, so the edited card is drawn where the server will put it (FTC-TAGS-050). An artist page
      // keeps its own section order.
      const at = String(state.view?.selected_artist || '').trim() ? -1 : nextGroups.findIndex((candidate) => (
        String(candidate?.artist_display || candidate?.artist || '')
          .localeCompare(artist, undefined, { sensitivity: 'base', numeric: true }) > 0
      ));
      nextGroups.splice(at < 0 ? nextGroups.length : at, 0, group);
    }
    group.albums.push(album);
    group.albums.sort(compareAlbumsWithinGalleryGroup);
  });
  return nextGroups.filter((group) => group.albums.length);
}

function patchAlbumGroupsWithExplicitArtistMigrations(
  groups,
  candidates,
  originalAlbum,
  removalPaths,
  replacementIdentityAliases,
  explicitAlbumArtistByPath,
  allowUnmatchedFallback,
  allowMigrationArtist,
  allowArbitraryGroupFallback = allowUnmatchedFallback,
) {
  const migrations = [];
  const membershipCandidates = [];
  candidates.forEach((candidate) => {
    const artist = getCandidateExplicitAlbumArtist(
      candidate,
      explicitAlbumArtistByPath,
    );
    if (artist === null) {
      membershipCandidates.push(candidate);
      return;
    }
    migrations.push({ album: candidate, artist });
  });
  const patchedGroups = patchAlbumGroupsPreservingMembership(
    groups,
    membershipCandidates,
    originalAlbum,
    removalPaths,
    replacementIdentityAliases,
    allowUnmatchedFallback,
    allowArbitraryGroupFallback,
  );
  return appendMigratedAlbumsToSemanticGroups(
    patchedGroups,
    migrations,
    allowMigrationArtist,
  );
}

function albumIsMountedInGroups(groups, album) {
  if (!album || !Array.isArray(groups)) return false;
  const albumPaths = getAlbumTrackPaths(album);
  return groups.some((group) => (
    (Array.isArray(group?.albums) ? group.albums : []).some((candidate) => (
      albumsShareRuntimeIdentityAlias(candidate, album)
      || albumsShareLogicalReleaseIdentity(candidate, album)
      || albumsShareTrackPath(candidate, albumPaths)
    ))
  ));
}

function synchronizeCurrentViewAlbumIndex() {
  const roleGroups = [
    ...(Array.isArray(state.view.primary_artist_groups)
      ? state.view.primary_artist_groups
      : []),
    ...(Array.isArray(state.view.family_artist_groups)
      ? state.view.family_artist_groups
      : []),
  ];
  const groups = roleGroups.length
    ? roleGroups
    : (Array.isArray(state.view.artist_groups) ? state.view.artist_groups : []);
  if (typeof rebuildAlbumIndex === 'function') {
    rebuildAlbumIndex(groups);
  }
  if (!(state.gallery?.albumIndex instanceof Map)) return;
  groups.forEach((group) => {
    (Array.isArray(group?.albums) ? group.albums : []).forEach((album) => {
      getAlbumRuntimeIdentityAliases(album).forEach((alias) => {
        state.gallery.albumIndex.set(alias, album);
      });
    });
  });
}

// The patched view is the current view, finishing saves already laid over it, plus these albums: its commit
// never lays them again (the overlay itself commits through here; FTC-TAGS-043's reload recursion).
const UPDATED_ALBUMS_COMMIT_OPTIONS = Object.freeze({ trackSidebarReveal: false, overlayPendingTagEdits: false });

// The selected artist's own albums: those it is not only featured on.
function countOwnAlbums(groups) {
  return (groups || []).flatMap((group) => group?.albums || [])
    .filter((album) => album && album.artist_relationship !== 'featured').length;
}

function trackCreditsArtist(track, artist) {
  // The edited value: a track's ``artists`` list is the one before the save.
  return String(track?.artist || '').trim().toLocaleLowerCase() === String(artist || '').trim().toLocaleLowerCase();
}

// Whether a featured album still credits the artist, its tracks read with this save's edits.
function albumStillCreditsArtist(album, artist, tagEdits) {
  const tracks = Array.isArray(album?.tracks) ? album.tracks : [];
  return album?.artist_relationship !== 'featured' || !tracks.length
    || tracks.some((track) => trackCreditsArtist({ ...track, ...(tagEdits?.[String(track?.path || '')] || {}) }, artist));
}

function countGroupAlbums(groups) {
  return (groups || []).reduce((sum, group) => sum + (group?.albums || []).length, 0);
}

function albumCreditsArtistThroughout(album, artist) {
  const tracks = Array.isArray(album?.tracks) ? album.tracks : [];
  return tracks.length > 0 && tracks.every((track) => trackCreditsArtist(track, artist));
}

// Removes from ``groups`` the albums with a track credited to ``artist`` and returns them; emptied groups go too.
function takeAlbumsCreditingArtist(groups, artist) {
  const taken = [];
  const kept = groups.flatMap((group) => {
    const albums = (group?.albums || []).filter((album) => {
      const credits = (album?.tracks || []).some((track) => trackCreditsArtist(track, artist));
      if (credits) taken.push(album);
      return !credits;
    });
    return albums.length ? [{ ...group, albums }] : [];
  });
  groups.splice(0, groups.length, ...kept);
  return taken;
}

const COPY_TRACK_COUNT_FIELDS = ['copy_track_count', 'copy_total_duration_seconds', 'copy_total_duration_display'];

// A save's albums list every track row, copies included; the server says which copy the card counts
// (DUP-COUNT-01). Its answer replaces any the visible card held; without one the card counts its tracks.
function adoptServerCopyTrackCount(album, serverAlbum) {
  const known = Boolean(serverAlbum) && Object.prototype.hasOwnProperty.call(serverAlbum, 'copy_track_count');
  if (!album || typeof album !== 'object' || (!known && COPY_TRACK_COUNT_FIELDS.every((field) => album[field] == null))) {
    return album;
  }
  const adopted = { ...album };
  COPY_TRACK_COUNT_FIELDS.forEach((field) => {
    adopted[field] = known ? (serverAlbum[field] ?? null) : null;
  });
  return adopted;
}

function applyUpdatedAlbumsToCurrentView(updatedAlbums, options = {}) {
  const incomingCandidates = Array.isArray(updatedAlbums) ? updatedAlbums.filter(Boolean) : [];
  const originalAlbum = options.originalAlbum || null;
  if (!incomingCandidates.length && !originalAlbum) return [];
  if (options.preserveGrouping) {
    patchVisibleAlbumsByTrackPath(incomingCandidates);
    if (!options.skipRender) {
      if (options.preserveScroll) preserveDocumentScrollPosition(() => renderView({ preserveScroll: true }));
      else renderView();
    }
    return incomingCandidates;
  }
  const editedPaths = new Set(Object.keys(options.tagEdits || {}));
  if (editedPaths.size && albumIsDemonstrablyFullyHydrated(originalAlbum)
      && !originalAlbum.tag_editor_collection
      && !incomingCandidates.some(candidate => albumsShareLogicalReleaseIdentity(candidate, originalAlbum))) {
    const returnedPaths = new Set(incomingCandidates.flatMap(candidate => Array.from(getAlbumTrackPaths(candidate))));
    const remainingTracks = originalAlbum.tracks.filter(track => (
      !editedPaths.has(String(track.path || '')) && !returnedPaths.has(String(track.path || ''))
    ));
    if (remainingTracks.length) {
      const remainingPaths = new Set(remainingTracks.map(track => String(track.path || '')));
      const duration = remainingTracks.reduce((sum, track) => sum + (Number(track.duration_seconds) || 0), 0);
      // Save responses contain edited destinations, not necessarily the untouched source.
      incomingCandidates.push({ ...originalAlbum, tracks: remainingTracks, copy_track_count: null,
        track_paths: Array.from(remainingPaths), track_count_preview: remainingTracks.length,
        total_duration_seconds: duration, total_duration_display: formatCanonicalAlbumDuration(duration),
        ...(Array.isArray(originalAlbum.track_rows) ? { track_rows: originalAlbum.track_rows.filter(row => remainingPaths.has(String(row.path || row.track_ref || ''))) } : {}),
      });
    }
  }
  const visibleAlbums = collectVisibleAlbumsUnique();
  const candidates = coalesceUniqueVisibleLogicalAlbumCandidates(
    incomingCandidates,
    visibleAlbums,
    originalAlbum,
  ).map((candidate, index) => adoptServerCopyTrackCount(
    enrichChangedLogicalReleaseFromHydratedAlbumIndex(candidate, originalAlbum),
    incomingCandidates[index],
  ));
  const removalPaths = new Set();
  candidates.forEach((album) => {
    getAlbumTrackPaths(album).forEach((path) => removalPaths.add(path));
  });
  if (originalAlbum) {
    getAlbumTrackPaths(originalAlbum).forEach((path) => removalPaths.add(path));
  }

  // An album the save emptied is gone from the library, whatever tracks its card lists.
  const replacementIdentityAliases = new Set(
    (options.retiredAlbumKeys || []).map((key) => String(key || '').trim()).filter(Boolean),
  );
  [...candidates, originalAlbum].filter(Boolean).forEach((album) => {
    [
      album.key,
      album.album_ref,
      typeof getAlbumRequestKey === 'function' ? getAlbumRequestKey(album) : '',
      typeof getAlbumIdentity === 'function' ? getAlbumIdentity(album) : '',
    ].forEach((value) => {
      const alias = String(value || '').trim();
      if (alias) replacementIdentityAliases.add(alias);
    });
  });

  const explicitAlbumArtistByPath = getExplicitAlbumArtistEditByPath(options.tagEdits);
  let grouped = state.view.artist_groups?.length
    ? patchAlbumGroupsWithExplicitArtistMigrations(
      state.view.artist_groups,
      candidates,
      originalAlbum,
      removalPaths,
      replacementIdentityAliases,
      explicitAlbumArtistByPath,
      true,
    )
    : groupAlbumsForCurrentView(candidates);
  if (!grouped.length && candidates.length) {
    grouped = groupAlbumsForCurrentView(candidates);
  }

  if (state.view.selected_artist) {
    const selectedArtist = String(state.view.selected_artist || '');
    const selectedArtistFamilyDisplayMode = resolveSelectedArtistFamilyDisplayModeForRuntimeView(state.view);
    const activeRelatedSet = new Set(Array.isArray(state.view.related_filter_artists) ? state.view.related_filter_artists : []);
    const hasMountedRoleGroups = Boolean(
      state.view.primary_artist_groups?.length
      || state.view.family_artist_groups?.length
    );
    const originalAlbumMountedInPrimaryGroups = albumIsMountedInGroups(
      state.view.primary_artist_groups,
      originalAlbum,
    );
    const originalAlbumMountedInFamilyGroups = albumIsMountedInGroups(
      state.view.family_artist_groups,
      originalAlbum,
    );
    const primaryGroups = !hasMountedRoleGroups
      ? grouped.filter((group) => String(group.artist || '') === selectedArtist)
      : patchAlbumGroupsWithExplicitArtistMigrations(
        state.view.primary_artist_groups,
        candidates,
        originalAlbum,
        removalPaths,
        replacementIdentityAliases,
        explicitAlbumArtistByPath,
        !originalAlbumMountedInFamilyGroups,
        (artist) => artist === selectedArtist,
        false,
      );
    const allFamilyGroups = !hasMountedRoleGroups
      ? grouped.filter((group) => String(group.artist || '') !== selectedArtist)
      : patchAlbumGroupsWithExplicitArtistMigrations(
        state.view.family_artist_groups,
        candidates,
        originalAlbum,
        removalPaths,
        replacementIdentityAliases,
        explicitAlbumArtistByPath,
        !originalAlbumMountedInPrimaryGroups,
        (artist) => artist !== selectedArtist,
        false,
      );
    // Some of the artist's album went to another Album Artist and stays in its folder: whether the folder now
    // makes that artist family is the server's folder rule, which the page cannot read. The page stays as it
    // is while the save is written and draws the server's answer once (owner, 11-29).
    const selectedKey = selectedArtist.toLocaleLowerCase();
    const albumArtistKeys = new Set(candidates.map((album) => String(album?.album_artist || '').trim().toLocaleLowerCase()));
    const editsAlbumArtist = Object.values(options.tagEdits || {}).some((edit) => edit && 'album_artist' in edit);
    if (editsAlbumArtist && String(originalAlbum?.album_artist || '').trim().toLocaleLowerCase() === selectedKey
        && albumArtistKeys.has(selectedKey) && albumArtistKeys.size > 1) {
      return candidates;
    }
    // As the server builds the page, an album one of whose tracks credits the artist is on its page, under
    // Featured On; the family lists only the albums the page does not.
    const featuredFromFamily = takeAlbumsCreditingArtist(allFamilyGroups, selectedArtist);
    // The artist lost its last own album while tracks of the edit are still credited to it (only featured now).
    const lostOwnAlbums = hasMountedRoleGroups && featuredFromFamily.length > 0
      && countOwnAlbums(state.view.primary_artist_groups) > 0 && countOwnAlbums(primaryGroups) === 0;
    if (lostOwnAlbums) {
      if (featuredFromFamily.some((album) => albumCreditsArtistThroughout(album, selectedArtist))) {
        // Still a family member through an album it is credited on throughout: only the server knows the family.
        return candidates;
      }
      // As the server builds it (owner, 11-29): with no own album and none credited throughout, the artist is in
      // no family; it keeps its page with the albums its tracks are still credited on.
      allFamilyGroups.length = 0;
    }
    if (featuredFromFamily.length) {
      const featured = featuredFromFamily.map((album) => ({ ...album, artist_relationship: 'featured' }));
      const own = primaryGroups.find((group) => String(group?.artist || '') === selectedArtist);
      if (own) own.albums = [...(own.albums || []), ...featured];
      else primaryGroups.push({ artist: selectedArtist, albums: featured });
    }
    // A featured album none of whose tracks credits the artist any more leaves its page.
    primaryGroups.splice(0, primaryGroups.length, ...primaryGroups
      .map((group) => ({ ...group, albums: (group?.albums || []).filter((album) => albumStillCreditsArtist(album, selectedArtist, options.tagEdits)) }))
      .filter((group) => group.albums.length));
    const destination = candidates.map((album) => String(album?.album_artist || '').trim())
      .find((artist) => artist && artist.toLocaleLowerCase() !== selectedArtist.toLocaleLowerCase());
    if (destination && hasMountedRoleGroups && !countGroupAlbums(primaryGroups) && !countGroupAlbums(allFamilyGroups)) {
      // Nothing credits the artist now and its albums went to another: the page stays as it is while the save
      // is written, and the save's end opens that artist (owner, 11-29), never an empty page.
      options.onSelectedArtistEmptied?.(destination);
      return candidates;
    }
    const nextFamilyArtists = [
      ...allFamilyGroups.map((group) => String(group.artist || '').trim()),
      ...featuredFromFamily.map((album) => String(album?.album_artist || '').trim()),
    ].filter((artist) => artist && artist !== selectedArtist);
    // An artist whose mounted family group this edit emptied (an undone credit move) is no longer family.
    const emptiedFamilyArtists = new Set(
      ((hasMountedRoleGroups ? state.view.family_artist_groups : state.view.artist_groups) || [])
        .map((group) => String(group.artist || '').trim())
        .filter((artist) => artist && artist !== selectedArtist && !nextFamilyArtists.includes(artist)),
    );
    const allFamilyArtists = lostOwnAlbums ? [] : Array.from(new Set([
      ...(Array.isArray(state.view.related_artists) ? state.view.related_artists : [])
        .filter((artist) => !emptiedFamilyArtists.has(String(artist || '').trim())),
      ...nextFamilyArtists,
    ])).sort((left, right) => left.localeCompare(right, undefined, { sensitivity: 'base' }));
    const visibleFamilyGroups = activeRelatedSet.size
      ? allFamilyGroups.filter((group) => groupMatchesRelatedArtists(group, activeRelatedSet))
      : (state.view.primary_filter_active ? [] : allFamilyGroups);
    const nextPrimaryGroups = (state.view.primary_filter_active || !activeRelatedSet.size) ? primaryGroups : [];
    const nextArtistGroups = selectedArtistFamilyDisplayMode === 'chronological'
      ? buildSelectedArtistChronologicalGroupsForRuntime(nextPrimaryGroups, visibleFamilyGroups)
      : [...nextPrimaryGroups, ...visibleFamilyGroups];
    mergeViewPayload({
      related_artists: allFamilyArtists,
      primary_artist_groups: nextPrimaryGroups,
      family_artist_groups: visibleFamilyGroups,
      artist_groups: nextArtistGroups,
      album_count: (nextPrimaryGroups.reduce((sum, group) => sum + (group.albums || []).length, 0)
        + visibleFamilyGroups.reduce((sum, group) => sum + (group.albums || []).length, 0)),
      artist_count: (nextPrimaryGroups.length + visibleFamilyGroups.length),
    }, UPDATED_ALBUMS_COMMIT_OPTIONS);
  } else {
    mergeViewPayload({
      artist_groups: grouped,
      album_count: grouped.reduce((sum, group) => sum + (group.albums || []).length, 0),
      artist_count: grouped.length,
    }, UPDATED_ALBUMS_COMMIT_OPTIONS);
  }
  if (options.skipRender) synchronizeCurrentViewAlbumIndex();
  if (!options.skipRender) {
    if (options.preserveScroll) {
      preserveDocumentScrollPosition(() => renderView({ preserveScroll: true }));
    } else {
      renderView();
    }
  }
  return candidates;
}

async function prependUtilityLogHistoryEntry(entry) {
  if (!entry || typeof entry !== 'object') return;
  state.utility.logHistoryController?.markStale(String(entry.revision || 'new-activity'));
}

function applyExplicitFinalizedAlbumArtistEdits(finalizedAlbums, tagEdits) {
  if (!tagEditsExplicitlyChangeAlbumArtist(tagEdits)) return finalizedAlbums;
  return (finalizedAlbums || []).map((album) => {
    let explicitCandidateAlbumArtist = null;
    const tracks = (Array.isArray(album?.tracks) ? album.tracks : []).map((track) => {
      const edits = tagEdits[String(track?.path || '')];
      if (
        !edits
        || typeof edits !== 'object'
        || !Object.prototype.hasOwnProperty.call(edits, 'album_artist')
      ) {
        return track;
      }
      explicitCandidateAlbumArtist = String(edits.album_artist || '').trim();
      return {
        ...track,
        album_artist: explicitCandidateAlbumArtist,
      };
    });
    if (explicitCandidateAlbumArtist === null) return album;
    return {
      ...album,
      album_artist: explicitCandidateAlbumArtist,
      tracks,
    };
  });
}

function claimProblematicSaveTaskMutation(taskId, originalAlbum, expectedAlbumKey = '') {
  const normalizedTaskId = String(taskId || '').trim();
  const selectedKey = String(state.utility?.selectedProblematicKey || '').trim();
  const normalizedExpectedAlbumKey = String(expectedAlbumKey || '').trim();
  if (
    !normalizedTaskId
    || state.utility?.activeTab !== 'problematic-files'
    || !state.utility?.loaded
    || !selectedKey
    || (normalizedExpectedAlbumKey && selectedKey !== normalizedExpectedAlbumKey)
  ) return null;
  const selectedAlbum = findProblematicItemByKey(selectedKey);
  const originalKey = String(originalAlbum?.key || '').trim();
  if (!selectedAlbum || !originalAlbum || (originalKey !== selectedKey && !albumsShareTrackPath(selectedAlbum, getAlbumTrackPaths(originalAlbum)))) {
    return null;
  }
  const existing = state.utility.problematicMutation;
  if (existing) {
    return String(existing.taskId || '') === normalizedTaskId
      && String(existing.albumKey || '') === selectedKey
      ? existing
      : null;
  }
  const list = typeof getUtilityModalElements === 'function'
    ? getUtilityModalElements()?.list
    : null;
  const mutation = {
    taskId: normalizedTaskId,
    albumKey: selectedKey,
    originalTrackPaths: Array.from(getAlbumTrackPaths(originalAlbum)),
    priorScrollTop: Number(list?.scrollTop || 0),
    priorScrollHeight: Number(list?.scrollHeight || 0),
  };
  if (String(state.utility.pinnedProblematicKey || '') === selectedKey) {
    state.utility.pinnedProblematicKey = '';
  }
  state.utility.problematicMutation = mutation;
  if (typeof renderUtilityModalContent === 'function') renderUtilityModalContent();
  return mutation;
}

// `problematicAlbum` is the save's own answer for its album (null: no problem left); undefined leaves
// the list for a later reconciliation.
// The selected album left the list: nothing stays selected, and the list does not pick another album.
function clearProblematicSelection() {
  state.utility.selectedProblematicKey = '';
  state.utility.problematicSelectionCleared = true;
}

async function settleProblematicSaveTaskMutation(taskId, { reconcileSelection = false, problematicAlbum } = {}) {
  const normalizedTaskId = String(taskId || '').trim();
  const mutation = state.utility?.problematicMutation;
  if (!mutation || String(mutation.taskId || '') !== normalizedTaskId) return false;
  const mutationOwnsView = (
    String(state.utility.selectedProblematicKey || '') === String(mutation.albumKey || '')
  );
  if (problematicAlbum !== undefined) {
    const originalPaths = new Set(mutation.originalTrackPaths || []);
    const listed = replaceProblematicEntries(state.utility.problematicFiles, mutation.albumKey, originalPaths, problematicAlbum);
    const searched = replaceProblematicEntries(
      state.utility.problematicServerSearchItems, mutation.albumKey, originalPaths, problematicAlbum,
    );
    if (problematicAlbum && !listed.placed && !searched.placed) listed.items.push(problematicAlbum);
    state.utility.problematicFiles = listed.items;
    state.utility.problematicServerSearchItems = searched.items;
    rememberProblematicServerSearchAnswer();
    rememberSettledProblematicSave(mutation.albumKey, originalPaths, problematicAlbum);
  }
  if (reconcileSelection && mutationOwnsView) {
    const items = getFilteredProblematicAlbums();
    const survivingKeys = new Set(items.map((album) => String(album?.key || '')).filter(Boolean));
    const selectedKey = String(mutation.albumKey || '');
    if (survivingKeys.has(selectedKey)) {
      state.utility.selectedProblematicKey = selectedKey;
    } else {
      const retainedAlbum = findAlbumByTrackPaths(
        items,
        new Set(Array.isArray(mutation.originalTrackPaths) ? mutation.originalTrackPaths : []),
      );
      if (retainedAlbum) state.utility.selectedProblematicKey = String(retainedAlbum.key || '');
      else clearProblematicSelection();
    }
    const survivorKey = String(state.utility.selectedProblematicKey || '');
    const survivor = items.find((album) => String(album?.key || '') === survivorKey) || null;
    if (survivor && survivor.detail_loaded !== true && typeof loadProblematicAlbumDetail === 'function') {
      await loadProblematicAlbumDetail(survivorKey, false, { render: false });
    }
  }
  const priorScrollTop = Number(mutation.priorScrollTop || 0);
  state.utility.problematicMutation = null;
  if (typeof renderUtilityModalContent === 'function') renderUtilityModalContent();
  const list = typeof getUtilityModalElements === 'function'
    ? getUtilityModalElements()?.list
    : null;
  if (list && mutationOwnsView) {
    const targetScrollHeight = Math.max(
      Number(mutation.priorScrollHeight || 0),
      priorScrollTop + Number(list.clientHeight || 0),
    );
    const ownerDocument = list.ownerDocument
      || (typeof document !== 'undefined' ? document : null);
    const retainedContent = ownerDocument?.createElement && typeof list.appendChild === 'function'
      ? ownerDocument.createElement('div')
      : null;
    let retainedContentHeight = Math.max(
      0,
      targetScrollHeight - Number(list.scrollHeight || 0),
    );
    if (retainedContent) {
      retainedContent.setAttribute('data-problematic-scroll-retainer', '');
      retainedContent.setAttribute('aria-hidden', 'true');
      retainedContent.style.flex = `0 0 ${retainedContentHeight}px`;
      retainedContent.style.height = `${retainedContentHeight}px`;
      retainedContent.style.pointerEvents = 'none';
      list.appendChild(retainedContent);
      const releaseRetainedGeometry = () => {
        retainedContent.remove?.();
        list.removeEventListener?.('pointerdown', releaseRetainedGeometry);
        list.removeEventListener?.('wheel', releaseRetainedGeometry);
        list.removeEventListener?.('keydown', releaseRetainedGeometry);
      };
      list.addEventListener?.('pointerdown', releaseRetainedGeometry);
      list.addEventListener?.('wheel', releaseRetainedGeometry, { passive: true });
      list.addEventListener?.('keydown', releaseRetainedGeometry);
    }
    const restoreOwnedScroll = () => {
      if (retainedContent && !retainedContent.isConnected && 'isConnected' in retainedContent) return;
      if (retainedContent) {
        // The line under the last row while more pages load goes away again: its height holds no place.
        const loadingLine = list.querySelector?.('[data-problematic-list-footer]');
        const loadingLineHeight = loadingLine
          ? Math.max(0, retainedContent.offsetTop - loadingLine.offsetTop) : 0;
        const naturalScrollHeight = Math.max(
          0,
          Number(list.scrollHeight || 0) - retainedContentHeight - loadingLineHeight,
        );
        retainedContentHeight = Math.max(0, targetScrollHeight - naturalScrollHeight);
        retainedContent.style.flex = `0 0 ${retainedContentHeight}px`;
        retainedContent.style.height = `${retainedContentHeight}px`;
      }
      list.scrollTop = priorScrollTop;
      // The render above read the offset the shrunken list clamped to; mount the restored offset's rows
      // before this frame paints (FTC-UTIL-PROBLEMS-017: never one frame of the wrong window).
      if (typeof syncProblematicFilesVirtualWindow === 'function') syncProblematicFilesVirtualWindow();
    };
    restoreOwnedScroll();
    if (typeof scheduleBrowserAnimationFrame === 'function') {
      scheduleBrowserAnimationFrame(() => {
        restoreOwnedScroll();
        scheduleBrowserAnimationFrame(restoreOwnedScroll);
      });
    }
  }
  return true;
}

async function refreshLoadedProblematicFilesAfterSaveCompletion() {
  if (!state.utility?.loaded && !state.utility?.loading) return false;
  const staleLoadPromise = state.utility.loadPromise;
  if (state.utility.loading && staleLoadPromise) {
    try {
      await staleLoadPromise;
    } catch (error) {
      console.warn(
        '[AlbumHaven][SaveTask] The previous Problematic Files load failed before the completed save refresh.',
        error,
      );
    }
  }
  const previousCompleteLoadPromise = state.utility.completeLoadPromise;
  const refreshPromise = loadProblematicFiles(true, { render: false });
  const completeRefreshPromise = state.utility.completeLoadPromise;
  if (completeRefreshPromise && completeRefreshPromise !== previousCompleteLoadPromise) {
    completeRefreshPromise.problematicSaveTaskRefresh = true;
  }
  await refreshPromise;
  const utilityOverlay = typeof getUtilityModalElements === 'function'
    ? getUtilityModalElements()?.overlay
    : null;
  if (
    !state.utility?.problematicMutation
    && !state.utility?.problematicNavigationActiveToken
    && utilityOverlay?.hidden === false
    && typeof renderUtilityModalContent === 'function'
  ) {
    renderUtilityModalContent();
  }
  return true;
}

async function reconcileCommittedTagEditDestination(terminalPayload, context = {}) {
  const status = String(
    terminalPayload?.status || terminalPayload?.save_task_status || '',
  ).trim().toLowerCase();
  const destinationArtist = String(terminalPayload?.destination_artist || '').trim();
  const destinationAlbumKey = String(
    terminalPayload?.destination_album_key || '',
  ).trim();
  const destinationAlbumId = Number(terminalPayload?.destination_album_id || 0);
  const shouldApplyResponse = typeof context.shouldApplyResponse === 'function'
    ? context.shouldApplyResponse
    : () => true;
  if (
    status !== 'completed'
    || !destinationArtist
    || !shouldApplyResponse(terminalPayload)
  ) return false;

  const orphanedArtists = new Set(
    (Array.isArray(terminalPayload?.orphaned_source_artists)
      ? terminalPayload.orphaned_source_artists
      : [])
      .map((artist) => String(artist || '').trim().toLocaleLowerCase())
      .filter(Boolean),
  );
  const selectedArtist = String(state.view?.selected_artist || '').trim();
  const selectedArtistKey = selectedArtist.toLocaleLowerCase();
  if (
    !selectedArtist
    || (
      selectedArtistKey !== destinationArtist.toLocaleLowerCase()
      && !orphanedArtists.has(selectedArtistKey)
    )
  ) return false;

  const activeQuery = String(state.view?.query || '').trim();
  if (
    activeQuery
    && selectedArtistKey === destinationArtist.toLocaleLowerCase()
    && String(state.view?.search_context?.selected_artist_source || '').trim() === 'auto_top_match'
  ) return false;
  const destinationView = {
    ...state.view,
    selected_artist: destinationArtist,
    all_artists_active: false,
    related_filter_artists: [],
    primary_filter_active: false,
    ...(activeQuery ? {
      search_context: {
        ...(state.view?.search_context || {}),
        selected_artist: destinationArtist,
        selected_artist_source: 'requested_artist',
      },
    } : {}),
  };
  const refreshed = await fetchAndRender(
    buildApiUrl(destinationView, { rootFullPayload: true }),
    false,
    {
      ...(context.renderOptions || {}),
      restartIfSameUrl: true,
      shouldApplyResponse,
    },
  );
  if (
    !refreshed
    || !shouldApplyResponse(terminalPayload)
    || String(state.view?.selected_artist || '').trim() !== destinationArtist
  ) return false;

  if (destinationAlbumKey) {
    const updatedDestinationAlbums = (
      Array.isArray(terminalPayload?.updated_albums) ? terminalPayload.updated_albums : []
    ).filter((album) => (
      getAlbumRuntimeIdentityAliases(album).has(destinationAlbumKey)
      || (
        destinationAlbumId > 0
        && Number(album?.album_id || 0) === destinationAlbumId
      )
    ));
    const destinationVisible = collectVisibleAlbumsUnique().some((album) => (
      getAlbumRuntimeIdentityAliases(album).has(destinationAlbumKey)
      || updatedDestinationAlbums.some((updatedAlbum) => (
        albumsShareTrackPath(album, getAlbumTrackPaths(updatedAlbum))
        || albumsShareLogicalReleaseIdentity(album, updatedAlbum)
      ))
    ));
    if (!destinationVisible) return false;
  }

  const destinationSidebarKey = destinationArtist.toLocaleLowerCase();
  const sidebarArtists = Array.isArray(state.view?.artists_sidebar)
    ? state.view.artists_sidebar
    : [];
  if (!sidebarArtists.some((item) => (
    String(item?.artist || '').trim().toLocaleLowerCase() === destinationSidebarKey
  ))) {
    const destinationGroup = [
      ...(state.view?.primary_artist_groups || []),
      ...(state.view?.artist_groups || []),
    ].find((group) => (
      String(group?.artist || group?.artist_display || '').trim().toLocaleLowerCase()
        === destinationSidebarKey
    ));
    const albumCount = Number(destinationGroup?.album_count || destinationGroup?.count || 0)
      || Math.max(1, Array.isArray(destinationGroup?.albums) ? destinationGroup.albums.length : 0);
    if (Number.isSafeInteger(state.view.artists_sidebar_start)) {
      // A window of the tree (0374) adds it only where it sorts among the held rows.
      applyArtistTreeDeltasToView(state.view, [[destinationSidebarKey, { artist: destinationArtist, delta: albumCount }]]);
    } else {
      state.view.artists_sidebar = [
        ...sidebarArtists,
        { artist: destinationArtist, count: albumCount },
      ].sort((left, right) => String(left?.artist || '').localeCompare(
        String(right?.artist || ''),
        undefined,
        { sensitivity: 'base' },
      ));
    }
  }

  if (orphanedArtists.size) {
    const heldArtists = state.view.artists_sidebar || [];
    state.view.artists_sidebar = heldArtists.filter((item) => (
      !orphanedArtists.has(String(item?.artist || '').trim().toLocaleLowerCase())
    ));
    if (Number.isSafeInteger(state.view.artists_sidebar_start)) {
      // A window of the tree (0374) counts the whole tree: it loses the held artists it dropped.
      state.view.artist_count = Math.max(0, Number(state.view.artist_count || 0)
        - (heldArtists.length - state.view.artists_sidebar.length));
    }
    for (const key of ['artist_groups', 'primary_artist_groups', 'family_artist_groups']) {
      state.view[key] = (state.view[key] || []).filter((group) => (
        !orphanedArtists.has(
          String(group?.artist || group?.artist_display || '').trim().toLocaleLowerCase(),
        )
      ));
    }
  }
  if (typeof buildUrl === 'function' && window?.history?.replaceState) {
    replaceBrowserViewState(state.view);
  }
  return true;
}

async function watchSaveTask(taskId, context = {}) {
  const normalizedId = String(taskId || '').trim();
  if (!normalizedId) return;
  const originalAlbum = context.originalAlbum || null;
  const hasProblematicMutationOriginKey = Object.prototype.hasOwnProperty.call(
    context,
    'problematicMutationOriginKey',
  );
  const problematicMutationOriginKey = String(
    context.problematicMutationOriginKey || '',
  ).trim();
  const problematicMutation = (
    !hasProblematicMutationOriginKey || problematicMutationOriginKey
  )
    ? claimProblematicSaveTaskMutation(
      normalizedId,
      originalAlbum,
      problematicMutationOriginKey,
    )
    : null;
  const hasOriginatingViewStateRevision = Object.prototype.hasOwnProperty.call(
    context,
    'originatingViewStateRevision',
  );
  const originatingViewStateRevision = Number(context.originatingViewStateRevision || 0);
  const tagEditMutationClaim = context.tagEditMutationClaim || (
    hasOriginatingViewStateRevision && originalAlbum
      ? claimTagEditViewMutation(originalAlbum)
      : null
  );
  // Owner (2026-11-19): after "Saved" the person may search or navigate at once. The save's own
  // Gallery requests must not abort that request or take the view back, so before each one the save
  // waits for a request in flight and, if someone else started it, follows the view it shows.
  let viewRequestIdAtCompletion = null;
  const ownViewRequestIds = new Set();
  let navigatedAfterCompletion = false;
  const latestViewRequestId = () => Number(state.ui?.activeViewRequestId || 0);
  const yieldToNavigationAfterCompletion = async () => {
    for (let waitedMs = 0; state.busy && waitedMs < 10000; waitedMs += 100) {
      await waitForBrowserTimeout(100);
    }
    const latestId = latestViewRequestId();
    if (latestId !== viewRequestIdAtCompletion && !ownViewRequestIds.has(latestId)) {
      navigatedAfterCompletion = true;
    }
  };
  const ownViewRequest = (request) => {
    ownViewRequestIds.add(latestViewRequestId());
    return request;
  };
  const originStillOwnsView = () => !navigatedAfterCompletion && (
    !hasOriginatingViewStateRevision
    || Number(state.ui?.viewStateRevision || 0) === originatingViewStateRevision
  );
  const originatingViewRequestUrl = String(context.originatingViewRequestUrl || '').trim();
  // A content search's top artist is refreshed as the same search so its other matches stay. A search for
  // an artist's own name keeps that artist: re-running it as a search reshuffled the open utilities.
  const saveTaskRefreshView = () => (
    (state.view?.search_context?.artist_name_match_artists || []).length
      ? state.view
      : viewForSearchRefresh(state.view)
  );
  const currentViewMatchesOriginRequest = () => (
    Boolean(originatingViewRequestUrl)
    && typeof buildApiUrl === 'function'
    && String(buildApiUrl(state.view) || '').trim() === originatingViewRequestUrl
  );
  const mutationStillOwnsOriginResources = () => (
    !tagEditMutationClaim
    || tagEditViewMutationStillOwnsResources(tagEditMutationClaim)
  );
  const canReconcileOriginView = () => (
    originStillOwnsView() && mutationStillOwnsOriginResources()
  );
  const mutationWasSuperseded = () => !mutationStillOwnsOriginResources();
  let absoluteScrollPosition = context.absoluteScrollPosition
    && Number.isFinite(Number(context.absoluteScrollPosition.scrollTop))
    && Number.isFinite(Number(context.absoluteScrollPosition.scrollLeft))
    ? {
      scrollLeft: Number(context.absoluteScrollPosition.scrollLeft),
      scrollTop: Number(context.absoluteScrollPosition.scrollTop),
    }
    : null;
  let absoluteScrollOwnerGeneration = Number.isSafeInteger(
    context.absoluteScrollOwnerGeneration,
  )
    ? context.absoluteScrollOwnerGeneration
    : null;
  let renderOptions = context.preserveAbsoluteScroll === true
    ? {
      preserveScroll: true,
      preserveAbsoluteScroll: true,
      ...(absoluteScrollPosition ? { absoluteScrollPosition } : {}),
    }
    : { preserveScroll: true };
  const refreshAbsoluteScrollForUserIntent = () => {
    if (
      !Number.isSafeInteger(absoluteScrollOwnerGeneration)
      || context.preserveAbsoluteScroll !== true
      || (!originStillOwnsView() && !currentViewMatchesOriginRequest())
      || typeof virtualGrid === 'undefined'
      || typeof virtualGrid?.getUserScrollIntentGeneration !== 'function'
      || typeof document === 'undefined'
      || typeof document.getElementById !== 'function'
    ) return false;
    const currentGeneration = virtualGrid.getUserScrollIntentGeneration();
    if (
      !Number.isSafeInteger(currentGeneration)
      || currentGeneration === absoluteScrollOwnerGeneration
    ) return false;
    const galleryScroll = document.getElementById('albums-scroll');
    if (
      !galleryScroll
      || !Number.isFinite(Number(galleryScroll.scrollTop))
      || !Number.isFinite(Number(galleryScroll.scrollLeft))
    ) return false;
    absoluteScrollPosition = {
      scrollLeft: Number(galleryScroll.scrollLeft),
      scrollTop: Number(galleryScroll.scrollTop),
    };
    absoluteScrollOwnerGeneration = currentGeneration;
    renderOptions = { ...renderOptions, absoluteScrollPosition };
    return true;
  };
  const currentRenderOptions = () => {
    refreshAbsoluteScrollForUserIntent();
    return renderOptions;
  };
  const currentViewRenderOptions = () => (
    originStillOwnsView() || currentViewMatchesOriginRequest()
      ? { ...currentRenderOptions(), preserveGalleryOptionsMenu: true }
      : { preserveScroll: true, preserveGalleryOptionsMenu: true }
  );
  const restoreOwnedAbsoluteScroll = () => {
    refreshAbsoluteScrollForUserIntent();
    if (
      !absoluteScrollPosition
      || (!originStillOwnsView() && !currentViewMatchesOriginRequest())
      || typeof document === 'undefined'
      || typeof document.getElementById !== 'function'
    ) return false;
    if (
      typeof virtualGrid !== 'undefined'
      && virtualGrid
      && typeof virtualGrid.restoreOwnedAbsoluteScrollPosition === 'function'
    ) {
      return virtualGrid.restoreOwnedAbsoluteScrollPosition(absoluteScrollPosition);
    }
    const galleryScroll = document.getElementById('albums-scroll');
    if (!galleryScroll) return false;
    galleryScroll.scrollLeft = absoluteScrollPosition.scrollLeft;
    galleryScroll.scrollTop = absoluteScrollPosition.scrollTop;
    return true;
  };
  let providedTerminalPayload = context.terminalPayload
    && typeof context.terminalPayload === 'object'
    && !Array.isArray(context.terminalPayload)
    ? {
      ...context.terminalPayload,
      task_id: String(
        context.terminalPayload.task_id
        || context.terminalPayload.save_task_id
        || normalizedId,
      ).trim(),
      status: String(
        context.terminalPayload.status
        || context.terminalPayload.save_task_status
        || '',
      ).trim().toLowerCase(),
    }
    : null;
  let completionAnnounced = false;
  // Owner (2026-11-23): a finishing save (files written, the library catching up) is watched until it ends,
  // so the page is never left silent: the usual notice at the usual point, then slower checks.
  let lastTaskStatus = '';
  let stillUpdatingShown = false;
  const showStillUpdating = () => {
    if (stillUpdatingShown || mutationWasSuperseded()) return;
    stillUpdatingShown = true;
    // Owner (2026-11-23), their words: "Tags still updating: your edits remain queued."
    showRepairAlert(
      'Your edits remain queued.',
      'info',
      8000,
      { title: 'Tags still updating', dismissible: true },
    );
  };
  for (let attempt = 0; attempt < 120 || (lastTaskStatus === 'finishing' && !mutationWasSuperseded()); attempt += 1) {
    const consumesProvidedTerminalPayload = Boolean(
      providedTerminalPayload
      && (attempt === 0 || providedTerminalPayload.status === 'completed'),
    );
    try {
      let data = providedTerminalPayload;
      if (!consumesProvidedTerminalPayload) {
        const response = await fetch(`/utilities/save-task/${encodeURIComponent(normalizedId)}`, { headers: { Accept: 'application/json' } });
        data = await response.json().catch(() => ({}));
        if (!response.ok || !data.ok) {
          throw new Error(data.error || 'Unable to load save task.');
        }
      } else if (!data.ok) {
        throw new Error(data.error || 'Unable to load save task.');
      }
      lastTaskStatus = String(data.status || '').trim().toLowerCase();
      const responseTaskId = String(data.task_id || '').trim();
      if (responseTaskId && responseTaskId !== normalizedId) {
        providedTerminalPayload = null;
        await waitForBrowserTimeout(500);
        continue;
      }
      if (data.status === 'completed') {
        const completionMessage = String(
          context.tagEditAlert?.completionMessage || '',
        ).trim();
        // EDIT-TAGS-PARTIAL-SAVE (owner, 2026-12-08): a partly saved edit names the tracks it could not save.
        const unsaved = context.tagEditAlert?.unsaved;
        // Owner (2026-11-19): "Saved" shows once the server has accepted the save; the Gallery
        // refetch below still runs and corrects the cards.
        if ((completionMessage || unsaved) && !completionAnnounced) {
          completionAnnounced = true;
          if (unsaved) {
            const completionWarnings = (Array.isArray(data.warnings) ? data.warnings : [])
              .map((warning) => String(warning || '').trim())
              .filter(Boolean);
            showRepairAlert([unsaved.message, ...completionWarnings].join(' '), 'warning', null, unsaved.options);
          } else {
            const completion = buildTagEditCompletionAlert(context.tagEditAlert, data);
            showRepairAlert(completion.message, completion.severity,
              completion.severity === 'warning' ? 8000 : 2000, { title: completion.title });
          }
          if (context.musicBrainzUnlinked) announceMusicBrainzLookup('album');
        }
        viewRequestIdAtCompletion ??= latestViewRequestId();
        const committedInventoryMutationRevision = Number(data.inventory_mutation_revision);
        const responseContainsCommittedInventoryMutation = (responseData) => (
          !Number.isSafeInteger(committedInventoryMutationRevision)
          || committedInventoryMutationRevision <= 0
          || (
            Number(responseData?.inventory_mutation_revision) >= committedInventoryMutationRevision
            && responseData?.gallery_page?.projection_stale !== true
          )
        );
        const preRefreshVisibleAlbums = collectVisibleAlbumsUnique();
        const openTrackModalRefreshes = [];
        const deferOpenTrackModalRefresh = (refresh) => openTrackModalRefreshes.push(refresh);
        // A save that answered with its own Problematic Files entry has updated the list already; a whole-list
        // read right after the commit can still serve the index row the save replaced.
        if (!context.problematicEntryApplied) await refreshLoadedProblematicFilesAfterSaveCompletion();
        await yieldToNavigationAfterCompletion();
        let destinationViewReconciled = false;
        // A save that took the last credit of the page's artist: the page held its view for this moment, and
        // opens the artist the album belongs to.
        const emptiedArtist = context.emptiedArtistDestination
          ? String(state.view?.selected_artist || '').trim()
          : '';
        const destinationPayload = emptiedArtist ? {
          ...data,
          destination_artist: data.destination_artist || context.emptiedArtistDestination,
          orphaned_source_artists: [...(data.orphaned_source_artists || []), emptiedArtist],
        } : data;
        if (destinationPayload.destination_artist && canReconcileOriginView()) {
          try {
            destinationViewReconciled = await ownViewRequest(reconcileCommittedTagEditDestination(
              destinationPayload,
              {
                renderOptions: { ...currentViewRenderOptions(), deferOpenTrackModalRefresh },
                shouldApplyResponse: responseData => (
                  !mutationWasSuperseded()
                  && responseContainsCommittedInventoryMutation(responseData)
                ),
              },
            ));
          } catch (destinationError) {
            console.warn(
              '[AlbumHaven][SaveTask] Saved tags, but failed to open the committed destination artist.',
              destinationError,
            );
          }
        }
        const finalizedAlbums = applyExplicitFinalizedAlbumArtistEdits(
          Array.isArray(data.updated_albums) ? data.updated_albums : [],
          context.tagEdits,
        );
        // Albums the save joined into another: their cards go, even those that list no tracks.
        const retiredAlbumKeys = Array.isArray(data.retired_album_keys) ? data.retired_album_keys : [];
        const structuralTagEditRequiresMountedGalleryChildReplacement = (
          tagEditsRequireMountedGalleryChildReplacement(context.tagEdits)
        );
        const finalizedAlbumsKeepOriginalMembership = (
          finalizedAlbumsPreserveOriginalMembership(originalAlbum, finalizedAlbums)
        );
        const structuralTagEditRequiresCanonicalView = (
          structuralTagEditRequiresMountedGalleryChildReplacement
          && finalizedAlbumsKeepOriginalMembership
        );
        const finalizedAlbumsHaveCanonicalRuntimeIdentities = (
          finalizedAlbums.length > 0
          && finalizedAlbums.every((album) => (
            String(album?.request_key || '').trim()
            || String(album?.identity_key || '').trim()
          ))
        );
        const structuralMembershipTransferRequiresCanonicalRefresh = (
          structuralTagEditRequiresMountedGalleryChildReplacement
          && !finalizedAlbumsKeepOriginalMembership
        );
        const finalizedAlbumsCoverOriginalMembership = (
          finalizedAlbumsCoverExpectedTrackPaths(
            originalAlbum,
            context.optimisticAlbums,
            finalizedAlbums,
          )
        );
        const structuralPartialMembershipRequiresCanonicalRefresh = (
          structuralTagEditRequiresMountedGalleryChildReplacement
          && !finalizedAlbumsCoverOriginalMembership
        );
        // A save that left a chosen file unsaved is drawn from the server's answer alone. The save's revision is
        // committed before the gallery lists a new album, so an answer that shows one of the save's albums must
        // show each of them the page showed; until then the page keeps what it drew and asks again.
        const namesSameAlbum = (left, right) => {
          const rightAliases = getAlbumRuntimeIdentityAliases(right);
          return Array.from(getAlbumRuntimeIdentityAliases(left)).some((alias) => rightAliases.has(alias))
            || albumsShareLogicalReleaseIdentity(left, right);
        };
        const savedAlbumsShown = finalizedAlbums.filter((saved) => (
          preRefreshVisibleAlbums.some((visible) => namesSameAlbum(visible, saved))
        ));
        const answerListsTheSavedAlbumsItShows = (responseData) => {
          if (!structuralPartialMembershipRequiresCanonicalRefresh) return true;
          const answered = [
            responseData?.primary_artist_groups, responseData?.family_artist_groups, responseData?.artist_groups,
          ].flatMap((groups) => (Array.isArray(groups) ? groups : []))
            .flatMap((group) => (Array.isArray(group?.albums) ? group.albums : []));
          const listed = savedAlbumsShown.filter((saved) => answered.some((entry) => namesSameAlbum(entry, saved)));
          return !listed.length || listed.length === savedAlbumsShown.length;
        };
        let modalUpdatedAlbums = finalizedAlbums;
        let viewRefreshed = destinationViewReconciled;
        let viewReconciledLocally = false;
        const currentViewContainsAffectedAlbum = () => {
          const affectedAlbums = [originalAlbum, ...finalizedAlbums].filter(Boolean);
          if (!affectedAlbums.length) return true;
          return collectVisibleAlbumsUnique().some((visibleAlbum) => (
            affectedAlbums.some((affectedAlbum) => {
              const visibleAliases = getAlbumRuntimeIdentityAliases(visibleAlbum);
              const sharesRuntimeIdentity = Array.from(
                getAlbumRuntimeIdentityAliases(affectedAlbum),
              ).some((alias) => visibleAliases.has(alias));
              return sharesRuntimeIdentity
                || albumsShareTrackPath(visibleAlbum, getAlbumTrackPaths(affectedAlbum))
                || albumsShareLogicalReleaseIdentity(visibleAlbum, affectedAlbum);
            })
          ));
        };
        await yieldToNavigationAfterCompletion();
        if (data.requires_view_refresh) {
          if (
            !viewRefreshed
            &&
            canReconcileOriginView()
            && finalizedAlbums.length
            && (
              !structuralTagEditRequiresCanonicalView
              || finalizedAlbumsHaveCanonicalRuntimeIdentities
            )
            && !(
              structuralPartialMembershipRequiresCanonicalRefresh
              && Number.isSafeInteger(committedInventoryMutationRevision)
              && committedInventoryMutationRevision > 0
            )
          ) {
            try {
              const reconciledAlbums = applyUpdatedAlbumsToCurrentView(
                finalizedAlbums,
                {
                  skipRender: true,
                  originalAlbum,
                  preserveScroll: true,
                  tagEdits: context.tagEdits,
                  retiredAlbumKeys,
                },
              );
              if (reconciledAlbums.length) modalUpdatedAlbums = reconciledAlbums;
              renderView({
                ...currentRenderOptions(),
                preserveMountedGalleryChildren: true,
              });
              viewReconciledLocally = true;
            } catch (reconciliationError) {
              console.warn(
                '[AlbumHaven][SaveTask] Saved tags, but failed to reconcile the finalized albums locally.',
                reconciliationError,
              );
            }
          }
          if (
            !viewRefreshed
            &&
            (
              !viewReconciledLocally
              || structuralPartialMembershipRequiresCanonicalRefresh
            )
            && !mutationWasSuperseded()
            && (originStillOwnsView() || currentViewContainsAffectedAlbum())
          ) {
            try {
              rememberCurrentRuntimeAlbumCoverAuthority(state.view);
              viewRefreshed = await ownViewRequest(fetchAndRender(
                buildApiUrl(saveTaskRefreshView(), { rootFullPayload: true }),
                false,
                {
                  ...currentViewRenderOptions(),
                  deferOpenTrackModalRefresh,
                  preserveMountedGalleryChildren: true,
                  preserveMissingAlbumCoverAuthority: true,
                  ...(!structuralTagEditRequiresCanonicalView
                    ? { retainMountedGalleryIfEquivalent: true }
                    : {}),
                  restartIfSameUrl: true,
                  shouldApplyResponse: responseData => (
                    !mutationWasSuperseded()
                    && responseContainsCommittedInventoryMutation(responseData)
                    && answerListsTheSavedAlbumsItShows(responseData)
                  ),
                },
              ));
              if (
                !viewRefreshed
                && Number.isSafeInteger(committedInventoryMutationRevision)
                && committedInventoryMutationRevision > 0
                && !mutationWasSuperseded()
                && (originStillOwnsView() || currentViewContainsAffectedAlbum())
              ) {
                await waitForBrowserTimeout(500);
                continue;
              }
              if (viewRefreshed && finalizedAlbums.length) {
                modalUpdatedAlbums = enrichFinalizedAlbumsWithCanonicalVisibleProjections(
                  finalizedAlbums,
                  collectVisibleAlbumsUnique(),
                  {
                    replaceCompactMembership: (finalizedAlbum) => (
                      originalAlbum
                      && albumsShareLogicalReleaseIdentity(finalizedAlbum, originalAlbum)
                    ),
                  },
                );
                if (
                  structuralMembershipTransferRequiresCanonicalRefresh
                  && finalizedAlbumsCoverOriginalMembership
                  && canReconcileOriginView()
                ) {
                  const reconciledAlbums = applyUpdatedAlbumsToCurrentView(
                    modalUpdatedAlbums,
                    {
                      skipRender: true,
                      originalAlbum,
                      preserveScroll: true,
                      tagEdits: context.tagEdits,
                      retiredAlbumKeys,
                    },
                  );
                  if (reconciledAlbums.length) modalUpdatedAlbums = reconciledAlbums;
                }
              }
              if (viewRefreshed && originalAlbum && !modalUpdatedAlbums.length) {
                modalUpdatedAlbums = collectVisibleAlbumsUnique();
              }
            } catch (refreshError) {
              console.warn('[AlbumHaven][SaveTask] Saved tags, but failed to refresh the view.', refreshError);
            }
          }
          if (
            structuralTagEditRequiresCanonicalView
            && !viewRefreshed
            && !viewReconciledLocally
            && canReconcileOriginView()
            && finalizedAlbums.length
          ) {
            const reconciledAlbums = applyUpdatedAlbumsToCurrentView(
              finalizedAlbums,
              {
                skipRender: true,
                originalAlbum,
                preserveScroll: true,
                tagEdits: context.tagEdits,
                retiredAlbumKeys,
              },
            );
            if (reconciledAlbums.length) modalUpdatedAlbums = reconciledAlbums;
            renderView({
              ...currentRenderOptions(),
              preserveMountedGalleryChildren: true,
            });
            viewReconciledLocally = true;
          }
        } else if (canReconcileOriginView()) {
          const reconciledAlbums = applyUpdatedAlbumsToCurrentView(
            finalizedAlbums,
            {
              skipRender: true,
              originalAlbum,
              preserveScroll: true,
              tagEdits: context.tagEdits,
              retiredAlbumKeys,
            },
          );
          if (reconciledAlbums.length) modalUpdatedAlbums = reconciledAlbums;
          renderView(currentRenderOptions());
        } else if (!originStillOwnsView() && currentViewContainsAffectedAlbum()) {
          try {
            await fetchAndRender(buildApiUrl(saveTaskRefreshView()), false, currentViewRenderOptions());
          } catch (refreshError) {
            console.warn(
              '[AlbumHaven][SaveTask] Saved tags, but the navigated view could not be refreshed.',
              refreshError,
            );
          }
        }
        if (!completionMessage && !consumesProvidedTerminalPayload) {
          showRepairAlert('Library view updated from saved files.', 'success', 1000);
        }
        await Promise.all(openTrackModalRefreshes);
        if (originalAlbum && canReconcileOriginView()) {
          if (
            structuralMembershipTransferRequiresCanonicalRefresh
            && viewRefreshed
          ) {
            synchronizeCurrentViewAlbumIndex();
          }
          const trackModal = document.getElementById('track-modal');
          const trackModalOpen = Boolean(trackModal && !trackModal.hidden);
          if (!viewRefreshed || trackModalOpen) {
            modalUpdatedAlbums = enrichFinalizedAlbumsWithOptimisticModalTracks(
              modalUpdatedAlbums,
              viewRefreshed && trackModalOpen
                ? preRefreshVisibleAlbums
                : context.optimisticAlbums,
            );
          }
          updateOpenTrackModalAfterTagEdit(
            originalAlbum,
            modalUpdatedAlbums,
            {
              patchVisibleState: !viewRefreshed,
              preserveHydratedModalAfterCanonicalSave: (
                viewRefreshed
                || finalizedAlbumsHaveCanonicalRuntimeIdentities
              ),
            },
          );
          if (
            structuralTagEditRequiresMountedGalleryChildReplacement
            && data.requires_view_refresh
            && !finalizedAlbums.length
            && typeof invalidateHydratedTrackModalAlbumDetails === 'function'
          ) {
            invalidateHydratedTrackModalAlbumDetails([
              originalAlbum,
              ...(Array.isArray(context.optimisticAlbums) ? context.optimisticAlbums : []),
              ...modalUpdatedAlbums,
            ]);
          }
          if (
            structuralTagEditRequiresMountedGalleryChildReplacement
            && data.requires_view_refresh
            && !finalizedAlbums.length
            && trackModalOpen
            && typeof loadTrackModalAlbumDetails === 'function'
          ) {
            const currentModalAlbum = state.modalReleases[state.modalReleaseIndex] || originalAlbum;
            const currentModalPaths = getAlbumTrackPaths(currentModalAlbum);
            const canonicalModalCandidates = modalUpdatedAlbums.length
              ? modalUpdatedAlbums
              : collectVisibleAlbumsUnique();
            const canonicalModalAlbum = canonicalModalCandidates.find((album) => (
              albumsShareTrackPath(album, currentModalPaths)
              || albumsShareRuntimeIdentityAlias(album, currentModalAlbum)
              || albumsShareLogicalReleaseIdentity(album, currentModalAlbum)
            ));
            const canonicalModalKey = getAlbumRequestKey(canonicalModalAlbum);
            if (canonicalModalKey) {
              try {
                const hydratedModalAlbum = await loadTrackModalAlbumDetails(canonicalModalKey);
                if (hydratedModalAlbum) {
                  modalUpdatedAlbums = canonicalModalCandidates.map((album) => (
                    album === canonicalModalAlbum ? hydratedModalAlbum : album
                  ));
                  updateOpenTrackModalAfterTagEdit(
                    originalAlbum,
                    modalUpdatedAlbums,
                    {
                      patchVisibleState: !viewRefreshed,
                      preserveHydratedModalAfterCanonicalSave: true,
                    },
                  );
                }
              } catch (hydrationError) {
                console.warn(
                  '[AlbumHaven][SaveTask] Saved tags, but failed to refresh open album details.',
                  hydrationError,
                );
              }
            }
          }
        }
        if (data.log_entry) {
          await prependUtilityLogHistoryEntry(data.log_entry);
        }
        if (problematicMutation) {
          await settleProblematicSaveTaskMutation(normalizedId, { reconcileSelection: true });
        }
        restoreOwnedAbsoluteScroll();
        // The saved collections replace the tree's counts from the edit (owner 2026-11-18).
        if (typeof syncCustomCollectionsAfterTagEdit === 'function') syncCustomCollectionsAfterTagEdit({ fresh: true });
        settleTagEditViewMutation(tagEditMutationClaim);
        return;
      }
      if (data.status === 'failed') {
        if (
          context.coverLookupOptimisticSplit
          && !mutationWasSuperseded()
          && typeof clearCoverLookupOptimisticSplit === 'function'
        ) {
          clearCoverLookupOptimisticSplit(context.coverLookupOptimisticSplit);
        }
        let viewRefreshed = false;
        if (!mutationWasSuperseded()) {
          try {
            viewRefreshed = await fetchAndRender(
              buildApiUrl(saveTaskRefreshView()),
              false,
              currentViewRenderOptions(),
            );
          } catch (refreshError) {
            console.warn(
              '[AlbumHaven][SaveTask] Tag edit failed and the compensated view could not be refreshed.',
              refreshError,
            );
          }
        }
        if (!viewRefreshed && originalAlbum && canReconcileOriginView()) {
          applyUpdatedAlbumsToCurrentView(
            [originalAlbum],
            {
              skipRender: true,
              originalAlbum,
              preserveScroll: true,
            },
          );
          renderView(currentRenderOptions());
        }
        if (originalAlbum && canReconcileOriginView()) {
          const reconciledAlbums = viewRefreshed
            ? collectVisibleAlbumsUnique()
            : [originalAlbum];
          updateOpenTrackModalAfterTagEdit(originalAlbum, reconciledAlbums, {
            preserveHydratedModalAfterFailedSave: true,
          });
        }
        if (data.log_entry) {
          try {
            await prependUtilityLogHistoryEntry(data.log_entry);
          } catch (historyError) {
            console.warn('[AlbumHaven][SaveTask] Could not persist the failed tag edit in browser history.', historyError);
          }
        }
        showRepairAlert(
          data.error || 'Tags were saved, but final refresh failed.',
          'error',
          null,
          { logHistoryLink: true },
        );
        if (problematicMutation) settleProblematicSaveTaskMutation(normalizedId);
        releaseFailedTagEditViewMutation(tagEditMutationClaim);
        return;
      }
    } catch (error) {
      if (consumesProvidedTerminalPayload) throw error;
      console.warn('[AlbumHaven][SaveTask] Could not check save task status.', error);
    }
    if (attempt >= 119) showStillUpdating();
    await waitForBrowserTimeout(attempt >= 119 ? 5000 : 500);
  }
  showStillUpdating();
  if (problematicMutation) settleProblematicSaveTaskMutation(normalizedId);
  settleTagEditViewMutation(tagEditMutationClaim);
}

// The copies of Album Details kept once opened are not touched here: forgetTagEditedAlbumDetails drops only those of
// the albums the save changed, and every other card the save's answer refreshes leaves its copy alone.
function cacheTagEditCandidateAlbums(candidates, sourceAliasOwner, sourceAliases, options = {}) {
  if (typeof cacheHydratedTrackModalAlbum !== 'function') return;
  const cacheOptions = { ...options, keepOpenedCopies: true };
  candidates.filter((candidate) => candidate !== sourceAliasOwner).forEach((candidate) => {
    const candidateRequestKey = String(getAlbumRequestKey(candidate) || '').trim();
    cacheHydratedTrackModalAlbum(candidateRequestKey, candidate, cacheOptions);
  });
  if (!sourceAliasOwner) return;
  const sourceRequestKey = String(getAlbumRequestKey(sourceAliasOwner) || '').trim();
  cacheHydratedTrackModalAlbum(
    sourceRequestKey,
    sourceAliasOwner,
    { ...cacheOptions, aliases: sourceAliases },
  );
}

// A tag save drops the kept copies (album-details-cache.js) of the album it edited and of any album its tracks moved
// to, so an old copy never shows over the user's change. The other albums its answer names keep theirs.
function forgetTagEditedAlbumDetails(originalAlbum, candidates) {
  if (typeof forgetOpenedAlbumDetails !== 'function' || typeof getTrackModalAlbumKeyAliases !== 'function') return;
  const originalPaths = getAlbumTrackPaths(originalAlbum);
  const edited = [originalAlbum, ...candidates.filter((candidate) => (
    albumsShareLogicalReleaseIdentity(candidate, originalAlbum) || albumsShareTrackPath(candidate, originalPaths)
  ))];
  forgetOpenedAlbumDetails(edited.flatMap((album) => getTrackModalAlbumKeyAliases(getAlbumRequestKey(album), album)));
}

function preserveHydratedModalAfterFailedSave(candidate, originalAlbum, enabled = false) {
  const originalTracks = Array.isArray(originalAlbum?.tracks)
    ? originalAlbum.tracks
    : [];
  if (!enabled || !originalTracks.length) return candidate;
  return {
    ...candidate,
    ...originalAlbum,
    tracks: originalTracks.slice(),
    preview_only: false,
  };
}

function preserveHydratedModalTrackDetails(candidate, originalAlbum, enabled = false) {
  const candidateTracks = Array.isArray(candidate?.tracks) ? candidate.tracks : [];
  const originalTracks = Array.isArray(originalAlbum?.tracks) ? originalAlbum.tracks : [];
  if (!enabled || !originalTracks.length) return candidate;
  if (!candidateTracks.length) {
    const declaredTrackCount = Number(candidate?.track_count_preview || 0);
    if (declaredTrackCount > 0 && declaredTrackCount !== originalTracks.length) {
      return originalAlbum;
    }
    if (declaredTrackCount !== originalTracks.length) return candidate;
    return {
      ...candidate,
      tracks: originalTracks.slice(),
      preview_only: false,
    };
  }
  const originalTracksByPath = new Map(originalTracks.map((track) => [
    String(track?.path || ''),
    track,
  ]));
  let hydratedTrackCount = 0;
  const tracks = candidateTracks.map((track) => {
    const hydratedTrack = originalTracksByPath.get(String(track?.path || ''));
    if (!hydratedTrack) return track;
    hydratedTrackCount += 1;
    return {
      ...hydratedTrack,
      ...track,
    };
  });
  if (!hydratedTrackCount) return candidate;
  return {
    ...candidate,
    tracks,
    preview_only: hydratedTrackCount === candidateTracks.length
      ? false
      : candidate.preview_only,
  };
}

// FTC-TAGS-020: an edit that merges tracks into an existing album yields an optimistic destination
// holding only the moved tracks. Album Details must show the whole album at once (owner rule), so
// the destination takes the tracks a fully hydrated copy of it already holds; when none is known
// but the gallery declares more tracks, it stays unhydrated so Album Details loads it.
function completeTagEditMergeDestination(candidate) {
  if (typeof getAlbumRequestKey !== 'function') return candidate;
  const key = String(getAlbumRequestKey(candidate) || '').trim();
  const candidateTracks = Array.isArray(candidate?.tracks) ? candidate.tracks : [];
  if (!key || !candidateTracks.length) return candidate;
  const cached = typeof getCachedHydratedTrackModalAlbum === 'function'
    ? getCachedHydratedTrackModalAlbum(key)
    : null;
  const indexed = typeof getIndexedAlbum === 'function' ? getIndexedAlbum(key) : null;
  const known = [cached, indexed].find((album) => (
    album && album !== candidate
    && albumIsDemonstrablyFullyHydrated(album)
    && albumsShareLogicalReleaseIdentity(album, candidate)
  ));
  if (known) {
    const merged = mergeVisibleAlbumWithOptimisticCandidate(known, candidate);
    return merged.tracks.length > candidateTracks.length ? merged : candidate;
  }
  const declaredTrackCount = Number(indexed?.track_count_preview || 0);
  if (indexed && indexed !== candidate && declaredTrackCount > candidateTracks.length) {
    return { ...candidate, preview_only: true, track_count_preview: declaredTrackCount };
  }
  return candidate;
}

function updateOpenTrackModalAfterTagEdit(originalAlbum, updatedAlbums, options = {}) {
  const trackModal = document.getElementById('track-modal');
  const modalOpen = Boolean(trackModal && !trackModal.hidden);
  // The source keeps only what the edit left it; only a destination it merged into gains tracks.
  const candidates = (Array.isArray(updatedAlbums) ? updatedAlbums.filter(Boolean) : [])
    .map((candidate) => (
      albumsShareLogicalReleaseIdentity(candidate, originalAlbum)
        ? candidate
        : completeTagEditMergeDestination(candidate)
    ));
  if (!candidates.length) return;
  forgetTagEditedAlbumDetails(originalAlbum, candidates);
  if (!modalOpen) {
    if (typeof cacheHydratedTrackModalAlbum !== 'function') return;
    const aliases = new Set([
      getAlbumRequestKey(originalAlbum),
      getAlbumIdentity(originalAlbum),
    ].map((alias) => String(alias || '').trim()).filter(Boolean));
    const sourceAliasOwner = candidates.find((candidate) => (
      albumsShareLogicalReleaseIdentity(candidate, originalAlbum)
    )) || candidates[0];
    cacheTagEditCandidateAlbums(candidates, sourceAliasOwner, aliases, {
      tagEditMutationClaim: options.tagEditMutationClaim || null,
    });
    return;
  }
  const currentAlbum = state.modalReleases[state.modalReleaseIndex] || originalAlbum;
  const currentPaths = getAlbumTrackPaths(currentAlbum);
  const originalPaths = getAlbumTrackPaths(originalAlbum);
  const updatedCurrentAlbum = getUpdatedAlbumForTrackPaths(candidates, currentPaths)
    || candidates.find((candidate) => albumsShareRuntimeIdentityAlias(candidate, currentAlbum))
    || null;
  const currentModalBelongsToMutation = (
    currentAlbum === originalAlbum
    || albumsShareRuntimeIdentityAlias(currentAlbum, originalAlbum)
    || albumsShareTrackPath(currentAlbum, originalPaths)
    || (
      updatedCurrentAlbum
      && albumsShareTrackPath(updatedCurrentAlbum, originalPaths)
    )
  );
  const remainingSourceAlbum = albumsShareLogicalReleaseIdentity(currentAlbum, originalAlbum)
    ? candidates.find((candidate) => (
      albumsShareLogicalReleaseIdentity(candidate, originalAlbum)
      && (
        getAlbumTrackPaths(candidate).size
        || Number(candidate?.track_count_preview || 0) > 0
      )
    ))
    : null;
  const updatedAlbum = remainingSourceAlbum
    || updatedCurrentAlbum
    || getUpdatedAlbumForTrackPaths(candidates, originalPaths)
    || candidates[0];
  if (!updatedAlbum) return;
  const failedSaveModalAlbum = preserveHydratedModalAfterFailedSave(
    updatedAlbum,
    originalAlbum,
    options.preserveHydratedModalAfterFailedSave === true
      && currentModalBelongsToMutation,
  );
  const modalAlbum = preserveHydratedModalTrackDetails(
    failedSaveModalAlbum,
    options.preserveHydratedModalAfterCanonicalSave === true
      && currentModalBelongsToMutation
      ? currentAlbum
      : originalAlbum,
    options.preserveHydratedModalAfterCanonicalSave === true
      && currentModalBelongsToMutation,
  );
  if (options.patchVisibleState !== false) {
    patchVisibleAlbumsByTrackPath(candidates);
  }
  const aliases = new Set([
    getAlbumRequestKey(originalAlbum),
    getAlbumIdentity(originalAlbum),
    ...(currentModalBelongsToMutation
      ? [getAlbumRequestKey(currentAlbum), getAlbumIdentity(currentAlbum)]
      : []),
  ].map((alias) => String(alias || '').trim()).filter(Boolean));
  const sourceAliasOwner = candidates.find((candidate) => (
    albumsShareLogicalReleaseIdentity(candidate, originalAlbum)
  )) || updatedAlbum;
  cacheTagEditCandidateAlbums(
    candidates,
    sourceAliasOwner === updatedAlbum ? modalAlbum : sourceAliasOwner,
    aliases,
    {
      tagEditMutationClaim: options.tagEditMutationClaim || null,
    },
  );
  if (!currentModalBelongsToMutation) return;
  const releaseSet = getAlbumReleaseSet(modalAlbum);
  state.modalReleases = releaseSet.releases.length ? releaseSet.releases : [modalAlbum];
  state.modalReleaseIndex = Math.max(0, releaseSet.selectedIndex || 0);
  renderTrackModalRelease(state.modalReleases[state.modalReleaseIndex] || modalAlbum);
}

// `coverFields`: the change was a cover save, which never changes the album. The open release keeps its identity,
// tracks, release tabs and second artbox and takes only the saved cover fields (rebuilding the releases from the
// save's answer dropped the second artbox and closed Album Details).
function updateTrackModalIfStillShowingAlbum(originalAlbum, updatedAlbums, options = {}) {
  const modalOpen = !document.getElementById('track-modal')?.hidden;
  if (!modalOpen) return;
  const currentAlbum = state.modalReleases[state.modalReleaseIndex] || null;
  if (!currentAlbum) return;
  const currentPaths = getAlbumTrackPaths(currentAlbum);
  const originalPaths = getAlbumTrackPaths(originalAlbum);
  if (!currentPaths.size || !originalPaths.size) return;
  const stillShowingOriginalAlbum = Array.from(currentPaths).some((path) => originalPaths.has(path));
  if (!stillShowingOriginalAlbum) return;
  if (options.coverFields) {
    Object.assign(currentAlbum, options.coverFields);
    // The server's confirmation of a cover already drawn at Save changes nothing on the page.
    if (typeof albumDetailsShowsCovers === 'function'
      && albumDetailsShowsCovers(document.getElementById('track-modal-cover'), currentAlbum)) return;
    renderTrackModalRelease(currentAlbum);
    return;
  }
  updateOpenTrackModalAfterTagEdit(originalAlbum, updatedAlbums);
}

// Every entry of a saved album (by key or by any of its files) gives way to its new entry, placed once
// where the first stood; a null entry drops them.
function replaceProblematicEntries(items, originalKey, originalPaths, updatedAlbum) {
  const updatedKey = String(updatedAlbum?.key || '');
  let placed = false;
  const next = [];
  for (const item of items || []) {
    const matches = (originalKey && item.key === originalKey)
      || (updatedKey && item.key === updatedKey)
      || albumsShareTrackPath(item, originalPaths);
    if (!matches) next.push(item);
    else if (updatedAlbum && !placed) {
      next.push(updatedAlbum);
      placed = true;
    }
  }
  return { items: next, placed };
}

// A list read can come from the index before it evaluated a save (a read never waits for the evaluator that
// holds the index): such an album's item says `pending`, and the save's own answer stays in its place until a
// read shows the album evaluated (FTC-UTIL-PROBLEMS-017).
// A held answer (a Problem exclusion the server may apply later, ignored_repair_intents.drain) also outlasts
// reads that show the album unchanged or leave it out (FTC-UTIL-PROBLEMS-001). `hold` is 'request' while its
// request is out (a pending row then can be an earlier change's) and 'intent' once the server kept it: its
// first pending row shows it applied, and from then on it ends as a save's does.
const MAX_SETTLED_PROBLEMATIC_SAVES = 20;

function rememberSettledProblematicSave(originalKey, originalPaths, answer, { hold = null } = {}) {
  const saves = (state.utility.problematicSettledSaves || []).filter((save) => save.originalKey !== originalKey);
  saves.push({ originalKey: String(originalKey || ''), originalPaths, answer: answer || null, hold });
  state.utility.problematicSettledSaves = saves.slice(-MAX_SETTLED_PROBLEMATIC_SAVES);
}

// `complete`: the read holds every listed item, so an album it leaves out has been evaluated too.
function keepSettledProblematicSaves(items, { complete = false } = {}) {
  const saves = state.utility.problematicSettledSaves || [];
  if (!saves.length) return items;
  let kept = items;
  state.utility.problematicSettledSaves = saves.flatMap((save) => {
    const answerKey = String(save.answer?.key || '');
    const matching = kept.filter((item) => item.key === save.originalKey
      || (answerKey && item.key === answerKey) || albumsShareTrackPath(item, save.originalPaths));
    const pending = matching.some((item) => item.pending === true);
    if (pending || (save.hold && matching.length)) {
      kept = replaceProblematicEntries(kept, save.originalKey, save.originalPaths, save.answer).items;
    }
    if (save.hold === 'request' || (save.hold && !pending)) return [save];
    if (pending) return [{ ...save, hold: null }];
    return !matching.length && !complete ? [save] : [];
  });
  return kept;
}

function applyRepairResultToProblematicFiles(originalAlbum, updatedAlbum) {
  const hasUpdatedAlbum = updatedAlbum && typeof updatedAlbum === 'object' && Object.keys(updatedAlbum).length;
  const previousItems = Array.isArray(state.utility.problematicFiles) ? state.utility.problematicFiles : [];
  const selectedKeyBefore = String(state.utility.selectedProblematicKey || '');
  const selectedIndexBefore = previousItems.findIndex((item) => String(item?.key || '') === selectedKeyBefore);
  const { items: nextItems, placed } = replaceProblematicEntries(
    previousItems,
    String(originalAlbum?.key || ''),
    getAlbumTrackPaths(originalAlbum),
    hasUpdatedAlbum ? updatedAlbum : null,
  );
  if (hasUpdatedAlbum && !placed) nextItems.push(updatedAlbum);

  state.utility.problematicFiles = nextItems;
  state.utility.loaded = true;
  if (hasUpdatedAlbum) {
    state.utility.selectedProblematicKey = String(updatedAlbum.key || '');
  } else if (selectedIndexBefore >= 0) {
    clearProblematicSelection();
  } else {
    state.utility.selectedProblematicKey = '';
  }
  state.utility.showRepairedDisplay = true;
  state.utility.repairSelections = {};
  state.utility.problemExclusionSelections = {};
  state.utility.separateReleaseSelections = {};
  state.utility.pendingRepairAction = '';
  renderUtilityModalContent();
}

function normalizeProblemFilterReason(reason) {
  const normalized = String(reason || '').trim();
  if (normalized === 'Inconsistent year' || normalized.startsWith('Year mismatch')) return 'Year mismatch';
  // Retired names (a filter saved under one still finds the label that replaced it).
  if (normalized === 'MBID: No matching edition') return 'MBID: Edition missing on MusicBrainz';
  if (normalized === 'Album not found') return 'Files missing';
  if (normalized === 'MusicBrainz has no info') return 'MBID: Album not found';
  if (normalized === 'MusicBrainz: artist undecided') return 'MBID: Artist undecided';
  // The two labels "Broken Files" replaced.
  if (normalized === 'Empty audio file' || normalized === 'Damaged audio file') return 'Broken Files';
  // Retired: the app rating wins over a file's rating tag, so a filter for it is dropped.
  if (normalized === 'File rating mismatch') return '';
  return normalized.startsWith('Incomplete track order:')
    ? 'Incomplete track order'
    : normalized;
}

function compareProblematicItems(left, right) {
  for (const field of ['name', 'album_artist']) {
    const compared = String(left?.[field] || '').toLowerCase()
      .localeCompare(String(right?.[field] || '').toLowerCase());
    if (compared) return compared;
  }
  const comparedYear = String(left?.year || '').localeCompare(String(right?.year || ''));
  if (comparedYear) return comparedYear;
  return String(left?.key || '').toLowerCase().localeCompare(String(right?.key || '').toLowerCase());
}

function mergeProblematicItems(...sources) {
  const byKey = new Map();
  for (const source of sources) {
    for (const item of source || []) {
      const key = String(item?.key || '');
      if (key && !byKey.has(key)) byKey.set(key, item);
    }
  }
  return Array.from(byKey.values()).sort(compareProblematicItems);
}

// A committed list is merged and sorted once, and its key index, problem types and filtered views are
// derived from it once: a render or a reopen reuses them. Every writer commits a new array (an append in
// place changes its length), so the sources' identities and lengths name the committed list.
const committedProblematicLists = new Map();

function getCommittedProblematicList(name, sources) {
  const cached = committedProblematicLists.get(name);
  if (cached && sources.every((source, index) => (
    source === cached.sources[index] && (source?.length || 0) === cached.lengths[index]
  ))) return cached;
  const list = {
    sources,
    lengths: sources.map((source) => source?.length || 0),
    items: mergeProblematicItems(...sources),
    byKey: null,
    reasonTypes: null,
    filtered: null,
  };
  committedProblematicLists.set(name, list);
  return list;
}

// Albums listed only for a MusicBrainz correction page in beside the list (musicbrainz-corrections.js).
// Without them the source is one shared empty array, so the committed lists stay cached.
const NO_PROBLEMATIC_CORRECTION_ITEMS = Object.freeze([]);
function problematicCorrectionItems() {
  return typeof musicBrainzCorrectionListItems === 'function'
    ? musicBrainzCorrectionListItems() : NO_PROBLEMATIC_CORRECTION_ITEMS;
}

function getProblematicBaseList() {
  return getCommittedProblematicList('base', [
    state.utility.problematicFiles,
    state.utility.problematicArtistItems,
    problematicCorrectionItems(),
  ]);
}

function getAllProblematicList() {
  return getCommittedProblematicList('all', [
    state.utility.problematicFiles,
    state.utility.problematicArtistItems,
    state.utility.problematicServerSearchItems,
    problematicCorrectionItems(),
  ]);
}

// The committed lists are shared: callers read them and never sort or change them in place.
function getProblematicBaseItems() {
  return getProblematicBaseList().items;
}

function getAllProblematicItems() {
  return getAllProblematicList().items;
}

function getProblematicItemsByKey() {
  const list = getAllProblematicList();
  list.byKey ||= new Map(list.items.map((item) => [String(item.key), item]));
  return list.byKey;
}

function findProblematicItemByKey(key) {
  return getProblematicItemsByKey().get(String(key || '')) || null;
}

// Each list shown (a committed list or one of its filtered views) is indexed by key once.
const problematicListIndexes = new WeakMap();

function getProblematicListIndex(items) {
  let indexed = problematicListIndexes.get(items);
  if (indexed?.length !== items.length) {
    const index = new Map();
    for (const item of items) if (!index.has(item.key)) index.set(item.key, item);
    indexed = { length: items.length, index };
    problematicListIndexes.set(items, indexed);
  }
  return indexed.index;
}

function getAlbumProblemFilterReasons(album) {
  return (Array.isArray(album?.problem_reasons) ? album.problem_reasons : [])
    .map((reason) => normalizeProblemFilterReason(reason))
    .filter(Boolean);
}

function getProblemReasonTypes() {
  const list = getProblematicBaseList();
  if (!list.reasonTypes) {
    const reasons = new Set();
    list.items.forEach((album) => {
      getAlbumProblemFilterReasons(album).forEach((reason) => {
        if (reason) reasons.add(reason);
      });
    });
    list.reasonTypes = Array.from(reasons).sort((a, b) => a.localeCompare(b));
  }
  const current = list.reasonTypes;
  let types;
  if (state.utility.problematicFilesComplete === true) {
    state.utility.completeProblemReasonTypes = Array.from(new Set([
      ...(state.utility.completeProblemReasonTypes || []),
      ...current,
    ])).sort((a, b) => a.localeCompare(b));
    types = state.utility.completeProblemReasonTypes;
  } else {
    types = Array.from(new Set([...(state.utility.completeProblemReasonTypes || []), ...current]))
      .sort((a, b) => a.localeCompare(b));
  }
  // Albums needing a MusicBrainz correction load only through this filter.
  const correction = Number(state.utility.musicBrainzCorrectionAlbumCount) > 0 && typeof MUSICBRAINZ_DATA_CORRECTION_LABEL === 'string'
    ? normalizeProblemFilterReason(MUSICBRAINZ_DATA_CORRECTION_LABEL) : '';
  return correction && !types.includes(correction) ? [...types, correction].sort((a, b) => a.localeCompare(b)) : types;
}

function albumMatchesProblemFilters(album, selectedFilters = state.utility.selectedProblemFilters || []) {
  const selected = (Array.isArray(selectedFilters) ? selectedFilters : [])
    .map((reason) => normalizeProblemFilterReason(reason))
    .filter(Boolean);
  if (!selected.length) return true;
  const reasons = new Set(getAlbumProblemFilterReasons(album));
  return selected.some((reason) => reasons.has(reason));
}

function getAlbumProblemFilterSortIndex(album) {
  const selected = state.utility.selectedProblemFilters || [];
  if (!selected.length) return Number.MAX_SAFE_INTEGER;
  const reasons = new Set(getAlbumProblemFilterReasons(album));
  const index = selected.findIndex((reason) => reasons.has(reason));
  return index === -1 ? Number.MAX_SAFE_INTEGER : index;
}

const renderedProblemFilterOptions = new WeakMap();

// An option of a utility search box's filter menu; `counted`: with room for its number at the end.
function buildUtilityFilterOptionHtml({ attribute, value, label, counted = false }) {
  return `<button class="utility-problem-filter-option" type="button" ${attribute}="${escapeHtml(value)}" role="option" aria-selected="false">
    <span class="utility-problem-filter-check" aria-hidden="true"></span>
    <span class="utility-problem-filter-label">${escapeHtml(label)}</span>${counted ? '<span class="utility-problem-filter-count"></span>' : ''}
  </button>`;
}

// Marked in place, an option keeps its place and the focus.
function markUtilityFilterOption(option, picked) {
  if ((option.getAttribute('aria-selected') === 'true') === picked) return;
  option.classList.toggle('is-selected', picked);
  option.setAttribute('aria-selected', String(picked));
  option.querySelector('.utility-problem-filter-check').innerHTML = picked
    ? '<svg viewBox="0 0 16 16"><path d="M3.5 8.5 6.5 11.5 12.5 4.5"/></svg>' : '';
}

// The arrow keys, Home and End over a filter menu's options, from its button or an option.
function focusUtilityFilterOption(options, { key, target }) {
  const current = options.indexOf(target);
  const next = key === 'Home' ? 0 : key === 'End' ? options.length - 1
    : current < 0 ? (key === 'ArrowUp' ? options.length - 1 : 0)
      : (current + (key === 'ArrowDown' ? 1 : -1) + options.length) % options.length;
  options[next]?.focus();
}

function renderProblemFilterControls(els) {
  const reasonTypes = getProblemReasonTypes();
  const selected = state.utility.selectedProblemFilters || [];
  const selectedSet = new Set(selected);
  const completeReasonTypesAvailable = state.utility.problematicFilesComplete === true
    || Boolean((state.utility.completeProblemReasonTypes || []).length);
  // A picked type stays offered after its last row leaves (a resolved Retry), so it can be cleared.
  const options = completeReasonTypesAvailable
    ? Array.from(new Set([...reasonTypes, ...selected])).sort((a, b) => a.localeCompare(b)) : [];
  if (!completeReasonTypesAvailable) state.utility.problemDropdownOpen = false;

  if (els.problemFilterButton) {
    const countSuffix = selected.length ? ` (${selected.length})` : '';
    els.problemFilterButton.setAttribute('aria-label', `Filters${countSuffix}`);
    els.problemFilterButton.setAttribute('title', `Filter by problem type${countSuffix}`);
    els.problemFilterButton.classList.toggle('is-active', Boolean(selected.length));
    // The ActionButton indicator dot says some types are on: the one colour every applied filter shows.
    els.problemFilterButton.setAttribute('data-indicator', selected.length ? 'dot' : 'none');
    els.problemFilterButton.setAttribute('aria-expanded', state.utility.problemDropdownOpen ? 'true' : 'false');
    els.problemFilterButton.hidden = false;
    els.problemFilterButton.disabled = !options.length;
  }

  if (els.problemFilterMenu) {
    els.problemFilterMenu.hidden = !state.utility.problemDropdownOpen;
    if (state.utility.problemDropdownOpen && typeof syncTriggerAnchor === 'function') {
      if (typeof activateTriggerSurface === 'function') activateTriggerSurface(els.problemFilterMenu, () => {
        state.utility.problemDropdownOpen = false;
        renderProblemFilterControls(els);
      });
      syncTriggerAnchor(els.problemFilterMenu, els.problemFilterButton);
    }
    else if (typeof clearTriggerAnchor === 'function') clearTriggerAnchor(els.problemFilterMenu);
    const optionsKey = JSON.stringify([completeReasonTypesAvailable, options]);
    // List refreshes and picks re-render the controls while the menu is open: the options are rebuilt
    // only when the reasons change, keeping the menu's scroll position either way, and a pick
    // only re-marks them, so the picked option stays where it was.
    if (renderedProblemFilterOptions.get(els.problemFilterMenu) !== optionsKey) {
      const scrollTop = els.problemFilterMenu.querySelector?.('.trigger-anchor-scroll')?.scrollTop || 0;
      const optionsHtml = options.length
        ? options.map((reason) => buildUtilityFilterOptionHtml({ attribute: 'data-problem-filter-value', value: reason, label: reason })).join('')
        : completeReasonTypesAvailable ? '<div class="utility-problem-filter-empty">No problem types found.</div>' : '';
      els.problemFilterMenu.innerHTML = `<div class="trigger-anchor-scroll">${optionsHtml}</div>`;
      const scroller = els.problemFilterMenu.querySelector?.('.trigger-anchor-scroll');
      if (scroller && scrollTop) scroller.scrollTop = scrollTop;
      renderedProblemFilterOptions.set(els.problemFilterMenu, optionsKey);
    }
    (els.problemFilterMenu.querySelectorAll?.('[data-problem-filter-value]') || []).forEach((option) => {
      markUtilityFilterOption(option, selectedSet.has(option.getAttribute('data-problem-filter-value')));
    });
  }
}

// A search or a problem filter asks the server, page by page, so matches beyond the rows loaded so far
// are found without loading the whole list. Its key names the query and the filters together.
function problematicServerQuery() {
  const q = String(state.utility.searchQuery || '').trim();
  const reasons = Array.from(new Set(state.utility.selectedProblemFilters || [])).sort();
  const key = q || reasons.length ? JSON.stringify([q.toLocaleLowerCase(), reasons]) : '';
  return { q, reasons, key };
}

// Reopening a search reuses its answer as the list now shows it, not as the server first sent it.
function rememberProblematicServerSearchAnswer() {
  const key = state.utility.problematicServerSearchSettledQuery;
  state.utility.problematicServerSearchCache = key ? {
    [key]: {
      items: state.utility.problematicServerSearchItems,
      hasMore: state.utility.problematicServerSearchHasMore,
      nextCursor: state.utility.problematicServerSearchNextCursor,
    },
  } : {};
}

function getFilteredProblematicAlbums() {
  const query = (state.utility.searchQuery || '').trim().toLowerCase();
  // A search or filter shows the server's matches with the loaded rows that match; while its request is
  // out, nothing (the list says it is searching).
  const serverKey = problematicServerQuery().key;
  const settled = Boolean(serverKey) && state.utility.problematicServerSearchSettledQuery === serverKey;
  if (serverKey && !settled && state.utility.problematicServerSearchPendingQuery === serverKey) return [];
  const list = settled ? getAllProblematicList() : getProblematicBaseList();
  const selectedFilters = state.utility.selectedProblemFilters || [];
  // Correction-only rows (paged in through their filter) stay hidden once it is cleared.
  const hidesCorrectionRows = Number(state.utility.musicBrainzCorrectionAlbumCount) > 0
    && typeof musicBrainzCorrectionRowsWanted === 'function' && !musicBrainzCorrectionRowsWanted(selectedFilters);
  if (!query && !selectedFilters.length && !hidesCorrectionRows) return list.items;
  // A view is filtered once per committed list, query and selected problem types.
  const viewKey = JSON.stringify([query, selectedFilters]);
  if (list.filtered?.key !== viewKey) {
    list.filtered = { key: viewKey, items: filterProblematicAlbums(list.items, query) };
  }
  return list.filtered.items;
}

function filterProblematicAlbums(items, query) {
  const filtered = items.filter((album) => {
    if (!albumMatchesProblemFilters(album)) return false;
    if (typeof isMusicBrainzCorrectionRowShown === 'function' && !isMusicBrainzCorrectionRowShown(album)) return false;
    if (!query) return true;
    const repairRows = Array.isArray(album.repair_preview_rows) ? album.repair_preview_rows : [];
    const trackTitles = Array.isArray(album.tracks) ? album.tracks.map((track) => String(track.title || '')) : [];
    const haystack = [
      String(album.name || ''),
      String(album.raw_name || ''),
      String(album.album_artist || ''),
      String(album.raw_album_artist || ''),
      String(album.year || ''),
      String(album.search_text || ''),
      ...trackTitles,
      ...repairRows.flatMap((row) => [
        String(row.track_title || ''),
        String(row.original || ''),
        String(row.repaired || ''),
      ]),
    ].join('\n').toLowerCase();
    return haystack.includes(query);
  });

  if (!(state.utility.selectedProblemFilters || []).length) return filtered;
  return filtered.slice().sort((a, b) => (
    getAlbumProblemFilterSortIndex(a) - getAlbumProblemFilterSortIndex(b)
    || String(a.name || '').localeCompare(String(b.name || ''))
    || String(a.album_artist || '').localeCompare(String(b.album_artist || ''))
    || String(a.year || '').localeCompare(String(b.year || ''))
  ));
}

function getProblematicAlbumIssueLabel(album) {
  if (album?.detail_loading_deferred) return 'Loading issues…';
  const count = Array.isArray(album?.problem_reasons) ? album.problem_reasons.length : 0;
  return `${count} issue${count === 1 ? '' : 's'}`;
}

function getSelectedProblematicAlbumFrom(items) {
  return getProblematicListIndex(items || []).get(state.utility.selectedProblematicKey) || null;
}

function getSelectedUtilityRule() {
  return (state.utility.rules || []).find((item) => item.key === state.utility.selectedRuleKey) || null;
}

// The first album in list order that holds the track. A `pending` item is the index's row from before a change
// it has not evaluated yet, so another album holding the track (where a save moved it) wins (FTC-TAGS-020).
function findProblematicAlbumHoldingTrack(items, trackPath) {
  const normalized = String(trackPath || '');
  let pendingHolder = null;
  for (const album of items || []) {
    const holds = (Array.isArray(album?.problematic_track_paths) && album.problematic_track_paths.includes(normalized))
      || (Array.isArray(album?.track_paths) && album.track_paths.includes(normalized));
    if (!holds) continue;
    if (album.pending !== true) return album;
    pendingHolder ||= album;
  }
  return pendingHolder;
}

function getProblematicAlbumForTrackPath(trackPath) {
  return findProblematicAlbumHoldingTrack(getAllProblematicItems(), trackPath);
}

// One pass for a whole track list: per-row lookups scanned every problematic
// album, so a long Loose Tracks list multiplied into millions of comparisons.
// Matches getProblematicAlbumForTrackPath.
function buildProblematicAlbumTrackPathIndex() {
  const index = new Map();
  for (const album of getAllProblematicItems()) {
    for (const paths of [album?.problematic_track_paths, album?.track_paths]) {
      if (!Array.isArray(paths)) continue;
      for (const path of paths) {
        const key = String(path || '');
        if (!index.has(key) || (index.get(key).pending === true && album?.pending !== true)) index.set(key, album);
      }
    }
  }
  return index;
}

async function openUtilityModalForTrack(trackPath) {
  const navigationToken = Number(state.utility.problematicNavigationToken || 0) + 1;
  state.utility.problematicNavigationToken = navigationToken;
  state.utility.problematicNavigationActiveToken = navigationToken;
  let openedCanonicalTarget = false;
  const ownsNavigation = () => (
    Number(state.utility.problematicNavigationToken || 0) === navigationToken
  );
  try {
    const summaryRequestTokenBeforePendingTasks = Number(
      state.utility.problematicSummaryRequestToken || 0,
    );
    const pendingSummaryAtNavigationStart = state.utility.completeLoadPromise
      || state.utility.initialLoadPromise;
    const pendingSaveTaskSummaryRequestToken = pendingSummaryAtNavigationStart
      ?.problematicSaveTaskRefresh
      ? Number(pendingSummaryAtNavigationStart.problematicSummaryRequestToken || 0)
      : 0;
    const pendingTasks = Object.values(
      state.utility.pendingProblematicSaveTasks || {},
    ).filter((entry) => (
      Array.isArray(entry?.trackPaths)
      && entry.trackPaths.includes(String(trackPath || ''))
      && entry.promise
      && typeof entry.promise.then === 'function'
    ));
    const optimisticAlbum = pendingTasks
      .flatMap((entry) => (Array.isArray(entry?.optimisticAlbums) ? entry.optimisticAlbums : []))
      .find((candidate) => albumsShareTrackPath(
        candidate,
        new Set([String(trackPath || '')].filter(Boolean)),
      )) || null;
    if (optimisticAlbum) {
      const optimisticKey = String(optimisticAlbum.key || '').trim();
      const existingItems = Array.isArray(state.utility.problematicFiles)
        ? state.utility.problematicFiles
        : [];
      state.utility.problematicFiles = [
        ...existingItems.filter((item) => String(item?.key || '').trim() !== optimisticKey),
        {
          ...optimisticAlbum,
          detail_loading_deferred: optimisticAlbum.detail_loaded !== true,
        },
      ];
      state.utility.pinnedProblematicKey = optimisticKey;
      state.utility.loaded = true;
      state.utility.loading = false;
      state.utility.selectedProblematicKey = optimisticKey;
      state.utility.focusedTrackPath = String(trackPath || '');
      state.utility.showRepairedDisplay = true;
      state.utility.deferProblematicAutoSelection = false;
      state.utility.selectedProblemFilters = [];
      state.utility.problemDropdownOpen = false;
      setUtilityActiveTab('problematic-files');
      openUtilityModal({ resetSearch: true, resetSelection: false, forceLoad: false });
    }
    const optimisticDetailPromise = !optimisticAlbum || optimisticAlbum.detail_loaded === true
      ? null
      : Promise.resolve().then(async () => {
        const acceptedPromises = pendingTasks
          .map((entry) => entry?.acceptedPromise)
          .filter((promise) => promise && typeof promise.then === 'function');
        if (acceptedPromises.length) {
          await Promise.allSettled(acceptedPromises);
        }
        if (!ownsNavigation()) return null;
        return loadProblematicAlbumDetail(
          optimisticAlbum?.key || '',
          true,
          { allowMissing: true },
        );
      });
    if (pendingTasks.length) {
      await Promise.allSettled(pendingTasks.map((entry) => entry.promise));
      if (!ownsNavigation()) return;
    }
    if (optimisticDetailPromise) {
      await Promise.allSettled([optimisticDetailPromise]);
      if (!ownsNavigation()) return;
    }
    if (!pendingTasks.length && !getProblematicAlbumForTrackPath(trackPath)) {
      const directAlbum = await loadProblematicAlbumDetailForTrackPath(trackPath);
      if (!ownsNavigation()) return;
      if (directAlbum) {
        const directKey = String(directAlbum.key || '').trim();
        state.utility.problematicFiles = [
          ...(state.utility.problematicFiles || []).filter((item) => String(item?.key || '').trim() !== directKey),
          { ...directAlbum, detail_loaded: true, detail_load_failed: false },
        ];
        state.utility.pinnedProblematicKey = directKey;
        const completeListPending = state.utility.problematicFilesComplete === false
          && Boolean(state.utility.completeLoadPromise);
        state.utility.loaded = true;
        state.utility.selectedProblematicKey = directKey;
        state.utility.focusedTrackPath = String(trackPath || '');
        state.utility.showRepairedDisplay = true;
        state.utility.deferProblematicAutoSelection = false;
        state.utility.selectedProblemFilters = [];
        state.utility.problemDropdownOpen = false;
        setUtilityActiveTab('problematic-files');
        openedCanonicalTarget = true;
        openUtilityModal({ resetSearch: true, resetSelection: false, forceLoad: false });
        // Fill in the rest of the list behind the open album.
        if (!completeListPending) void loadProblematicFiles(true);
        return;
      }
    }
    const summaryWasLoaded = state.utility.loaded;
    const pendingTaskRefreshedSummary = (
      pendingTasks.length > 0
      && (
        (
          pendingSaveTaskSummaryRequestToken > 0
          && pendingSaveTaskSummaryRequestToken
            === Number(state.utility.problematicSummaryRequestToken || 0)
          && state.utility.loaded
        )
        || Number(state.utility.problematicSummaryRequestToken || 0)
          > summaryRequestTokenBeforePendingTasks
      )
    );
    const loadTrackSummary = async () => {
      const complete = loadProblematicFiles(true, { render: false });
      const initial = state.utility.initialLoadPromise || complete;
      if (initial !== complete) {
        complete.then((result) => {
          if (result !== null && openedCanonicalTarget && ownsNavigation()
              && state.utility.activeTab === 'problematic-files'
              && state.utility.focusedTrackPath === String(trackPath || '')) {
            renderUtilityModalContent();
          }
        });
      }
      const result = await initial;
      if (result === null || !ownsNavigation()
          || (initial.problematicSummaryRequestToken !== undefined
            && initial.problematicSummaryRequestToken !== Number(state.utility.problematicSummaryRequestToken || 0))) return null;
      if (getProblematicAlbumForTrackPath(trackPath)) return result;
      // Only returned canonical track membership may identify the target.
      return complete;
    };
    if (!state.utility.loaded || (pendingTasks.length && !pendingTaskRefreshedSummary)) {
      const loadResult = await loadTrackSummary();
      if (loadResult === null || !ownsNavigation()) return;
    }
    let album = getProblematicAlbumForTrackPath(trackPath);
    if (!album && summaryWasLoaded) {
      const refreshResult = await loadTrackSummary();
      if (refreshResult === null || !ownsNavigation()) return;
      album = getProblematicAlbumForTrackPath(trackPath);
    }
    if (!ownsNavigation()) return;
    if (!album) {
      showToast('This track is not currently listed in Problematic Files.', 'error', 3200);
      return;
    }
    state.utility.selectedProblematicKey = album.key || '';
    state.utility.focusedTrackPath = String(trackPath || '');
    state.utility.showRepairedDisplay = true;
    state.utility.deferProblematicAutoSelection = false;
    state.utility.selectedProblemFilters = [];
    state.utility.problemDropdownOpen = false;
    setUtilityActiveTab('problematic-files');
    let refreshedStaleDetailTarget = false;
    let retriedCanonicalDetailTarget = false;
    if (!album.detail_loaded) {
      while (album && !album.detail_loaded) {
        const summaryOwner = Number(state.utility.problematicSummaryRequestToken || 0);
        state.utility.selectedProblematicKey = album.key || '';
        const detailRequest = loadProblematicAlbumDetail(
          album.key || '',
          undefined,
          { render: false, allowMissing: true },
        );
        const detailOwner = Number(state.utility.problematicDetailRequestToken || 0);
        const refreshedDetail = await detailRequest;
        if (!ownsNavigation()) return;
        const detailMissing = !refreshedDetail
          && Number(state.utility.problematicDetailRequestToken || 0) === detailOwner;
        const canonicalDetailTarget = detailMissing
          ? getProblematicAlbumForTrackPath(trackPath)
          : null;
        if (pendingTaskRefreshedSummary && canonicalDetailTarget && !retriedCanonicalDetailTarget) {
          retriedCanonicalDetailTarget = true;
          album = canonicalDetailTarget;
          continue;
        }
        const currentSummary = state.utility.completeLoadPromise
          || state.utility.initialLoadPromise;
        if (Number(state.utility.problematicSummaryRequestToken || 0) === summaryOwner) {
          const current = detailMissing ? null : getProblematicAlbumForTrackPath(trackPath);
          if (current && !current.detail_loaded && state.utility.detailLoadPromises?.[current.key]) {
            await state.utility.detailLoadPromises[current.key];
            if (!ownsNavigation()) return;
          }
          if (Number(state.utility.problematicSummaryRequestToken || 0) === summaryOwner) {
            album = detailMissing ? null : getProblematicAlbumForTrackPath(trackPath);
            if (!album && !refreshedStaleDetailTarget) {
              if (currentSummary && typeof currentSummary.then === 'function') {
                await currentSummary;
                if (!ownsNavigation()) return;
                album = getProblematicAlbumForTrackPath(trackPath)
                  || getSelectedProblematicAlbumFrom(state.utility.problematicFiles);
                if (album) continue;
              }
              refreshedStaleDetailTarget = true;
              const refreshResult = await loadTrackSummary();
              if (refreshResult === null || !ownsNavigation()) return;
              album = getProblematicAlbumForTrackPath(trackPath);
              if (album) continue;
            }
            if (album?.detail_loaded
                || !currentSummary
                || typeof currentSummary.then !== 'function') break;
          }
        }
        if (!currentSummary || typeof currentSummary.then !== 'function') {
          if (!state.utility.loaded) return;
          album = getProblematicAlbumForTrackPath(trackPath);
          if (!album) return;
          continue;
        }
        await currentSummary;
        if (!ownsNavigation()) return;
        album = getProblematicAlbumForTrackPath(trackPath);
      }
    }
    if (!album) return;
    state.utility.selectedProblematicKey = album.key || '';
    openedCanonicalTarget = true;
    openUtilityModal({ resetSearch: true, resetSelection: false, forceLoad: false });
  } finally {
    if (Number(state.utility.problematicNavigationActiveToken || 0) === navigationToken) {
      state.utility.problematicNavigationActiveToken = 0;
    }
  }
}

async function openMusicBrainzArtistProblem(occurrenceId) {
  const normalizedOccurrenceId = String(occurrenceId || '').trim();
  if (!normalizedOccurrenceId) return;
  const hadLoadedProblems = Boolean(state.utility.loaded);
  if (!state.utility.loaded) {
    const loadResult = await loadProblematicFiles(true, { render: false });
    if (loadResult === null) return;
  }
  const findProblem = () => getAllProblematicItems().find((item) => [
    item?.occurrence_id,
    item?.musicbrainz_occurrence_id,
    item?.key,
  ].some((value) => String(value || '').trim() === normalizedOccurrenceId));
  let problem = findProblem();
  if (!problem && hadLoadedProblems) {
    const loadResult = await loadProblematicFiles(true, { render: false });
    if (loadResult === null) return;
    problem = findProblem();
  }
  if (!problem) {
    showToast('This artist issue is not currently listed in Problematic Files.', 'error', 3200);
    return;
  }
  state.utility.selectedProblematicKey = String(problem.key || normalizedOccurrenceId);
  state.utility.deferProblematicAutoSelection = false;
  state.utility.selectedProblemFilters = [];
  state.utility.problemDropdownOpen = false;
  setUtilityActiveTab('problematic-files');
  if (isMusicBrainzArtistProblem(problem)) {
    await loadMusicBrainzArtistProblemDetail(problem, { render: false });
  } else if (!problem.detail_loaded) {
    await loadProblematicAlbumDetail(state.utility.selectedProblematicKey, true, { render: false });
  }
  openUtilityModal({ resetSearch: true, resetSelection: false, forceLoad: false });
}

const MUSICBRAINZ_ARTIST_MBID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const MUSICBRAINZ_MANUAL_VALIDATION_DELAY_MS = 350;
const MUSICBRAINZ_RETRY_POLL_DELAY_MS = 500;
const MUSICBRAINZ_RETRY_POLL_LIMIT = 90;

function isMusicBrainzArtistProblem(item) {
  return item?.entity_kind === 'artist';
}

// A CUE sheet whose audio file has no album is listed on its own: its entry names the sheet
// file and the problem, and has no album to open, edit or play.
function isCueSheetProblem(item) {
  return item?.entity_kind === 'cue_sheet';
}

function buildCueSheetProblemDetail(item) {
  const name = String(item.name || '').trim() || 'CUE sheet';
  const reason = String(item.problem_reasons?.[0] || '');
  const trackCount = Number(item.track_count || 0);
  const facts = [
    item.cue_source_kind === 'embedded' ? 'CUE sheet embedded in its audio file' : 'CUE sheet',
    item.album_artist ? `Performer: ${item.album_artist}` : '',
    item.cue_title ? `Title: ${item.cue_title}` : '',
    trackCount ? `${trackCount} track${trackCount === 1 ? '' : 's'}` : '',
  ].filter(Boolean);
  // Its path is the sheet's folder, not the file; it reaches path readers only and opens only where this client
  // may open one. Its Path row and problem label sit where an album's do.
  const folders = Array.isArray(item.open_directory_paths) ? item.open_directory_paths : [];
  const canOpenFolder = Boolean(item.allowed_actions?.['library.files.open_location']) && folders.length > 0;
  return `<div class="utility-detail-header" data-cue-sheet-problem="${escapeHtml(item.key)}">
      <div class="utility-detail-cover">${buildAlbumArtboxHtml({ state: 'missing', label: `CUE sheet ${name}` })}</div>
      <div class="utility-detail-summary">
        <h3 class="utility-detail-title">${escapeHtml(name)}</h3>
        ${facts.map((fact) => `<div class="utility-detail-meta">${escapeHtml(fact)}</div>`).join('')}
        ${buildProblematicFolderMeta('cue', folders, 'Path', 'Paths')}
      </div>
      ${canOpenFolder ? `<div class="utility-detail-header-actions">
        <div class="utility-detail-context-actions">
          ${buildProblematicOpenFolderButtonHtml(false)}
        </div>
      </div>` : ''}
    </div>
    <div class="utility-album-problem-labels">${buildAlertLabelHtml({ severity: 'error', message: reason })}</div>
    <p class="utility-detail-meta" data-cue-sheet-problem-message>${escapeHtml(item.problem_message || '')}</p>`;
}

function readMusicBrainzArtistMbid(value) {
  const trimmed = String(value || '').trim();
  const urlMatch = trimmed.match(/^https:\/\/musicbrainz\.org\/artist\/([0-9a-f-]{36})\/?$/i);
  const mbid = urlMatch ? urlMatch[1] : trimmed;
  return MUSICBRAINZ_ARTIST_MBID_PATTERN.test(mbid) ? mbid.toLowerCase() : null;
}

function getMusicBrainzArtistProblemView(detail = {}) {
  const reason = String(detail.problem_reason_code || '');
  if (reason === 'musicbrainz_artist_not_found') return 'not-found';
  // An unconfirmed single name match is a candidate to confirm, like several matches.
  if (reason === 'musicbrainz_artist_ambiguous' || reason === 'musicbrainz_manual_review_required') return 'multiple';
  if (reason === 'musicbrainz_artist_metadata_conflict') return 'conflict';
  if (reason === 'musicbrainz_mirror_replication_pending' || reason === 'musicbrainz_matched_entity_unavailable') return 'pending';
  return 'provider';
}

// A match its albums' release credits made: matched, yet still to confirm.
function hasMusicBrainzUnconfirmedCurrentMatch(detail = {}) {
  return getMusicBrainzArtistProblemView(detail) === 'multiple' && detail.match_state === 'matched'
    && Boolean(detail.artist_mbid);
}

function getMusicBrainzArtistProblemIdentityRows(detail = {}) {
  const view = getMusicBrainzArtistProblemView(detail);
  const candidates = Array.isArray(detail.candidates) ? detail.candidates : [];
  if ((view !== 'conflict' && !hasMusicBrainzUnconfirmedCurrentMatch(detail)) || !detail.artist_mbid) {
    return candidates.map((candidate) => ({ ...candidate, role: 'candidate' }));
  }
  const current = {
    artist_mbid: detail.artist_mbid,
    canonical_name: detail.canonical_name || detail.local_artist_name,
    disambiguation: detail.disambiguation,
    artist_kind: detail.artist_kind,
    country: detail.country,
    evidence_summary: detail.evidence_summary,
    musicbrainz_url: detail.musicbrainz_url,
    role: 'current',
  };
  return [current, ...candidates.filter((candidate) => candidate.artist_mbid !== detail.artist_mbid)
    .map((candidate) => ({ ...candidate, role: 'suggested' }))];
}

function formatMusicBrainzAttemptTime(value) {
  const date = value ? new Date(value) : null;
  if (!date || Number.isNaN(date.getTime())) return '';
  return date.toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });
}

function formatMusicBrainzNextRetry(value) {
  const date = value ? new Date(value) : null;
  if (!date || Number.isNaN(date.getTime())) return 'With the next library scan';
  const minutes = Math.round((date.getTime() - Date.now()) / 60000);
  if (minutes <= 0) return 'Shortly';
  if (minutes < 60) return `In ${minutes} minute${minutes === 1 ? '' : 's'}`;
  return formatMusicBrainzAttemptTime(value);
}

// A field's button that opens the MusicBrainz page of what is typed: it keeps its place, switched off, while the
// field names no page. A link to a known page is ButtonComponent.renderExternalServiceLink instead.
function buildMusicBrainzExternalLinkHtml(url, label, {
  disabled = false, className = '', title = 'Open artist page', disabledTitle = 'Enter a valid artist URL or MBID first',
} = {}) {
  return ButtonComponent.renderActionButton({
    ariaLabel: label,
    title: disabled ? disabledTitle : title,
    // The service's badge, as the header's Find on MusicBrainz button draws it; never the generic external icon.
    presentation: 'bare',
    className: `${className} ui-external-link--musicbrainz`.trim(),
    iconClass: 'ui-external-link__icon',
    disabled,
    attributes: { 'data-open-musicbrainz-url': disabled ? '' : url },
  });
}

// The shared identity table (X4: name, details and MBID each on their own line). It draws
// only the rows and selection it is given. A row: mbid, name, prefix, facts, evidence, url,
// discogsUrl (its Discogs page, where one is known).
// mobile: CompactDataTable's narrow mode ('stack' keeps the evidence and link on a phone).
function musicBrainzRowLinksHtml(links) {
  const shown = links.filter(Boolean);
  return shown.length > 1 ? `<span class="ui-external-link-list">${shown.join('')}</span>` : shown.join('');
}

function buildMusicBrainzIdentityTableHtml({
  rows, selectedMbid, ariaLabel, targetLabel, emptyHtml = '', mobile = 'preserve', inputName = 'musicbrainz-artist-identity',
  id = 'musicbrainz-artist-identities', linkTitle = 'Open artist page',
}) {
  const actionWidth = rows.some((row) => row.discogsUrl) ? '72px' : '44px';
  const tableRows = rows.map((row) => {
    const selected = selectedMbid === row.mbid;
    const name = `${row.prefix || ''}${row.name}`;
    return {
      key: row.mbid,
      ariaSelected: selected,
      className: selected ? 'is-selected' : '',
      cells: {
        target: `<label class="musicbrainz-identity-choice"><input class="musicbrainz-identity-radio" type="radio" name="${escapeHtml(inputName)}" value="${escapeHtml(row.mbid)}" data-musicbrainz-select-identity="${escapeHtml(row.mbid)}"${selected ? ' checked' : ''} aria-label="Select ${escapeHtml(name)}"><span class="musicbrainz-identity-copy"><span class="musicbrainz-identity-line"><strong>${escapeHtml(name)}</strong>${row.facts ? `<small>${escapeHtml(row.facts)}</small>` : ''}</span><span class="musicbrainz-identity-mbid">${escapeHtml(row.mbid)}</span></span></label>`,
        reason: `<span class="musicbrainz-identity-evidence">${escapeHtml(row.evidence || '')}</span>`,
        // The services' badge links; a row without a valid page shows none.
        action: musicBrainzRowLinksHtml([
          ButtonComponent.renderExternalServiceLink({ service: 'musicbrainz', variant: 'icon', subject: row.name, href: row.url, title: linkTitle }),
          row.discogsUrl && ButtonComponent.renderExternalServiceLink({ service: 'discogs', variant: 'icon', subject: row.name, href: row.discogsUrl }),
        ]),
      },
    };
  });
  return buildUtilityCompactTable({
    id,
    ariaLabel,
    columns: `minmax(220px,1.4fr) minmax(160px,1fr) ${actionWidth}`,
    actionTrackWidth: actionWidth,
    columnsConfig: [
      { key: 'target', label: targetLabel },
      { key: 'reason', label: 'Local evidence' },
      { key: 'action', label: 'Actions', action: true, header: 'screen-reader' },
    ],
    headers: 'visible', density: 'compact', overflow: 'local', mobile, frame: 'outline',
    selection: 'single', rows: tableRows,
    emptyHtml,
  });
}

function buildMusicBrainzArtistProblemTableHtml(detail, ui) {
  const conflict = getMusicBrainzArtistProblemView(detail) === 'conflict';
  return buildMusicBrainzIdentityTableHtml({
    rows: getMusicBrainzArtistProblemIdentityRows(detail).map((row) => ({
      mbid: row.artist_mbid,
      name: row.canonical_name || 'Unknown artist',
      prefix: row.role === 'current' ? 'Currently assigned: ' : row.role === 'suggested' ? 'Suggested: ' : '',
      facts: [row.country, row.artist_kind, row.disambiguation].filter(Boolean).join(' · '),
      evidence: row.evidence_summary || 'Name only',
      url: row.musicbrainz_url,
    })),
    selectedMbid: ui.selectedMbid,
    ariaLabel: conflict ? 'MusicBrainz identity comparison' : 'MusicBrainz artist candidates',
    targetLabel: conflict ? 'Artist identity / MBID' : 'Candidate artist / MBID',
    emptyHtml: '<p class="utility-detail-meta">No candidate artists are stored yet. Retry to search again.</p>',
  });
}

function buildMusicBrainzManualResolutionHtml(detail, ui) {
  const mbid = readMusicBrainzArtistMbid(ui.manualValue);
  const searchUrl = `https://musicbrainz.org/search?query=${encodeURIComponent(detail.local_artist_name || '')}&type=artist&method=indexed`;
  const actionsAvailable = detail.actions_available !== false;
  const helper = !actionsAvailable ? 'MusicBrainz matching actions are unavailable in this read-only session.'
    : ui.validating ? 'Verifying with MusicBrainz…'
    : ui.validationError ? ui.validationError
      : ui.validated ? `Verified: ${ui.validated.canonical_name || ui.validated.artist_mbid}`
        : 'Paste the selected artist page URL or MBID to verify it before assignment.';
  return `<div class="musicbrainz-manual-resolution">
      <strong>No MusicBrainz artist matched automatically.</strong>
      <p class="utility-detail-meta">Find the correct artist on MusicBrainz, then paste the artist page URL or bare artist MBID here. Album Haven verifies the entity before assignment.</p>
      <label class="musicbrainz-manual-field-label" for="musicbrainz-manual-artist">MusicBrainz artist URL or MBID</label>
      <div class="musicbrainz-manual-field-row">
        <div class="search-field musicbrainz-manual-field">
          <div class="search-field-control ui-input-action">
            <input id="musicbrainz-manual-artist" type="search" autocomplete="off" spellcheck="false" placeholder="Paste artist URL or MBID" value="${escapeHtml(ui.manualValue || '')}" data-musicbrainz-manual-artist="1"${actionsAvailable ? '' : ' disabled'}>
            <span class="search-field-action">${buildMusicBrainzExternalLinkHtml(mbid ? `https://musicbrainz.org/artist/${mbid}` : '', 'Open entered artist on MusicBrainz', { disabled: !mbid, className: 'search-field-button' })}</span>
          </div>
        </div>
        ${ButtonComponent.renderButton({ label: 'Find manually', attributes: { 'data-open-musicbrainz-url': searchUrl } })}
      </div>
      <div class="musicbrainz-manual-helper${ui.validationError ? ' is-error' : ''}" role="status" aria-live="polite">${escapeHtml(helper)}</div>
    </div>`;
}

function buildMusicBrainzProviderStatusHtml(detail, view) {
  const lastAttempt = formatMusicBrainzAttemptTime(detail.last_attempt_at) || 'Not yet attempted';
  const intro = view === 'pending'
    ? 'The local MusicBrainz mirror is catching up. Local library data is unaffected.'
    : 'Existing identity and metadata preserved. Album Haven will retry automatically.';
  const guidance = view === 'pending'
    ? 'Album Haven retries automatically while the mirror replicates. Use Retry now to check immediately.'
    : 'Restore the configured local service, then use Retry now if you do not want to wait. Candidate selection stays unavailable until provider evidence can be verified.';
  return `<p class="utility-detail-meta">${escapeHtml(intro)}</p>
    <h4 class="utility-detail-section-title">Retry status</h4>
    <dl class="musicbrainz-retry-status">
      <dt>Last attempt</dt><dd>${escapeHtml(lastAttempt)}</dd>
      <dt>Next retry</dt><dd>${escapeHtml(formatMusicBrainzNextRetry(detail.next_attempt_at))}</dd>
      <dt>Configured provider</dt><dd>Local metadata service</dd>
      <dt>Local library</dt><dd>Unaffected</dd>
    </dl>
    <p class="utility-detail-meta">${escapeHtml(guidance)}</p>`;
}

const MUSICBRAINZ_ALBUM_NOT_FOUND_LABEL = 'MBID: Album not found';
const MUSICBRAINZ_EDITION_MISSING_LABEL = 'MBID: Edition missing on MusicBrainz';

function buildMusicBrainzArtistProblemDetail(item) {
  const detail = item?.musicbrainz_detail;
  if (item?.musicbrainz_detail_failed) {
    return buildOnPageAlertHtml({ severity: 'error', title: 'Artist details unavailable', message: 'Unable to load this MusicBrainz artist issue.' });
  }
  if (!detail) return '<div class="utility-empty-state">Loading artist identity…</div>';
  const ui = item.musicbrainz_ui || {};
  const actionsAvailable = detail.actions_available !== false;
  const view = getMusicBrainzArtistProblemView(detail);
  const label = String(detail.unresolved_reason || item.problem_reasons?.[0] || '');
  const albumCount = Number(detail.local_album_count || item.local_album_count || 0);
  const lastChecked = formatMusicBrainzAttemptTime(detail.last_checked_at);
  const artwork = buildAlbumArtboxHtml({ state: 'missing', label: `Artist ${detail.local_artist_name || ''}` });
  let body = '';
  let actions = '';
  if (view === 'not-found') {
    body = buildMusicBrainzManualResolutionHtml(detail, ui);
    actions = ButtonComponent.renderButton({ label: 'Assign MBID', variant: 'primary', disabled: !actionsAvailable || !ui.validated || ui.busy, attributes: { 'data-musicbrainz-assign': '1' } });
  } else if (view === 'multiple' || view === 'conflict') {
    body = `<h4 class="utility-detail-section-title">${view === 'conflict' ? 'Identity comparison' : 'Candidate artists'}</h4>
      <div class="utility-detected-table">${buildMusicBrainzArtistProblemTableHtml(detail, ui)}</div>`;
    const hasCurrent = view === 'conflict' || hasMusicBrainzUnconfirmedCurrentMatch(detail);
    const canAssign = Boolean(ui.selectedMbid) && ui.selectedMbid !== (hasCurrent ? detail.artist_mbid : null);
    actions = `${hasCurrent && detail.artist_mbid ? ButtonComponent.renderButton({ label: 'Keep current MBID', disabled: !actionsAvailable || ui.busy, attributes: { 'data-musicbrainz-keep-current': '1' } }) : ''}
      ${ButtonComponent.renderButton({ label: 'Assign MBID', variant: 'primary', disabled: !actionsAvailable || !canAssign || ui.busy, attributes: { 'data-musicbrainz-assign': '1' } })}`;
  } else {
    body = buildMusicBrainzProviderStatusHtml(detail, view);
    actions = ButtonComponent.renderButton({ label: 'Retry now', variant: 'primary', disabled: !actionsAvailable || ui.busy, attributes: { 'data-musicbrainz-retry': '1' } });
  }
  actions = `${actionsAvailable ? buildMusicBrainzLookupButtonHtml({ subject: 'artist', disabled: ui.busy }) : ''}${actions}`;
  const pendingDots = view === 'pending'
    ? '<span class="artist-musicbrainz-pending" aria-hidden="true"><span data-pending-dot>.</span><span data-pending-dot>.</span><span data-pending-dot>.</span></span>'
    : '';
  return `<div class="utility-detail-header musicbrainz-artist-problem" data-musicbrainz-artist-problem="${escapeHtml(item.local_artist_id)}">
      <div class="utility-detail-cover">${artwork}</div>
      <div class="utility-detail-summary">
        <h3 class="utility-detail-title">${escapeHtml(detail.local_artist_name || item.name || 'Unknown Artist')}</h3>
        <div class="utility-detail-meta">Artist</div>
        <div class="utility-detail-meta">${escapeHtml(`${albumCount} local album${albumCount === 1 ? '' : 's'}`)}</div>
        ${lastChecked ? `<div class="utility-detail-meta">Last checked: ${escapeHtml(lastChecked)}</div>` : ''}
        <div class="utility-album-problem-labels">${buildAlertLabelHtml({ severity: view === 'pending' ? 'info' : 'warning', message: label })}${pendingDots}</div>
      </div>
    </div>
    ${body}
    ${ui.error ? buildOnPageAlertHtml({ severity: 'error', title: 'MusicBrainz action failed', message: ui.error }) : ''}
    <div class="utility-detected-actions">${actions}</div>`;
}

// G: the album menu's lookup for an artist or album entry, also when it already has a match.
function buildMusicBrainzLookupButtonHtml({ subject, disabled = false, attributes = {} }) {
  if (typeof canRequestMusicBrainzLookups !== 'function' || !canRequestMusicBrainzLookups()) return '';
  return ButtonComponent.renderButton({
    label: `Search MusicBrainz for the ${subject}`, disabled, attributes: { ...attributes, 'data-musicbrainz-lookup': subject },
  });
}

function isMusicBrainzAlbumProblem(item) {
  return item?.entity_kind === 'musicbrainz_album';
}

// What the decided edition says about the album's tracklist: the gap labels (musicbrainz_problem_labels.py names
// them too) and every detail line, kept together.
const MUSICBRAINZ_EDITION_WORDING = {
  missingTracks: 'MBID: Missing tracks',
  missingCd: 'MBID: Missing CD',
  tracksToCombine: 'MBID: Tracks need combining',
  tracksLine: (count, disc) => `MusicBrainz's edition has ${count} tracks on disc ${disc}; these aren't in your files:`,
  discLine: (disc, count, tracks) => `${disc} of ${count} isn't in your files (${tracks} tracks).`,
  mappingLine: "No MusicBrainz edition has your tracklist. On the closest edition, your tracks add up to these longer tracks:",
  mappingColumns: { title: 'Track on MusicBrainz', length: 'Length', local: 'Your tracks', together: 'Together' },
  copiedLine: 'MusicBrainz gives these tracks the same title and the same length to the second, so the length is likely copied from one to another:',
  copiedColumns: { track: 'Track', title: 'Title on MusicBrainz', length: 'On MusicBrainz', local: 'Your file' },
  combineLine: 'On MusicBrainz these files are one track. Join them into one file, or keep them as its parts:',
  combineSuggestion: 'Suggested: join these files into one track',
};

// An album MusicBrainz has no release of (S5): its label and lookup. A listed album shows
// them beneath its detected problems; an album listed only for this has this detail.
// MusicBrainz album labels sit in the entry's problem-label row with its other problems; only their explanations and tables go under Detected problems.
const MIXED_TRACK_LIST_LABEL = 'Mixed track list';
// A problem with the local copy is red; a suggestion, or a gap on MusicBrainz's side, is yellow.
const MUSICBRAINZ_PROBLEM_LABELS = ['MBID: Extra local tracks', MUSICBRAINZ_EDITION_MISSING_LABEL,
  MUSICBRAINZ_EDITION_WORDING.missingTracks,
  MUSICBRAINZ_EDITION_WORDING.missingCd, MUSICBRAINZ_ALBUM_NOT_FOUND_LABEL, 'File may be cut off', MIXED_TRACK_LIST_LABEL];
const MUSICBRAINZ_SUGGESTION_LABELS = ['MBID: Remote info update needed',
  MUSICBRAINZ_EDITION_WORDING.tracksToCombine, 'MBID: Rare edition',
  'File split suggested', "Track from a release you don't have",
  'MBID: Bonus disc of another album', 'MBID: Edition split across albums', 'MBID: Lengths differ slightly',
  'MBID: Album name differs'];
const MUSICBRAINZ_ALBUM_LABELS = [...MUSICBRAINZ_PROBLEM_LABELS, ...MUSICBRAINZ_SUGGESTION_LABELS];
function musicBrainzLabelSeverity(reason) {
  return MUSICBRAINZ_SUGGESTION_LABELS.includes(reason) ? 'warning' : 'error';
}
function buildMusicBrainzLabelRowHtml(album, shown = []) {
  return (Array.isArray(album?.problem_reasons) ? album.problem_reasons : [])
    .filter(reason => MUSICBRAINZ_ALBUM_LABELS.includes(reason) && !shown.includes(reason))
    .map(reason => buildAlertLabelHtml({ severity: musicBrainzLabelSeverity(reason), message: reason })).join('')
    + (album?.musicbrainz_artist_undecided && !shown.includes(MUSICBRAINZ_ARTIST_UNDECIDED_LABEL)
      ? buildAlertLabelHtml({ severity: 'warning', message: MUSICBRAINZ_ARTIST_UNDECIDED_LABEL }) : '')
    + ((album?.musicbrainz_unlinked || album?.musicbrainz_correction?.corrections?.length || (album?.musicbrainz_release_candidates
        && album.problem_reasons?.includes(MUSICBRAINZ_DATA_CORRECTION_LABEL))) && !shown.includes(MUSICBRAINZ_DATA_CORRECTION_LABEL)
      ? buildAlertLabelHtml({ severity: 'warning', message: MUSICBRAINZ_DATA_CORRECTION_LABEL }) : '');
}

// An album row's problem detail is built from its files; its MusicBrainz labels come from the index with the row
// (the server's carry_labels for the first opened album). The row keeps them, so a label's filter still lists it.
function withRowMusicBrainzLabels(item, detail) {
  const labels = [...MUSICBRAINZ_ALBUM_LABELS, MUSICBRAINZ_ARTIST_UNDECIDED_LABEL,
    ...(typeof MUSICBRAINZ_DATA_CORRECTION_LABEL === 'string' ? [MUSICBRAINZ_DATA_CORRECTION_LABEL] : [])];
  const reasons = Array.isArray(detail?.problem_reasons) ? detail.problem_reasons : [];
  const carried = (Array.isArray(item?.problem_reasons) ? item.problem_reasons : [])
    .filter((reason) => labels.includes(reason) && !reasons.includes(reason));
  return { ...item, ...detail, problem_reasons: [...reasons, ...carried] };
}

function buildMusicBrainzAlbumSectionsHtml(album) {
  const reasons = Array.isArray(album?.problem_reasons) ? album.problem_reasons : [];
  return [
    album?.musicbrainz_artist_undecided ? buildMusicBrainzArtistUndecidedBodyHtml(album) : '',
    album?.musicbrainz_unlinked ? buildMusicBrainzUnlinkedBodyHtml(album.musicbrainz_unlinked) : '',
    album?.musicbrainz_release_candidates ? buildMusicBrainzReleaseCandidatesHtml(album.musicbrainz_release_candidates) : '',
    album?.musicbrainz_album_key && reasons.includes(MUSICBRAINZ_ALBUM_NOT_FOUND_LABEL) ? buildMusicBrainzAlbumLookupHtml(album) : '',
    buildMusicBrainzRemoteInfoHtml(album),
    album?.musicbrainz_edition_gaps ? buildMusicBrainzEditionGapsHtml(album.musicbrainz_edition_gaps) : '',
    album?.musicbrainz_edition_mapping ? buildMusicBrainzEditionMappingHtml(album.musicbrainz_edition_mapping) : '',
    album?.musicbrainz_bonus_disc_of ? buildMusicBrainzBonusDiscHtml(album.musicbrainz_bonus_disc_of) : '',
    buildMixedTrackListHtml(album?.mixed_track_list),
    buildMusicBrainzAlbumNameHtml(album?.musicbrainz_album_name),
    album?.musicbrainz_tracks_to_combine ? buildMusicBrainzTracksToCombineHtml(album.musicbrainz_tracks_to_combine) : '',
    album?.musicbrainz_one_file ? buildMusicBrainzOneFileHtml(album.musicbrainz_one_file) : '',
    album?.musicbrainz_edition_missing && reasons.includes(MUSICBRAINZ_EDITION_MISSING_LABEL) ? buildMusicBrainzEditionMissingHtml(album.musicbrainz_edition_missing) : '',
    album?.musicbrainz_edition_parts ? buildMusicBrainzEditionPartsHtml(album.musicbrainz_edition_parts) : '',
    reasons.includes('MBID: Rare edition') ? buildMusicBrainzRareEditionHtml(album.musicbrainz_rare_suggestions) : '',
  ].join('');
}

// "MBID: Rare edition": what makes it rare, then the releases the matcher suggests in its place, when it stored any.
function buildMusicBrainzRareEditionHtml(suggestions) {
  const table = buildMusicBrainzSuggestedReleasesHtml(Array.isArray(suggestions) ? suggestions : [], {
    id: 'problematic-musicbrainz-rare-suggestions', ariaLabel: 'Suggested MusicBrainz releases',
  });
  return `<p class="utility-detail-meta">This album matches a rare edition: a bootleg, a pseudo-release or an unofficial release. It is kept as it is.</p>${table ? `<div class="utility-detected-table">${table}</div>` : ''}`;
}

// "MBID: Bonus disc of another album": the local album whose edition holds this disc, as a link that opens it, and
// the disc. The Edits Queue item that adds the disc to that album clears it.
function buildMusicBrainzBonusDiscHtml(bonus) {
  const title = String(bonus?.title || '').trim();
  const position = Number(bonus?.disc_position);
  if (!title || !Number.isInteger(position) || position < 1) return '';
  const discTitle = String(bonus.disc_title || '').trim();
  const link = `<button type="button" class="ui-text-link" data-open-album-key="${escapeHtml(bonus.album_key || '')}" data-open-album-title="${escapeHtml(title)}">${escapeHtml(title)}</button>`;
  return `<p class="utility-detail-meta">Bonus disc of ${link}${escapeHtml(`, CD ${position}${discTitle ? ` • ${discTitle}` : ''}`)}</p>`;
}

// "Mixed track list": the albums this album's foreign songs belong to, by name (each holds no song while its
// songs are here, so there is nothing to open).
function buildMixedTrackListHtml(mixed) {
  const titles = (Array.isArray(mixed?.albums) ? mixed.albums : [])
    .map((album) => String(album?.title || '').trim()).filter(Boolean);
  if (!titles.length) return '';
  return `<p class="utility-detail-meta">${escapeHtml(titles.length === 1
    ? `This album holds songs of another album: ${titles[0]}. Move them back to it with Edit Tags.`
    : `This album holds songs of other albums: ${titles.join(', ')}. Move them back with Edit Tags.`)}</p>`;
}

// "MBID: Album name differs": the album's own name beside its matched release's.
function buildMusicBrainzAlbumNameHtml(name) {
  const local = String(name?.local || '').trim();
  const release = String(name?.release || '').trim();
  if (!local || !release) return '';
  return `<p class="utility-detail-meta">${escapeHtml(`Named “${local}”; its MusicBrainz release is “${release}”.`)}</p>`;
}

// An album matched to an exact edition: the edition's tracks its files lack, disc by disc, and its discs no file
// holds (the server lists audio discs only).
function buildMusicBrainzEditionGapsHtml(gaps) {
  const tracks = Array.isArray(gaps.missing_tracks) ? gaps.missing_tracks : [];
  const discs = [...new Set(tracks.map((track) => track.disc))];
  const trackTables = discs.map((disc) => {
    const lacking = tracks.filter((track) => track.disc === disc);
    const table = buildUtilityCompactTable({
      id: `problematic-musicbrainz-missing-tracks-${disc}`, ariaLabel: `Tracks missing from disc ${disc}`,
      columns: '56px minmax(0,1fr)',
      columnsConfig: [{ key: 'track', label: 'Track' }, { key: 'title', label: 'Title on MusicBrainz' }],
      headers: 'visible', density: 'compact', overflow: 'local', mobile: 'stack', frame: 'outline',
      rows: lacking.map((track) => ({ key: `${disc}.${track.position}`, cells: {
        track: escapeHtml(track.position), title: escapeHtml(track.title || '—'),
      } })),
    });
    return `<p class="utility-detail-meta">${escapeHtml(MUSICBRAINZ_EDITION_WORDING.tracksLine(lacking[0].disc_track_count, disc))}</p>
      <div class="utility-detected-table">${table}</div>`;
  });
  const discName = (item) => `${item.format || 'Disc'} ${item.position}`;
  const line = (text) => `<p class="utility-detail-meta">${escapeHtml(text)}</p>`;
  const missing = (Array.isArray(gaps.missing_discs) ? gaps.missing_discs : []).map((item) => (
    line(MUSICBRAINZ_EDITION_WORDING.discLine(discName(item), item.disc_count, item.track_count))));
  return [...trackTables, ...missing].join('');
}

// An album holding one disc of an edition other albums of yours hold the rest of, or part of a disc whose rest they
// hold: names them and the choice.
function buildMusicBrainzEditionPartsHtml(parts) {
  const others = parts.others || [];
  const disc = Number(parts.disc_number);
  const halves = others.length > 0 && others.every((other) => Number(other.disc_number) === disc);
  let opening;
  if (halves) {
    const titles = others.map((other) => `"${other.title || ''}"`);
    const named = titles.length > 1 ? `albums ${titles.slice(0, -1).join(', ')} and ${titles[titles.length - 1]}` : `album ${titles[0]}`;
    const whole = Number(parts.total_discs) > 1 ? `CD ${disc} of its edition` : 'the album';
    opening = `This album holds part of ${whole}; the rest of it is your ${named}.`;
  } else {
    const named = others.map((other) => `CD ${other.disc_number} is your album "${other.title || ''}"`);
    opening = `This album is CD ${disc} of a ${parts.total_discs}-CD edition. ${named.join('; ')}.`;
  }
  const sentence = `${opening} No album of yours holds the whole edition.`
    + ' Combine them to keep the edition as one album, or leave them as they are.';
  return `<p class="utility-detail-meta">${escapeHtml(sentence)}</p>`;
}

// An edition MusicBrainz lacks: Discogs lists it (with its release), or only the files hold it.
function buildMusicBrainzEditionMissingHtml(missing) {
  const where = missing.source === 'discogs_edition' ? 'Discogs has it' : 'your files hold it';
  return `<p class="utility-detail-meta">${escapeHtml(`MusicBrainz lacks this edition; ${where}.`)}</p>`;
}

// An album of one file holding a whole release by length: split it into the release's tracks.
function buildMusicBrainzOneFileHtml(oneFile) {
  return `<p class="utility-detail-meta">${escapeHtml(`This file is the whole release by length (${musicBrainzEditionLength(oneFile.total_seconds)}). Split it into its ${oneFile.track_count} tracks?`)}</p>`;
}

// A length in seconds as m:ss, or h:mm:ss from an hour; a dash for none.
function musicBrainzEditionLength(seconds) {
  const total = Math.round(Number(seconds));
  if (!(total > 0)) return '—';
  const pad = (value) => String(value).padStart(2, '0');
  const [hours, minutes] = [Math.floor(total / 3600), Math.floor((total % 3600) / 60)];
  return hours ? `${hours}:${pad(minutes)}:${pad(total % 60)}` : `${minutes}:${pad(total % 60)}`;
}

// A table of an edition's tracks under its line, with the release page.
function buildMusicBrainzEditionTracksHtml(edition, { id, ariaLabel, line, columns, columnsConfig, cells, note = '', phone = { mobile: 'stack' } }) {
  const tracks = Array.isArray(edition.tracks) ? edition.tracks : [];
  const table = buildUtilityCompactTable({
    id, ariaLabel, columns, columnsConfig, headers: 'visible', density: 'compact', overflow: 'local',
    ...phone, frame: 'outline',
    rows: tracks.map((track) => ({ key: `${track.disc}.${track.position}`, cells: cells(track) })),
  });
  return `<p class="utility-detail-meta">${escapeHtml(line)}</p>
    <div class="utility-detected-table">${table}</div>${note ? `<p class="utility-detail-meta">${escapeHtml(note)}</p>` : ''}`;
}

// An album no edition matches: the closest edition's tracks that several of its tracks add up to.
function buildMusicBrainzEditionMappingHtml(mapping) {
  const words = MUSICBRAINZ_EDITION_WORDING.mappingColumns;
  return buildMusicBrainzEditionTracksHtml(mapping, {
    id: 'problematic-musicbrainz-edition-mapping', ariaLabel: 'Tracks your tracks add up to',
    line: MUSICBRAINZ_EDITION_WORDING.mappingLine, columns: 'minmax(0,1.4fr) 80px minmax(0,1fr) 80px',
    columnsConfig: [{ key: 'title', label: words.title }, { key: 'length', label: words.length },
      { key: 'local', label: words.local }, { key: 'together', label: words.together }],
    cells: (track) => ({
      title: escapeHtml(track.title || '—'), length: escapeHtml(musicBrainzEditionLength(track.length_s)),
      local: escapeHtml((Array.isArray(track.local_tracks) ? track.local_tracks : []).join(', ')),
      together: escapeHtml(musicBrainzEditionLength(track.local_s)),
    }),
  });
}

// The exact edition's tracks several files hold as its parts: each file, and their sum as the proof. Joining them is a
// suggestion only.
function buildMusicBrainzTracksToCombineHtml(combine) {
  const words = MUSICBRAINZ_EDITION_WORDING.mappingColumns;
  return buildMusicBrainzEditionTracksHtml(combine, {
    id: 'problematic-musicbrainz-tracks-to-combine', ariaLabel: 'Tracks your files hold as parts',
    line: MUSICBRAINZ_EDITION_WORDING.combineLine, note: MUSICBRAINZ_EDITION_WORDING.combineSuggestion,
    columns: 'minmax(0,1.2fr) 80px minmax(0,1.4fr) 80px',
    columnsConfig: [{ key: 'title', label: words.title }, { key: 'length', label: words.length },
      { key: 'local', label: words.local }, { key: 'together', label: words.together }],
    cells: (track) => ({
      title: escapeHtml(track.title || '—'), length: escapeHtml(musicBrainzEditionLength(track.length_s)),
      local: (Array.isArray(track.files) ? track.files : []).map((file) => escapeHtml(
        `${file.track_number}. ${file.title || '—'} · ${musicBrainzEditionLength(file.length_s)}`)).join('<br>'),
      together: escapeHtml(musicBrainzEditionLength(track.local_s)),
    }),
  });
}

// A table of track lengths on phones: one cell a track, its number and title on one line and each length under it
// with its column's name. The column headers are for screen readers only.
const MUSICBRAINZ_LENGTHS_PHONE = { mobile: 'grouped', mobileColumns: 'minmax(0,1fr)', mobileHeaders: 'hidden' };
const musicBrainzLengthsColumns = (columns) => [...columns.map((column) => ({ ...column, visibility: 'desktop' })),
  { key: 'summary', label: 'Track', visibility: 'mobile' }];
// ``lengths``: each as [its column's name, its cell]. ``other``: another title of the track, with its column's name.
function buildMusicBrainzLengthsSummaryHtml(number, title, lengths, other = null) {
  const named = ([name, html]) => `${escapeHtml(name)}: ${html}`;
  return `<span class="utility-track-problem-file">${escapeHtml(`${number}. ${title}`)}</span><span class="utility-detail-meta">${
    other ? `<span class="utility-detail-meta-label">${named(other)}</span>` : ''}${lengths.map(named).join(' · ')}</span>`;
}

// An edition whose tracks repeat one title and one length: MusicBrainz's data needs the update.
function buildMusicBrainzCopiedLengthsHtml(copied) {
  const words = MUSICBRAINZ_EDITION_WORDING.copiedColumns;
  return buildMusicBrainzEditionTracksHtml(copied, {
    id: 'problematic-musicbrainz-copied-lengths', ariaLabel: 'Tracks repeating a title and its length',
    line: MUSICBRAINZ_EDITION_WORDING.copiedLine, columns: '56px minmax(0,1.4fr) 100px 80px',
    columnsConfig: musicBrainzLengthsColumns([{ key: 'track', label: words.track }, { key: 'title', label: words.title },
      { key: 'length', label: words.length }, { key: 'local', label: words.local }]),
    phone: MUSICBRAINZ_LENGTHS_PHONE,
    cells: (track) => {
      const length = escapeHtml(musicBrainzEditionLength(track.length_s));
      const local = escapeHtml(musicBrainzEditionLength(track.local_s));
      return {
        track: escapeHtml(track.position), title: escapeHtml(track.title || '—'), length, local,
        summary: buildMusicBrainzLengthsSummaryHtml(track.position, track.title || '—', [[words.length, length], [words.local, local]]),
      };
    },
  });
}

// The releases suggested for an album without a confirmed match, each with its local evidence and the shared
// service badges to its MusicBrainz and, when known, Discogs page. ``prefix`` leads each release name; ``oneLine`` keeps
// name and year on one line where the table has the width (stacked on phones).
function buildMusicBrainzSuggestedReleasesHtml(suggestions, {
  id, ariaLabel, heading = 'Suggested match', prefix = 'Suggested: ', oneLine = false,
}) {
  return suggestions.length ? buildUtilityCompactTable({
    id, ariaLabel, columns: 'minmax(0,1.4fr) minmax(0,1fr) 72px', actionTrackWidth: '72px',
    columnsConfig: [{ key: 'release', label: heading }, { key: 'evidence', label: 'Local evidence' },
      { key: 'action', label: 'Actions', action: true, header: 'screen-reader' }],
    headers: 'visible', density: 'compact', overflow: 'local', mobile: 'stack', frame: 'outline',
    rows: suggestions.map((suggestion, index) => {
      const subject = suggestion.title || 'the release';
      const links = [['musicbrainz', suggestion.musicbrainz_url], ['discogs', suggestion.discogs_url]]
        .map(([service, href]) => href && ButtonComponent.renderExternalServiceLink({ service, variant: 'icon', subject, href }))
        .filter(Boolean);
      const facts = musicBrainzSuggestionFacts(suggestion);
      return { key: suggestion.release_group_mbid || `${id}-${index}`, cells: {
        release: `<span class="musicbrainz-identity-line${oneLine ? ' musicbrainz-identity-line--one-line' : ''}">${prefix ? `<span>${escapeHtml(prefix)}</span>` : ''}<strong>${escapeHtml(suggestion.title || 'Unknown release')}</strong>${facts ? `<small>${escapeHtml(facts)}</small>` : ''}</span>`,
        action: links.length ? `<span class="ui-external-link-list">${links.join('')}</span>` : '',
        evidence: `<span class="musicbrainz-identity-evidence">${escapeHtml(musicBrainzSuggestionEvidence(suggestion))}</span>`,
      } };
    }),
  }) : '';
}

const MUSICBRAINZ_SUGGESTS_TEXT = 'MusicBrainz suggests the matches below.';

// The release picked in an opened album's list of suggested releases, and what MusicBrainz Info's verify said of it.
// One album's pick is kept at a time.
function musicBrainzReleasePick(albumKey) {
  const pick = state.utility.musicBrainzReleasePick;
  return pick?.albumKey === albumKey ? pick : null;
}

// A release that credits no artist cannot decide the album's band, so it is never saved.
const musicBrainzReleasePickSaves = (pick) => pick?.verified?.status === 'ok'
  && pick.verified.artist_line?.case !== 'no_artist' && !pick.busy;

// An album's suggested releases, one of which is picked and saved here as MusicBrainz Info saves it: the artist
// choice's table, what the save would make of the album, and Save. Without the permission, the list alone.
function buildMusicBrainzReleasePickHtml(albumKey, suggestions, { id, ariaLabel, prefix }) {
  if (!suggestions.length) return '';
  if (!canReviewMusicBrainzMatches()) {
    return `<div class="utility-detected-table">${buildMusicBrainzSuggestedReleasesHtml(suggestions, { id, ariaLabel, prefix })}</div>`;
  }
  const pick = musicBrainzReleasePick(albumKey) || {};
  const verified = pick.verified?.status === 'ok' ? pick.verified : null;
  const refusal = pick.verified && !verified
    ? MUSICBRAINZ_INFO_REFUSALS[pick.verified.status] || MUSICBRAINZ_INFO_REFUSALS.invalid : '';
  const table = buildMusicBrainzIdentityTableHtml({
    rows: suggestions.map((item) => ({
      mbid: item.release_group_mbid, name: item.title || 'Unknown release', prefix, facts: musicBrainzSuggestionFacts(item),
      evidence: musicBrainzSuggestionEvidence(item), url: item.musicbrainz_url, discogsUrl: item.discogs_url,
    })),
    selectedMbid: pick.mbid || null, ariaLabel, targetLabel: 'Suggested match', mobile: 'stack',
    inputName: `${id}-pick`, id, linkTitle: 'Open release group page',
  });
  const save = ButtonComponent.renderButton({
    label: 'Save', variant: 'primary', disabled: !musicBrainzReleasePickSaves(pick),
    attributes: { 'data-musicbrainz-save-release': albumKey },
  });
  return `<div class="utility-detected-table" data-musicbrainz-release-pick="${escapeHtml(albumKey)}">${table}</div>
    ${pick.verifying ? '<p class="utility-detail-meta" role="status">Verifying with MusicBrainz…</p>' : ''}
    ${verified ? `<div class="musicbrainz-info__result">${buildMusicBrainzInfoVerifiedHtml(verified)}</div>` : ''}
    ${pick.error || refusal ? buildOnPageAlertHtml({ severity: 'error', title: 'MusicBrainz action failed', message: pick.error || refusal }) : ''}
    <div class="utility-detected-actions">${save}</div>`;
}

// An album the user unlinked from MusicBrainz (Edit Tags' Continue & Unlink, a cleared MBID): no match is picked
// for it automatically; one of the release groups suggested for it is picked here.
function buildMusicBrainzUnlinkedBodyHtml(unlinked) {
  const suggestions = Array.isArray(unlinked.suggestions) ? unlinked.suggestions : [];
  return `<p class="utility-detail-meta">You unlinked this album from MusicBrainz, so no match is picked for it automatically. ${suggestions.length ? MUSICBRAINZ_SUGGESTS_TEXT : 'No match is suggested yet.'}</p>
    ${buildMusicBrainzReleasePickHtml(unlinked.album_key, suggestions, {
    id: 'problematic-musicbrainz-unlinked-suggestions', ariaLabel: 'Suggested MusicBrainz matches', prefix: 'Suggested: ' })}`;
}

// An album the look-up left undecided: the releases it compared, read by the album's key when its details open and
// kept while they stay open. One is picked here.
function buildMusicBrainzReleaseCandidatesHtml({ album_key: albumKey }) {
  const read = state.utility.musicBrainzReleaseCandidates;
  const known = read?.albumKey === albumKey ? read : null;
  if (known?.failed) {
    return buildOnPageAlertHtml({ severity: 'error', title: 'Suggested releases unavailable',
      message: 'Unable to load the releases suggested for this album.' });
  }
  if (!known?.suggestions) return '<p class="utility-detail-meta" role="status">Loading suggested releases...</p>';
  const pick = buildMusicBrainzReleasePickHtml(albumKey, known.suggestions, {
    id: 'problematic-musicbrainz-release-candidates', ariaLabel: 'Suggested MusicBrainz releases', prefix: '',
  });
  return pick ? `<p class="utility-detail-meta">${MUSICBRAINZ_SUGGESTS_TEXT}</p>
    ${pick}` : '';
}

// One read per opened album; the newest opened album's answer is the one kept.
async function loadMusicBrainzReleaseCandidates(candidates) {
  const albumKey = candidates?.album_key;
  if (!albumKey || state.utility.musicBrainzReleaseCandidates?.albumKey === albumKey) return;
  const read = state.utility.musicBrainzReleaseCandidates = { albumKey, suggestions: null, failed: false };
  try {
    const response = await fetch(`/api/musicbrainz/albums/identity?album_key=${encodeURIComponent(albumKey)}`, { headers: { Accept: 'application/json' } });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok || !Array.isArray(payload?.suggestions)) throw new Error('Suggested releases unavailable.');
    read.suggestions = payload.suggestions;
    read.revision = payload.revision;
  } catch {
    read.failed = true;
  }
  if (state.utility.musicBrainzReleaseCandidates === read) renderProblematicFiles({ preserveProblematicTree: true });
}

// What the save compares the album with: read with the album's releases when its details opened, else now.
async function musicBrainzReleasePickRevision(albumKey) {
  const read = state.utility.musicBrainzReleaseCandidates;
  if (read?.albumKey === albumKey && read.revision) return read.revision;
  return (await readMusicBrainzInfoAnswer(await fetch(`/api/musicbrainz/albums/identity?album_key=${encodeURIComponent(albumKey)}`,
    { headers: { Accept: 'application/json' } }))).revision;
}

// A picked row asks what MusicBrainz Info asks of a pasted ID; an answer for a row no longer picked is dropped.
async function pickMusicBrainzSuggestedRelease(albumKey, mbid) {
  const pick = state.utility.musicBrainzReleasePick = {
    albumKey, mbid, revision: musicBrainzReleasePick(albumKey)?.revision, verifying: true, verified: null, busy: false, error: '' };
  renderProblematicFiles({ preserveProblematicTree: true });
  let answer;
  try {
    [answer, pick.revision] = await Promise.all([verifyMusicBrainzAlbumInfo(albumKey, mbid),
      pick.revision || musicBrainzReleasePickRevision(albumKey)]);
  } catch {
    answer = { status: 'unavailable' };
  }
  if (state.utility.musicBrainzReleasePick !== pick) return;
  pick.verifying = false;
  pick.verified = answer;
  renderProblematicFiles({ preserveProblematicTree: true });
}

// MusicBrainz Info's own save of the picked release; the list's next read says what became of the album.
async function saveMusicBrainzSuggestedRelease(albumKey) {
  const pick = musicBrainzReleasePick(albumKey);
  if (!musicBrainzReleasePickSaves(pick) || !canReviewMusicBrainzMatches()) return;
  pick.busy = true;
  renderProblematicFiles({ preserveProblematicTree: true });
  let status;
  try {
    status = await saveMusicBrainzAlbumInfo(albumKey, pick.revision, { reference: pick.mbid });
  } catch (error) {
    // Nothing was saved. The reason stands here without its pointer to the window, and the list and the album's
    // releases are read anew, so the details show what is stored now and a release is picked again.
    state.utility.musicBrainzReleasePick = { albumKey,
      error: String(error?.message || 'MusicBrainz action failed.').replace(/\s*Open MusicBrainz Info again\.$/, '') };
    await refreshAfterMusicBrainzReleasePick(albumKey);
    return;
  }
  state.utility.musicBrainzReleasePick = null;
  if (status === 'saved') {
    if (typeof showToast === 'function') showToast('MusicBrainz Info saved.', 'success', 2400);
    if (typeof refreshMusicBrainzLookupNotifications === 'function') void refreshMusicBrainzLookupNotifications({ force: true });
  }
  await refreshAfterMusicBrainzReleasePick(albumKey);
}

// The list says what became of the album. Its releases stay as read until the list has answered, so the entry,
// drawn meanwhile, asks for nothing; they are read anew only for an album the list still holds, or to say why
// nothing was saved.
async function refreshAfterMusicBrainzReleasePick(albumKey) {
  await loadProblematicFiles(true);
  state.utility.musicBrainzReleaseCandidates = null;
  const listed = (state.utility.problematicFiles || [])
    .some((item) => item?.musicbrainz_release_candidates?.album_key === albumKey);
  if (listed || state.utility.musicBrainzReleasePick?.error) renderProblematicFiles({ preserveProblematicTree: true });
}

function handleMusicBrainzReleasePickEvent(event) {
  const target = event.target;
  const table = event.type === 'change' && target?.matches?.('[data-musicbrainz-select-identity]')
    && target.closest?.('[data-musicbrainz-release-pick]');
  if (table) {
    void pickMusicBrainzSuggestedRelease(table.dataset.musicbrainzReleasePick, target.value);
    return true;
  }
  const save = event.type === 'click' && target?.closest?.('[data-musicbrainz-save-release]');
  if (!save) return false;
  event.preventDefault();
  void saveMusicBrainzSuggestedRelease(save.dataset.musicbrainzSaveRelease);
  return true;
}

// "MBID: Remote info update needed" names the field MusicBrainz lacks; a missing value is a problem label.
function buildMusicBrainzRemoteLengthsHtml(remote) {
  const words = MUSICBRAINZ_EDITION_WORDING.copiedColumns;
  const rows = Array.isArray(remote?.rows) ? remote.rows : [];
  const lengthLabel = seconds => (typeof seconds === 'number' && Number.isFinite(seconds) && seconds > 0
    ? `${Math.floor(Math.round(seconds) / 60)}:${String(Math.round(seconds) % 60).padStart(2, '0')}` : '—');
  const table = buildUtilityCompactTable({
    id: 'problematic-musicbrainz-remote-lengths', ariaLabel: 'Tracks without a length on MusicBrainz',
    columns: '56px minmax(0,1.2fr) minmax(0,1.2fr) 80px minmax(110px,0.8fr)',
    columnsConfig: musicBrainzLengthsColumns([{ key: 'track', label: 'Track' }, { key: 'here', label: 'Title here' },
      { key: 'remote', label: words.title }, { key: 'length', label: 'Length here' },
      { key: 'remoteLength', label: words.length }]),
    headers: 'visible', density: 'compact', overflow: 'local', ...MUSICBRAINZ_LENGTHS_PHONE, frame: 'outline',
    rows: rows.map((row) => {
      const number = row.track_number ?? '—';
      const here = row.title_here || '—';
      const remoteTitle = escapeHtml(row.title_musicbrainz || '—');
      const length = escapeHtml(lengthLabel(row.length_here));
      const remoteLength = buildAlertLabelHtml({ severity: 'info', message: 'No length' });
      return { key: `${row.disc_number}.${row.track_number}`, cells: {
        track: escapeHtml(number), here: escapeHtml(here), remote: remoteTitle, length, remoteLength,
        summary: buildMusicBrainzLengthsSummaryHtml(number, here, [['Length here', length], [words.length, remoteLength]],
          remoteTitle === escapeHtml(here) ? null : [words.title, remoteTitle]),
      } };
    }),
  });
  return `<p class="utility-detail-meta">MusicBrainz has no ${escapeHtml(remote.field || 'track length')} for ${escapeHtml(remote.missing)} of this release's ${escapeHtml(remote.total)} tracks. Missing on MusicBrainz: ${escapeHtml(remote.field || 'track length')}. Adding them on MusicBrainz clears this; the app's own MusicBrainz editor will offer it later.</p>
    <div class="utility-detected-table">${table}</div>`;
}

// "MBID: Remote info update needed": what MusicBrainz lacks for the album, sorted by kind, each kind under its own
// section heading (the server stores the reasons of one sentence as musicbrainz_remote_reasons, the lengths as
// their rows).
const MUSICBRAINZ_REMOTE_KINDS = { genre: 'Genre', credit: 'Artist credit', parts: 'Part numbers',
  lengths: 'Missing track lengths', copied: 'Repeated track lengths' };
const MUSICBRAINZ_REMOTE_REASON_TEXT = { genre: 'MusicBrainz has no genre for this album.',
  credit: 'MusicBrainz credits one artist twice on this release.',
  parts: 'MusicBrainz numbers the parts of this work in another style.' };
function buildMusicBrainzRemoteInfoHtml(album) {
  const reasons = Array.isArray(album?.musicbrainz_remote_reasons) ? album.musicbrainz_remote_reasons : [];
  const kinds = [
    ...Object.entries(MUSICBRAINZ_REMOTE_REASON_TEXT).map(([reason, text]) => [reason, reasons.includes(reason)
      ? `<p class="utility-detail-meta" data-musicbrainz-remote-${reason}>${escapeHtml(text)}</p>` : '']),
    ['lengths', album?.musicbrainz_remote_lengths ? buildMusicBrainzRemoteLengthsHtml(album.musicbrainz_remote_lengths) : ''],
    ['copied', album?.musicbrainz_copied_lengths ? buildMusicBrainzCopiedLengthsHtml(album.musicbrainz_copied_lengths) : ''],
  ];
  return kinds.filter(([, html]) => html)
    .map(([kind, html]) => `<div data-musicbrainz-remote-kind="${kind}">${buildUtilitySectionHeading(MUSICBRAINZ_REMOTE_KINDS[kind])}${html}</div>`)
    .join('');
}

function buildMusicBrainzAlbumLookupHtml(album) {
  // A release its look-up compared may be this album: then nothing says MusicBrainz lacks it.
  const text = [album.musicbrainz_release_candidates ? '' : 'Not on MusicBrainz.',
    album.musicbrainz_edition_missing?.source === 'discogs_edition' ? 'Discogs has it.' : ''].filter(Boolean).join(' ');
  return `${text ? `<p class="utility-detail-meta">${text}</p>` : ''}
    <div class="utility-detected-actions">${buildMusicBrainzLookupButtonHtml({
      subject: 'album', attributes: { 'data-musicbrainz-lookup-album': album.musicbrainz_album_key },
    })}</div>`;
}

// A Loose Tracks entry whose files name no artist shows the one its folder supposes, marked as supposed.
const PROBLEMATIC_SUPPOSED_ARTIST_MARK = ' (supposed)';
function problematicDetailArtist(album, showConverted) {
  const supposed = album?.loose_track_artist ? '' : String(album?.loose_track_supposed_artist || '').trim();
  return supposed ? `${supposed}${PROBLEMATIC_SUPPOSED_ARTIST_MARK}`
    : getProblematicAlbumDisplayValue(album, 'album_artist', showConverted) || 'Unknown Artist';
}

// A listed entry whose details the library no longer has: what the list still knows of it (its name, the folder
// of a Loose Tracks entry, the problems it was listed for) and that it is gone.
const PROBLEMATIC_ENTRY_GONE = { title: 'Entry no longer exists', message: 'Its files were deleted from disk.' };
function buildProblematicGoneDetail(item) {
  const title = String(item?.name || 'Unknown Album');
  const labels = (Array.isArray(item?.problem_reasons) ? item.problem_reasons : [])
    .map(reason => buildAlertLabelHtml({ severity: musicBrainzLabelSeverity(reason), message: reason })).join('');
  return `${buildUtilityAlbumDetailHeaderHtml({
    cover: buildUtilityAlbumArtbox(item, { label: `Album cover for ${title}` }),
    title, artist: item?.album_artist || 'Unknown Artist', year: item?.year || undefined,
    meta: buildProblematicFolderMeta('album', [item?.loose_track_folder_path], 'Path', 'Paths'), opens: false,
  })}
    ${labels ? `<div class="utility-album-problem-labels">${labels}</div>` : ''}
    <div class="utility-detail-alert">${buildOnPageAlertHtml({ severity: 'error', ...PROBLEMATIC_ENTRY_GONE })}</div>`;
}

function buildMusicBrainzAlbumProblemDetail(item) {
  const title = String(item.name || 'Unknown Album');
  const undecided = item.musicbrainz_artist_undecided;
  const links = buildDetailServiceLinksHtml(item);
  return `${buildUtilityAlbumDetailHeaderHtml({
    cover: buildUtilityAlbumArtbox(item, { label: `Album cover for ${title}`, interactive: true }),
    title, artist: item.album_artist || 'Unknown Artist', year: item.year,
    meta: undecided?.track_count ? `<div class="utility-detail-meta">Tracks: ${escapeHtml(undecided.track_count)}</div>` : '',
    actions: links ? `<div class="utility-detail-service-actions">${links}</div>` : '',
  })}
    <div class="utility-album-problem-labels">${buildMusicBrainzLabelRowHtml(item)}</div>
    <h4 class="utility-detail-section-title">Detected problems</h4>
    ${buildMusicBrainzAlbumSectionsHtml(item)}`;
}

// A split name's album the evidence could not decide (rows P1, P2): the favoured
// artist is proposed, and only Assign artist files the album.
const MUSICBRAINZ_ARTIST_UNDECIDED_LABEL = 'MBID: Artist undecided';

function canReviewMusicBrainzMatches() {
  return window.AlbumHavenCapabilities?.allows?.('library.metadata_matches.review') === true;
}

function getMusicBrainzArtistUndecidedSelection(item) {
  const chosen = item.musicbrainz_undecided_ui?.selectedMbid;
  return chosen || item.musicbrainz_artist_undecided.candidates.find((artist) => artist.favoured)?.artist_mbid || null;
}

function buildMusicBrainzArtistUndecidedBodyHtml(item) {
  const undecided = item.musicbrainz_artist_undecided;
  const ui = item.musicbrainz_undecided_ui || {};
  const selectedMbid = getMusicBrainzArtistUndecidedSelection(item);
  const rows = undecided.candidates.map((artist) => ({
    mbid: artist.artist_mbid,
    name: artist.canonical_name || 'Unknown artist',
    prefix: artist.favoured ? 'Suggested: ' : '',
    facts: artist.disambiguation || [artist.country, artist.artist_kind].filter(Boolean).join(' · '),
    evidence: [
      Number(artist.found) > 0 ? `${artist.found} of ${artist.sampled} sampled recordings` : 'No sampled recordings',
      artist.folder_album ? `same folder as ${artist.folder_album}` : '',
    ].filter(Boolean).join('; '),
    url: artist.musicbrainz_url, discogsUrl: artist.discogs_url,
  }));
  const table = buildMusicBrainzIdentityTableHtml({
    rows, selectedMbid, ariaLabel: 'MusicBrainz artist candidates', targetLabel: 'Candidate artist / MBID',
  });
  const assign = ButtonComponent.renderButton({
    label: 'Assign artist', variant: 'primary',
    disabled: !selectedMbid || ui.busy || !canReviewMusicBrainzMatches(),
    attributes: { 'data-musicbrainz-assign-album-artist': '1' },
  });
  return `<p class="utility-detail-meta">${undecided.candidates.length} artists have this name. Choose one:</p>
    <h4 class="utility-detail-section-title">Candidate artists</h4>
    <div class="utility-detected-table">${table}</div>
    ${ui.error ? buildOnPageAlertHtml({ severity: 'error', title: 'MusicBrainz action failed', message: ui.error }) : ''}
    <div class="utility-detected-actions">${assign}</div>`;
}

async function assignMusicBrainzAlbumArtist(item) {
  const artistMbid = getMusicBrainzArtistUndecidedSelection(item);
  const ui = item.musicbrainz_undecided_ui || (item.musicbrainz_undecided_ui = {});
  if (!artistMbid || ui.busy || !canReviewMusicBrainzMatches()) return;
  ui.busy = true;
  ui.error = '';
  renderProblematicFiles({ preserveProblematicTree: true });
  try {
    const response = await fetch('/api/musicbrainz/albums/artist', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify({ album_key: item.musicbrainz_artist_undecided.album_key, artist_mbid: artistMbid }),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(payload?.detail || 'MusicBrainz action failed.');
    if (typeof showToast === 'function') showToast('Artist assigned.', 'info', 2600);
    await loadProblematicFiles(true);
    void refreshGalleryArtistMusicBrainzStatus({ force: true });
  } catch (error) {
    ui.error = error?.message || 'MusicBrainz action failed.';
  } finally {
    ui.busy = false;
    renderProblematicFiles({ preserveProblematicTree: true });
  }
}

function handleMusicBrainzArtistUndecidedEvent(event) {
  const choosing = event.type === 'change' && event.target?.matches?.('[data-musicbrainz-select-identity]');
  const assigning = event.type === 'click' && event.target?.closest?.('[data-musicbrainz-assign-album-artist]');
  // Utility clicks and keystrokes all pass here: only this entry's own look up the selection.
  if (!choosing && !assigning) return false;
  const item = getSelectedProblematicAlbum();
  if (!item?.musicbrainz_artist_undecided) return false;
  if (choosing) {
    const ui = item.musicbrainz_undecided_ui || (item.musicbrainz_undecided_ui = {});
    ui.selectedMbid = event.target.value;
    renderProblematicFiles({ preserveProblematicTree: true });
    return true;
  }
  event.preventDefault();
  void assignMusicBrainzAlbumArtist(item);
  return true;
}

async function loadMusicBrainzArtistProblemDetail(item, { force = false, render = true } = {}) {
  if (!isMusicBrainzArtistProblem(item)) return null;
  if (!force && (item.musicbrainz_detail || item.musicbrainz_detail_loading)) return item.musicbrainz_detail || null;
  item.musicbrainz_detail_loading = true;
  item.musicbrainz_detail_failed = false;
  try {
    const response = await fetch(`/api/musicbrainz/artists/${encodeURIComponent(item.local_artist_id)}`, { headers: { Accept: 'application/json' } });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok || !payload?.artist) throw new Error(payload?.detail || 'Artist details unavailable.');
    const detail = payload.artist;
    const view = getMusicBrainzArtistProblemView(detail);
    const identities = getMusicBrainzArtistProblemIdentityRows(detail);
    item.musicbrainz_detail = detail;
    item.musicbrainz_ui = {
      selectedMbid: view === 'conflict'
        ? (identities.find((row) => row.role === 'suggested')?.artist_mbid || detail.artist_mbid || null)
        : (identities.length === 1 ? identities[0].artist_mbid : null),
      manualValue: '',
    };
  } catch {
    item.musicbrainz_detail_failed = true;
  } finally {
    item.musicbrainz_detail_loading = false;
  }
  if (render) renderProblematicFiles({ preserveProblematicTree: true });
  return item.musicbrainz_detail || null;
}

function getSelectedMusicBrainzArtistProblem() {
  const item = getSelectedProblematicAlbum();
  return isMusicBrainzArtistProblem(item) ? item : null;
}

async function postMusicBrainzArtistAction(item, path, body, method = 'POST') {
  const response = await fetch(`/api/musicbrainz/artists/${encodeURIComponent(item.local_artist_id)}/${path}`, {
    method,
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify(body),
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(response.status === 404 ? 'No MusicBrainz artist has that MBID.' : (payload?.detail || 'MusicBrainz is unavailable. Try again shortly.'));
  }
  return payload;
}

async function runMusicBrainzArtistMutation(item, perform, successMessage, { refreshSurvivingDetail = false } = {}) {
  const ui = item.musicbrainz_ui || (item.musicbrainz_ui = {});
  if (ui.busy) return;
  ui.busy = true;
  ui.error = '';
  renderProblematicFiles({ preserveProblematicTree: true });
  try {
    const result = await perform();
    if (typeof showToast === 'function') showToast(successMessage, 'info', 2600);
    if (result?.enqueued === true) {
      const occurrenceId = (problem) => String(problem?.musicbrainz_occurrence_id
        ?? problem?.occurrence_id ?? problem?.problem_occurrence_id
        ?? problem?.musicbrainz_detail?.problem_occurrence_id ?? '');
      const previousOccurrenceId = occurrenceId(item);
      const previousLastAttemptAt = String(item.musicbrainz_detail?.last_attempt_at || '');
      for (let attempt = 0; attempt < MUSICBRAINZ_RETRY_POLL_LIMIT; attempt += 1) {
        if (attempt > 0) await waitForBrowserTimeout(MUSICBRAINZ_RETRY_POLL_DELAY_MS);
        try {
          const response = await fetch(`/api/musicbrainz/artists/${encodeURIComponent(item.local_artist_id)}`, { headers: { Accept: 'application/json' } });
          const payload = await response.json().catch(() => ({}));
          if (response.status === 404) break;
          if (!response.ok || !payload?.artist) continue;
          const currentLastAttemptAt = String(payload.artist.last_attempt_at || '');
          if (occurrenceId(payload.artist) !== previousOccurrenceId
              || (currentLastAttemptAt && currentLastAttemptAt !== previousLastAttemptAt)) break;
        } catch {
          // The bounded poll can recover from a transient status request failure.
        }
      }
      const refreshedProblems = await loadProblematicFiles(true, { preserveSelectedDetail: true });
      const refreshedItem = Array.isArray(refreshedProblems)
        ? refreshedProblems.find((problem) => problem.key === item.key) : null;
      if (refreshedItem && refreshSurvivingDetail) {
        await loadMusicBrainzArtistProblemDetail(refreshedItem, { force: true, render: false });
      }
    } else {
      await loadProblematicFiles(true);
    }
    void refreshGalleryArtistMusicBrainzStatus({ force: true });
  } catch (error) {
    ui.error = error?.message || 'MusicBrainz action failed.';
  } finally {
    ui.busy = false;
    renderProblematicFiles({ preserveProblematicTree: true });
  }
}

function scheduleMusicBrainzManualValidation(item) {
  const ui = item.musicbrainz_ui || (item.musicbrainz_ui = {});
  clearTimeout(ui.validationTimer);
  ui.validated = null;
  ui.validationError = '';
  const mbid = readMusicBrainzArtistMbid(ui.manualValue);
  ui.validating = Boolean(mbid);
  if (!mbid) return;
  const requestedValue = ui.manualValue;
  ui.validationTimer = setTimeout(async () => {
    try {
      const payload = await postMusicBrainzArtistAction(item, 'validate', { artist_reference: requestedValue });
      if (ui.manualValue === requestedValue) ui.validated = payload.candidate || null;
    } catch (error) {
      if (ui.manualValue === requestedValue) ui.validationError = error?.message || 'Unable to verify that artist.';
    } finally {
      if (ui.manualValue === requestedValue) {
        ui.validating = false;
        syncMusicBrainzManualStatus(ui);
      }
    }
  }, MUSICBRAINZ_MANUAL_VALIDATION_DELAY_MS);
  syncMusicBrainzManualStatus(ui);
}

// Updates only the helper and Assign button so the field keeps focus and caret.
function syncMusicBrainzManualStatus(ui) {
  const helper = document.querySelector('.musicbrainz-manual-helper');
  if (helper) {
    helper.textContent = ui.validating ? 'Verifying with MusicBrainz…'
      : ui.validationError ? ui.validationError
        : ui.validated ? `Verified: ${ui.validated.canonical_name || ui.validated.artist_mbid}`
          : 'Paste the selected artist page URL or MBID to verify it before assignment.';
    helper.classList.toggle('is-error', Boolean(ui.validationError));
  }
  const assign = document.querySelector('[data-musicbrainz-assign]');
  if (assign) ButtonComponent.setDisabled(assign, !ui.validated || Boolean(ui.busy));
}

// An album's MusicBrainz or Discogs changes that wait for approval in Settings > Edits Queue.
function problematicPendingCorrectionRows(album) {
  const rows = album?.musicbrainz_correction?.corrections;
  return Array.isArray(rows) ? rows.filter((row) => row.mode === 'review' && row.state === 'pending') : [];
}

// An album's changes the user undid, also those no longer listed in the Edits Queue. A CUE sheet's is redone only
// where files may be written.
function problematicUndoneCorrectionRows(album) {
  const rows = album?.musicbrainz_correction?.corrections;
  const writes = window.AlbumHavenCapabilities?.allows?.('library.files.edit_tags') === true;
  return Array.isArray(rows) ? rows.filter((row) => row.state === 'undone' && (writes || row.kind !== 'one_file_cue')) : [];
}

// Waiting changes offer the queue at their row and Approve, undone ones Redo, through Edits Queue's own routes.
function buildProblematicCorrectionActionsHtml(album) {
  if (!canReviewMusicBrainzCorrections()) return '';
  const waiting = problematicPendingCorrectionRows(album).length > 0;
  const buttons = [
    waiting && { label: 'Go to Edits Queue', variant: 'secondary', attributes: { 'data-problematic-edits-queue-open': '1' } },
    problematicUndoneCorrectionRows(album).length > 0
      && { label: 'Redo', variant: waiting ? 'secondary' : 'primary', attributes: { 'data-problematic-edits-queue-redo': '1' } },
    waiting && { label: 'Approve', variant: 'primary', attributes: { 'data-problematic-edits-queue-approve': '1' } },
  ].filter(Boolean);
  return buttons.length ? `<div class="utility-detected-actions">${buttons.map(ButtonComponent.renderButton).join('')}</div>` : '';
}

function selectedProblematicItem() {
  const key = String(state.utility.selectedProblematicKey || '');
  return [...(state.utility.problematicFiles || []), ...(state.utility.problematicArtistItems || []),
    ...(state.utility.problematicServerSearchItems || []), ...musicBrainzCorrectionListItems()]
    .find((item) => String(item?.key || '') === key) || null;
}

// The queue's row key: the album's key and the change's own five fields.
function problematicCorrectionRowKey(album, row) {
  return Object.fromEntries(EDITS_QUEUE_ROW_KEYS.map((key) => [key, key === 'album_key' ? album.musicbrainz_correction.album_key : row[key]]));
}

// The album as stored now. Once it needs no correction it loses the label, and with no other problem leaves the list.
async function reloadProblematicCorrectionAlbum(album) {
  if (isMusicBrainzCorrectionProblem(album)) {
    await loadMusicBrainzCorrectionDetail(album, { changed: true });
    const rows = album.musicbrainz_correction.corrections;
    if (rows && !rows.some((row) => row.mode === 'review' || row.state === 'undone')) removeMusicBrainzCorrectionListItem(album.musicbrainz_correction.album_key);
  } else {
    const named = album.musicbrainz_correction;
    const loaded = await loadProblematicAlbumDetail(album.key, true);
    // The detail names the correction anew while one is needed; else the row still holds the one from before.
    if (loaded && loaded.musicbrainz_correction === named) {
      const { musicbrainz_correction: _settled, ...rest } = loaded;
      const settled = { ...rest, problem_reasons: (loaded.problem_reasons || []).filter((reason) => loaded.musicbrainz_unlinked || loaded.musicbrainz_release_candidates
        || reason !== MUSICBRAINZ_DATA_CORRECTION_LABEL) };
      ['problematicFiles', 'problematicServerSearchItems'].forEach((owner) => {
        state.utility[owner] = (state.utility[owner] || []).flatMap((item) => (item?.key !== album.key ? [item]
          : settled.problem_reasons.length ? [settled] : []));
      });
      // Its row among the albums listed only for a correction, hidden while its own row named one, would come back.
      if (named) removeMusicBrainzCorrectionListItem(named.album_key);
    }
  }
  renderProblematicFiles();
}

const PROBLEMATIC_CORRECTION_ACTIONS = {
  approve: { section: 'review', rows: problematicPendingCorrectionRows, done: 'approved' },
  redo: { section: 'applied', rows: problematicUndoneCorrectionRows, done: 'redone' },
};

async function decideProblematicCorrection(album, action) {
  const { section, rows: chosen, done } = PROBLEMATIC_CORRECTION_ACTIONS[action];
  const failed = `The changes could not be ${done}.`;
  const rows = chosen(album).map((row) => problematicCorrectionRowKey(album, row));
  if (!rows.length || album.musicbrainz_correction_deciding) return;
  album.musicbrainz_correction_deciding = true;
  let decided = 0;
  try {
    for (let start = 0; start < rows.length; start += EDITS_QUEUE_PICK_LIMIT) {
      const response = await fetch(`/api/musicbrainz/corrections/rows/${action}`, { method: 'POST',
        headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
        body: JSON.stringify({ section, rows: rows.slice(start, start + EDITS_QUEUE_PICK_LIMIT) }) });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(payload?.detail || failed);
      decided += Number(payload?.decided || 0);
    }
    if (action === 'redo' && !decided) showToast(EDITS_QUEUE_NOT_SUGGESTED, 'info', 3200);
    else showToast(`${decided} change${decided === 1 ? '' : 's'} ${done}.`, 'success', 2200);
  } catch (error) {
    showToast(error?.message || failed, 'error', 3200);
    // Turns already sent are saved: show what is stored.
    if (!decided) return;
  } finally {
    album.musicbrainz_correction_deciding = false;
  }
  await reloadProblematicCorrectionAlbum(album);
}

function handleMusicBrainzArtistProblemEvent(event) {
  const target = event.target;
  const queueAction = event.type === 'click'
    && ['approve', 'redo', 'open'].find((action) => target?.closest?.(`[data-problematic-edits-queue-${action}]`));
  const queued = queueAction && selectedProblematicItem();
  if (queued) {
    event.preventDefault();
    const [first] = problematicPendingCorrectionRows(queued);
    if (queueAction !== 'open') void decideProblematicCorrection(queued, queueAction);
    else if (first) openEditsQueueRow({ ...problematicCorrectionRowKey(queued, first), kind: first.kind });
    return true;
  }
  const externalLink = target?.closest?.('[data-open-musicbrainz-url]');
  if (event.type === 'click' && externalLink) {
    event.preventDefault();
    const url = externalLink.dataset.openMusicbrainzUrl;
    if (url && /^https:\/\/musicbrainz\.org\//.test(url)) window.open(url, '_blank', 'noopener,noreferrer');
    return true;
  }
  if (handleMusicBrainzReleasePickEvent(event)) return true;
  if (handleMusicBrainzArtistUndecidedEvent(event)) return true;
  const item = getSelectedMusicBrainzArtistProblem();
  if (!item) return false;
  const ui = item.musicbrainz_ui || (item.musicbrainz_ui = {});
  if (event.type === 'input' && target?.matches?.('[data-musicbrainz-manual-artist]')) {
    ui.manualValue = target.value;
    scheduleMusicBrainzManualValidation(item);
    const mbid = readMusicBrainzArtistMbid(ui.manualValue);
    const row = target.closest('.musicbrainz-manual-field-row');
    const link = row?.querySelector('[data-open-musicbrainz-url]');
    if (link) {
      ButtonComponent.setDisabled(link, !mbid);
      link.dataset.openMusicbrainzUrl = mbid ? `https://musicbrainz.org/artist/${mbid}` : '';
      link.title = mbid ? 'Open artist page' : 'Enter a valid artist URL or MBID first';
    }
    return true;
  }
  if (event.type === 'change' && target?.matches?.('[data-musicbrainz-select-identity]')) {
    ui.selectedMbid = target.value;
    renderProblematicFiles({ preserveProblematicTree: true });
    return true;
  }
  if (event.type !== 'click') return false;
  const detail = item.musicbrainz_detail || {};
  if (target?.closest?.('[data-musicbrainz-retry]')) {
    event.preventDefault();
    void runMusicBrainzArtistMutation(
      item,
      () => postMusicBrainzArtistAction(item, 'retry', {}),
      'MusicBrainz retry queued.',
      { refreshSurvivingDetail: true },
    );
    return true;
  }
  if (target?.closest?.('[data-musicbrainz-lookup]')) {
    event.preventDefault();
    void requestMusicBrainzLookup({ targetKind: 'artist', localArtistId: item.local_artist_id });
    return true;
  }
  if (target?.closest?.('[data-musicbrainz-keep-current]')) {
    event.preventDefault();
    void runMusicBrainzArtistMutation(item, () => postMusicBrainzArtistAction(item, 'match', {
      artist_mbid: detail.artist_mbid,
      evidence_summary: 'Owner kept the currently assigned MusicBrainz artist.',
    }, 'PUT'), 'Current MBID kept.');
    return true;
  }
  if (target?.closest?.('[data-musicbrainz-assign]')) {
    event.preventDefault();
    const mbid = getMusicBrainzArtistProblemView(detail) === 'not-found' ? ui.validated?.artist_mbid : ui.selectedMbid;
    if (!mbid) return true;
    void runMusicBrainzArtistMutation(item, () => postMusicBrainzArtistAction(item, 'match', {
      artist_mbid: mbid,
      evidence_summary: getMusicBrainzArtistProblemView(detail) === 'not-found'
        ? 'Owner assigned a verified MusicBrainz artist manually.'
        : 'Owner selected this MusicBrainz artist in Problematic Files.',
    }, 'PUT'), 'MBID assigned.');
    return true;
  }
  return false;
}

function getIgnorableProblemRows(album) {
  const albumRows = Array.isArray(album?.album_problem_rows) ? album.album_problem_rows : [];
  const trackRows = (Array.isArray(album?.track_problem_rows) ? album.track_problem_rows : [])
    .flatMap((row) => Array.isArray(row.ignorable_reasons) ? row.ignorable_reasons : [])
    .filter((item) => String(item.row_key || ''));
  return [...albumRows.filter((item) => String(item?.row_key || '')), ...trackRows];
}

function selectProblemExclusion(rowKey, { toggle = true } = {}) {
  const normalizedKey = String(rowKey || '');
  const alreadySelected = Boolean(
    normalizedKey && state.utility.problemExclusionSelections?.[normalizedKey],
  );
  const selections = { ...(state.utility.problemExclusionSelections || {}) };
  if (normalizedKey && (!toggle || !alreadySelected)) selections[normalizedKey] = true;
  else delete selections[normalizedKey];
  state.utility.problemExclusionSelections = selections;
}

function extendProblemExclusionRange(reason, startIndex, endIndex, selected = true) {
  const album = getSelectedProblematicAlbum();
  const rows = Array.isArray(album?.track_problem_rows) ? album.track_problem_rows : [];
  const normalizedReason = String(reason || '');
  const from = Math.min(Number(startIndex), Number(endIndex));
  const to = Math.max(Number(startIndex), Number(endIndex));
  if (!Number.isInteger(from) || !Number.isInteger(to) || from < 0 || to >= rows.length) return false;
  const keys = [];
  for (let index = from; index <= to; index += 1) {
    const match = (Array.isArray(rows[index]?.ignorable_reasons) ? rows[index].ignorable_reasons : [])
      .find((item) => normalizeProblemFilterReason(item?.reason) === normalizeProblemFilterReason(normalizedReason) && String(item?.row_key || ''));
    if (match) keys.push(String(match.row_key));
  }
  if (!keys.length) return false;
  const selections = { ...(state.utility.problemExclusionSelections || {}) };
  keys.forEach(key => {
    if (selected) selections[key] = true;
    else delete selections[key];
  });
  state.utility.problemExclusionSelections = selections;
  return true;
}

function getRepairRowKeysFromButton(button) {
  const rowKey = button?.getAttribute('data-repair-row-key') || '';
  const rowKeysPayload = button?.getAttribute('data-repair-row-keys') || '';
  let rowKeys = rowKey ? [rowKey] : [];
  if (rowKeysPayload) {
    try {
      const parsed = JSON.parse(rowKeysPayload);
      rowKeys = Array.isArray(parsed) ? parsed.map((value) => String(value || '')).filter(Boolean) : rowKeys;
    } catch (error) {
      console.warn('[AlbumHaven][Utilities] Could not parse problem action row keys.', error);
    }
  }
  return rowKeys;
}

function applyNotProblemChoice(button, choice) {
  const rowKeys = getRepairRowKeysFromButton(button);
  if (!rowKeys.length) return false;
  rowKeys.forEach((key) => {
    state.utility.repairSelections[key] = choice;
  });
  return true;
}

function applyRepairChoice(button, choice) {
  const rowKeys = getRepairRowKeysFromButton(button);
  if (!rowKeys.length) return false;
  const changed = rowKeys.some((key) => state.utility.repairSelections[key] !== choice);
  if (!changed) return false;
  rowKeys.forEach((key) => {
    state.utility.repairSelections[key] = choice;
  });
  return true;
}

function initializeRepairSelections(album) {
  const rows = Array.isArray(album?.repair_preview_rows) ? album.repair_preview_rows : [];
  const ignorableRows = getIgnorableProblemRows(album);
  const nextSelections = {};
  rows.forEach((row) => {
    const rowKey = String(row.row_key || '');
    if (!rowKey) return;
    nextSelections[rowKey] = state.utility.repairSelections[rowKey] || 'repair';
  });
  state.utility.repairSelections = nextSelections;
  const validExclusionKeys = new Set(ignorableRows.map((row) => String(row?.row_key || '')).filter(Boolean));
  state.utility.problemExclusionSelections = Object.fromEntries(
    Object.entries(state.utility.problemExclusionSelections || {})
      .filter(([rowKey, selected]) => selected && validExclusionKeys.has(rowKey)),
  );
}

function getSelectedRepairRowKeys() {
  return Object.entries(state.utility.repairSelections)
    .filter(([, value]) => value === 'repair')
    .map(([key]) => key);
}

function getIgnoredRepairRowKeys() {
  return Object.entries(state.utility.problemExclusionSelections || {})
    .filter(([, selected]) => Boolean(selected))
    .map(([key]) => key);
}

function getSelectedRepairFileCount() {
  return new Set(getSelectedRepairRowKeys().map((value) => String(value).split('::')[0]).filter(Boolean)).size;
}

function getSelectedSeparateReleaseKeys() {
  return Object.entries(state.utility.separateReleaseSelections || {})
    .filter(([, selected]) => Boolean(selected))
    .map(([key]) => key);
}

function openRuleRevertConfirm(rule) {
  state.utility.pendingRuleRevert = rule;
  state.utility.pendingRepairAction = 'revert-rule';
  openRepairConfirmModal();
}
function getVisibleProblemSuggestions(album = getSelectedProblematicAlbum()) {
  const albumKey = String(album?.key || '');
  if (state.utility.proposalAlbumKey && state.utility.proposalAlbumKey !== albumKey) state.utility.proposalSelections = {};
  state.utility.proposalAlbumKey = albumKey;
  const query = String(state.utility.searchQuery || '').trim().toLocaleLowerCase();
  return (Array.isArray(album?.suggested_edits) ? album.suggested_edits : []).filter(proposal => {
    if (!proposal?.id || proposal.eligible === false) return false;
    if (!query) return true;
    const track = (album.tracks || []).find(item => item.path === proposal.path) || {};
    return [album.name, album.album_artist, track.title, track.artist, proposal.original, proposal.corrected, proposal.path]
      .some(value => String(value || '').toLocaleLowerCase().includes(query));
  });
}

function getApplicableProblemSuggestions() {
  const visible = getVisibleProblemSuggestions();
  const selections = state.utility.proposalSelections || {};
  return visible.filter(proposal => selections[proposal.id]);
}

function toggleProblemSuggestion(id, { selected } = {}) {
  const proposal = getVisibleProblemSuggestions().find(item => item.id === id);
  if (!proposal) return false;
  const selections = { ...(state.utility.proposalSelections || {}) };
  const enabled = selected === undefined ? !selections[id] : Boolean(selected);
  if (enabled) selections[id] = true;
  else delete selections[id];
  state.utility.proposalSelections = selections;
  return true;
}

function getDraggableProblemSuggestions() {
  const proposals = new Map(getVisibleProblemSuggestions().map(item => [item.id, item]));
  return Array.from(document.querySelectorAll('[data-problem-suggestion-id]'))
    .filter(button => !button.disabled)
    .map(button => proposals.get(button.getAttribute('data-problem-suggestion-id')))
    .filter(Boolean);
}

// options.original: the value only as the file holds it (the tag display toggle's original mode).
function formatProblemSuggestionLabel(proposal, { original: originalOnly = false } = {}) {
  const label = { album: 'Album', album_artist: 'Album artist', artist: 'Artist', title: 'Title', year: 'Year', track_number: 'Track', disc_number: 'Disc', album_disc_marker: 'Album / disc', album_edition: 'Album / edition' }[proposal.field] || proposal.field;
  const original = proposal.original === null || proposal.original === undefined || proposal.original === '' ? 'missing' : String(proposal.original);
  return originalOnly ? `${label}: ${original}` : `${label}: ${original} → ${String(proposal.corrected ?? '')}`;
}

function syncProblemSuggestionSelection() {
  document.querySelectorAll?.('[data-problem-suggestion-id]').forEach(button => {
    button.setAttribute('aria-pressed', state.utility.proposalSelections?.[button.getAttribute('data-problem-suggestion-id')] ? 'true' : 'false');
  });
  const apply = document.querySelector?.('[data-apply-problem-suggestions]');
  if (apply) {
    const label = apply.querySelector?.('.ui-button__content') || apply;
    label.textContent = 'Apply';
    ButtonComponent.setDisabled(apply, !getSelectedProblematicAlbum()?.allowed_actions?.['library.files.edit_tags'] || !getApplicableProblemSuggestions().length || Boolean(state.utility.proposalApplyBusy));
  }
}
function syncProblemExclusionSelection() {
  document.querySelectorAll?.('[data-problem-exclusion-row-key]').forEach(button => {
    button.setAttribute('aria-pressed', state.utility.problemExclusionSelections?.[button.getAttribute('data-problem-exclusion-row-key')] ? 'true' : 'false');
  });
  document.querySelectorAll?.('[data-album-problem-type]').forEach(button => {
    const keys = getIgnorableProblemRows(getSelectedProblematicAlbum()).filter(item => normalizeProblemFilterReason(item.reason) === button.getAttribute('data-album-problem-type')).map(item => item.row_key);
    button.setAttribute('aria-pressed', keys.length && keys.every(key => state.utility.problemExclusionSelections?.[key]) ? 'true' : 'false');
  });
  const action = document.querySelector?.('[data-open-exclusion-confirm]');
  if (action) ButtonComponent.setDisabled(action, !getIgnoredRepairRowKeys().length || !getSelectedProblematicAlbum()?.allowed_actions?.['library.rules.manage']);
}

// Every text of the look-up by sound, for the Edits Queue and MusicBrainz Info.
function soundLookupText(kind, { agreeing = 0, songs = 0 } = {}) {
  return { sound_release: 'Release found by sound', suggested: `Found by sound: ${agreeing} of ${songs} ${songs === 1 ? 'song is' : 'songs are'} on this release`,
    loose_track: 'Found by sound', not_found: 'Not found by sound', several_releases: 'Several different songs found by sound' }[kind] || '';
}
