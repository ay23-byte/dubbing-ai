#!/usr/bin/env node
/**
 * Alert delivery drill (Phase 17.17).
 *
 *   node scripts/test-alert-delivery.mjs --out docs/phase17/evidence/ALERT_DELIVERY.json
 *
 * An alerting stack is only real if a fired alert reaches something. This script does three things, none of
 * which need the internet:
 *
 *   1. **Validates the rule files** structurally: every rule has an expression, a `for:` that is not zero,
 *      a severity the route handles, a summary, and a `runbook_url` whose anchor exists in
 *      `docs/OPERATIONS.md`. An alert whose runbook link 404s at 3 a.m. is an alert nobody can act on.
 *   2. **Delivers every rule as a synthetic Alertmanager v4 webhook** to a local receiver, exactly as
 *      Alertmanager would, and asserts the payload arrives intact (alertname, labels, annotations, status).
 *   3. **Exercises retry**: the receiver fails the first delivery with 500, and the sender retries. A delivery
 *      path that has never been seen to retry is a delivery path that has never been tested.
 *
 * What it cannot do: prove delivery to the authorised external destination (Slack/PagerDuty/email), because
 * that destination does not exist for this project yet. That requirement is BLOCKED, not passed — see
 * docs/PHASE_17_REPORT.md. This drill is the part that can be proven here: the rules are valid, the runbook
 * anchors resolve, and a webhook posted by this pipeline is accepted and retried.
 */
import { readFileSync, mkdirSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { dirname, resolve } from 'node:path';
import { load } from 'js-yaml';

const ROOT = resolve(dirname(new URL(import.meta.url).pathname), '..');
const RULES = resolve(ROOT, 'deploy/alerts/dubverse.rules.yml');
const ROUTES = resolve(ROOT, 'deploy/alerts/alertmanager.example.yml');
const SCRAPE = resolve(ROOT, 'deploy/prometheus/prometheus.yml');
const OPERATIONS = resolve(ROOT, 'docs/OPERATIONS.md');
const OUT = resolve(String(process.argv.includes('--out') ? process.argv[process.argv.indexOf('--out') + 1] : 'docs/phase17/evidence/ALERT_DELIVERY.json'));

const findings = [];
const record = (name, ok, facts = {}) => {
  findings.push({ name, ok, facts });
  process.stdout.write(`${ok ? 'PASS' : 'FAIL'} ${name} ${JSON.stringify(facts)}\n`);
};

/** GitHub anchor slug for a markdown heading: lowercase, spaces to hyphens, punctuation dropped. */
const slug = (heading) =>
  heading
    .trim()
    .toLowerCase()
    .replace(/[`*_]/g, '')
    .replace(/[^\w\s-]/g, '')
    .replace(/\s+/g, '-');

const headings = new Set(
  readFileSync(OPERATIONS, 'utf8')
    .split('\n')
    .filter((line) => /^#{2,4}\s/.test(line))
    .map((line) => slug(line.replace(/^#{2,4}\s+/, ''))),
);

const rulesDoc = load(readFileSync(RULES, 'utf8'));
const rules = (rulesDoc.groups ?? []).flatMap((group) => (group.rules ?? []).map((rule) => ({ ...rule, group: group.name })));

const problems = [];
for (const rule of rules) {
  if (!rule.alert) problems.push(`${rule.group}: a rule has no alert name`);
  if (!rule.expr) problems.push(`${rule.alert}: no expr`);
  const holdFor = String(rule.for ?? '');
  if (!holdFor || holdFor === '0s' || holdFor === '0m') problems.push(`${rule.alert}: 'for' must be greater than zero`);
  const severity = rule.labels?.severity;
  if (!['warning', 'critical', 'page', 'info'].includes(severity)) problems.push(`${rule.alert}: bad severity ${severity}`);
  if (!rule.annotations?.summary) problems.push(`${rule.alert}: no summary`);
  const url = rule.annotations?.runbook_url ?? '';
  const anchor = url.split('#')[1];
  if (!anchor) problems.push(`${rule.alert}: runbook_url has no anchor`);
  else if (!headings.has(anchor)) problems.push(`${rule.alert}: runbook anchor #${anchor} does not exist in docs/OPERATIONS.md`);
}

record('rules_are_valid', problems.length === 0, {
  rules: rules.length,
  groups: (rulesDoc.groups ?? []).map((group) => group.name),
  problems,
});

// The scrape config must actually load the rules and point at an Alertmanager, or the rules are decoration.
const scrape = load(readFileSync(SCRAPE, 'utf8'));
const ruleFiles = scrape.rule_files ?? [];
const targets = (scrape.alerting?.alertmanagers ?? []).flatMap((manager) => (manager.static_configs ?? []).flatMap((c) => c.targets ?? []));
// The rule files live in a volume inside the container, so the proof that the rules are the repository's
// rules is the bind mount — check it rather than trusting the container path.
const compose = readFileSync(resolve(ROOT, 'deploy/production/docker-compose.production.yml'), 'utf8');
const mountLine = compose.split('\n').find((line) => line.includes('../alerts:')) ?? '';
const ruleDir = ruleFiles[0]?.replace(/\/\*.*$/, '') ?? '';
const mountTarget = mountLine.trim().replace(/^-\s*/, '').split(':')[1] ?? '';
record('prometheus_scrape_config_wires_the_alerts', ruleFiles.length > 0 && targets.length > 0 && mountTarget === ruleDir, {
  rule_files: ruleFiles,
  alertmanager_targets: targets,
  bind_mount: mountLine.trim() || null,
});

const routes = load(readFileSync(ROUTES, 'utf8'));
const routeTree = routes.route ?? {};
const receivers = (routes.receivers ?? []).map((receiver) => receiver.name);
record('alertmanager_routes_cover_every_severity', ['critical', 'warning'].every((sev) => JSON.stringify(routeTree).includes(sev)) && receivers.length > 0, {
  receivers,
  default_receiver: routeTree.receiver ?? null,
});

// ---------------------------------------------------------------- delivery drill
const received = [];
let failNext = true;
const receiver = createServer((req, res) => {
  let body = '';
  req.on('data', (chunk) => (body += chunk));
  req.on('end', () => {
    if (failNext) {
      failNext = false;
      res.statusCode = 500;
      res.end('synthetic failure: the first delivery must be retried');
      return;
    }
    try {
      received.push({ path: req.url, contentType: req.headers['content-type'], payload: JSON.parse(body) });
      res.statusCode = 200;
      res.end('ok');
    } catch (error) {
      res.statusCode = 400;
      res.end(String(error));
    }
  });
});

await new Promise((ready) => receiver.listen(0, '127.0.0.1', ready));
const { port } = receiver.address();
const endpoint = `http://127.0.0.1:${port}/alerts`;

/** Alertmanager v4 webhook payload for one rule. */
function payloadFor(rule, { status = 'firing' } = {}) {
  const labels = { alertname: rule.alert, ...(rule.labels ?? {}), severity: rule.labels?.severity ?? 'warning' };
  return {
    version: '4',
    groupKey: `{}:{alertname="${rule.alert}"}`,
    status,
    receiver: 'phase17-drill',
    groupLabels: { alertname: rule.alert },
    commonLabels: labels,
    commonAnnotations: rule.annotations ?? {},
    externalURL: 'http://alertmanager.local',
    alerts: [
      {
        status,
        labels,
        annotations: rule.annotations ?? {},
        startsAt: new Date().toISOString(),
        endsAt: '0001-01-01T00:00:00Z',
        generatorURL: 'http://prometheus.local/graph',
        fingerprint: `${rule.alert}`.padEnd(16, '0').slice(0, 16),
      },
    ],
  };
}

const post = async (body) => {
  const response = await fetch(endpoint, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  return { status: response.status, text: await response.text() };
};

const retryAttempts = [];
let deliveries = 0;
for (const rule of rules) {
  const payload = payloadFor(rule);
  let attempt = 0;
  let delivered = false;
  while (attempt < 3 && !delivered) {
    attempt += 1;
    const outcome = await post(payload);
    retryAttempts.push({ alert: rule.alert, attempt, status: outcome.status });
    if (outcome.status === 200) delivered = true;
    else await new Promise((wake) => setTimeout(wake, 50 * attempt));
  }
  if (delivered) deliveries += 1;
}
receiver.close();

record('synthetic_alerts_are_delivered', deliveries === rules.length, {
  delivered: deliveries,
  rules: rules.length,
  endpoint,
});
record('delivery_retries_a_transient_failure', retryAttempts.some((row) => row.attempt === 2 && row.status === 200), {
  first_attempt_failed: retryAttempts.some((row) => row.attempt === 1 && row.status === 500),
  total_attempts: retryAttempts.length,
});

const intact = received.filter((entry) => {
  const alert = entry.payload?.alerts?.[0];
  return (
    entry.payload?.version === '4' &&
    entry.payload?.status === 'firing' &&
    typeof alert?.labels?.alertname === 'string' &&
    alert?.labels?.severity &&
    alert?.annotations?.summary &&
    alert?.annotations?.runbook_url
  );
});
record('payload_arrives_intact', intact.length === received.length && received.length === rules.length, {
  received: received.length,
  with_alertname_severity_summary_and_runbook: intact.length,
  sample: received[0]?.payload?.alerts?.[0]?.labels ?? null,
});

const passed = findings.filter((row) => row.ok).length;
const summary = {
  generated_at: new Date().toISOString(),
  rules_file: 'deploy/alerts/dubverse.rules.yml',
  rules: rules.map((rule) => ({ alert: rule.alert, severity: rule.labels?.severity, for: rule.for })),
  findings,
  passed,
  failed: findings.length - passed,
  external_destination: {
    status: 'BLOCKED',
    reason:
      'No authorised Slack/PagerDuty/email destination exists for this project, so end-to-end delivery to a ' +
      'real receiver has not been proven. The drill proves rule validity, runbook anchors, payload shape, ' +
      'acceptance by an HTTP receiver and retry on failure.',
  },
};
mkdirSync(dirname(OUT), { recursive: true });
writeFileSync(OUT, `${JSON.stringify(summary, null, 2)}\n`);
process.stdout.write(`\n${passed}/${findings.length} checks passed → ${OUT}\n`);
process.exitCode = passed === findings.length ? 0 : 1;
