'use strict';

// How the Chrome helpers name an error in a public log: by its code, else its class. Never by its message, which can
// hold a full local path or a whole command line. execFile reports its own timeout as a kill without a code.
function errorLabel(error) {
  if (typeof error?.code === 'number') return `exit ${error.code}`;
  return String(error?.code || (error?.killed ? 'ETIMEDOUT' : error?.name) || 'Error');
}

module.exports = { errorLabel };
