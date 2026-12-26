#!/usr/bin/env node
/**
 * Container configuration validation.
 *
 * A broken compose file or Dockerfile is discovered at `docker compose up` — usually by whoever is
 * trying to reproduce a bug at 23:00. This script makes the failure a CI failure instead:
 *
 *   - parses `docker-compose.yml` and asserts the invariants the local stack relies on
 *     (healthchecks, dependency order, GPU worker behind a profile, no plaintext production secrets);
 *   - parses every Dockerfile directive-by-directive and checks the ones that silently break builds:
 *     a parseable base image, an ENTRYPOINT/CMD, a non-root USER, and no `latest` base tags.
 *
 * It cannot build the images (no Docker daemon in CI by design). What it *can* do — and does — is
 * catch the class of mistake that costs an afternoon: YAML indentation, a service that depends on
 * something that does not exist, a missing healthcheck, a root container.
 */
import { readFileSync, readdirSync, existsSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
let parse;
try {
  ({ parse } = await import('yaml'));
} catch {
  console.error(
    '[containers] the `yaml` package is not installed — run `npm ci` first (CI does this before validating)',
  );
  process.exit(1);
}

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const problems = [];
const checks = [];

function check(description, condition, detail) {
  checks.push(description);
  if (!condition) problems.push(`${description} — ${detail}`);
}

// ---------------------------------------------------------------- compose
const composePath = join(ROOT, 'docker-compose.yml');
check('docker-compose.yml exists', existsSync(composePath), 'missing from the repository');
const compose = parse(readFileSync(composePath, 'utf8'));
const services = compose.services ?? {};

const expectedServices = ['postgres', 'migrate', 'api', 'worker', 'web'];
for (const name of expectedServices) {
  check(`compose defines the ${name} service`, Boolean(services[name]), 'service is missing');
}
check('compose defines a GPU worker behind a profile', Array.isArray(services['worker-gpu']?.profiles), 'worker-gpu must not run by default');
check(
  'the GPU worker requests an nvidia device',
  JSON.stringify(services['worker-gpu']?.deploy ?? {}).includes('nvidia'),
  'worker-gpu has no nvidia device reservation',
);

for (const name of ['api', 'worker', 'postgres']) {
  check(`compose service ${name} has a healthcheck`, Boolean(services[name]?.healthcheck), 'no healthcheck');
}

check(
  'the worker waits for migrations',
  JSON.stringify(services.worker?.depends_on ?? {}).includes('service_completed_successfully'),
  'worker may start before the queue table exists',
);
check(
  'the API exposes its port',
  (services.api?.ports ?? []).some((entry) => String(entry).includes('8787')),
  'api port 8787 is not published',
);

const composeText = readFileSync(composePath, 'utf8');
for (const forbidden of ['SUPABASE_SERVICE_ROLE_KEY: sk', 'STRIPE_SECRET_KEY: sk', 'password: postgres']) {
  check(`compose contains no hardcoded production secret (${forbidden.split(':')[0]})`, !composeText.includes(forbidden), 'hardcoded credential');
}
check(
  'the demo database password is clearly local',
  composeText.includes('POSTGRES_PASSWORD: dubverse'),
  'expected the throwaway local credential `dubverse`',
);

// ---------------------------------------------------------------- Dockerfiles
const dockerfiles = readdirSync(ROOT).filter((file) => file.endsWith('Dockerfile') || file === 'Dockerfile');
const workerDockerfile = join(ROOT, 'worker', 'Dockerfile');
if (existsSync(workerDockerfile)) dockerfiles.push(join('worker', 'Dockerfile'));

check('at least three Dockerfiles exist', dockerfiles.length >= 3, `found ${dockerfiles.length}`);

for (const file of dockerfiles) {
  const source = readFileSync(join(ROOT, file), 'utf8');
  const fromLines = source.split('\n').filter((line) => line.trim().toUpperCase().startsWith('FROM '));
  check(`${file} declares a base image`, fromLines.length > 0, 'no FROM line');
  for (const line of fromLines) {
    const image = line.trim().split(/\s+/)[1] ?? '';
    check(`${file} base image is pinned and not :latest`, Boolean(image) && !image.endsWith(':latest') && image.includes(':'), `found ${image}`);
  }
  check(`${file} runs as a non-root user`, /^\s*USER\s+(?!root)\w+/m.test(source), 'no non-root USER');
  check(`${file} declares an entrypoint or command`, /^\s*(ENTRYPOINT|CMD)\s/m.test(source), 'nothing to run');
}

// ---------------------------------------------------------------- .env.example
const envExample = readFileSync(join(ROOT, '.env.example'), 'utf8');
for (const key of ['VITE_SUPABASE_URL', 'SUPABASE_SERVICE_ROLE_KEY', 'ALLOWED_ORIGINS', 'DATABASE_URL', 'MONTHLY_SPEND_CAP_USD']) {
  check(`.env.example documents ${key}`, envExample.includes(`${key}=`), 'variable missing');
}
check(
  '.env.example ships no real secret values',
  !/^(SUPABASE_SERVICE_ROLE_KEY|DATABASE_URL|STRIPE_SECRET_KEY)=\S+$/m.test(envExample),
  'a secret-looking variable has a value',
);

if (problems.length > 0) {
  console.error(`[containers] ${problems.length} problem(s):\n  - ${problems.join('\n  - ')}`);
  process.exit(1);
}

console.log(`[containers] ok — ${checks.length} checks across ${dockerfiles.length} Dockerfile(s) and docker-compose.yml`);
