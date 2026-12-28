/**
 * Emergency switches (Phase 17.13).
 *
 * An operator needs a way to stop the expensive or dangerous half of the product without a deploy. Three
 * switches exist, they are environment variables, and each one closes a *write* — never a read:
 *
 *   KILL_SWITCH_WRITES=true         every non-GET request is refused (use when the database is in doubt)
 *   KILL_SWITCH_JOBS=true           new dubbing jobs are refused; running jobs continue and finish
 *   KILL_SWITCH_UPLOADS=true        new uploads are refused; existing media is still served
 *   KILL_SWITCH_BILLING=true        checkout and plan changes are refused; webhooks still apply entitlements
 *
 * Two decisions worth stating:
 *
 *   1. **Reads stay open.** Someone has to be able to look at what is happening while it is being fixed;
 *      a switch that takes the dashboard down with it is a switch nobody dares pull.
 *   2. **The refusal is a 503 with a code, not a 500 and not a dropped connection.** The client can tell
 *      "we are deliberately not taking work right now" from "we are broken", and the log line says which
 *      switch fired, so an operator reading the log knows that the refusal was the plan.
 *
 * Scopes are derived from the route and method rather than added by hand to 40 handlers: a handler added
 * tomorrow is covered without anyone remembering to cover it.
 */

import { HttpError } from './http.js';

export const SWITCH_SCOPES = ['writes', 'jobs', 'uploads', 'billing'];

const ENV_BY_SCOPE = {
  writes: 'KILL_SWITCH_WRITES',
  jobs: 'KILL_SWITCH_JOBS',
  uploads: 'KILL_SWITCH_UPLOADS',
  billing: 'KILL_SWITCH_BILLING',
};

const WRITE_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);

/** True for `1`, `true`, `yes`, `on` — anything else, including a typo, leaves the switch closed. */
function truthy(value) {
  return ['1', 'true', 'yes', 'on'].includes(String(value ?? '').trim().toLowerCase());
}

export function readSwitches(env = process.env) {
  const state = {};
  for (const scope of SWITCH_SCOPES) {
    state[scope] = truthy(env[ENV_BY_SCOPE[scope]]);
  }
  return {
    state,
    // A reason is what gets logged and returned; it names the variable to unset.
    reasonFor(scope) {
      return `the ${scope} kill switch is engaged (${ENV_BY_SCOPE[scope]}=true); this is deliberate, not an outage`;
    },
    open(scope) {
      return !state[scope];
    },
  };
}

/**
 * Which switch, if any, governs this request.
 *
 * Order matters: the broad switches are checked first so pulling `KILL_SWITCH_WRITES` cannot be undone by a
 * narrower route. `GET`/`HEAD`/`OPTIONS` are never governed — reads stay open by design.
 */
export function scopeFor(method, path) {
  const verb = String(method ?? 'GET').toUpperCase();
  if (!WRITE_METHODS.has(verb)) return null;
  const route = String(path ?? '');
  if (/(^|\/)billing(\/|$)|\/checkout|\/subscription|\/credit-packs/.test(route)) return 'billing';
  if (/upload/.test(route)) return 'uploads';
  if (/(^|\/)jobs(\/|$)|\/projects(\/|$)/.test(route) && verb === 'POST') return 'jobs';
  return 'writes';
}

/** Throws the documented 503 if the governing switch is engaged. Called from the kernel. */
export function assertSwitchOpen(switches, method, path, log = null) {
  const scope = scopeFor(method, path);
  if (!scope) return null;
  // A narrower scope engaged is enough to refuse; the broad one is checked too, so order cannot be relied on.
  const fired = ['writes', scope].find((candidate) => !switches.open(candidate));
  if (!fired) return null;
  const reason = switches.reasonFor(fired);
  if (log?.warn) log.warn('switch.engaged', { scope: fired, method, path: String(path ?? '').split('?')[0] });
  throw new HttpError(503, 'KILL_SWITCH_ACTIVE', reason, { scope: fired });
}
