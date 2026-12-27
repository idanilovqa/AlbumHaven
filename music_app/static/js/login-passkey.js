(() => {
  'use strict';

  // "Sign in with a passkey" on the sign-in page and on the code page. Hidden where the browser has no passkeys.
  const form = document.querySelector('.login-form');
  const area = document.querySelector('[data-passkey-host]');
  const button = document.querySelector('[data-passkey-sign-in]');
  const passkeys = window.AlbumHavenPasskeys;
  if (!form || !area || !button || !passkeys?.available(area.dataset.passkeyHost)) return;
  area.hidden = false;
  const withoutPasskeys = document.querySelector('[data-without-passkeys]');
  if (withoutPasskeys) withoutPasskeys.hidden = true;

  const token = form.querySelector('input[name="csrf_token"]');
  const failure = document.querySelector('.login-alert');
  const json = { headers: { Accept: 'application/json' }, credentials: 'same-origin', redirect: 'error' };
  const useToken = (body) => { if (typeof body?.csrf_token === 'string') token.value = body.csrf_token; };

  const signIn = async () => {
    // The one-time token is the question the passkey signs, so an old page gets a new one first.
    const page = await window.fetch('/login', json);
    if (!page.ok) throw new Error('Sign-in is temporarily unavailable.');
    useToken(await page.json());
    const challenge = window.btoa(token.value).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
    const credential = await passkeys.use({
      challenge, rpId: area.dataset.passkeyHost, userVerification: 'required', timeout: 60000,
    });
    const reply = await window.fetch('/login/passkey', { ...json, method: 'POST', body: new URLSearchParams({
      credential: JSON.stringify(credential), csrf_token: token.value,
      return_to: form.querySelector('input[name="return_to"]').value,
    }) });
    const body = await reply.json().catch(() => null);
    if (reply.ok && typeof body?.redirect === 'string') return body.redirect;
    useToken(body);
    throw new Error('That passkey was not accepted. Try again, or sign in another way.');
  };

  button.addEventListener('click', async () => {
    if (button.disabled) return;
    button.disabled = true;
    failure.hidden = true;
    try {
      const address = await signIn();
      window.AlbumHavenStartupProgress?.show(25);
      window.location.assign(address);
    } catch (error) {
      failure.querySelector('.on-page-alert__message').textContent = error.message;
      failure.hidden = false;
      button.disabled = false;
    }
  });
  window.addEventListener('pageshow', () => { button.disabled = false; });
})();
