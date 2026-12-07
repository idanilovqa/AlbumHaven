// Loaded first on every mount page: what the SDK's in-page checks share.
window.componentSdk = {
  // A short, readable name for an element in a failure message.
  describe(element) {
    if (!element) return 'nothing';
    const role = element.getAttribute('role');
    const name = element.getAttribute('aria-label') || element.textContent.trim().replace(/\s+/g, ' ').slice(0, 40);
    return `${element.tagName.toLowerCase()}${element.id ? `#${element.id}` : ''}${[...element.classList].map((name) => `.${name}`).join('')}${role ? `[role=${role}]` : ''}${name ? ` "${name}"` : ''}`;
  },
};
