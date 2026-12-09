/* Reusable editor page footer. The owning controller supplies state and actions. */
(function (scope) {
  'use strict';
  const ButtonComponent = typeof module !== 'undefined' && module.exports ? require('./button-component.js') : scope.ButtonComponent;

  // A page's own actions: Refresh in the left slot, others before Cancel and Save. Each dispatches by its key.
  const renderPageAction = item => ButtonComponent.renderButton({ label: item.label, variant: 'secondary', className: 'button-secondary',
    disabled: item.disabled === true, attributes: { ...item.attributes, 'data-editor-footer-action': item.key } });

  // An action the page does not offer (showReset: false, no onRetry, secondary: false, primary: false) is not rendered.
  function mountFooter(container, options = {}) {
    const primary = options.primary === false ? null : options.primary || {};
    const secondary = options.secondary === false ? null : options.secondary || {};
    const leadingActions = [].concat(options.leadingActions || []);
    const actions = [].concat(options.actions || []);
    container.innerHTML = `<footer class="editor-footer" data-editor-footer>
      ${options.showReset === false ? '' : ButtonComponent.renderButton({ label: options.resetLabel || 'Reset', variant: 'secondary', action: 'reset', className: 'button-secondary editor-footer-reset background-reset', attributes: { 'data-editor-footer-action': 'reset', 'data-background-reset': true } })}
      ${leadingActions.map(renderPageAction).join('')}
      ${options.status ? `<p class="editor-footer-status" role="status">${String(options.status).replace(/[&<>"']/g, character => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[character]))}</p>` : ''}
      <div class="editor-footer-actions">${options.onRetry ? ButtonComponent.renderButton({ label: 'Try again', variant: 'secondary', action: 'retry', className: 'button-secondary', attributes: { 'data-editor-footer-action': 'retry', 'data-background-retry': true, hidden: true } }) : ''}
        ${actions.map(renderPageAction).join('')}
        ${secondary ? ButtonComponent.renderButton({ label: secondary.label || 'Cancel', variant: 'secondary', quiet: true, action: 'secondary', className: 'button-secondary', attributes: { 'data-editor-footer-action': 'secondary', 'data-background-cancel': true, ...secondary.attributes } }) : ''}
        ${primary ? ButtonComponent.renderButton({ label: primary.label || 'Save', variant: 'primary', action: 'primary', className: 'background-save', attributes: { 'data-editor-footer-action': 'primary', 'data-background-save': true, disabled: !options.canSave, ...primary.attributes } }) : ''}</div>
    </footer>`;
    // One element or several, kept in the given order before the footer's own controls.
    const leading = [].concat(options.leadingElement || []).filter(Boolean);
    if (leading.length) container.querySelector('[data-editor-footer]').prepend(...leading);
    const pageActions = new Map([...leadingActions, ...actions].map(item => [item.key, item]));
    const click = event => {
      const button = event.target?.closest?.('[data-editor-footer-action]');
      const action = button?.getAttribute('data-editor-footer-action');
      if (action === 'reset') options.onReset?.();
      else if (action === 'retry') options.onRetry?.();
      else if (action === 'secondary') secondary?.action?.();
      else if (action === 'primary' && !button.disabled) primary?.action?.();
      else if (pageActions.has(action) && !button.disabled) pageActions.get(action).action?.();
    };
    container.addEventListener?.('click', click);
    return () => container.removeEventListener?.('click', click);
  }

  const api = { mountFooter };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (scope) scope.EditorPage = api;
})(typeof window !== 'undefined' ? window : null);
