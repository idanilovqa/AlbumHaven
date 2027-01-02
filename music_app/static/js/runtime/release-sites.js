/* The sites New Releases reads. Settings, New releases lists every one: a switch per site that applies to this
   member only, the member's own sites, and why a site cannot be read. "Add a site" is one small window with one
   address field, opened from Settings and from Home's header. The member's genres are switches of the same kind. */
const releaseSitesState = { sites: null, genres: [], status: 'idle', view: 'news', request: 0 };
const RELEASE_SITE_VIEWS = Object.freeze([['news', 'News and reviews'], ['shop', 'Shops'], ['genres', 'Genres']]);
const RELEASE_SITE_ERRORS = Object.freeze({
  invalid_site_address: 'Enter a web address.',
  site_already_listed: 'This site is already in the list.',
  site_limit_reached: 'You have added the most sites allowed.',
});

function buildAddReleaseSiteButtonHtml(className = '') {
  return ButtonComponent.renderActionButton({
    icon: 'addSite', presentation: 'tile', ariaLabel: 'Add a site', title: 'Add a site', className,
    attributes: { 'data-add-release-site': '1' },
  });
}

function buildReleaseSwitchHtml(label, on, attributes) {
  return `<button class="gallery-switch release-site__switch" type="button" role="switch" aria-checked="${on}" aria-label="${label}"${attributes}>`
    + '<span class="gallery-switch__track" aria-hidden="true"><span class="gallery-switch__knob"></span></span></button>';
}

function buildReleaseSiteHtml(site) {
  const unreadable = site.status === 'unreadable';
  const checked = site.status === 'ok' ? `Read ${new Date(site.checked_at).toLocaleDateString(undefined, { day: 'numeric', month: 'long' })}` : 'Not read yet';
  const badge = unreadable ? buildStatusBadgeHtml({ label: "Can't be read", variant: 'warning' }) : '';
  const name = escapeHtml(site.name);
  const remove = site.own ? ButtonComponent.renderActionButton({
    icon: 'close', presentation: 'bare', size: 'small', ariaLabel: `Remove ${site.name}`, title: 'Remove',
    className: 'release-site__remove', attributes: { 'data-remove-release-site': String(site.id) },
  }) : '';
  // A site that cannot be read has nothing to switch; a member's own one is removed instead.
  const on = site.enabled === true && !unreadable;
  const toggle = buildReleaseSwitchHtml(`Read ${name}`, on, site.key && !unreadable ? ` data-release-site-switch="${escapeHtml(site.key)}"` : ' disabled');
  return `<li class="release-site${unreadable ? ' is-unreadable' : ''}" data-release-site="${name}">`
    + `<a href="${escapeHtml(site.url)}" target="_blank" rel="noopener noreferrer">${name}</a>`
    + `<span class="release-site__note">${escapeHtml(unreadable ? site.reason : checked)}</span><span class="release-site__state">${badge}</span>${remove}${toggle}</li>`;
}

// The genres New and Upcoming open with; "All" there still shows everything.
function buildReleaseGenresHtml(genres) {
  const rows = genres.map(({ name, chosen }) => {
    const genre = escapeHtml(name);
    return `<li class="release-site"><span>${genre}</span>${buildReleaseSwitchHtml(genre, chosen === true, ` data-release-genre-switch="${genre}"`)}</li>`;
  });
  return `<div class="release-sites-bar"><strong>Genres you're interested in</strong></div>`
    + `<p class="release-site__note">New and Upcoming releases open with these.</p><ul class="release-sites">${rows.join('')}</ul>`;
}

function buildReleaseSitesHtml() {
  const { sites, genres, status, view } = releaseSitesState;
  if (!sites) return buildHomeStatusHtml(status === 'failed' ? 'failed' : 'loading', '');
  if (view === 'genres') return buildReleaseGenresHtml(genres);
  const shown = sites.filter(site => site.kind === view);
  const section = (title, rows) => (rows.length
    ? `${buildUtilitySectionHeading(`${title} (${rows.length})`)}<ul class="release-sites">${rows.map(buildReleaseSiteHtml).join('')}</ul>` : '');
  const title = RELEASE_SITE_VIEWS.find(([key]) => key === view)[1];
  return `<div class="release-sites-bar"><strong>${title}</strong>${buildAddReleaseSiteButtonHtml()}</div>`
    + section('Added by you', shown.filter(site => site.own))
    + section('Read every day', shown.filter(site => !site.own && site.status !== 'unreadable'))
    + section("Can't be read", shown.filter(site => !site.own && site.status === 'unreadable'));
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
    releaseSitesState.genres = Array.isArray(payload.genres) ? payload.genres : [];
    releaseSitesState.status = 'ready';
  } catch (_error) {
    if (request !== releaseSitesState.request) return;
    releaseSitesState.sites = null;
    releaseSitesState.status = 'failed';
  }
  if (state.utility.activeTab === 'release-sites') renderUtilityModalContent();
}

// The list in Settings and Home's Reviews and Shop editions all follow the member's sites.
function releaseSitesChanged() {
  if (state.utility.activeTab === 'release-sites') void loadUtilityReleaseSites();
  else releaseSitesState.sites = null;
  refreshHomeAfterSiteChange();
}

function jsonRequest(method, body) {
  return { method, headers: { Accept: 'application/json', 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
}

async function switchReleaseSite(toggle) {
  const enabled = toggle.getAttribute('aria-checked') !== 'true';
  const key = toggle.getAttribute('data-release-site-switch');
  toggle.setAttribute('aria-checked', String(enabled));
  try {
    await fetchHomeJson('/home/release-sources/switch', jsonRequest('PUT', { key, enabled }));
    const site = releaseSitesState.sites?.find(candidate => candidate.key === key);
    if (site) site.enabled = enabled;
    refreshHomeAfterSiteChange();
  } catch (_error) {
    toggle.setAttribute('aria-checked', String(!enabled));
    showToast('Unable to change this site.', 'error', 3200);
  }
}

async function switchReleaseGenre(toggle) {
  const chosen = toggle.getAttribute('aria-checked') !== 'true';
  const genre = toggle.getAttribute('data-release-genre-switch');
  toggle.setAttribute('aria-checked', String(chosen));
  try {
    await fetchHomeJson('/home/release-genres', jsonRequest('PUT', { genre, chosen }));
    const listed = releaseSitesState.genres.find(candidate => candidate.name === genre);
    if (listed) listed.chosen = chosen;
    refreshHomeAfterGenreChange();
  } catch (_error) {
    toggle.setAttribute('aria-checked', String(!chosen));
    showToast('Unable to change this genre.', 'error', 3200);
  }
}

async function removeReleaseSite(id) {
  try {
    await fetchHomeJson(`/home/release-sites/${encodeURIComponent(id)}`, { method: 'DELETE' });
    releaseSitesChanged();
  } catch (_error) {
    showToast('Unable to remove this site.', 'error', 3200);
  }
}

function buildAddReleaseSiteFormHtml() {
  return '<form class="add-release-site" data-add-release-site-form novalidate>'
    + '<label for="add-release-site-address">Address of a news, review or shop site</label>'
    + '<div class="add-release-site__row"><input id="add-release-site-address" name="address" type="url" inputmode="url" autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="https://" maxlength="2048" autofocus>'
    + `${ButtonComponent.renderButton({ label: 'Add', type: 'submit', variant: 'primary' })}</div>`
    + '<p class="add-release-site__message" role="status" hidden></p></form>';
}

function openAddReleaseSiteWindow(anchor) {
  openFloatingWindow({ title: 'Add a site', bodyHtml: buildAddReleaseSiteFormHtml(), anchor });
}

async function submitAddReleaseSite(form) {
  const field = form.querySelector('input[name="address"]');
  const submit = form.querySelector('button[type="submit"]');
  const message = form.querySelector('[role="status"]');
  // Why an address is refused stands in red (owner, 2027-01-01).
  const say = (text, refused = false) => { message.textContent = text; message.hidden = false; message.classList.toggle('is-refused', refused); };
  if (!field.value.trim()) { say(RELEASE_SITE_ERRORS.invalid_site_address, true); return; }
  submit.disabled = true;
  say('Reading the site…');
  try {
    const { site } = await fetchHomeJson('/home/release-sites', jsonRequest('POST', { address: field.value.trim() }));
    if (!form.isConnected) return;
    if (site.status === 'ok') {
      field.value = '';
      say(`Added: ${site.name}.`);
    } else say(`Added, but it can't be read: ${String(site.reason || '').replace(/\.$/, '').toLowerCase()}. It is listed in Settings.`, true);
    releaseSitesChanged();
  } catch (error) {
    if (form.isConnected) say(RELEASE_SITE_ERRORS[error?.message] || 'Album Haven could not add the site.', true);
  } finally {
    submit.disabled = false;
  }
}

function initReleaseSites() {
  document.addEventListener('click', (event) => {
    const add = event.target.closest?.('[data-add-release-site]');
    if (add) { openAddReleaseSiteWindow(add); return; }
    const toggle = event.target.closest?.('[data-release-site-switch]');
    if (toggle) { void switchReleaseSite(toggle); return; }
    const genre = event.target.closest?.('[data-release-genre-switch]');
    if (genre) { void switchReleaseGenre(genre); return; }
    const remove = event.target.closest?.('[data-remove-release-site]');
    if (remove) { void removeReleaseSite(remove.getAttribute('data-remove-release-site')); return; }
    const key = event.target.closest?.('[data-utility-release-sites-key]')?.getAttribute('data-utility-release-sites-key');
    if (!key || key === releaseSitesState.view) return;
    releaseSitesState.view = key;
    renderUtilityModalContent();
  });
  document.addEventListener('submit', (event) => {
    const form = event.target.closest?.('[data-add-release-site-form]');
    if (!form) return;
    event.preventDefault();
    void submitAddReleaseSite(form);
  });
}
