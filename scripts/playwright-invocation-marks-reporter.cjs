'use strict';

// Playwright's main-process marks of one functional invocation (scripts/ci/invocation-marks.cjs). Listed last,
// so its onEnd runs after every other reporter's, the blob report's included.
const { markInvocation } = require('./ci/invocation-marks.cjs');

class InvocationMarksReporter {
  constructor() {
    this.lastTestEndedAt = null;
    markInvocation('playwright-reporters-created');
  }

  onBegin() {
    markInvocation('playwright-begin');
  }

  onTestBegin() {
    if (this.lastTestEndedAt === null) markInvocation('first-test-begin');
  }

  onTestEnd() {
    this.lastTestEndedAt = Date.now();
  }

  onEnd() {
    if (this.lastTestEndedAt !== null) markInvocation('last-test-end', { at: this.lastTestEndedAt });
    markInvocation('reporters-ended');
  }

  onExit() {
    markInvocation('playwright-exit');
  }

  printsToStdio() {
    return false;
  }
}

module.exports = InvocationMarksReporter;
