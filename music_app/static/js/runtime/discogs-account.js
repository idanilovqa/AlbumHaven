// A user's own Discogs connection: the section in Settings > Integrations, the return from discogs.com, and the
// refresh that keeps the Physical Collection page in step. Each member connects only their own account.

function discogsAccountLink(username, list, text) {
  return `<a class="discogs-account-link" href="https://www.discogs.com/user/${encodeURIComponent(username)}/${list}" target="_blank" rel="noopener noreferrer">${escapeHtml(text)}</a>`;
}

function buildDiscogsIntegrationDetail(item) {
  const button = options => window.ButtonComponent.renderButton(options);
  const connected = item.connected === true;
  const waits = item.state === 'confirm_account';
  const lines = [];
  if (waits) {
    lines.push(`<p data-discogs-confirm-text>This is a different Discogs account than before. Copy the records kept here (${escapeHtml(String(item.copies))} in the collection, ${escapeHtml(String(item.wants))} wanted) to ${escapeHtml(item.username)}?</p>`);
  } else if (connected) {
    lines.push(`<p data-discogs-collection>${discogsAccountLink(item.username, 'collection', `Collection: ${item.copies}`)}</p>`,
      `<p data-discogs-wants>${discogsAccountLink(item.username, 'wants', `Want list: ${item.wants}`)}</p>`,
      `<p data-discogs-pending>Waiting to be sent: ${escapeHtml(String(item.pending))}</p>`,
      `<p data-discogs-last-sync>Last sync: ${item.last_sync_at ? escapeHtml(new Date(item.last_sync_at).toLocaleString()) : 'not yet'}</p>`);
    if (item.last_error === 'many_removed') lines.push('<p data-discogs-warning>Many records are no longer on Discogs. They were kept here; remove them here if that is right.</p>');
    if (item.last_error === 'unreachable') lines.push('<p data-discogs-warning>Discogs could not be reached. Your changes are kept and sent later.</p>');
    if (item.last_error === 'refused') lines.push('<p data-discogs-warning>Discogs did not accept one change. The record is unchanged there.</p>');
  } else if (item.state === 'revoked') {
    lines.push('<p data-discogs-warning>Access was withdrawn on Discogs. Your lists are kept here. Connect again to keep them in step.</p>');
  }
  const actions = waits
    ? `${button({ label: `Copy to ${item.username}`, variant: 'primary', attributes: { 'data-discogs-account-action': 'confirm' } })}${button({ label: 'Disconnect', attributes: { 'data-discogs-account-action': 'disconnect' } })}`
    : `${button({ label: 'Connect Discogs', disabled: connected || !item.api_configured, attributes: { 'data-discogs-account-action': 'connect' } })}
      ${button({ label: 'Disconnect', disabled: !connected, attributes: { 'data-discogs-account-action': 'disconnect' } })}
      ${connected ? button({ label: 'Sync now', attributes: { 'data-discogs-account-action': 'sync' } }) : ''}`;
  return `<div class="utility-rule-detail"><section class="library-settings-section">${buildUtilitySectionHeading('Discogs')}
    <p class="settings-lastfm-identity">${escapeHtml(connected ? item.username : 'Discogs')}
      ${connected && !waits ? '<span class="settings-connected-status"><span aria-hidden="true">&#10003;</span><span>Connected</span></span>' : ''}</p>
    ${lines.length ? `<div class="lastfm-scrobble-status" aria-label="Discogs status">${lines.join('')}</div>` : ''}
    <div class="settings-integration-actions">${actions}</div>
    ${item.api_configured ? '' : '<p class="utility-rule-album-meta">Discogs connection is unavailable on this server.</p>'}
    <p class="utility-rule-album-meta">Your collection and want list are kept the same here and on Discogs. Connect opens discogs.com, where you approve it. This application uses Discogs' API but is not affiliated with, sponsored or endorsed by Discogs.</p>
    </section></div>`;
}

async function runDiscogsAccountAction(action, control) {
  if (action === 'disconnect' && !await showAppConfirmDialog({
    title: 'Disconnect Discogs', message: 'Your collection and want list stay here and on Discogs. They are no longer kept in step.', acceptLabel: 'Disconnect', cancelLabel: 'Cancel',
  })) return;
  control.disabled = true;
  try {
    const payload = await physicalCollectionFetch(`/api/discogs-account/${action}`, { method: 'POST' });
    if (action === 'connect') {
      // Approval happens on discogs.com, which sends the browser back here.
      window.location.assign(payload.authorize_url);
      return;
    }
    if (action === 'sync') showToast(payload.connected ? 'Discogs is in step' : 'Discogs is not connected', payload.connected ? 'success' : 'error', 2600);
  } catch (error) {
    showToast(error.code === 'not_configured' ? 'Discogs connection is unavailable on this server' : "Discogs couldn't be reached. Try again.", 'error', 3600);
  }
  control.disabled = false;
  if (typeof loadUtilityIntegrations === 'function') await loadUtilityIntegrations(true);
}

function handleDiscogsAccountClick(event) {
  const control = event.target.closest?.('[data-discogs-account-action]');
  if (!control || control.disabled) return;
  event.preventDefault();
  runDiscogsAccountAction(control.getAttribute('data-discogs-account-action'), control);
}

// After the user comes back from discogs.com: say what happened once, and keep the address clean.
function announceDiscogsReturn() {
  const address = new URL(window.location.href);
  const result = address.searchParams.get('discogs');
  if (!result) return;
  address.searchParams.delete('discogs');
  window.history.replaceState(window.history.state, '', address);
  const text = {
    connected: ['Discogs connected. Your lists are being brought together.', 'success'],
    confirm: ['A different Discogs account. Open Settings, Integrations, Discogs to continue.', 'info'],
    declined: ['Discogs was not connected', 'info'],
  }[result] || ["Discogs couldn't be connected. Try again.", 'error'];
  showToast(text[0], text[1], 4200);
}

// Brings the open Physical Collection page up to date with Discogs; a connected user's page reloads only on a change.
async function refreshDiscogsCollection() {
  if (refreshDiscogsCollection.running) return;
  refreshDiscogsCollection.running = true;
  try {
    const payload = await physicalCollectionFetch('/api/discogs-account/sync', { method: 'POST' });
    if (payload.changed && typeof physicalCollectionChanged === 'function') physicalCollectionChanged();
  } catch (_error) {
    // The page keeps showing the app's own saved lists.
  } finally {
    refreshDiscogsCollection.running = false;
  }
}

document.addEventListener('click', handleDiscogsAccountClick);
announceDiscogsReturn();
