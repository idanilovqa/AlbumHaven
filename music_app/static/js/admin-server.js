(() => {
  // Standalone Settings documents own their app-bar menu; the library runtime attaches its own.
  const accountMenu = document.querySelector('.shell-app-bar [data-account-menu-component]');
  if (accountMenu && !document.getElementById('app-shell') && typeof attachAccountMenu === 'function') attachAccountMenu(accountMenu);
  const ACTIVE_STATES = new Set(['queued', 'running', 'cancel_requested']);

  const configurationLocked = operationState => {
    const value = String(operationState || 'idle');
    return ACTIVE_STATES.has(value) || value === 'canceled';
  };

  const messageTarget = alert => alert?.querySelector?.('.on-page-alert__message') || alert;

  const showAlert = (alert, message = '') => {
    if (!alert) return;
    messageTarget(alert).textContent = message;
    alert.hidden = !message;
  };

  const formatBytes = value => {
    const bytes = Math.max(0, Number(value || 0));
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
    return `${(bytes / (1024 * 1024 * 1024)).toFixed(1)} GB`;
  };

  // Refusals read as sentences, never as a silent no-op (owner, 11-10).
  const REFUSALS = {
    'CSRF validation failed.': 'Your session changed. Reload the page and try again.',
    'Action not permitted.': 'Preview storage can be changed only by the server owner on a computer.',
  };

  async function readJson(response) {
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(REFUSALS[data?.detail] || data?.detail || 'The request could not be completed.');
    return data;
  }

  const WATCH_RECOVERY_URL = '/admin/server/library-watch-recovery';

  // One saved on/off setting: a change is stored at once, and shown as it was when it could not be. ``show`` sets the
  // stored value.
  function mountServerSwitch(toggle, error, { url, name, csrfToken, request, onSaved }) {
    let disposed = false;
    const show = enabled => {
      if (disposed) return;
      toggle.checked = enabled;
      toggle.disabled = false;
    };
    const onChange = async () => {
      const wanted = toggle.checked;
      toggle.disabled = true;
      showAlert(error);
      try {
        const saved = await readJson(await request(url, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json', 'X-Album-Haven-CSRF': csrfToken },
          body: JSON.stringify({ [name]: wanted }),
        }));
        show(saved[name] === true);
        if (!disposed) await onSaved?.();
      } catch (failure) {
        if (disposed) return;
        show(!wanted);
        showAlert(error, failure.message);
      }
    };
    toggle.addEventListener('change', onChange);
    return { show, dispose() {
      disposed = true;
      toggle.removeEventListener('change', onChange);
    } };
  }

  // The languages whose titles are not translated, for the whole installation: each is added from the search field's list
  // and taken off by its pill. ``onSaved`` gets the server's answer, whose counts leave their titles out.
  function mountTitleLanguages(root, form, request, onSaved) {
    const section = root.querySelector('[data-title-languages]');
    const input = section?.querySelector('input[type="search"]');
    if (!input) return () => {};
    const chosen = section.querySelector('[data-title-languages-chosen]');
    const error = section.querySelector('[data-title-languages-error]');
    let disposed = false;
    let languages = [];
    let saved = [];
    let wanted = [];
    let saving = false;
    const show = () => {
      chosen.innerHTML = languages.filter(({ code }) => wanted.includes(code)).map(({ code, name }) => window.ButtonComponent
        .renderRemovablePill({ label: name, attributes: { 'data-title-language-remove': code } })).join('')
        || '<p>None: titles in every language are translated.</p>';
    };
    const save = async () => {
      if (saving) return;
      saving = true;
      showAlert(error);
      try {
        // What is changed while one list is being saved goes out together with the next.
        while (!disposed && wanted.join() !== saved.join()) {
          const sent = wanted;
          const answer = await readJson(await request('/admin/server/title-translations/languages', {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json', 'X-Album-Haven-CSRF': String(form.dataset.csrfToken || '') },
            body: JSON.stringify({ excluded: sent }),
          }));
          saved = answer.excluded;
          if (wanted === sent) wanted = saved;
          if (!disposed) onSaved?.(answer);
        }
      } catch (failure) {
        if (disposed) return;
        wanted = saved;
        showAlert(error, failure.message);
        show();
      } finally {
        saving = false;
      }
    };
    // In the order of the list, as the server answers them.
    const change = code => {
      wanted = languages.map(language => language.code)
        .filter(item => (item === code ? !wanted.includes(code) : wanted.includes(item)));
      show();
      void save();
    };
    const detach = attachSearchChoices(input.closest('.search-field'), {
      choices: () => languages.filter(({ code }) => !wanted.includes(code)).map(({ code, name }) => ({ value: code, label: name })),
      onChoose: change,
    });
    const onRemove = event => {
      const code = event.target.closest('[data-title-language-remove]')?.getAttribute('data-title-language-remove');
      if (!code) return;
      change(code);
      // The pill that had the focus is gone. The field would open a phone's keyboard, so its button takes it.
      (chosen.querySelector('button') || section.querySelector('[data-search-submit]')).focus({ preventScroll: true });
    };
    chosen.addEventListener('click', onRemove);
    request('/admin/server/title-translations', { headers: { Accept: 'application/json' } })
      .then(readJson)
      .then(data => {
        if (disposed) return;
        ({ languages, excluded: saved } = data);
        wanted = saved;
        input.disabled = false;
        window.ButtonComponent.setDisabled(section.querySelector('[data-search-submit]'), false);
        show();
      })
      .catch(failure => { if (!disposed) showAlert(error, failure.message); });
    return () => {
      disposed = true;
      detach();
      chosen.removeEventListener('click', onRemove);
    };
  }

  // Owner decision 2026-12-04: one switch for restarting the watcher, and the server when needed.
  function mountWatchRecovery(root, form, request) {
    const section = root.querySelector('[data-watch-recovery]');
    const toggle = section?.querySelector('[data-watch-recovery-switch]');
    if (!toggle) return () => {};
    const error = section.querySelector('[data-watch-recovery-error]');
    let disposed = false;
    const setting = mountServerSwitch(toggle, error, { url: WATCH_RECOVERY_URL, name: 'automatic_recovery',
      csrfToken: String(form.dataset.csrfToken || ''), request });
    request(WATCH_RECOVERY_URL, { headers: { Accept: 'application/json' } })
      .then(readJson)
      .then(data => setting.show(data.automatic_recovery === true))
      .catch(failure => { if (!disposed) showAlert(error, failure.message); });
    return () => {
      disposed = true;
      setting.dispose();
    };
  }

  const albums = count => `${count} ${count === 1 ? 'album' : 'albums'}`;
  const NEEDS_KEY = 'Unavailable: it needs a Claude key and MusicBrainz lookups turned on.';

  // Paid checks start only after the user approved a number of albums and a cost limit, both shown first, and only while
  // AI is on: ``aiIs`` says whether it is.
  // Paid work with an approval of its own. ``counted``: its unit; the words after it say what Claude does with one.
  // ``rows``: for each row of its table how much is left, in words, and about what that costs (null: nothing to pay for).
  // ``notes``: what else its numbers rest on, a line each. ``lacks``: why it cannot be switched on, or ''.
  function mountPaidCovers(root, form, request, confirmChange, {
    name, title, rows, notes, lacks, counted = albums, does = 'checks', submitLabel = 'Start checks',
    allDone = 'every approved album was checked', next = 'check',
  }) {
    const section = root.querySelector(`[data-${name}]`);
    const toggle = section?.querySelector(`[data-${name}-switch]`);
    if (!toggle) return { aiIs() {}, reload() {}, dispose() {} };
    const url = `/admin/server/${name}`;
    const error = section.querySelector(`[data-${name}-error]`);
    let disposed = false;
    let ai = null;
    let offer = null;
    // The switch goes back without a word when the approval is not given.
    const approved = async (address, change) => {
      if (!toggle.checked) return request(address, change);
      const { albums: count, cost_limit_usd: limit } = offer;
      const started = await confirmChange(
        `Claude ${does} up to ${counted(count)} and stops at $${limit}, whichever comes first. This costs money.`,
        { title, submitLabel },
      );
      if (!started) throw new Error('');
      return request(address, { ...change, body: JSON.stringify({ enabled: true, albums: count, cost_limit_usd: limit }) });
    };
    const show = data => {
      const { enabled, approval } = data;
      offer = data.offer;
      setting.show(enabled === true);
      const locked = enabled ? '' : !ai ? AI_OFF_WHY : lacks(data);
      toggle.disabled = Boolean(locked);
      const why = section.querySelector(`[data-${name}-why]`);
      if (why) {
        why.textContent = locked;
        why.hidden = !locked;
      }
      for (const [row, [left, cost]] of Object.entries(rows(data))) {
        const price = cost === null ? '\u2013' : cost < 0.01 ? 'under $0.01' : `about ${dollars(cost)}`;
        for (const [column, text] of [['left', left], ['cost', price], ['numbers', cost === null ? `${left} left` : `${left} left, ${price}`]]) {
          const cell = section.querySelector(`[data-paid-number="${row}:${column}"]`);
          if (cell) cell.textContent = text;
        }
      }
      // What is left to pay stands in the table; what was paid stands here.
      const ended = { albums: ` It ended because ${allDone}.`, cost: ` It ended because the next ${next} could have passed the cost limit.` }[approval?.used_up] || '';
      const spent = approval ? `${enabled ? 'Spent so far' : 'Last approval'}: ${dollars(approval.spent_usd)} of ${dollars(approval.cost_limit_usd)}, for ${approval.albums_used} of ${counted(approval.albums)}.${ended}` : '';
      section.querySelector(`[data-${name}-waiting]`)?.replaceChildren(...[...notes(data), spent].filter(Boolean).map(line => {
        const text = document.createElement('p');
        text.textContent = line;
        return text;
      }));
    };
    const load = () => request(url, { headers: { Accept: 'application/json' } })
      .then(readJson)
      .then(data => { if (!disposed) show(data); })
      .catch(failure => { if (!disposed) showAlert(error, failure.message); });
    const setting = mountServerSwitch(toggle, error,
      { url, name: 'enabled', csrfToken: String(form.dataset.csrfToken || ''), request: approved, onSaved: load });
    return {
      aiIs(enabled) {
        if (enabled === ai) return;
        ai = enabled;
        void load();
      },
      reload: load,
      dispose() {
        disposed = true;
        setting.dispose();
      },
    };
  }

  // What the estimate for existing covers counts on.
  const existingCovers = ({ albums: count, unread, unjudged, wrong, answered, wrong_share: share }) => (!count ? [] : [
    wrong ? `${albums(wrong)} ${wrong === 1 ? 'is' : 'are'} already known to show a wrong cover.` : '',
    !unjudged ? '' : share === null
      ? 'Too few covers were checked to know how many are wrong, so the cost counts on every one being wrong.'
      : `The cost counts on ${Number((share * 100).toFixed(1))}% wrong covers, as among the ${answered} checked so far.`,
    unread ? `${albums(unread)} still ${unread === 1 ? 'has' : 'have'} a free comparison ahead, which can lower the cost.` : '',
  ]);

  // The free look at the covers albums came with, which starts by itself: how far it has come.
  const existingPass = walk => (!walk ? '' : walk.completed_at
    ? `The free look at existing covers has gone through all ${albums(walk.total)}.`
    : `The free look at existing covers has gone through ${walk.walked} of ${albums(walk.total)}.`);

  // What is left of a unit, and its cost: none where nothing is left.
  const leftToPay = (count, cost, left = String(count)) => [left, count ? cost : null];

  const COVER_CHECKS = {
    name: 'cover-checks',
    title: 'Check covers with Claude',
    lacks: ({ available }) => (available ? '' : NEEDS_KEY),
    rows: ({ missing, unsettled, asked, existing, expected_by_group: cost, expected_usd: all }) => ({
      missing: leftToPay(missing, cost.missing), unsettled: leftToPay(unsettled, cost.unsettled), asked: leftToPay(asked, cost.asked),
      existing: leftToPay(existing.albums, cost.existing), all: leftToPay(missing + unsettled + asked + existing.albums, all),
    }),
    notes: ({ missing, unsettled, asked, existing, existing_pass: walk, highest_usd: most }) => [
      missing + unsettled + asked + existing.albums ? `The most it can cost is ${dollars(most)}, and it always stops at the limit you approve.` : '',
      ...existingCovers(existing), existingPass(walk)],
  };
  // Machine translations of titles (title_translations): the same approval, counted in titles.
  const titles = count => `${count} ${count === 1 ? 'title' : 'titles'}`;
  const TITLE_TRANSLATIONS = {
    name: 'title-translations',
    title: 'Translate titles with Claude',
    counted: titles,
    does: 'translates',
    submitLabel: 'Start translating',
    allDone: 'every approved title was asked about',
    next: 'question',
    lacks: ({ available }) => (available ? '' : 'Unavailable: it needs a Claude key.'),
    // More than so many are not counted.
    rows: ({ waiting, expected_usd: cost }) => ({ all: leftToPay(waiting, cost, waiting >= 10000 ? `${waiting} or more` : String(waiting)) }),
    notes: () => [],
  };
  const EDITION_COVERS = {
    name: 'edition-covers',
    title: 'Add covers of other editions',
    lacks: ({ available, has_key: hasKey }) => (available ? '' : hasKey ? 'No album waits.' : NEEDS_KEY),
    rows: ({ albums: count, expected_usd: cost }) => ({ all: leftToPay(count, cost) }),
    notes: ({ albums: count, pictures, being_read: left }) => [
      count ? `${albums(count)} with ${pictures} different ${pictures === 1 ? 'picture' : 'pictures'}.` : '',
      left ? `The editions of ${albums(left)} are still to be read, which is free.` : ''],
  };

  const RESEARCH_PAUSES = { capped: 'monthly limit reached', provider_limit: 'the provider\'s own limit reached', out_of_credit: 'out of credit', key_refused: 'key refused' };

  const ALBUM_RESEARCH_URL = '/admin/server/album-research';
  const counted = (count, one, many) => `${count} ${count === 1 ? one : many}`;

  const LIST_AGAIN_URL = `${ALBUM_RESEARCH_URL}/page-lists/try-again`;
  const FREE_STEPS_URL = `${ALBUM_RESEARCH_URL}/free-steps`;
  const AI_RUNS_URL = '/admin/server/ai-runs';
  // Why a control of this tab cannot be used, and what makes it usable: a locked control without a reason reads as broken.
  const AI_OFF_WHY = 'Turn on "AI enhancement of search results" first.';
  const AUTOMATIC_OFF_WHY = 'Searches that start by themselves are turned off on this server. Whoever runs the server turns them on in its settings and restarts it.';
  const NO_KEY_WHY = 'Add an API key to the server first.';
  const GROUP_OFF_WHY = 'Switch Search on for this group first.';
  const AI_FIRST_RUNS_URL = '/admin/server/ai-first-runs';
  const AI_RUNS = {
    albums: { label: 'Search albums', one: 'album', many: 'albums', about: 'Looks each album up on the web, twice where the first look does not settle it.' },
    deep_search: { label: 'Deep search', one: 'album', many: 'albums', about: 'A longer search for albums the first two looks left open.' },
    independent_look: { label: 'Independent look', one: 'album', many: 'albums', about: 'The other provider looks for albums the deep search left open.' },
    tags: { label: 'Look up tags', one: 'tag', many: 'tags', about: 'Finds out what unknown tags mean.' },
    genres: { label: 'Look up genres', one: 'album', many: 'albums', about: 'Finds a genre for albums and artists that have none.' },
    given_page: { label: 'Read pages given for albums', one: 'page', many: 'pages', about: 'Reads a page somebody connects an album to, when our own reader cannot.' },
    ...Object.fromEntries([
      ['unmatched', 'albums not found'], ['extra_tracks', 'albums with extra tracks'], ['doubtful_matches', 'albums not surely matched'], ['genres', 'albums and artists without a genre'],
    ].map(([group, name]) => [`again_${group}`, { label: `Search again, ${name}`, one: 'album', many: 'albums',
      about: 'Asks once more about albums that were searched before without a proven result, or that changed since. What you settled yourself is left alone.' }])),
    new_albums: { label: 'Search new albums', one: 'album', many: 'albums', about: 'Each album added from now on that nothing matched is searched once, until one of these limits is reached.' },
  };
  const dollars = value => `$${value > 0 && value < 0.01 ? value : value.toFixed(2)}`;
  const costRange = (low, high) => low === high ? dollars(low) : `${dollars(low)} to ${dollars(high)}`;
  // Another feature's run has its own page; here it is named and counted.
  const aiRun = kind => AI_RUNS[kind] || { label: kind.replaceAll('_', ' '), one: 'item', many: 'items' };
  function aiRunText({ kind, state, items, finished, item_limit: limit, cost_limit_usd: most, used_usd: used, held_usd: held = 0, waiting_free: free = 0 }) {
    const { label, one, many } = aiRun(kind);
    const unasked = ['limit_reached', 'stopped'].includes(state) && kind !== 'new_albums' && items > finished ? ` ${items - finished} not asked about.` : '';
    const later = free ? ` ${counted(free, 'more album waits', 'more albums wait')} for a free step first and ${free === 1 ? 'is' : 'are'} not in this run.` : '';
    const ended = { done: ' Finished.', stopped: ' Stopped.', limit_reached: ' Stopped at its limit.' }[state] || '';
    return `${label}: ${finished} of ${counted(kind === 'new_albums' ? limit : items, one, many)} done, ${dollars(used)} of ${dollars(most)} used.${held ? ` The question being asked can cost up to ${dollars(held)} more.` : ''}${ended}${unasked}${later}`;
  }
  // A cost of so many: a dash where there is nothing to pay for, and a first guess is called one.
  const costOf = (count, plan) => (!count || !plan ? '\u2013'
    : `about ${costRange(count * plan.low_usd, count * plan.high_usd)}${plan.measured ? '' : ' (a first guess)'}`);

  // Where every album stands, in numbers that add up: ``total`` = still in the free searches + ready for the paid one +
  // searched. An album that changed since it was searched counts as searched. ``steps``: how many wait at each free step.
  function albumPlaces({ groups, free_waiting: held = {} }) {
    const sum = pick => ['unmatched', 'doubtful_matches', 'extra_tracks'].reduce((all, name) => all + pick(groups[name]), 0);
    const total = sum(({ albums }) => albums);
    const free = sum(({ free: albums = 0 }) => albums);
    const paid = sum(({ albums_waiting: albums }) => albums);
    const steps = Object.fromEntries(['matching', 'discogs', 'linked_pages', 'page_lists', 'deezer'].map(step => [step, held[step] || 0]));
    const inLine = Math.max(0, free - Object.values(steps).reduce((all, albums) => all + albums, 0));
    return { total, free, paid, searched: total - free - paid, steps: { in_line: inLine, ...steps, paid } };
  }
  function albumPlacesText({ total, free, paid, searched }, groups) {
    if (!total) return 'Every album is matched. Nothing is left to search.';
    return `${counted(total, 'album is', 'albums are')} not settled: ${groups.unmatched.albums} not found, ${groups.doubtful_matches.albums} not surely matched, ${groups.extra_tracks.albums} with extra tracks. `
      + `Of these, ${free} ${free === 1 ? 'is' : 'are'} still in the free searches, ${paid} ${paid === 1 ? 'is' : 'are'} ready for the paid search and ${searched} ${searched === 1 ? 'was' : 'were'} already searched.`;
  }

  // The free list a step needs, in plain words, only while something is wrong with it: '' otherwise.
  function pageListText({ site, state, files_total: total, files_read: read, rests_until: rests }, hour) {
    const what = `${site} is a free music site. The app looks an album up in the site's own list of albums.`;
    if (state === 'not_loaded') return `${what} That list is not on this server yet, so this step is skipped. Whoever runs the server loads it with scripts/load_album_page_list.py.`;
    if (state === 'loading') return `${what} That list is being loaded: ${read} of ${counted(total, 'file', 'files')}. Albums wait for it.`;
    if (state === 'refused') return `${what} The site turned the app away, so this step is skipped.${total > 0 && read >= total ? ' Try again asks it for one page to see whether it lets the app in now.' : ''}`;
    return rests ? `${what} The site did not let the app in. The app asks again after ${hour(rests)}, and the albums on its list wait until then.` : '';
  }

  // The two searches of one group: which can be started, and why not. ``rest``: what nobody was asked about yet; ``again``:
  // what was, without a proven result, or changed since. ``ready``: how many it can ask about now; ``first``: the search that starts by itself; ``plan``: what one costs.
  function aiGroupSearches(name, { enabled, automatic, isOn, first, numbers, ready, plan, running }) {
    const { free = 0, albums_searched: searched, changed = 0, again } = numbers;
    const locked = !enabled ? AI_OFF_WHY : !isOn ? GROUP_OFF_WHY : (plan?.least_limit_usd ?? null) === null ? NO_KEY_WHY : '';
    const starts = automatic && !locked && first.state === 'scheduled';
    const rest = locked || (first.state === 'running' ? 'its first search goes on.' : starts ? ''
      : running.has(name === 'genres' ? 'genres' : 'albums') ? 'a search is running. The next one can start when it ends.'
        : ready ? '' : free ? `the ${counted(free, 'album', 'albums')} left ${free === 1 ? 'is' : 'are'} still in the free searches.` : 'nothing is left.');
    const more = locked || (running.has(`again_${name}`) ? 'they are being searched again now.'
      : again ? '' : searched + changed ? 'every searched album has a proven result.' : 'nothing was searched yet.');
    const why = locked || [rest && `Search the rest: ${rest}`, more && `Search again: ${more}`].filter(Boolean).join(' ');
    return { rest: !rest, again: !more, starts, why };
  }

  // What goes on in a group besides its numbers. ``hour``: a time in the reader's words; ``pausedUntil``: while no key can pay.
  function aiGroupNews({ enabled, automatic, isOn, first, numbers, pausedUntil, checked }, hour) {
    const { free = 0, changed = 0, albums_waiting: waiting } = numbers;
    const paused = pausedUntil ? ` Paused until ${pausedUntil}.` : '';
    const soon = new Date(first.starts_at) > new Date();
    return [
      first.state === 'running' ? `Searching now: ${first.finished} of ${counted(first.items, 'album', 'albums')}, ${dollars(first.used_usd)} spent. Switch Search off to stop it.${paused}` : '',
      first.state === 'scheduled' && enabled && isOn ? `Starts by itself ${soon ? hour(first.starts_at) : 'within a minute'}.${paused}` : '',
      automatic && enabled && !isOn && waiting + free && first.state !== 'finished' ? 'Switched on, its search starts by itself an hour later.' : '',
      free && waiting ? `${free} of the rest ${free === 1 ? 'is' : 'are'} still in the free searches.` : '',
      changed ? `${changed} changed since ${changed === 1 ? 'it was' : 'they were'} searched.` : '',
      checked === null ? '' : `Still looking for them: ${counted(checked, 'album', 'albums')} checked so far.`,
    ].filter(Boolean).join(' ');
  }

  // The number and the money a run may use, asked for before it starts; null when it is not approved.
  function askForLimits({ kind, waiting, low_usd: low, high_usd: high, least_limit_usd: least, title }, openDialog) {
    const { label, about, many } = AI_RUNS[kind];
    const most = waiting || 20;
    // The last question starts only while all it could cost still fits.
    const suggested = least + Math.ceil(most * high);
    const read = (content, name) => {
      const value = Number(content.querySelector(`[name="${name}"]`).value);
      if (!Number.isInteger(value) || value < 1) throw new Error('Enter whole numbers above zero.');
      return value;
    };
    return openDialog({
      title: title || label,
      description: `${about} ${waiting ? `${waiting} wait: about ${costRange(waiting * low, waiting * high)} for all.` : ''} One question can cost up to $${least}, though it rarely does, and none starts unless that much is left. So the limit cannot be lower.`,
      contentHtml: `<label class="app-form-field"><span>At most this many ${many}</span><input type="number" name="item_limit" min="1"${waiting ? ` max="${waiting}"` : ''} step="1" inputmode="numeric" value="${most}"></label>
        <label class="app-form-field"><span>Cost limit in US dollars</span><input type="number" name="cost_limit_usd" min="${least}" step="1" inputmode="numeric" value="${suggested}"></label>`,
      submitLabel: 'Approve and start',
      onSubmit: content => {
        const limits = { kind, item_limit: read(content, 'item_limit'), cost_limit_usd: read(content, 'cost_limit_usd') };
        if (limits.cost_limit_usd < least) throw new Error(`The cost limit must be at least $${least}.`);
        return limits;
      },
    });
  }

  // The Enhancement tab: whether AI is on, what each key spent this month, where the albums stand, and the approved searches.
  function mountAlbumResearch(root, form, request, openDialog, aiIs = () => {}) {
    const section = root.querySelector('[data-album-research]');
    const runList = section?.querySelector('[data-ai-runs]');
    if (!runList) return () => {};
    let disposed = false;
    let plans = {};
    let running = new Set();
    let ready = {};  // By group: how many albums its next search can ask about.
    let startsByItself = new Set();  // Groups whose search is due: Start now sends it off at once.
    const error = section.querySelector('[data-album-research-error]');
    const csrfToken = String(form.dataset.csrfToken || '');
    const find = (name, value) => section.querySelector(value === undefined ? `[data-${name}]` : `[data-${name}="${value}"]`);
    const serverSwitch = (name, attribute) => mountServerSwitch(find(attribute), error,
      { url: ALBUM_RESEARCH_URL, name, csrfToken, request, onSaved: () => load() });
    const groups = [
      ['unmatched', 'album-research-unmatched', 'albums not found'],
      ['extra_tracks', 'album-research-extra', 'albums with extra tracks'],
      ['doubtful_matches', 'album-research-doubtful', 'albums not surely matched'],
      ['genres', 'album-research-genres', 'albums and artists without a genre'],
    ].map(([name, attribute, title]) => ({ name, title, toggle: find(attribute), setting: serverSwitch(name, attribute) }));
    const secondSearch = find('album-research-second-search');
    const secondSearchSetting = serverSwitch('second_search', 'album-research-second-search');
    const newAlbums = find('ai-new-albums');
    const listNotice = find('page-list-notice');
    const listAgain = find('page-list-again');
    const freeAgain = find('free-search-again');
    const automaticNote = find('ai-automatic');
    const day = value => new Date(value).toLocaleDateString(undefined, { day: 'numeric', month: 'long' });
    const hour = value => new Date(value).toLocaleString(undefined, { day: 'numeric', month: 'long', hour: '2-digit', minute: '2-digit' });
    const setDisabled = (button, disabled) => window.ButtonComponent.setDisabled(button, disabled);
    const setLabel = (button, text) => { button.querySelector('.ui-button__content').textContent = text; };
    const canPay = kind => (plans[kind]?.least_limit_usd ?? null) !== null;
    // A line that has nothing to say is not there.
    const say = (element, text) => {
      element.textContent = text;
      element.hidden = !text;
    };
    const setNumbers = (name, numbers) => {
      for (const [column, text] of Object.entries(numbers)) find('ai-number', `${name}:${column}`).textContent = text;
    };

    const showKeys = (keys, cap) => {
      for (const tile of section.querySelectorAll('[data-ai-key]')) {
        const key = keys.find(({ name }) => name === tile.dataset.aiKey);
        tile.dataset.usageState = !key ? 'absent' : key.paused_reason ? 'paused' : 'open';
        tile.querySelector('[data-usage-amount]').textContent = key ? dollars(key.spent_usd) : '';
        tile.style.setProperty('--usage-share', `${key ? Math.min(100, Math.round(100 * key.spent_usd / cap)) : 0}%`);
        tile.querySelector('[data-usage-note]').textContent = !key ? 'Not on this server.'
          : `spent of the $${cap} a month${key.paused_reason ? `. Rests until ${day(key.paused_until)}: ${RESEARCH_PAUSES[key.paused_reason] || 'unavailable'}.` : ''}`;
      }
    };

    const showSteps = (research) => {
      const places = albumPlaces(research);
      for (const [step, albums] of Object.entries(places.steps)) {
        const shown = find('step-flow', step);
        shown.querySelector('[data-step-flow-count]').textContent = String(albums);
        shown.toggleAttribute('data-step-flow-empty', !albums);
      }
      say(find('ai-sum'), albumPlacesText(places, research.groups));
      const { discogs_matched: onDiscogs = 0, discogs_open: unproven = 0, without_lengths: bare = 0 } = research;
      say(find('ai-free-found'), [
        onDiscogs || unproven ? `Discogs settled ${counted(onDiscogs, 'album', 'albums')} and has ${unproven} more that ${unproven === 1 ? 'is' : 'are'} not proven to be the same.` : '',
        bare ? `${counted(bare, 'album was', 'albums were')} confirmed by a release without track lengths.` : '',
      ].filter(Boolean).join(' '));
      const lists = (research.page_lists || []).map(list => ({ list, text: pageListText(list, hour) })).filter(({ text }) => text);
      showAlert(listNotice, lists.map(({ text }) => text).join(' '));
      const leftOut = lists.find(({ list }) => list.state === 'refused' && list.files_total > 0 && list.files_read >= list.files_total)?.list;
      listAgain.hidden = !leftOut;
      setDisabled(listAgain, false);
      if (leftOut) {
        listAgain.dataset.site = leftOut.site;
        setLabel(listAgain, `Try ${leftOut.site} again`);
      }
      setDisabled(freeAgain, !research.groups.unmatched.albums);
      say(find('ai-why', 'free'), research.groups.unmatched.albums ? 'Asks every free site once more about the albums not found. Costs nothing.'
        : 'Repeat free searches: every album is found.');
    };

    const showGroups = (research, { enabled, automatic, first, pausedUntil }) => {
      startsByItself = new Set();
      ready = {};
      for (const { name, title, toggle, setting } of groups) {
        const isOn = research[name] === true;
        const numbers = research.groups[name];
        const { albums, albums_waiting: waiting, free = 0, artists = 0, artists_waiting: unknown = 0 } = numbers;
        const plan = plans[name === 'genres' ? 'genres' : 'albums'];
        setting.show(isOn);
        toggle.disabled = !enabled;
        const left = waiting + free;
        ready[name] = name === 'genres' ? plan?.waiting || 0 : waiting;  // Also those whose artist alone has none.
        const cost = costOf(left, plan);
        setNumbers(name, { albums, searched: albums - left, left, cost,
          numbers: `${counted(albums, 'album', 'albums')}: ${albums - left} searched, ${left} not yet. To search the rest: ${cost}.` });
        say(find('ai-artists', name), !artists ? '' : name === 'genres' ? `Also ${counted(artists, 'artist', 'artists')}, ${unknown} not asked about yet.`
          : `The same question also asks about ${counted(unknown, 'artist', 'artists')} MusicBrainz does not have, at no extra cost.`);
        const state = { enabled, automatic, isOn, first: first[name], numbers, ready: ready[name], plan, running, pausedUntil,
          // The look for albums without a genre goes a batch at a time: how far it is, until it is through.
          checked: name === 'genres' && research.genres_checking ? research.genres_checked || 0 : null };
        const { rest, again, starts, why } = aiGroupSearches(name, state);
        if (starts) startsByItself.add(name);
        say(find('ai-why', name), [aiGroupNews(state, hour), why].filter(Boolean).join(' '));
        const restButton = find('ai-rest', name);
        const label = starts ? 'Start now' : 'Search the rest';
        setLabel(restButton, label);
        restButton.setAttribute('aria-label', `${label}, ${title}`);
        setDisabled(restButton, !rest);
        setDisabled(find('ai-run', `again_${name}`), !again);
      }
    };

    // Each started search with how far it is; one that goes on has the button that stops it beside it.
    const showRuns = (runs, waitingFree) => {
      const newest = runs.find(run => run.kind === 'albums' && run.state !== 'stopped');
      runList.replaceChildren(...runs.map((run) => {
        const row = document.createElement('div');
        row.className = 'ai-run';
        const text = document.createElement('p');
        text.textContent = aiRunText(run === newest ? { ...run, waiting_free: waitingFree } : run);
        row.append(text);
        if (run.state === 'running') {
          row.insertAdjacentHTML('beforeend', window.ButtonComponent.renderButton({
            label: 'Stop', size: 'small', ariaLabel: `Stop: ${aiRun(run.kind).label}`, attributes: { 'data-ai-stop': run.kind } }));
        }
        return row;
      }));
      if (!runs.length) runList.textContent = 'None yet.';
    };

    const showMore = (enabled) => {
      for (const kind of ['deep_search', 'independent_look', 'tags']) {
        const plan = plans[kind];
        const waiting = plan?.waiting || 0;
        const cost = costOf(waiting, plan);
        setNumbers(kind, { waiting, cost, numbers: `${waiting} waiting. For all: ${cost}.` });
        const why = !enabled ? AI_OFF_WHY : !canPay(kind) ? NO_KEY_WHY : running.has(kind) ? 'It is running now.' : waiting ? '' : 'Nothing waits for it.';
        say(find('ai-why', kind), why);
        setDisabled(find('ai-run', kind), Boolean(why));
      }
    };

    const load = () => request(ALBUM_RESEARCH_URL, { headers: { Accept: 'application/json' } })
      .then(readJson)
      .then(({ keys, enabled, automatic, first_runs: first, plans: found = [], runs = [], notices = [], cap_usd: cap, ...research }) => {
        if (disposed) return;
        plans = Object.fromEntries(found.map(plan => [plan.kind, plan]));
        // Albums of the switched groups that a free step holds: no run takes them yet.
        const waitingFree = groups.reduce((sum, { name }) => sum + (name !== 'genres' && research[name] === true ? research.groups[name].free || 0 : 0), 0);
        main.show(enabled === true);
        aiIs(enabled === true);
        automaticNote.textContent = automatic
          ? 'A group switched on starts its first search by itself an hour later. It asks about each album once, and only your keys\' monthly limit ends it early.'
          : 'Nothing starts by itself on this server. A switch says what may be searched; you start each search and approve its limit.';
        running = new Set(runs.filter(run => run.state === 'running').map(run => run.kind));
        const allRest = keys.length > 0 && keys.every(key => key.paused_reason);
        showKeys(keys, cap);
        say(find('ai-notices'), notices.length ? notices.map(showLocalTimes).join(' ')
          : enabled && allRest ? 'Paid searches are paused: no key can be used now.' : '');
        showSteps(research);
        showGroups(research, { enabled: enabled === true, automatic: automatic === true, first, pausedUntil: allRest ? day(keys.map(key => key.paused_until).sort()[0]) : '' });
        showRuns(runs, waitingFree);
        showMore(enabled === true);
        secondSearchSetting.show(research.second_search === true);
        secondSearch.disabled = !enabled;
        say(find('ai-why', 'second_search'), enabled ? '' : AI_OFF_WHY);
        newAlbums.checked = running.has('new_albums');
        newAlbums.disabled = !enabled || !automatic || !canPay('new_albums');
        say(find('ai-why', 'new_albums'), !enabled ? AI_OFF_WHY : !automatic ? AUTOMATIC_OFF_WHY : canPay('new_albums') ? '' : NO_KEY_WHY);
      })
      .catch(failure => { if (!disposed) showFailure(failure); });
    const main = serverSwitch('enabled', 'ai-enabled');

    // The error stands at the top of a long tab: it comes into view.
    const showFailure = (failure) => {
      showAlert(error, failure.message);
      error.scrollIntoView({ block: 'nearest' });
    };
    const post = async (url, body) => readJson(await request(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Album-Haven-CSRF': csrfToken },
      body: JSON.stringify(body),
    }));
    // A failure stays shown while the tab is read anew.
    const thenLoad = async work => {
      showAlert(error);
      try {
        await work();
      } catch (failure) {
        if (!disposed) showFailure(failure);
      }
      if (!disposed) await load();
    };
    // Nothing is asked before its number and its money are approved.
    const start = (plan, scope = {}) => thenLoad(async () => {
      const limits = await askForLimits(plan, openDialog);
      if (limits) await post(AI_RUNS_URL, { ...limits, ...scope });
    });
    const startRest = (name) => {
      if (startsByItself.has(name)) return thenLoad(() => post(AI_FIRST_RUNS_URL, { group: name }));
      const plan = { ...plans[name === 'genres' ? 'genres' : 'albums'], waiting: ready[name], title: `Search the rest: ${groups.find(group => group.name === name).title}` };
      return name === 'genres' ? start(plan) : start(plan, { group: name });
    };
    const onClick = ({ target }) => {
      const button = target.closest('button');
      if (!button || button.disabled) return undefined;
      const { aiRest, aiRun: kind, aiStop, site } = button.dataset;
      const work = aiRest ? () => startRest(aiRest)
        : kind ? () => start(plans[kind])
          : aiStop ? () => thenLoad(() => post(`${AI_RUNS_URL}/stop`, { kind: aiStop }))
            : button === freeAgain ? () => thenLoad(() => post(FREE_STEPS_URL, {}))
              : button === listAgain ? () => thenLoad(() => post(LIST_AGAIN_URL, { site }))
                : null;
      if (!work) return undefined;
      setDisabled(button, true);
      return work();
    };
    const onNewAlbums = () => {
      newAlbums.disabled = true;
      return running.has('new_albums') ? thenLoad(() => post(`${AI_RUNS_URL}/stop`, { kind: 'new_albums' })) : start(plans.new_albums);
    };
    section.addEventListener('click', onClick);
    newAlbums.addEventListener('change', onNewAlbums);
    void load();
    return () => {
      disposed = true;
      section.removeEventListener('click', onClick);
      newAlbums.removeEventListener('change', onNewAlbums);
      main.dispose();
      groups.forEach(({ setting }) => setting.dispose());
      secondSearchSetting.dispose();
    };
  }

  window.AlbumHavenMountAdminServer = function mountAdminServer(root = document, options = {}) {
    const form = root.querySelector('[data-admin-server]');
    if (!form) return () => {};
    const modes = [...form.querySelectorAll('[data-preview-mode]')];
    const albumFolders = form.querySelector('[data-preview-mode="album_folders"]');
    const custom = form.querySelector('[data-preview-mode="custom"]');
    const pathInput = form.querySelector('[data-preview-path]');
    const save = form.querySelector('[data-preview-save]');
    const cancel = form.querySelector('[data-preview-cancel]');
    const retry = form.querySelector('[data-preview-retry]');
    const status = form.querySelector('[data-preview-status]');
    const error = form.querySelector('[data-preview-error]');
    const counts = form.querySelector('[data-preview-counts]');
    const browse = form.querySelector('[data-path-input-browse]');
    const failure = form.querySelector('[data-preview-failure]');
    const request = options.request || fetch;
    // Owner (11-09): the move is confirmed in the app's own dialog, never the browser's confirm().
    const confirmChange = options.confirm || ((message, { title = 'Move album previews', submitLabel = 'Move previews' } = {}) => showAppFormDialog({
      title,
      description: message,
      submitLabel,
      onSubmit: () => true,
    }).then(Boolean));
    const chooseFolder = options.chooseFolder || (settings => window.AlbumHavenPathInput.choose(settings));
    const canBrowse = Boolean(browse?.hasAttribute?.('data-path-input-browsable'));
    const setButtonDisabled = (button, disabled) => window.ButtonComponent.setDisabled(button, disabled);
    const schedule = options.setTimeout || setTimeout;
    const unschedule = options.clearTimeout || clearTimeout;
    let state = null;
    let retryClicked = false;
    let pollTimer = null;
    let disposed = false;

    const selectedMode = () => custom.checked ? 'custom' : 'album_folders';
    // Owner (11-10): "if specific folder or vice versa fails don't reselect the other option after reload". The
    // requested option stays chosen, marked not finished until the move switches to it.
    const savedMode = () => String(state?.requested_mode || state?.mode || 'album_folders');
    const savedPath = () => String(state?.requested_root || state?.active_root || '');
    const markUnfinished = (requestedMode) => modes.forEach((control) => {
      const label = control.parentElement?.querySelector?.('span');
      if (!label) return;
      if (!label.dataset.label) label.dataset.label = label.textContent;
      label.textContent = control.getAttribute('data-preview-mode') === requestedMode
        ? `${label.dataset.label} (not finished)` : label.dataset.label;
    });
    // Save is available only for a valid, unsaved choice: a special path always needs a folder.
    const syncControls = () => {
      const locked = !state || configurationLocked(state.operation_state);
      const special = selectedMode() === 'custom';
      const path = pathInput.value.trim();
      pathInput.disabled = !special || locked;
      // The buttons render disabled with aria-disabled; the shared Button keeps both in step (UI-7).
      if (browse) setButtonDisabled(browse, !special || locked || !canBrowse);
      const changed = selectedMode() !== savedMode() || (special && path !== savedPath());
      setButtonDisabled(save, locked || !changed || (special && !path));
    };
    const syncPathControl = () => {
      // Owner (11-09, UI-8): the proposed folder is the field's value, ready to save or edit.
      if (selectedMode() === 'album_folders') pathInput.value = '';
      else if (!pathInput.value.trim()) pathInput.value = String(state?.suggested_path || '');
      syncControls();
    };

    const schedulePoll = () => {
      if (pollTimer !== null) unschedule(pollTimer);
      pollTimer = null;
      if (!disposed && state && ACTIVE_STATES.has(String(state.operation_state || 'idle'))) {
        pollTimer = schedule(load, 2000);
      }
    };

    const render = next => {
      state = next;
      const mode = savedMode();
      // The saved choice is shown settled, not animated in; a choice made here still animates.
      modes.forEach((control) => { control.dataset.uiRadioRestored = ''; });
      albumFolders.checked = mode === 'album_folders';
      custom.checked = mode === 'custom';
      pathInput.value = mode === 'custom' ? savedPath() : '';
      const active = ACTIVE_STATES.has(String(next.operation_state || 'idle'));
      const locked = configurationLocked(next.operation_state);
      modes.forEach(control => { control.disabled = locked; });
      cancel.hidden = !active;
      const canceled = String(next.operation_state || 'idle') === 'canceled';
      retry.hidden = !((Number(next.failed_count || 0) > 0 || canceled) && !active);
      retry.textContent = canceled ? 'Resume move' : 'Retry failed files';
      const inventoryCount = Number(next.inventory_count ?? next.total_count ?? 0);
      const inventoryBytes = Number(next.inventory_bytes ?? next.total_bytes ?? 0);
      const totalCount = Number(next.total_count || 0);
      // UI-8 (owner, 11-09): the summary separates previews moved with a fresh checksum and previews left to be
      // regenerated from real failures; it stays after the move finishes.
      const regenerateLater = Number(next.regenerate_later_count || 0);
      const rechecked = Number(next.rechecked_count || 0);
      const movement = totalCount > 0 && String(next.operation_state || 'idle') !== 'idle'
        ? [` · ${Number(next.completed_count || 0) - regenerateLater} of ${totalCount} moved`,
          rechecked ? ` · ${rechecked} re-checked` : '',
          regenerateLater ? ` · ${regenerateLater} to be regenerated` : '',
          ` · ${Number(next.failed_count || 0)} failed`].join('')
        : '';
      // Owner (11-09): the move cleans the album folders' leftover .album-haven folders and says what it left.
      const cleanup = next.cache_cleanup || {};
      const cleaned = [
        Number(cleanup.cleaned_count || 0) ? ` · cleaned up ${Number(cleanup.cleaned_count)} cache folders` : '',
        Number(cleanup.kept_count || 0) ? ` · ${Number(cleanup.kept_count)} kept (they hold other files)` : '',
        Number(cleanup.left_count || 0) ? ` · ${Number(cleanup.left_count)} left for later (drive unavailable)` : '',
      ].join('');
      counts.textContent = `${inventoryCount} previews · ${formatBytes(inventoryBytes)} stored${movement}${cleaned}`;
      // Owner (11-10): an unfinished move says so plainly instead of looking like the new folder is in use.
      const destination = next.requested_mode === 'custom' ? String(next.requested_root || 'the special path') : 'album folders';
      const failedCount = Number(next.failed_count || 0);
      // Owner (11-10): "I don't think I need a separate info message. We already print into there in the line. Maybe
      // show it when it tells user to click retry - but after retry is clicked remove it." The summary line carries
      // progress and results; the note shows only while the move waits for Retry or Resume.
      markUnfinished(next.requested_mode || null);
      showAlert(status, next.requested_mode && !active && !retryClicked
        ? (canceled
          ? `Moving to ${destination} was canceled. Previews stay where they are until the move is resumed.`
          : failedCount
            ? `Moving to ${destination}: ${failedCount} ${failedCount === 1 ? 'file' : 'files'} failed. The switch happens after they're retried.`
            : '')
        : '');
      if (!active) retryClicked = false;
      window.ButtonComponent.setBusy(retry, false);
      window.ButtonComponent.setBusy(cancel, false);
      counts.hidden = false;
      const failures = Array.isArray(next.failure_summary) ? next.failure_summary : [];
      const lastFailure = failures.at(-1);
      failure.textContent = lastFailure?.error ? `Last failure: ${lastFailure.error}` : '';
      failure.hidden = !failure.textContent;
      syncPathControl();
      schedulePoll();
    };

    async function load() {
      try {
        const response = await request('/admin/server/preview-storage', { headers: { Accept: 'application/json' } });
        render(await readJson(response));
        showAlert(error);
      } catch (failure) {
        showAlert(error, failure.message);
        schedulePoll();
      }
    }

    const mutate = async (url, body) => {
      showAlert(error);
      const response = await request(url, {
        method: url.endsWith('/preview-storage') ? 'PUT' : 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-Album-Haven-CSRF': String(form.dataset.csrfToken || ''),
        },
        body: JSON.stringify(body),
      });
      const next = await readJson(response);
      render(next);
      return next;
    };

    modes.forEach(control => control.addEventListener('change', () => {
      modes.forEach((mode) => { delete mode.dataset.uiRadioRestored; });
      syncPathControl();
    }));
    pathInput.addEventListener('input', syncControls);
    browse?.addEventListener('click', async event => {
      event.preventDefault?.();
      if (browse.disabled) return;
      try {
        const chosen = await chooseFolder({
          title: 'Choose server folder',
          isCurrent: () => !disposed,
          onError: failure => showAlert(error, failure.message),
        });
        if (!chosen || disposed) return;
        pathInput.value = chosen;
        syncControls();
      } catch (failure) {
        if (!disposed) showAlert(error, failure.message || 'Folder picker unavailable.');
      }
    });
    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (save.disabled) return;
      const mode = selectedMode();
      if (!(await confirmChange('Move generated album previews to the selected location? Covers stay available while the move runs.'))) return;
      setButtonDisabled(save, true);
      try {
        const next = await mutate('/admin/server/preview-storage', {
          mode,
          path: mode === 'custom' ? pathInput.value.trim() : '',
          expected_revision: Number(state.revision),
          confirmed: true,
        });
        showAlert(status, next.unchanged ? 'Preview storage is unchanged.' : 'Preview relocation started.');
      } catch (failure) {
        showAlert(error, failure.message);
        syncControls();
      }
    });
    cancel.addEventListener('click', async () => {
      try {
        await mutate('/admin/server/preview-storage/cancel', {});
        showAlert(status, 'Cancellation requested. The current file will finish safely.');
      } catch (failure) {
        showAlert(error, failure.message);
      }
    });
    retry.addEventListener('click', async () => {
      if (retry.disabled) return;
      // Owner (11-10): "I clicked Retry failed files - but saw no reaction". The click shows at once.
      window.ButtonComponent.setBusy(retry, true);
      retryClicked = true;
      showAlert(status);
      try {
        await mutate('/admin/server/preview-storage/retry', {});
      } catch (failure) {
        window.ButtonComponent.setBusy(retry, false);
        retryClicked = false;
        showAlert(error, failure.message);
      }
    });

    const stopTitleLanguages = mountTitleLanguages(root, form, request, () => translations.reload());
    const stopWatchRecovery = mountWatchRecovery(root, form, request);
    const paidCovers = [COVER_CHECKS, EDITION_COVERS, TITLE_TRANSLATIONS].map(kind => mountPaidCovers(root, form, request, confirmChange, kind));
    const translations = paidCovers[2];
    const stopAlbumResearch = mountAlbumResearch(root, form, request, options.openDialog || (settings => showAppFormDialog(settings)),
      enabled => paidCovers.forEach(covers => covers.aiIs(enabled)));
    const tabs = root.querySelector('#server-settings-tabs');
    if (tabs) mountInPageTabs(tabs);
    setButtonDisabled(save, true);
    void load();
    return () => {
      stopTitleLanguages();
      stopWatchRecovery();
      stopAlbumResearch();
      paidCovers.forEach(covers => covers.dispose());
      disposed = true;
      if (pollTimer !== null) unschedule(pollTimer);
    };
  };

})();
