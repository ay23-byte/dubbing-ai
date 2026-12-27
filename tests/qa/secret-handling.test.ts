import { describe, expect, it } from 'vitest';
import { execFileSync } from 'node:child_process';
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join, relative } from 'node:path';

/**
 * Phase 11 — secret handling audit, executed rather than asserted in prose.
 *
 * The repository is scanned the way a code-reviewer would scan it: every tracked text file is matched
 * against the shapes credentials actually take. Two rules are enforced:
 *
 *   1. no credential material in tracked files, including test fixtures and documentation;
 *   2. nothing secret may reach the browser bundle — a `VITE_`-prefixed variable is inlined into client
 *      JavaScript at build time, so a provider key with that prefix is a published key.
 *
 * When a pattern is added here it stays: a false positive is fixed by changing the code, not the test.
 */
const ROOT = join(__dirname, '..', '..');

const SKIP_DIRS = new Set([
  '.git', 'node_modules', 'dist', 'build', 'coverage', '.venv', '__pycache__', '.pytest_cache',
  'docs/phase11/acceptance', 'test-results', 'playwright-report',
]);

function trackedFiles(): string[] {
  const out = execFileSync('git', ['ls-files'], { cwd: ROOT, encoding: 'utf8' });
  return out.split('\n').filter(Boolean).filter((file) => {
    if (!/\.(js|mjs|cjs|ts|tsx|jsx|json|md|ya?ml|toml|ini|cfg|env|example|py|sql|sh)$/.test(file)) return false;
    const absolute = join(ROOT, file);
    try {
      if (statSync(absolute).size > 512 * 1024) return false;
    } catch {
      return false;
    }
    return !SKIP_DIRS.has(file.split('/')[0] ?? '') && !SKIP_DIRS.has(file.split('/').slice(0, 2).join('/'));
  });
}

interface Rule {
  name: string;
  pattern: RegExp;
  /** Files that legitimately contain the pattern (they are about detecting it). */
  allow?: RegExp;
}

const RULES: Rule[] = [
  { name: 'AWS access key id', pattern: /\bAKIA[0-9A-Z]{16}\b/ },
  { name: 'private key block', pattern: /-----BEGIN (?:RSA |EC |OPENSSH |PGP )?PRIVATE KEY-----/ },
  { name: 'Stripe live secret key', pattern: /\bsk_live_[0-9A-Za-z]{10,}/ },
  { name: 'Stripe live publishable key', pattern: /\bpk_live_[0-9A-Za-z]{10,}/ },
  { name: 'Stripe webhook secret', pattern: /\bwhsec_[0-9A-Za-z]{10,}/ },
  { name: 'ElevenLabs key', pattern: /\bsk_[0-9a-f]{32,}\b/ },
  { name: 'Google API key', pattern: /\bAIza[0-9A-Za-z_-]{30,}\b/ },
  { name: 'OpenAI key', pattern: /\bsk-[A-Za-z0-9]{32,}\b/ },
  { name: 'Supabase service role JWT', pattern: /\beyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9\.[\w-]{20,}\.[\w-]{20,}/ },
  {
    // A DSN with an inline password is only a finding when it points at something that is not the local
    // development database: `docker-compose.yml` and the worker's test fixtures use the documented
    // `dubverse:dubverse@postgres` pair, which is a local service, not a credential.
    name: 'credential in a non-local connection string',
    pattern: /postgres(?:ql)?:\/\/(?!dubverse:dubverse@)([^\s'"@:]+):([^\s'"@]{6,})@(?!localhost|127\.0\.0\.1|postgres:|db:)/,
  },
  { name: 'placeholder that someone will fill in later', pattern: /(?:api[_-]?key|secret|password)\s*[:=]\s*['"][A-Za-z0-9+/]{24,}['"]/i },
];

describe('secret handling', () => {
  it('contains no credential material in any tracked file', () => {
    const files = trackedFiles();
    expect(files.length).toBeGreaterThan(80);
    const hits: string[] = [];
    for (const file of files) {
      if (file === 'tests/qa/secret-handling.test.ts') continue;
      if (RULES.some((rule) => rule.allow?.test(file))) continue;
      const text = readFileSync(join(ROOT, file), 'utf8');
      for (const rule of RULES) {
        if (rule.pattern.test(text)) hits.push(`${file}: ${rule.name}`);
      }
    }
    expect(hits, `credential-shaped strings found:\n${hits.join('\n')}`).toEqual([]);
  });

  it('keeps every environment file out of the repository except the documented example', () => {
    const out = execFileSync('git', ['ls-files'], { cwd: ROOT, encoding: 'utf8' });
    const envFiles = out.split('\n').filter((file) => /(^|\/)\.env/.test(file));
    expect(envFiles.filter((file) => !file.endsWith('.example'))).toEqual([]);
    const ignore = readFileSync(join(ROOT, '.gitignore'), 'utf8');
    expect(ignore).toMatch(/^\.env$/m);
  });

  it('never exposes a server-side credential through a VITE_ variable', () => {
    // Vite inlines these into the client bundle. The names below are the ones that must never appear there.
    const forbidden = /\bVITE_[A-Z_]*(?:SERVICE_ROLE|SECRET|PRIVATE|API_KEY|TOKEN|PASSWORD|WEBHOOK)/;
    const files = trackedFiles();
    const offenders: string[] = [];
    // Documentation and the tests that assert the rule necessarily contain the forbidden names; what must
    // not happen is a *definition* of such a variable anywhere the build can inline it.
    const defining = /(?:^|\s)(?:const|let|var)\s+VITE_[A-Z_]*(?:SERVICE_ROLE|SECRET|PRIVATE|API_KEY|TOKEN)/;
    const assignments = /["']?\bVITE_[A-Z_]*(?:SERVICE_ROLE|SECRET|PRIVATE|API_KEY|TOKEN|PASSWORD|WEBHOOK)[A-Z_]*["']?\s*[:=]\s*["'`]/;
    // Only shipped code and the environment files can turn a name into a bundle value; a test that asserts
    // the rule (by passing such a variable to the config loader and expecting a refusal) cannot.
    const shipped = /^(?:server|api|src|scripts|worker\/dubverse_worker)\//;
    const envFile = /(?:^|\/)\.env/;
    for (const file of files) {
      if (!shipped.test(file) && !envFile.test(file)) continue;
      const text = readFileSync(join(ROOT, file), 'utf8');
      if (defining.test(text) || assignments.test(text)) offenders.push(file);
      else if (forbidden.test(text)) offenders.push(file);
    }
    expect(offenders).toEqual([]);
  });

  it('documents every variable the server reads, so deployments never guess', () => {
    const example = readFileSync(join(ROOT, '.env.example'), 'utf8');
    const declared = new Set(
      example
        .split('\n')
        .map((line) => line.match(/^([A-Z][A-Z0-9_]+)=/)?.[1])
        .filter((name): name is string => Boolean(name)),
    );
    expect(declared.size).toBeGreaterThan(20);
    // The Phase 10/11 surface in particular: billing, provider keys and the cost cap.
    for (const name of [
      'STRIPE_SECRET_KEY',
      'STRIPE_WEBHOOK_SECRET',
      'PROVIDER_API_KEY_ASR',
      'PROVIDER_API_KEY_TTS',
      'MONTHLY_SPEND_CAP_USD',
      'SUPABASE_SERVICE_ROLE_KEY',
    ]) {
      expect(declared.has(name), `${name} is not documented in .env.example`).toBe(true);
    }
  });

  it('does not log request bodies or auth headers anywhere in the server', () => {
    const serverDir = join(ROOT, 'server');
    const offenders: string[] = [];
    const walk = (dir: string): void => {
      for (const entry of readdirSync(dir)) {
        const path = join(dir, entry);
        if (statSync(path).isDirectory()) {
          walk(path);
          continue;
        }
        if (!entry.endsWith('.js')) continue;
        const text = readFileSync(path, 'utf8');
        // Logging a whole request or an Authorization header is how credentials end up in log storage.
        if (/(?:log|logger)\.\w+\([^)]*\breq\.(?:body|headers)\b/.test(text)) offenders.push(relative(ROOT, path));
        if (/headers\.authorization/i.test(text) && !/redact|mask|\[redacted\]/i.test(text)) {
          offenders.push(relative(ROOT, path));
        }
      }
    };
    walk(serverDir);
    expect(offenders).toEqual([]);
  });
});
