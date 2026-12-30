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
  function mountPaidCovers(root, form, request, confirmChange, {
    name, title, describe, counted = albums, does = 'checks', submitLabel = 'Start checks',
    allDone = 'every approved album was checked', next = 'check',
  }) {
    const section = root.querySelector(`[data-${name}]`);
    const toggle = section?.querySelector(`[data-${name}-switch]`);
    if (!toggle) return { aiIs() {}, dispose() {} };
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
      toggle.disabled = !enabled && (!ai || data.available === false);
      const text = document.createElement('p');
      const used = approval ? ` ${enabled ? 'Approved' : 'Last approval'}: ${approval.albums_used} of ${counted(approval.albums)} and $${approval.spent_usd.toFixed(2)} of $${approval.cost_limit_usd.toFixed(2)} used.` : '';
      const ended = { albums: ` It ended because ${allDone}.`, cost: ` It ended because the next ${next} could have passed the cost limit.` }[approval?.used_up] || '';
      text.textContent = `${describe(data)}${used}${ended}`;
      section.querySelector(`[data-${name}-waiting]`)?.replaceChildren(text);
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
      dispose() {
        disposed = true;
        setting.dispose();
      },
    };
  }

  // What the estimate for existing covers counts on.
  const existingCovers = ({ albums: count, unread, unjudged, wrong, answered, wrong_share: share }) => {
    if (!count) return '';
    const known = wrong ? ` ${albums(wrong)} ${wrong === 1 ? 'is' : 'are'} already known to show a wrong cover.` : '';
    const counted = !unjudged ? '' : share === null
      ? ' Too few covers were checked to know how many are wrong, so the expected cost counts on every one being wrong.'
      : ` The expected cost counts on ${Number((share * 100).toFixed(1))}% wrong covers, as among the ${answered} checked so far.`;
    const free = unread ? ` ${albums(unread)} still ${unread === 1 ? 'has' : 'have'} a free comparison ahead, which can lower the cost.` : '';
    return `${known}${counted}${free}`;
  };

  // The free look at the covers albums came with, which starts by itself: how far it has come.
  const existingPass = walk => (!walk ? '' : walk.completed_at
    ? ` The free look at existing covers has gone through all ${albums(walk.total)}.`
    : ` The free look at existing covers has gone through ${walk.walked} of ${albums(walk.total)}.`);

  const COVER_CHECKS = {
    name: 'cover-checks',
    title: 'Check covers with Claude',
    describe: ({ available, missing, unsettled, asked, existing, existing_pass: walk, expected_usd: cost, highest_usd: most }) => (!available ? `${NEEDS_KEY}${existingPass(walk)}`
      : `Waiting: ${albums(missing)} without a cover, ${albums(unsettled)} with a cover that is not settled, ${albums(asked)} you asked for${existing.albums ? `, ${albums(existing.albums)} whose own cover is to be checked` : ''}. Expected cost: about $${cost.toFixed(2)}. The most it can cost is $${most.toFixed(2)}, and it always stops at the limit you approve.${existingCovers(existing)}${existingPass(walk)}`),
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
    describe: ({ available, waiting, expected_usd: cost }) => (!available ? 'Unavailable: it needs a Claude key.'
      : waiting ? `Waiting: ${titles(waiting)}${waiting >= 10000 ? ' or more' : ''}. Expected cost: about $${cost.toFixed(2)}.` : 'No titles are waiting.'),
  };
  const EDITION_COVERS = {
    name: 'edition-covers',
    title: 'Add covers of other editions',
    describe: ({ has_key: hasKey, albums: count, pictures, being_read: left, expected_usd: cost }) => {
      if (!hasKey) return NEEDS_KEY;
      const reading = left ? ` The editions of ${albums(left)} are still to be read, which is free.` : '';
      return count ? `Waiting: ${albums(count)} with ${pictures} different ${pictures === 1 ? 'picture' : 'pictures'}. Expected cost: about $${cost.toFixed(2)}.${reading}`
        : `No album waits.${reading}`;
    },
  };

  const RESEARCH_PAUSES = { capped: 'monthly limit reached', provider_limit: 'the provider\'s own limit reached', out_of_credit: 'out of credit', key_refused: 'key refused' };

  // What costs nothing and comes before any question, by the step that has not answered yet.
  const FREE_STEPS = {
    copies: 'telling the album\'s copies apart',
    matching: 'MusicBrainz matching with the newest rules', discogs: 'Discogs', linked_pages: 'a page the artist links to did not answer',
    page_lists: 'a site that lists them rests, or its list is loading', deezer: 'Deezer did not answer', youtube: 'YouTube', in_line: 'not looked at yet',
  };
  const ALBUM_RESEARCH_URL = '/admin/server/album-research';
  const counted = (count, one, many) => `${count} ${count === 1 ? one : many}`;

  const LIST_AGAIN_URL = `${ALBUM_RESEARCH_URL}/page-lists/try-again`;
  const FREE_STEPS_URL = `${ALBUM_RESEARCH_URL}/free-steps`;
  const AI_RUNS_URL = '/admin/server/ai-runs';
  // Why a control of this tab cannot be used, said in a line under it: a locked control without a reason reads as broken.
  const AI_OFF_WHY = 'Turn on "AI enhancement of search results" first.';
  const AUTOMATIC_OFF_WHY = 'Searches that start by themselves are turned off on this server. Whoever runs the server turns them on in its settings and restarts it.';
  const NO_KEY_WHY = 'Add an API key to the server first.';
  const NOTHING_AGAIN_WHY = 'Search again: nothing to search again yet.';
  const AI_FIRST_RUNS_URL = '/admin/server/ai-first-runs';
  const AI_RUNS = {
    albums: { label: 'Research albums', one: 'album', many: 'albums', about: 'Looks each album up on the web, twice where the first look does not settle it.' },
    deep_search: { label: 'Deep search', one: 'album', many: 'albums', about: 'A longer search for albums the first two looks left open.' },
    independent_look: { label: 'Independent look', one: 'album', many: 'albums', about: 'The other provider looks for albums the deep search left open.' },
    tags: { label: 'Look up tags', one: 'tag', many: 'tags', about: 'Finds out what unknown tags mean.' },
    genres: { label: 'Look up genres', one: 'album', many: 'albums', about: 'Finds a genre for albums and artists that have none.' },
    given_page: { label: 'Read pages given for albums', one: 'page', many: 'pages', about: 'Reads a page somebody connects an album to, when our own reader cannot.' },
    ...Object.fromEntries([
      ['unmatched', 'albums not found'], ['extra_tracks', 'albums with extra tracks'], ['doubtful_matches', 'doubtful matches'], ['genres', 'albums and artists without a genre'],
    ].map(([group, name]) => [`again_${group}`, { label: `Search again, ${name}`, button: 'Search again', one: 'album', many: 'albums',
      waits: ['album can be searched again', 'albums can be searched again'],
      about: 'Asks once more about albums that were searched before without a proven result, or that changed since. What you settled yourself is left alone.' }])),
    new_albums: { label: 'Research new albums', one: 'album', many: 'albums', about: 'Each album added from now on that nothing matched is searched once, until one of these limits is reached.' },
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
  function aiPlanText({ kind, waiting, low_usd: low, high_usd: high, measured }) {
    const { label, one, many, waits = [`${one} waits`, `${many} wait`] } = AI_RUNS[kind];
    const each = costRange(low, high);
    return `${label}: ${counted(waiting, ...waits)}, about ${each} each${measured ? '' : ' (a guess until it has run)'}.`;
  }

  // What a switch covers, in numbers: how many albums and artists, how many of them were searched, and what is left.
  function aiGroupText({ albums, albums_searched: searched, albums_waiting: waiting, free = 0, changed, artists, artists_searched: known, artists_waiting: unknown }) {
    const parts = [`${searched} searched`, `${waiting} waiting`, ...(changed ? [`${changed} changed since searched`] : []), ...(free ? [`${free} in a free step first`] : [])];
    return `${counted(albums, 'album', 'albums')}: ${parts.join(', ')}.${artists ? ` ${counted(artists, 'artist', 'artists')}: ${known} searched, ${unknown} waiting.` : ''}`;
  }

  // What a switch's first search will do or did, and what is left of it costs. ``left``: the albums nobody was asked about yet;
  // ``plan``: what one of them costs; ``pausedUntil``: while no key can pay.
  function aiFirstRunText({ state, starts_at: startsAt, items, finished, used_usd: used }, { left, plan, isOn, enabled, automatic, pausedUntil }) {
    const paused = pausedUntil ? ` Paused until ${pausedUntil}.` : '';
    if (state === 'running') return `First search: ${finished} of ${counted(items, 'album', 'albums')} done, ${dollars(used)} used.${paused}`;
    if (state === 'finished') return 'First search finished.';
    const cost = `${counted(left, 'album', 'albums')}, about ${costRange(left * plan.low_usd, left * plan.high_usd)}`;
    if (state === 'scheduled') {
      const start = new Date(startsAt);
      return `First search starts ${start > new Date() ? `at ${start.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })}` : 'once matching is done, usually within a minute'}: ${cost}.${paused}`;
    }
    if (!left) return '';
    if (!automatic) return `Searching what is left: ${cost}.`;
    if (!isOn || !enabled) return `Its first search starts an hour after ${isOn ? 'AI' : 'this'} is turned on: ${cost}.`;
    return `First search ${state === 'stopped' ? 'stopped' : 'not started'}: ${cost}.`;
  }

  // The number and the money a run may use, asked for before it starts; null when it is not approved.
  function askForLimits({ kind, waiting, low_usd: low, high_usd: high, least_limit_usd: least }, openDialog) {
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
      title: label,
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

  // The Enhancement tab: whether AI is on, what each key spent this month, what waits, and the approved runs.
  function mountAlbumResearch(root, form, request, openDialog, aiIs = () => {}) {
    const section = root.querySelector('[data-album-research]');
    const list = section?.querySelector('[data-album-research-keys]');
    if (!list) return () => {};
    let disposed = false;
    let plans = {};
    let waitingFree = 0;  // Albums of the switched groups that a free step holds: no run takes them yet.
    let shown = { enabled: false, automatic: false, runs: [], known: false };
    let running = new Set();
    const error = section.querySelector('[data-album-research-error]');
    const runList = section.querySelector('[data-ai-runs]');
    const csrfToken = String(form.dataset.csrfToken || '');
    const serverSwitch = (name, selector, onSaved) => mountServerSwitch(section.querySelector(selector), error,
      { url: ALBUM_RESEARCH_URL, name, csrfToken, request, onSaved });
    const groups = [
      ['unmatched', '[data-album-research-unmatched]'],
      ['extra_tracks', '[data-album-research-extra]'],
      ['doubtful_matches', '[data-album-research-doubtful]'],
      ['genres', '[data-album-research-genres]'],
    ].map(([name, selector]) => {
      const toggle = section.querySelector(selector);
      const note = toggle.closest('.gallery-switch')?.querySelector('small');
      return { name, toggle, note, about: note?.textContent || '', startNow: section.querySelector(`[data-ai-first-run="${name}"]`), setting: serverSwitch(name, selector, () => load()) };
    });
    const secondSearch = section.querySelector('[data-album-research-second-search]');
    const secondSearchSetting = serverSwitch('second_search', '[data-album-research-second-search]', () => load());
    const line = text => {
      const element = document.createElement('p');
      element.textContent = text;
      return element;
    };
    const buttons = [...section.querySelectorAll('[data-ai-run]')];
    const automaticNote = section.querySelector('[data-ai-automatic]');
    const moreInfo = section.querySelector('[data-ai-more-info]');
    const newAlbums = section.querySelector('[data-ai-new-albums]');
    const listAgain = section.querySelector('[data-page-list-again]');
    const freeAgain = section.querySelector('[data-free-search-again]');
    const day = value => new Date(value).toLocaleDateString(undefined, { day: 'numeric', month: 'long' });
    const hour = value => new Date(value).toLocaleString(undefined, { day: 'numeric', month: 'long', hour: '2-digit', minute: '2-digit' });
    const setDisabled = (button, disabled) => window.ButtonComponent.setDisabled(button, disabled);
    const say = (name, text) => {
      const why = section.querySelector(`[data-ai-why="${name}"]`);
      why.textContent = text;
      why.hidden = !text;
    };

    // ``known``: the server answered. Until then everything is locked and the error above says why.
    const showRuns = ({ enabled, automatic, runs, known = true }) => {
      const aiOff = known ? AI_OFF_WHY : '';
      const canPay = kind => (plans[kind]?.least_limit_usd ?? null) !== null;
      const [noKey, nothing] = [[], []];
      running = new Set(runs.filter(run => run.state === 'running').map(run => run.kind));
      const waiting = Object.values(plans).filter(plan => plan.waiting > 0 && !running.has(plan.kind));
      const newest = runs.find(run => run.kind === 'albums' && run.state !== 'stopped');
      runList.replaceChildren(...[...runs.map(run => aiRunText(run === newest ? { ...run, waiting_free: waitingFree } : run)), ...waiting.map(aiPlanText)].map(line));
      for (const button of buttons) {
        const plan = plans[button.dataset.aiRun];
        const isRunning = running.has(button.dataset.aiRun);
        const { label, button: short = label } = AI_RUNS[button.dataset.aiRun];
        button.textContent = `${isRunning ? 'Stop: ' : ''}${short}`;
        if (short !== label) button.setAttribute('aria-label', `${isRunning ? 'Stop: ' : ''}${label}`);
        const off = !enabled || !(isRunning || (plan?.waiting > 0 && plan.least_limit_usd !== null));
        setDisabled(button, off);
        if (off && enabled) (plan && !canPay(plan.kind) ? noKey : nothing).push(button.dataset.aiRun);
      }
      for (const { name } of groups) {
        const again = `again_${name}`;
        say(name, !enabled ? aiOff : noKey.includes(again) ? `Search again: ${NO_KEY_WHY}` : nothing.includes(again) ? NOTHING_AGAIN_WHY : '');
      }
      const named = (start, kinds) => {
        const labels = kinds.filter(kind => !kind.startsWith('again_')).map(kind => AI_RUNS[kind].label);
        return labels.length ? `${start}${labels.join(', ')}.` : '';
      };
      say('runs', !enabled ? aiOff : [named('No API key on the server for: ', noKey), named('Nothing waits for: ', nothing)].filter(Boolean).join(' '));
      say('second_search', enabled ? '' : aiOff);
      newAlbums.checked = running.has('new_albums');
      newAlbums.disabled = !enabled || !automatic || !canPay('new_albums');
      say('new_albums', !enabled ? aiOff : !automatic ? AUTOMATIC_OFF_WHY : canPay('new_albums') ? '' : NO_KEY_WHY);
    };
    const load = () => request(ALBUM_RESEARCH_URL, { headers: { Accept: 'application/json' } })
      .then(readJson)
      .then(({ keys, enabled, automatic, first_runs: first, plans: found = [], runs = [], notices = [], cap_usd: cap, ...research }) => {
        if (disposed) return;
        const lines = keys.map(key => `${key.name}: ${dollars(key.spent_usd)} of $${cap} this month${
          key.paused_reason ? `. Paused until ${day(key.paused_until)}: ${RESEARCH_PAUSES[key.paused_reason] || 'unavailable'}` : ''}.`);
        if (!keys.length) lines.push('No API key is set.');
        else if (notices.length) lines.push(...notices.map(showLocalTimes));
        else if (enabled && keys.every(key => key.paused_reason)) lines.push('Research is paused: no key can be used now.');
        const { albums: unmatched, free: notLooked = 0 } = research.groups.unmatched;
        if (unmatched) lines.push(`Free searches: ${unmatched - notLooked} of ${counted(unmatched, 'album', 'albums')} not found by matching ${unmatched - notLooked === 1 ? 'is' : 'are'} done.`);
        setDisabled(freeAgain, !unmatched);
        for (const [step, about] of Object.entries(FREE_STEPS)) {
          const albums = research.free_waiting?.[step];
          if (albums) lines.push(`${counted(albums, 'album waits', 'albums wait')} for a free step first: ${about}.`);
        }
        const leftOut = (research.page_lists || []).find(({ state, files_total: total, files_read: read }) => state === 'refused' && total > 0 && read >= total);
        listAgain.hidden = !leftOut;
        setDisabled(listAgain, false);
        if (leftOut) {
          listAgain.dataset.site = leftOut.site;
          listAgain.textContent = `Try ${leftOut.site} again`;
        }
        for (const { site, state, files_total: total, files_read: read, rests_until: rests } of research.page_lists || []) {
          if (state === 'not_loaded') lines.push(`The list of album pages of ${site} is not loaded, so no album is looked up in it. scripts/load_album_page_list.py loads it.`);
          else if (state === 'loading') lines.push(`The list of album pages of ${site} is loading: ${read} of ${counted(total, 'file', 'files')}.`);
          else if (state === 'refused') lines.push(`${site} turns this program away, so albums are not looked up there.`);
          else if (rests) lines.push(`${site} did not let this program in. It is left alone and tried again after ${hour(rests)}; the albums it lists wait for it.`);
        }
        if (research.without_lengths) lines.push(`Confirmed by a release without track lengths: ${counted(research.without_lengths, 'album', 'albums')}.`);
        if (research.discogs_matched || research.discogs_open) {
          lines.push(`Found on Discogs instead: ${counted(research.discogs_matched, 'album', 'albums')}. Found there but not proven: ${research.discogs_open}.`);
        }
        list.replaceChildren(...lines.map(line));
        plans = Object.fromEntries(found.map(plan => [plan.kind, plan]));
        waitingFree = groups.reduce((sum, { name }) => sum + (name !== 'genres' && research[name] === true ? research.groups[name].free || 0 : 0), 0);
        main.show(enabled === true);
        aiIs(enabled === true);
        automaticNote.textContent = automatic
          ? 'Turning a switch on starts its first search an hour later. It asks about each album once, and only your keys\' monthly limit ends it early.'
          : 'Searches that start by themselves are turned off on this server. A switch only chooses what a run you approve covers.';
        moreInfo.textContent = automatic ? `First searches finished: ${groups.filter(({ name }) => name !== 'unmatched' && first[name].state === 'finished').length} of 3.` : '';
        moreInfo.hidden = !automatic;
        const pausedUntil = keys.length && keys.every(key => key.paused_reason) ? day(keys.map(key => key.paused_until).sort()[0]) : '';
        for (const { name, toggle, note, about, startNow, setting } of groups) {
          setting.show(research[name] === true);
          toggle.disabled = !enabled;
          // The look for albums without a genre goes a batch at a time: how far it is, until it is through.
          const looking = name === 'genres' && research.genres_checking ? ` Still looking: ${counted(research.genres_checked || 0, 'album', 'albums')} checked so far.` : '';
          const numbers = research.groups[name];
          const plan = plans[name === 'genres' ? 'genres' : 'albums'];
          const left = numbers.albums_waiting + numbers.free;
          const canPay = (plan?.least_limit_usd ?? null) !== null;
          const firstRun = canPay ? aiFirstRunText(first[name], { left, plan, isOn: research[name], enabled, automatic, pausedUntil }) : '';
          if (note) note.textContent = [about, aiGroupText(numbers) + looking, firstRun].filter(Boolean).join(' ');
          const { state } = first[name];
          startNow.hidden = !(automatic && enabled && research[name] && canPay && (state === 'scheduled' || left > 0 && ['none', 'stopped'].includes(state)));
          setDisabled(startNow, false);
        }
        secondSearchSetting.show(research.second_search === true);
        secondSearch.disabled = !enabled;
        shown = { enabled: enabled === true, automatic: automatic === true, runs };
        showRuns(shown);
      })
      .catch(failure => {
        if (disposed) return;
        showAlert(error, failure.message);
        showRuns(shown);
      });
    const main = serverSwitch('enabled', '[data-ai-enabled]', () => load());

    const post = async (url, body) => readJson(await request(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Album-Haven-CSRF': csrfToken },
      body: JSON.stringify(body),
    }));
    const thenLoad = async work => {
      showAlert(error);
      try {
        await work();
      } catch (failure) {
        if (!disposed) showAlert(error, failure.message);
      }
      if (!disposed) await load();
    };
    const startOrStop = kind => thenLoad(async () => {
      const stopping = running.has(kind);
      const body = stopping ? { kind } : await askForLimits(plans[kind], openDialog);
      if (body) await post(`${AI_RUNS_URL}${stopping ? '/stop' : ''}`, body);
    });
    const onRun = ({ currentTarget: button }) => { setDisabled(button, true); return startOrStop(button.dataset.aiRun); };
    const onNewAlbums = () => { newAlbums.disabled = true; return startOrStop('new_albums'); };
    const onStartNow = ({ currentTarget: button }) => {
      setDisabled(button, true);
      return thenLoad(() => post(AI_FIRST_RUNS_URL, { group: button.dataset.aiFirstRun }));
    };
    const onFreeAgain = () => {
      setDisabled(freeAgain, true);
      return thenLoad(() => post(FREE_STEPS_URL, {}));
    };
    const onListAgain = () => {
      setDisabled(listAgain, true);
      return thenLoad(() => post(LIST_AGAIN_URL, { site: listAgain.dataset.site }));
    };
    listAgain.addEventListener('click', onListAgain);
    freeAgain.addEventListener('click', onFreeAgain);
    buttons.forEach(button => button.addEventListener('click', onRun));
    groups.forEach(({ startNow }) => startNow.addEventListener('click', onStartNow));
    newAlbums.addEventListener('change', onNewAlbums);
    void load();
    return () => {
      disposed = true;
      listAgain.removeEventListener('click', onListAgain);
      freeAgain.removeEventListener('click', onFreeAgain);
      buttons.forEach(button => button.removeEventListener('click', onRun));
      groups.forEach(({ startNow }) => startNow.removeEventListener('click', onStartNow));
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

    const stopWatchRecovery = mountWatchRecovery(root, form, request);
    const paidCovers = [COVER_CHECKS, EDITION_COVERS, TITLE_TRANSLATIONS].map(kind => mountPaidCovers(root, form, request, confirmChange, kind));
    const stopAlbumResearch = mountAlbumResearch(root, form, request, options.openDialog || (settings => showAppFormDialog(settings)),
      enabled => paidCovers.forEach(covers => covers.aiIs(enabled)));
    const tabs = root.querySelector('#server-settings-tabs');
    if (tabs) mountInPageTabs(tabs);
    setButtonDisabled(save, true);
    void load();
    return () => {
      stopWatchRecovery();
      stopAlbumResearch();
      paidCovers.forEach(covers => covers.dispose());
      disposed = true;
      if (pollTimer !== null) unschedule(pollTimer);
    };
  };

})();
