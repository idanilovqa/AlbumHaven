/* Settings, New releases: every site the daily refresh knows, and why one cannot be read. */
const releaseSitesState = { sites: null, status: 'idle', view: 'news', request: 0 };
const RELEASE_SITE_VIEWS = Object.freeze([['news', 'News and reviews'], ['shop', 'Shops']]);

function buildReleaseSiteHtml(site) {
  const unreadable = site.status === 'unreadable';
  const checked = site.status === 'ok' ? `Read ${new Date(site.checked_at).toLocaleDateString(undefined, { day: 'numeric', month: 'long' })}` : 'Not read yet';
  const badge = unreadable ? buildStatusBadgeHtml({ label: "Can't be read", variant: 'warning' }) : '';
  return `<li class="release-site${unreadable ? ' is-unreadable' : ''}" data-release-site="${escapeHtml(site.name)}">`
    + `<a href="${escapeHtml(site.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(site.name)}</a>`
    + `<span class="release-site__note">${escapeHtml(unreadable ? site.reason : checked)}</span>${badge}</li>`;
}

function buildReleaseSitesHtml() {
  const { sites, status, view } = releaseSitesState;
  if (!sites) return buildHomeStatusHtml(status === 'failed' ? 'failed' : 'loading', '');
  const shown = sites.filter(site => site.kind === view);
  const section = (title, rows) => (rows.length
    ? `${buildUtilitySectionHeading(`${title} (${rows.length})`)}<ul class="release-sites">${rows.map(buildReleaseSiteHtml).join('')}</ul>` : '');
  return section('Read every day', shown.filter(site => site.status !== 'unreadable'))
    + section("Can't be read", shown.filter(site => site.status === 'unreadable'));
}

function renderUtilityReleaseSites() {
  const els = getUtilityModalElements();
  if (!els.overlay || !els.list || !els.detail || state.utility.activeTab !== 'release-sites') return;
  if (els.sidebarLabel) els.sidebarLabel.textContent = 'New releases';
  if (els.count) els.count.textContent = String(releaseSitesState.sites?.length || '');
  if (els.problemFilterButton) {
    els.problemFilterButton.disabled = true;
    els.problemFilterButton.hidden = true;
  }
  if (els.problemFilterMenu) els.problemFilterMenu.hidden = true;
  els.list.innerHTML = RELEASE_SITE_VIEWS.map(([key, label]) => window.NavigationTree.renderItem({
    key, label, variant: 'panel', action: true, selected: key === releaseSitesState.view,
    attributes: { 'data-utility-release-sites-key': key },
  })).join('');
  els.detail.innerHTML = buildReleaseSitesHtml();
}

async function loadUtilityReleaseSites() {
  const request = ++releaseSitesState.request;
  releaseSitesState.status = 'loading';
  renderUtilityModalContent();
  try {
    const payload = await fetchHomeJson('/home/release-sources');
    if (request !== releaseSitesState.request) return;
    releaseSitesState.sites = Array.isArray(payload.sources) ? payload.sources : [];
    releaseSitesState.status = 'ready';
  } catch (_error) {
    if (request !== releaseSitesState.request) return;
    releaseSitesState.sites = null;
    releaseSitesState.status = 'failed';
  }
  if (state.utility.activeTab === 'release-sites') renderUtilityModalContent();
}

function initReleaseSites() {
  document.addEventListener('click', (event) => {
    const key = event.target.closest?.('[data-utility-release-sites-key]')?.getAttribute('data-utility-release-sites-key');
    if (!key || key === releaseSitesState.view) return;
    releaseSitesState.view = key;
    renderUtilityModalContent();
  });
}
