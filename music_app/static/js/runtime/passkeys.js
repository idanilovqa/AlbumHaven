// Passkeys: the browser has the device check a fingerprint, face or PIN. Only its signed answer reaches the server.
(() => {
  const bytes = (text) => Uint8Array.from(atob(text.replace(/-/g, '+').replace(/_/g, '/')), (mark) => mark.charCodeAt(0));
  const text = (buffer) => btoa(String.fromCharCode(...new Uint8Array(buffer)))
    .replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  const known = (credentials) => (credentials || []).map((credential) => ({ ...credential, id: bytes(credential.id) }));

  const ask = async (request) => {
    try {
      return await request();
    } catch (error) {
      if (error?.name === 'InvalidStateError') throw new Error('This device already has a passkey for your account.');
      throw new Error('No passkey was used. Try again.');
    }
  };
  const answer = (credential, response) => ({
    id: credential.id, rawId: text(credential.rawId), type: credential.type, clientExtensionResults: {},
    response: { clientDataJSON: text(credential.response.clientDataJSON), ...response },
  });

  window.AlbumHavenPasskeys = {
    // A passkey works only at the address it was made for.
    available: (host) => Boolean(host) && window.location.hostname === host
      && typeof window.PublicKeyCredential === 'function' && Boolean(window.navigator?.credentials),

    async create(options) {
      const credential = await ask(() => window.navigator.credentials.create({ publicKey: {
        ...options, challenge: bytes(options.challenge), user: { ...options.user, id: bytes(options.user.id) },
        excludeCredentials: known(options.excludeCredentials),
      } }));
      return answer(credential, {
        attestationObject: text(credential.response.attestationObject),
        transports: credential.response.getTransports?.() || [],
      });
    },

    async use(options) {
      const credential = await ask(() => window.navigator.credentials.get({ publicKey: {
        ...options, challenge: bytes(options.challenge), allowCredentials: known(options.allowCredentials),
      } }));
      const { authenticatorData, signature, userHandle } = credential.response;
      return answer(credential, {
        authenticatorData: text(authenticatorData), signature: text(signature),
        ...(userHandle ? { userHandle: text(userHandle) } : {}),
      });
    },
  };
})();
