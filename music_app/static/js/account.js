(() => {
  'use strict';

  // Writes go through the page's own fetch, which adds the session's token and asks "Confirm it's you" when needed.
  async function changeTwoStep(path, body) {
    const response = await window.fetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {}),
    });
    const answer = await response.json().catch(() => null);
    if (!response.ok) throw new Error(answer?.detail || 'This could not be changed. Try again shortly.');
    return answer;
  }

  async function saveRecoveryCodes(codes) {
    const text = `Album Haven recovery codes\n\n${codes.join('\n')}\n`;
    await window.showAppFormDialog({
      title: 'Save your recovery codes',
      submitLabel: 'I saved them',
      cancelLabel: 'Close',
      contentHtml: '<p class="two-step-note">If you lose your phone, one of these signs you in. Each works once. They are shown only now.</p>'
        + `<div class="two-step-codes">${codes.map((code) => `<code>${code}</code>`).join('')}</div>`
        + '<div class="two-step-copy"><button type="button" class="button ui-button ui-button--secondary ui-button--small" data-copy><span class="ui-button__content">Copy</span></button>'
        + '<button type="button" class="button ui-button ui-button--secondary ui-button--small" data-download><span class="ui-button__content">Download</span></button>'
        + '<button type="button" class="button ui-button ui-button--secondary ui-button--small" data-print><span class="ui-button__content">Print</span></button></div>',
      onMount(content) {
        const copy = content.querySelector('[data-copy]');
        copy.addEventListener('click', async () => {
          let copied = true;
          try { await window.navigator.clipboard.writeText(text); } catch (_error) { copied = false; }
          copy.querySelector('span').textContent = copied ? 'Copied' : 'Select the codes to copy them';
        });
        content.querySelector('[data-download]').addEventListener('click', () => {
          const link = window.document.createElement('a');
          link.href = `data:text/plain;charset=utf-8,${encodeURIComponent(text)}`;
          link.download = 'album-haven-recovery-codes.txt';
          link.click();
        });
        content.querySelector('[data-print]').addEventListener('click', () => {
          const page = window.document.createElement('iframe');
          page.hidden = true;
          page.srcdoc = `<pre style="font-size:16pt">${text}</pre>`;
          page.addEventListener('load', () => page.contentWindow.print());
          content.append(page);
        });
      },
    });
  }

  async function setUpAuthenticator() {
    const { key, picture } = await changeTwoStep('/account/authenticator/begin');
    const done = await window.showAppFormDialog({
      title: 'Set up your authenticator app',
      submitLabel: 'Turn on',
      submitOnEnter: true,
      contentHtml: '<ol class="two-step-steps"><li>In your authenticator app, add an account and choose <b>Other</b>.</li>'
        + '<li>Scan this picture. The account is called <b>Album Haven</b>.</li></ol>'
        + `<img class="two-step-qr" alt="Picture to scan with your authenticator app" src="${picture}">`
        + `<p class="two-step-note">Can\u2019t scan? Type this key: <code>${key.match(/.{1,4}/g).join(' ')}</code></p>`
        + '<label class="identity-confirmation-field"><span>Code from the app</span><input inputmode="numeric" autocomplete="one-time-code" maxlength="20"></label>',
      onSubmit(content) {
        const code = content.querySelector('input').value.trim();
        if (!code) throw new Error('Type the 6-digit code the app shows.');
        return changeTwoStep('/account/authenticator/finish', { code });
      },
    });
    if (done?.recovery_codes?.length) await saveRecoveryCodes(done.recovery_codes);
    return Boolean(done);
  }

  async function addPasskey() {
    const passkey = await window.AlbumHavenPasskeys.create(await changeTwoStep('/account/passkeys/begin'));
    const { recovery_codes: codes } = await changeTwoStep('/account/passkeys/finish', { passkey });
    if (codes.length) await saveRecoveryCodes(codes);
    return true;
  }

  async function renamePasskey({ passkeyId, passkeyName, passkeyNameLength }) {
    return Boolean(await window.showAppFormDialog({
      title: 'Rename passkey',
      submitLabel: 'Rename',
      submitOnEnter: true,
      contentHtml: '<label class="identity-confirmation-field"><span>Name</span><input autocomplete="off"></label>',
      onMount(content) {
        const input = content.querySelector('input');
        input.maxLength = Number(passkeyNameLength);
        input.value = passkeyName;
      },
      onSubmit: (content) => changeTwoStep(
        `/account/passkeys/${passkeyId}/rename`, { name: content.querySelector('input').value }),
    }));
  }

  const twoStepActions = {
    'add-passkey': addPasskey,
    'rename-passkey': renamePasskey,
    async 'remove-passkey'({ passkeyId, passkeyName }) {
      if (!window.confirm(`Remove the passkey \u201c${passkeyName}\u201d? It no longer signs you in. If nothing else is left, your password alone will.`)) return false;
      return changeTwoStep(`/account/passkeys/${passkeyId}/remove`);
    },
    'set-up': setUpAuthenticator,
    async 'turn-off'(_details, section) {
      if (!window.confirm(section.querySelector('[data-two-step-action="remove-passkey"]')
        ? 'Turn off the authenticator app? Signing in with your password will then need a passkey or a recovery code.'
        : 'Turn off two-step sign-in? Your password alone will sign you in, and your recovery codes stop working.')) return false;
      return changeTwoStep('/account/authenticator/turn-off');
    },
    async 'new-codes'() {
      if (!window.confirm('Get new recovery codes? The old ones stop working.')) return false;
      await saveRecoveryCodes((await changeTwoStep('/account/recovery-codes')).recovery_codes);
      return true;
    },
  };

  function bindTwoStep(section) {
    const passkeys = section?.querySelector('[data-passkey-host]');
    if (passkeys && window.AlbumHavenPasskeys?.available(passkeys.dataset.passkeyHost)) {
      passkeys.hidden = false;
      const withoutPasskeys = section.querySelector('[data-without-passkeys]');
      if (withoutPasskeys) withoutPasskeys.hidden = true;
    }
    section?.addEventListener('click', async (event) => {
      const button = event.target.closest('[data-two-step-action]');
      if (!button || button.disabled) return;
      const alert = section.querySelector('[data-two-step-error]');
      alert.hidden = true;
      button.disabled = true;
      try {
        // The page shows what the server now holds, other devices included.
        if (await twoStepActions[button.dataset.twoStepAction](button.dataset, section)) window.location.reload();
      } catch (error) {
        alert.querySelector('.on-page-alert__message').textContent = error.message;
        alert.hidden = false;
      } finally {
        button.disabled = false;
      }
    });
  }

  function mount(root) {
  const document = root;
  const cleanup = () => {};

  document.querySelectorAll('[data-password-toggle]').forEach((button) => {
    button.addEventListener('click', () => {
      const input = document.getElementById
        ? document.getElementById(button.dataset.passwordToggle || '')
        : document.querySelector(`[id="${button.dataset.passwordToggle || ''}"]`);
      if (!input) return;
      const revealing = input.type === 'password';
      input.type = revealing ? 'text' : 'password';
      button.textContent = revealing ? 'Hide' : 'Show';
      button.setAttribute('aria-pressed', String(revealing));
      input.focus();
    });
  });

  bindTwoStep(document.querySelector('[data-two-step]'));

  const form = document.querySelector('[data-password-form]');
  if (!form) return cleanup;
  const password = form.querySelector('[name="new_password"]');
  const confirmation = form.querySelector('[name="confirm_password"]');
  const error = form.querySelector('[data-password-match-error]');

  const validateMatch = () => {
    if (!password || !confirmation || !error) return true;
    const matches = password.value === confirmation.value;
    confirmation.setCustomValidity(matches ? '' : 'Passwords do not match.');
    error.textContent = matches ? '' : 'Passwords do not match.';
    return matches;
  };

  confirmation?.addEventListener('input', validateMatch);
  password?.addEventListener('input', () => {
    if (confirmation?.value) validateMatch();
  });
  form.addEventListener('submit', (event) => {
    if (!validateMatch()) event.preventDefault();
  });
  return cleanup;
  }
  window.AlbumHavenMountAccount = mount;
  // Existing standalone consumers still work; the Settings controller owns mounting in the shared host.
  if (!document.querySelector('[data-settings-host]')) mount(document);
})();
