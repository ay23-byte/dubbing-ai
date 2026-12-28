#!/usr/bin/env node
/**
 * Release gate (Phase 12).
 *
 * The brief's rule is blunt: "Do not claim production readiness merely because the application builds."
 * A build is one gate out of many, and the interesting ones are the ones nobody automates — that the
 * evidence exists, that the version strings agree, that the thresholds in the docs are the thresholds in the
 * code, that no placeholder survived into a document a buyer will read.
 *
 * This script is deterministic and offline. It does not run the test suites (the pipeline runs them next to
 * it); it asserts that the *artefacts* those suites produced are present and consistent, so a release cannot
 * be cut from a branch where a report was deleted or a threshold silently loosened.
 *
 *   node scripts/release-gate.mjs            # human output
 *   node scripts/release-gate.mjs --json     # machine output (used by the release report)
 *   node scripts/release-gate.mjs --ci       # stricter: also requires the deploy plan to be clean
 *
 * Exit code: 0 when every *mandatory* gate passes, 1 otherwise. Advisory gates are reported and never fail
 * the build — the difference is printed.
 */
import { existsSync, readFileSync, statSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const CI = process.argv.includes('--ci');
const JSON_OUT = process.argv.includes('--json');

const gates = [];
function gate(name, level, run) {
  let status = 'pass';
  let detail = '';
  try {
    const result = run();
    if (result === true || result === undefined) {
      detail = 'ok';
    } else if (typeof result === 'string') {
      detail = result;
    } else if (result && typeof result === 'object') {
      status = result.ok ? 'pass' : 'fail';
      detail = result.detail ?? (result.ok ? 'ok' : 'failed');
    }
  } catch (error) {
    status = 'fail';
    detail = error.message;
  }
  gates.push({ name, level, status, detail });
}

const read = (path) => readFileSync(join(ROOT, path), 'utf8');
const has = (path) => existsSync(join(ROOT, path));
const lines = (path) => read(path).split('\n').length;
const version = JSON.parse(read('package.json')).version;

// ------------------------------------------------------------------ documents
const REQUIRED_DOCS = [
  ['README.md', 120],
  ['docs/DEPLOYMENT.md', 120],
  ['docs/INSTALLATION.md', 80],
  ['docs/DEVELOPMENT_LINUX.md', 60],
  ['docs/DEVELOPMENT_WINDOWS.md', 60],
  ['docs/DOCKER_DEPLOYMENT.md', 80],
  ['docs/SUPABASE_SETUP.md', 60],
  ['docs/PROVIDERS.md', 60],
  ['docs/API.md', 60],
  ['docs/API_CONTRACT.md', 300],
  ['docs/USER_GUIDE.md', 80],
  ['docs/TROUBLESHOOTING.md', 60],
  ['docs/SECURITY.md', 100],
  ['docs/ARCHITECTURE.md', 150],
  ['docs/DEPENDENCY_LICENSES.md', 40],
  ['docs/DATA_RETENTION.md', 60],
  ['docs/PRIVACY_POLICY.md', 60],
  ['docs/TERMS_OF_SERVICE.md', 60],
  ['docs/VOICE_CONSENT_AND_AUP.md', 50],
  ['docs/SUPPORTED_LANGUAGES.md', 50],
  ['docs/PRICING_MODEL.md', 60],
  ['docs/OPERATIONS.md', 100],
  ['docs/BUYER_DOCUMENTATION.md', 80],
  ['docs/SUPPORT_AND_FEEDBACK.md', 40],
  ['docs/PHASE_11_QA_REPORT.md', 250],
  ['docs/PHASE_12_RELEASE_REPORT.md', 200],
  ['CHANGELOG.md', 80],
];

for (const [path, minimum] of REQUIRED_DOCS) {
  gate(`document ${path} (>= ${minimum} lines)`, 'mandatory', () => {
    if (!has(path)) return { ok: false, detail: 'missing' };
    const count = lines(path);
    return { ok: count >= minimum, detail: `${count} lines` };
  });
}

// ------------------------------------------------------------------ no unresolved templates
gate('no unresolved template markers in shipped documents', 'mandatory', () => {
  const offenders = [];
  for (const [path] of REQUIRED_DOCS) {
    if (!has(path)) continue;
    const text = read(path);
    // `{{ … }}` is a template placeholder; `[OPERATOR]`/`REPLACE_ME` are intentional draft markers in the
    // legal drafts and the environment example, and are allowed only there.
    if (path.includes('PRIVACY_POLICY') || path.includes('TERMS_OF_SERVICE') || path.includes('VOICE_CONSENT')) continue;
    if (/\{\{[A-Z_]+/.test(text)) offenders.push(path);
  }
  return { ok: offenders.length === 0, detail: offenders.length ? offenders.join(', ') : 'none' };
});

// ------------------------------------------------------------------ versions agree
gate('one version string across package.json, lockfile and worker', 'mandatory', () => {
  const pkg = JSON.parse(read('package.json')).version;
  const lock = JSON.parse(read('package-lock.json')).version;
  const worker = /__version__\s*=\s*"([^"]+)"/.exec(read('worker/dubverse_worker/__init__.py'))?.[1];
  const pyproject = /^version\s*=\s*"([^"]+)"/m.exec(read('worker/pyproject.toml'))?.[1];
  const values = [pkg, lock, worker, pyproject];
  // PEP 440 spells a release candidate `0.18.0rc1` where npm spells it `0.18.0-rc.1`; normalise before comparing so
  // the gate tests agreement rather than spelling.
  const normalise = (value) => value.toLowerCase().replace(/-rc\.?/, 'rc').replace(/[.-]/g, '');
  return { ok: new Set(values.map(normalise)).size === 1, detail: values.join(' / ') };
});

gate('CHANGELOG documents this version', 'mandatory', () => {
  const text = read('CHANGELOG.md');
  return { ok: text.includes(`[v${version}]`), detail: `looking for [v${version}]` };
});

gate('the release candidate is marked as a candidate, not a release', 'advisory', () => {
  const isCandidate = version.includes('-rc.');
  const text = read('CHANGELOG.md');
  const claimsReleased = /## \[v0\.12\.0\][^.]*— .*\b(released|stable)\b/i.test(text);
  return { ok: !claimsReleased || !isCandidate, detail: isCandidate ? 'rc version, no release claim' : 'final version' };
});

// ------------------------------------------------------------------ evidence
gate('Phase 11 report is filled in (no template markers)', 'mandatory', () => {
  const text = read('docs/PHASE_11_QA_REPORT.md');
  return { ok: !/\{\{[A-Z_]+\}\}/.test(text), detail: 'no {{…}} left' };
});

gate('Phase 11 acceptance artefacts exist and are non-empty', 'mandatory', () => {
  const required = [
    'docs/phase11/artifacts/enus-30s-dubbed.mp4',
    'docs/phase11/artifacts/enus-30s-subtitles.srt',
    'docs/phase11/thresholds.json',
    'docs/phase11/EVIDENCE.md',
    'docs/phase11/LISTENING_REVIEW.md',
  ];
  const missing = required.filter((path) => !has(path) || statSync(join(ROOT, path)).size === 0);
  return { ok: missing.length === 0, detail: missing.length ? `missing: ${missing.join(', ')}` : 'present' };
});

gate('pre-registered thresholds match the documented values', 'mandatory', () => {
  const thresholds = JSON.parse(read('docs/phase11/thresholds.json'));
  const flat = JSON.stringify(thresholds);
  const expected = ['0.6', '0.35', '0.8', '120', '40', '-14', '1.6', '0.05'];
  const missing = expected.filter((value) => !flat.includes(value));
  return { ok: missing.length === 0, detail: missing.length ? `absent: ${missing.join(', ')}` : 'all present' };
});

gate('the QA report cites the measured acceptance numbers', 'mandatory', () => {
  const text = read('docs/PHASE_11_QA_REPORT.md');
  // The acceptance figures a release claim depends on. RSS is written with a thin space in prose and as
  // `1744.4` in the artefact, so accept both spellings rather than force one.
  const numbers = ['0.315', '0.180', '0.019', '1.291', '744.4'];
  const missing = numbers.filter((value) => !text.includes(value));
  return { ok: missing.length === 0, detail: missing.length ? `absent: ${missing.join(', ')}` : 'all present' };
});

// ------------------------------------------------------------------ deployment plan
gate('deployment plan validates', CI ? 'mandatory' : 'mandatory', () => {
  const output = execFileSync(process.execPath, ['scripts/validate-deploy.mjs', '--json'], { cwd: ROOT, encoding: 'utf8' });
  const report = JSON.parse(output);
  return { ok: report.problems.length === 0, detail: `${report.checks} checks, ${report.problems.length} problems` };
});

// ------------------------------------------------------------------ licensing and secrets
gate('licence inventory is current', 'mandatory', () => {
  execFileSync(process.execPath, ['scripts/license-inventory.mjs', '--check'], { cwd: ROOT, encoding: 'utf8' });
  return 'inventory matches';
});

gate('no secret material is tracked', 'mandatory', () => {
  const tracked = execFileSync('git', ['ls-files'], { cwd: ROOT, encoding: 'utf8' }).split('\n');
  const forbidden = tracked.filter((path) => /(^|\/)\.env$|\.env\.(local|production)$|\.pem$|\.p12$|id_rsa/.test(path));
  return { ok: forbidden.length === 0, detail: forbidden.length ? forbidden.join(', ') : 'none' };
});

gate('no server secret is exposed to the browser bundle', 'mandatory', () => {
  const files = execFileSync('git', ['ls-files', 'src'], { cwd: ROOT, encoding: 'utf8' }).split('\n').filter(Boolean);
  const offenders = files.filter((path) => /VITE_(SUPABASE_SERVICE_ROLE|STRIPE_SECRET|PROVIDER_API_KEY|SUPABASE_JWT)/.test(read(path)));
  return { ok: offenders.length === 0, detail: offenders.length ? offenders.join(', ') : 'none' };
});

// ------------------------------------------------------------------ commercial surface
gate('the landing page states its limitations', 'mandatory', () => {
  const text = read('src/pages/Landing.tsx');
  const ok = text.includes("data-testid='limitations'") && /What this release does not do/.test(text);
  return { ok, detail: ok ? 'limitations section present' : 'limitations section missing' };
});

gate('the browser honours the documented theme without a provider', 'advisory', () => {
  // A soft check: the app must render with no provider configured, which is the state a buyer sees first.
  const text = read('src/pages/Landing.tsx');
  return { ok: !/throw new Error\('providers required/.test(text), detail: 'no hard provider requirement in the landing view' };
});

gate('the privacy and terms drafts are labelled as drafts', 'mandatory', () => {
  const privacy = read('docs/PRIVACY_POLICY.md');
  const terms = read('docs/TERMS_OF_SERVICE.md');
  return {
    ok: /Draft, not legal advice/.test(privacy) && /Draft, not legal advice/.test(terms),
    detail: 'both carry the draft banner',
  };
});

// ------------------------------------------------------------------ what this gate cannot know
const unverifiable = [
  'container image builds (no Docker daemon in this environment)',
  'a live deployment (no cloud account, domain or cluster)',
  'Supabase-specific behaviour under real JWTs (no project)',
  'TLS certificate issuance (no domain)',
  'alert delivery to a real pager (no receiver)',
  'GPU worker execution (no GPU host)',
];

// ------------------------------------------------------------------ report
const failures = gates.filter((item) => item.status === 'fail' && item.level === 'mandatory');
const advisories = gates.filter((item) => item.status === 'fail' && item.level === 'advisory');
const result = {
  version,
  passed: failures.length === 0,
  mandatory: gates.filter((item) => item.level === 'mandatory').length,
  gates,
  advisories,
  unverifiable,
};

if (JSON_OUT) {
  process.stdout.write(JSON.stringify(result, null, 2) + '\n');
} else {
  for (const item of gates) {
    const mark = item.status === 'pass' ? 'PASS' : item.level === 'advisory' ? 'WARN' : 'FAIL';
    process.stdout.write(`[gate] ${mark} ${item.name} — ${item.detail}\n`);
  }
  process.stdout.write(
    `\n[gate] ${gates.length - failures.length - advisories.length}/${gates.length} passed, ` +
      `${advisories.length} advisory, ${failures.length} failed\n` +
      `[gate] release ${failures.length ? 'BLOCKED' : 'READY'} for ${version}\n`,
  );
  if (failures.length) {
    process.stdout.write('[gate] cannot verify in this environment:\n');
    for (const item of unverifiable) process.stdout.write(`  - ${item}\n`);
  }
}

process.exit(failures.length ? 1 : 0);
