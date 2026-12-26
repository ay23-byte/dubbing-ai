import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join, relative, sep } from 'node:path';
import { describe, expect, it } from 'vitest';

/**
 * Deployment configuration guards.
 *
 * D-21: `vercel.json` used to install with `npm install --ignore-scripts`, which can resolve a
 * dependency tree that does not match the committed lockfile. A lockfile-exact install
 * (`npm ci --ignore-scripts`) is verified locally: clean install + `npm run build` succeed.
 *
 * Every `api/**` entrypoint must stay a thin adapter over `server/`: no request parsing, no
 * credential access, no Supabase client construction inside the entrypoint itself.
 */

const ROOT = join(import.meta.dirname, '..');

function entrypoints(dir = join(ROOT, 'api')): string[] {
  const out: string[] = [];
  for (const entry of readdirSync(dir)) {
    const path = join(dir, entry);
    if (statSync(path).isDirectory()) out.push(...entrypoints(path));
    else if (entry.endsWith('.js')) out.push(path);
  }
  return out;
}

describe('deployment configuration', () => {
  it('installs from the lockfile on Vercel (D-21 regression)', () => {
    const config = JSON.parse(readFileSync(join(ROOT, 'vercel.json'), 'utf8'));
    expect(config.installCommand).toBe('npm ci --ignore-scripts');
  });

  it('keeps every api entrypoint a thin adapter over server/', () => {
    const files = entrypoints();
    expect(files.length).toBeGreaterThan(8);
    for (const file of files) {
      const relativePath = relative(ROOT, file).split(sep).join('/');
      const source = readFileSync(file, 'utf8');
      expect(source, `${relativePath} must import from server/`).toMatch(/from '(?:\.\.\/)+server\//);
      expect(source, `${relativePath} must not touch the request directly`).not.toMatch(/\breq\b|\(request, response\)/);
      expect(source, `${relativePath} must not build a Supabase client (D-08)`).not.toMatch(/createClient|SERVICE_ROLE/);
      expect(source, `${relativePath} must not set CORS headers (D-08)`).not.toMatch(/Access-Control-Allow-Origin/);
      expect(source.length, `${relativePath} is too large to be a thin adapter`).toBeLessThan(2048);
    }
  });

  it('exposes no wildcard-origin or service-role client helper under api/', () => {
    for (const file of entrypoints()) {
      const source = readFileSync(file, 'utf8');
      expect(source).not.toMatch(/'\*'|"\*"/);
    }
  });
});
