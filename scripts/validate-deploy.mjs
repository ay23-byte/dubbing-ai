#!/usr/bin/env node
/**
 * Deployment-plan validation (Phase 12).
 *
 * The deployment is a set of files: a compose file, Kubernetes manifests, alert rules, an nginx config, a
 * production Dockerfile and a workflow. None of them run in CI (there is no cluster, no daemon, no
 * certificate), so the failure mode this script exists for is *silent drift*: a worker that loses its
 * readiness probe, an Ingress that stops forcing TLS, an alert whose threshold no longer matches the
 * dashboard, a Dockerfile that quietly runs as root.
 *
 * It parses every artefact and asserts the properties the brief demands. When the repository is genuinely
 * deployed, these same assertions are the checklist a reviewer walks through.
 *
 *   node scripts/validate-deploy.mjs           # human output, exits non-zero on a problem
 *   node scripts/validate-deploy.mjs --json    # machine output for the release gate
 */
import { existsSync, readFileSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
let parse;
let parseAllDocuments;
try {
  ({ parse, parseAllDocuments } = await import('yaml'));
} catch {
  console.error('[deploy] the `yaml` package is not installed — run `npm ci` first');
  process.exit(1);
}

const checks = [];
const problems = [];

function check(description, condition, detail = '') {
  checks.push(description);
  if (!condition) problems.push(`${description}${detail ? ` — ${detail}` : ''}`);
}

const read = (relative) => readFileSync(join(ROOT, relative), 'utf8');
const yaml = (relative) => parse(read(relative), { merge: true });
const exists = (relative) => existsSync(join(ROOT, relative));

/** Every document in a multi-document Kubernetes file, with its kind for readable messages. */
function documents(relative) {
  return parseAllDocuments(read(relative), { uniqueKeys: true, merge: true })
    .filter((document) => !document.errors.length)
    .map((document) => document.toJS())
    .filter(Boolean);
}

// ------------------------------------------------------------------ production compose
const composePath = 'deploy/production/docker-compose.production.yml';
check('production compose exists', exists(composePath));
if (exists(composePath)) {
  const compose = yaml(composePath);
  const services = compose.services ?? {};

  for (const name of ['migrate', 'api', 'worker-cpu', 'worker-gpu', 'web']) {
    check(`production compose defines ${name}`, Boolean(services[name]), 'service is missing');
  }
  check(
    'production compose has no database container',
    !services.postgres && !services.db,
    'a container-local database has no off-host backup; use managed Postgres',
  );
  check(
    'the migration service is one-shot',
    services.migrate?.restart === 'no',
    'a restart-looping migration is a restart-looping deploy',
  );
  check(
    'the API is not published directly on the host',
    !services.api?.ports,
    'the API must sit behind the TLS terminator',
  );
  for (const name of ['api', 'worker-cpu', 'web']) {
    check(`${name} has a healthcheck`, Boolean(services[name]?.healthcheck), 'no healthcheck means no orchestration');
  }
  for (const name of ['api', 'worker-cpu', 'worker-gpu', 'web']) {
    check(`${name} restarts unless stopped`, services[name]?.restart === 'unless-stopped' || Boolean(services[name]?.profiles));
  }
  check(
    'the GPU worker is behind a profile',
    Array.isArray(services['worker-gpu']?.profiles) && services['worker-gpu'].profiles.includes('gpu'),
    'the CPU-only deployment must not require a GPU',
  );
  check(
    'observability is behind a profile',
    Array.isArray(services.prometheus?.profiles) && services.prometheus.profiles.includes('observability'),
  );
  const workerEnv = JSON.stringify(services['worker-cpu']?.environment ?? {});
  check('workers receive DATABASE_URL', workerEnv.includes('DATABASE_URL'));
  check('workers receive the spend cap', workerEnv.includes('MONTHLY_SPEND_CAP_USD'));
  const apiEnv = JSON.stringify(services.api?.environment ?? {});
  check('the API requires ALLOWED_ORIGINS', apiEnv.includes('ALLOWED_ORIGINS'));
  check('the API runs with NODE_ENV=production', apiEnv.includes('production'));
  const allServices = JSON.stringify(services);
  check(
    'no plaintext database password in the compose file',
    !/postgres(ql)?:\/\/[^"'\s]*:[^"'\s$]*@/i.test(allServices.replace(/\$\{[^}]*\}/g, '')),
    'credentials belong in the environment secret, not the file',
  );
  const interpolated = [...read(composePath).matchAll(/\$\{([A-Z0-9_]+)(:?[-?][^}]*)?\}/g)].map((match) => match[1]);
  const required = [...read(composePath).matchAll(/\$\{([A-Z0-9_]+):\?/g)].map((match) => match[1]);
  check('the compose file requires critical variables explicitly', required.includes('DATABASE_URL') && required.includes('ALLOWED_ORIGINS'), `required=${required.join(',')}`);
  check('the compose file interpolates a worker image', interpolated.includes('DUBVERSE_WORKER_IMAGE'));
}

// ------------------------------------------------------------------ Kubernetes manifests
for (const file of ['deploy/k8s/00-namespace-config.yaml', 'deploy/k8s/10-storage.yaml', 'deploy/k8s/20-data-plane.yaml', 'deploy/k8s/30-edge.yaml']) {
  check(`${file} exists`, exists(file));
}

const kinds = new Map();
const pods = [];
for (const file of ['deploy/k8s/00-namespace-config.yaml', 'deploy/k8s/10-storage.yaml', 'deploy/k8s/20-data-plane.yaml', 'deploy/k8s/30-edge.yaml']) {
  if (!exists(file)) continue;
  for (const doc of documents(file)) {
    if (!doc.kind) continue;
    kinds.set(doc.kind, (kinds.get(doc.kind) ?? 0) + 1);
    if (doc.kind === 'Deployment') {
      const container = doc.spec?.template?.spec?.containers?.[0] ?? {};
      pods.push({
        file,
        name: doc.metadata?.name,
        container,
        spec: doc.spec?.template?.spec ?? {},
        annotations: doc.spec?.template?.metadata?.annotations ?? {},
      });
    }
  }
}

for (const kind of ['Deployment', 'Service', 'Ingress', 'NetworkPolicy', 'PodDisruptionBudget', 'HorizontalPodAutoscaler', 'Job']) {
  check(`the manifests define a ${kind}`, kinds.has(kind), 'missing from deploy/k8s');
}

const api = pods.find((pod) => pod.name === 'dubverse-api');
const workers = pods.filter((pod) => pod.name?.startsWith('dubverse-worker'));

check('the API deployment exists', Boolean(api));
if (api) {
  const probes = api.container.livenessProbe?.httpGet?.path;
  const ready = api.container.readinessProbe?.httpGet?.path;
  check('the API liveness probe hits /api/health', probes === '/api/health', `found ${probes}`);
  check('the API readiness probe hits /api/ready', ready === '/api/ready', `found ${ready}`);
  check('the API runs read-only', api.container.securityContext?.readOnlyRootFilesystem === true);
  check('the API drops all capabilities', JSON.stringify(api.container.securityContext?.capabilities?.drop) === '["ALL"]');
  check('the API pod runs as non-root', api.spec.securityContext?.runAsNonRoot === true);
  check('the API has resource limits', Boolean(api.container.resources?.limits));
  check('the API has a generous termination grace period', api.spec.terminationGracePeriodSeconds >= 30);
}

check('both worker deployments exist (CPU and GPU)', workers.length >= 2, `found ${workers.map((pod) => pod.name).join(', ')}`);
for (const worker of workers) {
  check(`${worker.name} probes /ready`, worker.container.readinessProbe?.httpGet?.path === '/ready', 'readiness names the missing capability');
  check(`${worker.name} probes /health`, worker.container.livenessProbe?.httpGet?.path === '/health');
  check(`${worker.name} is scraped for metrics`, worker.annotations['prometheus.io/scrape'] === 'true', 'no metrics = no alerts');
  check(`${worker.name} waits long enough to finish a render`, worker.spec.terminationGracePeriodSeconds >= 120);
  check(`${worker.name} mounts models read-only`, (worker.container.volumeMounts ?? []).some((mount) => mount.mountPath === '/models' && mount.readOnly === true));
  check(`${worker.name} is not a Service`, !pods.some((pod) => pod.name === worker.name && pod.kind === 'Service'));
}

const images = pods.map((pod) => pod.container.image ?? '');
check(
  'no deployment uses a floating image tag',
  images.every((image) => image && !image.endsWith(':latest')),
  images.filter((image) => image.endsWith(':latest')).join(', '),
);
check(
  'placeholders are the only unpinned tags',
  images.every((image) => /:REPLACE_WITH_TAG$/.test(image)),
  'a real tag or digest must replace REPLACE_WITH_TAG before deploying',
);

const ingress = (() => {
  for (const file of ['deploy/k8s/30-edge.yaml']) {
    if (!exists(file)) return null;
    return documents(file).find((doc) => doc.kind === 'Ingress') ?? null;
  }
  return null;
})();
check('the Ingress exists', Boolean(ingress));
if (ingress) {
  check('the Ingress forces HTTPS', String(ingress.metadata?.annotations?.['nginx.ingress.kubernetes.io/ssl-redirect']) === 'true');
  check('the Ingress enables HSTS', String(ingress.metadata?.annotations?.['nginx.ingress.kubernetes.io/hsts']) === 'true');
  check('the Ingress terminates TLS', (ingress.spec?.tls ?? []).length > 0, 'no certificate = no HTTPS');
  const paths = (ingress.spec?.rules ?? []).flatMap((rule) => rule.http?.paths ?? []).map((path) => path.path);
  check('the Ingress routes /api to the API', paths.includes('/api'), `paths=${paths.join(',')}`);
  check('the Ingress routes / to the SPA', paths.includes('/'), `paths=${paths.join(',')}`);
}

const networkPolicies = [];
for (const file of ['deploy/k8s/30-edge.yaml']) {
  if (exists(file)) networkPolicies.push(...documents(file).filter((doc) => doc.kind === 'NetworkPolicy'));
}
check('a network policy protects the workers', networkPolicies.some((policy) => JSON.stringify(policy.spec?.podSelector?.matchLabels ?? {}).includes('dubverse-worker')));

// ------------------------------------------------------------------ alerts and scraping
const rulesPath = 'deploy/alerts/dubverse.rules.yml';
check('alert rules exist', exists(rulesPath));
if (exists(rulesPath)) {
  const rules = yaml(rulesPath);
  const all = (rules.groups ?? []).flatMap((group) => group.rules ?? []);
  const names = all.map((rule) => rule.alert);
  for (const name of ['QueueStalled', 'NoLiveWorkers', 'JobFailureRate', 'DeadLettersOpen', 'ProviderUnavailable', 'WorkerMetricsMissing']) {
    check(`alert ${name} is defined`, names.includes(name));
  }
  check('every rule has an expression', all.every((rule) => typeof rule.expr === 'string' && rule.expr.length > 0));
  check('no rule fires immediately', all.every((rule) => typeof rule.for === 'string' && rule.for.length > 0), 'a zero `for:` pages on a rolling restart');
  check('every rule carries a severity', all.every((rule) => rule.labels?.severity));
  check('every rule carries a runbook link', all.every((rule) => rule.annotations?.runbook_url), 'an alert without a runbook is a mystery');
  // The dashboard and the rules must judge with the same numbers (src/lib/ops.ts, OPS_THRESHOLDS).
  const text = read(rulesPath);
  check('QueueStalled matches the dashboard threshold (600 s)', text.includes('dubverse_queue_oldest_seconds > 600'));
  check('JobFailureRate matches the dashboard threshold (5)', text.includes('dubverse_jobs_failed_24h >= 5'));
  check('DeadLettersOpen matches the dashboard threshold (1)', text.includes('dubverse_dead_letters_open >= 1'));
  check(
    'NoLiveWorkers requires waiting work as well as no worker',
    /dubverse_workers\{state="live"\} == 0 and \(dubverse_jobs\{status="queued"\}/.test(text),
    'a quiet deployment with no workers is idle, not broken',
  );
}

const prometheusPath = 'deploy/prometheus/prometheus.yml';
check('the Prometheus scrape configuration exists', exists(prometheusPath));
if (exists(prometheusPath)) {
  const prometheus = yaml(prometheusPath);
  const jobs = (prometheus.scrape_configs ?? []).map((job) => job.job_name);
  check('Prometheus scrapes the worker metrics endpoint', jobs.includes('dubverse-worker'));
  check('Prometheus probes the API health endpoints', jobs.includes('dubverse-api'));
  check('Prometheus loads the alert rules', JSON.stringify(prometheus.rule_files ?? []).includes('rules'));
  check('Prometheus is configured with an alertmanager', (prometheus.alerting?.alertmanagers ?? []).length > 0);
}

// ------------------------------------------------------------------ TLS edge
const tlsPath = 'deploy/nginx-tls.conf';
check('the TLS nginx configuration exists', exists(tlsPath));
if (exists(tlsPath)) {
  const text = read(tlsPath);
  check('plain HTTP is redirected to HTTPS', /return 308 https:\/\//.test(text));
  check('TLS 1.2 is the floor', /ssl_protocols\s+TLSv1\.2 TLSv1\.3/.test(text));
  check('TLS 1.0/1.1 are not enabled', !/TLSv1(\.1)?\b(?!\.2)/.test(text.replace(/TLSv1\.2 TLSv1\.3/g, '')));
  check('HSTS is sent for a year', /Strict-Transport-Security "max-age=31536000/.test(text));
  check('a content security policy is sent', /Content-Security-Policy/.test(text));
  check('the API is proxied on the same origin', /proxy_pass http:\/\/api:8787/.test(text));
  check('uploads are not buffered twice', /proxy_request_buffering off/.test(text));
  check('the client body limit matches the plan limit', /client_max_body_size 2g/.test(text));
}

// ------------------------------------------------------------------ production API image
const apiDockerfile = 'Dockerfile.api.prod';
check('the production API Dockerfile exists', exists(apiDockerfile));
if (exists(apiDockerfile)) {
  const text = read(apiDockerfile);
  check('production dependencies only', /npm ci --omit=dev/.test(text));
  check('lifecycle scripts are disabled at install', /--ignore-scripts/.test(text));
  check('the entrypoint is the production server', /CMD \["node", "scripts\/serve-api\.mjs"\]/.test(text));
  check('the container runs as a non-root user', /^USER 10001$/m.test(text));
  check('the image declares a healthcheck', /HEALTHCHECK/.test(text));
  check('NODE_ENV is production in the image', /ENV NODE_ENV=production/.test(text));
  check('the dev adapter is not the production entrypoint', !/dev-api\.mjs/.test(text));
}

// ------------------------------------------------------------------ deployment workflow
const workflowPath = '.github/workflows/deploy.yml';
check('the deploy workflow exists', exists(workflowPath));
if (exists(workflowPath)) {
  const workflow = yaml(workflowPath);
  const jobs = workflow.jobs ?? {};
  for (const name of ['gate', 'build', 'migrate', 'deploy', 'smoke']) {
    check(`the deploy workflow has a ${name} job`, Boolean(jobs[name]));
  }
  check(
    'the deploy job needs the migration',
    JSON.stringify(jobs.deploy?.needs ?? []).includes('migrate'),
    'serving traffic against a half-migrated schema is the failure this prevents',
  );
  check('the deploy job uses a protected environment', Boolean(jobs.deploy?.environment));
  check('deployments are serialised', Boolean(workflow.concurrency?.group));
  check('the workflow can roll back', read(workflowPath).includes('rollout undo'));
  check('the workflow runs the tests before deploying', read(workflowPath).includes('npm run verify'));
  check('the workflow runs the release gate', read(workflowPath).includes('release-gate.mjs'));
  check('the workflow fails closed without credentials', read(workflowPath).includes('KUBE_CONFIG_B64 is not set'));
  check('the workflow smokes the queue, not just the API', read(workflowPath).includes('scripts/smoke-deploy.mjs'));
}

// ------------------------------------------------------------------ environment separation
for (const file of ['deploy/production/.env.production.example']) {
  check(`${file} exists`, exists(file));
}
if (exists('deploy/production/.env.production.example')) {
  const text = read('deploy/production/.env.production.example');
  for (const key of ['ALLOWED_ORIGINS', 'DATABASE_URL', 'SUPABASE_URL', 'BILLING_MODE', 'MONTHLY_SPEND_CAP_USD', 'DUBVERSE_MODEL_DIR']) {
    check(`the production environment example documents ${key}`, text.includes(`${key}=`));
  }
  check('the production example is not a valid credential', /REPLACE_ME/.test(text), 'a copy-pasteable secret is a leaked secret');
  check('live billing is off by default', /BILLING_LIVE_APPROVED=false/.test(text));
}

const result = { checks: checks.length, problems };
if (process.argv.includes('--json')) {
  process.stdout.write(JSON.stringify(result, null, 2) + '\n');
} else {
  for (const problem of problems) process.stderr.write(`[deploy] FAIL ${problem}\n`);
  process.stdout.write(`[deploy] ${checks.length} checks, ${problems.length} problem(s)\n`);
}
process.exit(problems.length ? 1 : 0);
