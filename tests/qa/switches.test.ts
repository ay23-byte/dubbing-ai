import { describe, it, expect } from 'vitest';

import { readSwitches, scopeFor, assertSwitchOpen, SWITCH_SCOPES } from '../../server/switches.js';

type SwitchState = Record<(typeof SWITCH_SCOPES)[number], boolean>;
const stateOf = (env: Record<string, string | undefined>) =>
  readSwitches(env).state as SwitchState;
import { HttpError } from '../../server/http.js';

describe('kill switches', () => {
  it('treats only explicit truthy spellings as engaged', () => {
    for (const value of ['1', 'true', 'TRUE', 'yes', 'on', ' on ']) {
      expect(stateOf({ KILL_SWITCH_WRITES: value }).writes, String(value)).toBe(true);
    }
    // A typo must not stop production; it must leave the switch closed and be visible in the config review.
    for (const value of ['', '0', 'false', 'no', 'off', 'maybe', undefined]) {
      expect(stateOf({ KILL_SWITCH_WRITES: value }).writes, String(value)).toBe(false);
    }
  });

  it('reports every scope so a dashboard can show them all', () => {
    expect(Object.keys(readSwitches({}).state).sort()).toEqual([...SWITCH_SCOPES].sort());
  });

  it('maps writes to the narrowest switch that governs them', () => {
    expect(scopeFor('POST', '/api/projects')).toBe('jobs');
    expect(scopeFor('POST', '/api/media/upload')).toBe('uploads');
    expect(scopeFor('POST', '/api/billing/checkout')).toBe('billing');
    expect(scopeFor('PATCH', '/api/workspaces/42')).toBe('writes');
    // Reads are never governed: someone has to be able to look while it is being fixed.
    for (const verb of ['GET', 'HEAD', 'OPTIONS']) {
      expect(scopeFor(verb, '/api/projects')).toBeNull();
      expect(scopeFor(verb, '/api/billing/plans')).toBeNull();
    }
  });

  it('refuses a governed write with 503 KILL_SWITCH_ACTIVE and names the scope', () => {
    const switches = readSwitches({ KILL_SWITCH_JOBS: 'true' });
    let caught: unknown = null;
    try {
      assertSwitchOpen(switches, 'POST', '/api/projects');
    } catch (error) {
      caught = error;
    }
    expect(caught).toBeInstanceOf(HttpError);
    expect((caught as HttpError).status).toBe(503);
    expect((caught as HttpError).code).toBe('KILL_SWITCH_ACTIVE');
    expect((caught as HttpError).details).toEqual({ scope: 'jobs' });
    expect((caught as HttpError).message).toContain('KILL_SWITCH_JOBS');
  });

  it('lets a narrow scope through while the broad switch is open', () => {
    const switches = readSwitches({ KILL_SWITCH_JOBS: 'true' });
    expect(() => assertSwitchOpen(switches, 'POST', '/api/media/upload')).not.toThrow();
    expect(() => assertSwitchOpen(switches, 'GET', '/api/projects')).not.toThrow();
  });

  it('blocks everything writable once KILL_SWITCH_WRITES is engaged', () => {
    const switches = readSwitches({ KILL_SWITCH_WRITES: 'true' });
    for (const [verb, path] of [
      ['POST', '/api/media/upload'],
      ['POST', '/api/billing/checkout'],
      ['DELETE', '/api/projects/7'],
    ]) {
      expect(() => assertSwitchOpen(switches, verb, path), `${verb} ${path}`).toThrow(/kill switch/);
    }
    expect(() => assertSwitchOpen(switches, 'GET', '/api/projects/7')).not.toThrow();
  });
});
