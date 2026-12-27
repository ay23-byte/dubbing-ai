import { execFileSync } from 'node:child_process';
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

  it('keeps the dependency licence inventory current and free of denied licences (rule R8)', () => {
    // Fails when a dependency is added without regenerating the inventory, or when a dependency
    // carries a licence this product cannot ship (AGPL/GPL/SSPL/BUSL/CC-BY-NC/unlicensed).
    const output = execFileSync(process.execPath, ['scripts/license-inventory.mjs', '--check'], {
      cwd: ROOT,
      encoding: 'utf8',
    });
    expect(output).toContain('no denied licences');
  });

  it('installs reproducibly from committed lockfiles (rule R9)', () => {
    const lock = JSON.parse(readFileSync(join(ROOT, 'package-lock.json'), 'utf8'));

    // The Python lock must pin every requirement exactly.
    const pythonLock = readFileSync(join(ROOT, 'worker', 'requirements.lock.txt'), 'utf8');
    const pinned = pythonLock.split('\n').filter((line) => line.trim() && !line.startsWith('#'));
    expect(pinned.length).toBeGreaterThan(10);
    for (const line of pinned) expect(line).toMatch(/^[A-Za-z0-9._-]+==\d+\.\d+/);
    // ...and the tested environment must actually match it.
    // Phase 11 moved fastapi off 0.115.6, which pinned starlette<0.42 — a version with eight advisories.
    expect(pinned).toContain('fastapi==0.168.5');
    expect(pinned).toContain('starlette==1.11.2');

    /**
     * Minimal semver range check: enough for `^x.y.z`, `~x.y.z` and exact pins, which is all this
     * manifest uses. `^0.y.z` is treated as a minor-locked range (npm's rule for 0.x).
     */
    const satisfies = (range: string, version: string): boolean => {
      const [major, minor, patch] = version.split('.').map(Number);
      if (range.startsWith('^') || range.startsWith('~')) {
        const [rMajor, rMinor, rPatch] = range.slice(1).split('.').map(Number);
        const compatible =
          range.startsWith('~') || rMajor === 0
            ? major === rMajor && minor === rMinor
            : major === rMajor && minor > rMinor;
        return compatible || (major === rMajor && minor === rMinor && patch >= rPatch);
      }
      return range === version;
    };

    const manifest = JSON.parse(readFileSync(join(ROOT, 'package.json'), 'utf8'));
    for (const [name, range] of Object.entries(manifest.dependencies ?? {})) {
      // No floating specifiers: `*`, `latest`, or git/url dependencies (a tag can move under us).
      expect(String(range), `${name} must not float`).not.toMatch(/^(\*|latest$)|git\+|https?:/);
      const locked = lock.packages?.[`node_modules/${name}`]?.version;
      expect(locked, `${name} is missing from package-lock.json`).toBeTruthy();
      expect(satisfies(String(range), String(locked)), `${name}@${locked} does not satisfy ${range}`).toBe(true);
    }
  });

  it('exposes no wildcard-origin or service-role client helper under api/', () => {
    for (const file of entrypoints()) {
      const source = readFileSync(file, 'utf8');
      expect(source).not.toMatch(/'\*'|"\*"/);
    }
  });
});
