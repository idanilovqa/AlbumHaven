(() => {
  const originalFetch = window.fetch.bind(window);
  const safeMethods = new Set(['GET', 'HEAD', 'OPTIONS']);
  const csrfCookieName = '__Host-album_haven_csrf';

  const readCookie = (name) => {
    for (const part of String(document.cookie || '').split(';')) {
      const separator = part.indexOf('=');
      if (separator < 0) continue;
      const key = part.slice(0, separator).trim();
      if (key !== name) continue;
      try {
        return decodeURIComponent(part.slice(separator + 1));
      } catch (_error) {
        return '';
      }
    }
    return '';
  };

  const readSessionCsrfCookie = () => readCookie(csrfCookieName);
  window.readSessionCsrfCookie = readSessionCsrfCookie;

  // The browser finishes an unread body by itself only when the answer may be stored. An unread
  // no-store one keeps its request open, and a large one its connection, so a copy is read to the
  // end here, whether or not the caller ever reads its own.
  const fetchSameOrigin = async (input, init) => {
    const response = await originalFetch(input, init);
    if (response?.body && /\bno-store\b/i.test(response.headers.get('Cache-Control') || '')) {
      response.clone().arrayBuffer().catch(() => {});
    }
    return response;
  };

  const fetchSameOriginRead = async (input, init) => {
    try {
      return await fetchSameOrigin(input, init);
    } catch (error) {
      if (error?.name !== 'TypeError') throw error;
      return fetchSameOrigin(input, init);
    }
  };

  // The password and the code go to the server once, from this dialog; nothing keeps them. False when the person cancels.
  const confirmIdentity = async () => {
    if (typeof showAppFormDialog !== 'function') return false;
    const needs = await window.fetch('/account/confirm-identity')
      .then((response) => (response.ok ? response.json() : null)).catch(() => null);
    const codeField = needs?.code_needed
      ? '<label class="identity-confirmation-field"><span>Code from your authenticator app</span>'
        + '<input name="code" inputmode="numeric" autocomplete="one-time-code" maxlength="20" required></label>' : '';
    let confirmOnEnter;
    return showAppFormDialog({
      title: 'Confirm it\u2019s you',
      description: 'This change asks for your password when you last confirmed over 10 minutes ago.',
      contentHtml: '<label class="identity-confirmation-field"><span>Current password</span>'
        + '<input type="password" name="password" autocomplete="current-password" required></label>' + codeField,
      submitLabel: 'Confirm',
      onMount(content) {
        content.addEventListener('keydown', confirmOnEnter = (event) => {
          if (event.key !== 'Enter') return;
          event.preventDefault();
          document.getElementById('app-form-submit').click();
        });
      },
      onClose(content) { content.removeEventListener('keydown', confirmOnEnter); },
      async onSubmit(content) {
        const password = content.querySelector('[name="password"]').value;
        const code = content.querySelector('[name="code"]')?.value.trim();
        if (!password) throw new Error('Enter your current password.');
        if (code === '') throw new Error('Type the 6-digit code the app shows.');
        const response = await window.fetch('/account/confirm-identity', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(code ? { password, code } : { password }),
        });
        if (response.ok) return true;
        const refused = await response.json().catch(() => null);
        throw new Error(refused?.detail || 'This could not be checked. Try again shortly.');
      },
    }).then(Boolean);
  };

  window.fetch = (input, init) => {
    const requestInit = init && typeof init === 'object' ? init : undefined;
    const method = String(requestInit?.method || input?.method || 'GET').toUpperCase();
    let url;
    try {
      url = new URL(input?.url ?? input, window.location.href);
    } catch (_error) {
      return originalFetch(input, init);
    }
    if (safeMethods.has(method)) {
      return url.origin === window.location.origin
        ? fetchSameOriginRead(input, init)
        : originalFetch(input, init);
    }
    if (url.origin !== window.location.origin) return originalFetch(input, init);
    const send = () => {
      const csrfToken = readSessionCsrfCookie();
      if (!csrfToken) return fetchSameOrigin(input, init);
      const headers = new Headers(requestInit?.headers || input?.headers || undefined);
      headers.set('X-Album-Haven-CSRF', csrfToken);
      return fetchSameOrigin(input, {
        ...(requestInit || {}),
        credentials: requestInit?.credentials ?? input?.credentials ?? 'same-origin',
        headers,
      });
    };
    // Owner (11-09): writes failed now and then when the page's token was missing or out of date. The server
    // refuses such a write before any work and sends the session's current token, so it is retried once.
    // A Request input or a streamed body cannot be sent twice.
    const replayable = !(typeof Request === 'function' && input instanceof Request)
      && !(typeof ReadableStream === 'function' && requestInit?.body instanceof ReadableStream);
    const refusal = (response) => (
      replayable && response?.status === 403 && typeof response.clone === 'function'
        ? response.clone().json().catch(() => null) : null
    );
    // Live change events wait while this tab's own writes are in flight, including the one retry.
    const write = () => {
      window.albumHavenWritesInFlight = Number(window.albumHavenWritesInFlight || 0) + 1;
      const settle = () => { window.albumHavenWritesInFlight -= 1; };
      return send().then(async (response) => (
        (await refusal(response))?.detail === 'CSRF validation failed.' ? send() : response
      )).finally(settle);
    };
    // A change that needs a recent confirmation was refused before any work: ask, then send it again once.
    return write().then(async (response) => (
      (await refusal(response))?.confirm_identity === true && await confirmIdentity() ? write() : response
    ));
  };
})();
