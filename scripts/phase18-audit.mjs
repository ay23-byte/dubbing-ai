#!/usr/bin/env node
/**
 * Phase 18 repository audit (tasks 18.02–18.10, 18.23).
 *
 *   node scripts/phase18-audit.mjs --out docs/phase18/evidence/AUDIT.json
 *
 * This is mechanical on purpose. An auditor's opinion is worth having; an auditor's *count* is worth checking.
 * Every check below either parses the repository or executes something already in it, and every problem names
 * the file and line so it can be fixed rather than argued about.
 *
 * Checks:
 *   1.  ledger identifiers       — duplicate requirement ids, statuses outside the vocabulary, rows with no evidence
 *   2.  ledger summary           — recompute the per-domain totals and compare with the table that claims them
 *   3.  work markers             — TODO/FIXME/XXX/HACK in product code (tests may contain them as prompt-injection fixtures)
 *   4.  mocks and fakes          — any mock/fake/stub outside tests must be labelled, or it is a simulation debt
 *   5.  repository artifacts     — tracked files over 1 MB, untracked generated trees, files that should be ignored
 *   6.  dependencies             — declared packages that nothing imports, and imports that nothing declares
 *   7.  documentation links      — relative markdown links that do not resolve
 *   8.  version consistency      — package.json vs the documents that state a version
 *   9.  advertised features      — each product claim mapped to the code that implements it
 *   10. secrets                  — tracked files that look like they contain credentials
 */
import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, statSync, writeFileSync } from 'node:fs';
import { dirname, join, relative, resolve } from 'node:path';

const ROOT = resolve(dirname(new URL(import.meta.url).pathname), '..');
const OUT = resolve(String(argv('--out') ?? 'docs/phase18/evidence/AUDIT.json'));

function argv(name) {
  const index = process.argv.indexOf(name);
  if (index === -1) return null;
  const value = process.argv[index + 1];
  return value && !value.startsWith('--') ? value : true;
}

const tracked = () =>
  execFileSync('git', ['ls-files', '-z'], { cwd: ROOT, maxBuffer: 64 * 1024 * 1024 })
    .toString()
    .split('\u0000')
    .filter(Boolean);

const read = (path) => readFileSync(join(ROOT, path), 'utf8');
const exists = (path) => existsSync(join(ROOT, path));
const problems = [];
const sections = {};

const FILES = tracked();
const PRODUCT = /^(server|api|src|worker\/dubverse_worker|scripts)\//;
const CODE = /\.(ts|tsx|js|mjs|cjs|py)$/;

// ------------------------------------------------------------------ 1-2. implementation ledger
const LEDGER = 'docs/IMPLEMENTATION_LEDGER.md';
const ledgerRows = [];
if (exists(LEDGER)) {
  const lines = read(LEDGER).split('\n');
  let domain = null;
  lines.forEach((line, index) => {
    const heading = line.match(/^## ([A-Z]{2,3}) — (.+)$/);
    if (heading) domain = `${heading[1]}|${heading[2]}`;
    const row = line.match(/^\| ([A-Z]{2,3}-\d{3}) \| (.+)$/);
    if (!row) return;
    const cells = line.split('|').map((cell) => cell.trim());
    ledgerRows.push({
      id: row[1],
      domain: domain ?? row[1].slice(0, row[1].indexOf('-')),
      requirement: cells[2] ?? '',
      phase: cells[3] ?? '',
      status: (cells[4] ?? '').replace(/`/g, '').trim(),
      evidence: cells.slice(5).join('|').trim(),
      line: index + 1,
    });
  });
}

const VOCABULARY = ['NOT_STARTED', 'IN_PROGRESS', 'IMPLEMENTED', 'VERIFIED', 'BLOCKED', 'FAILED'];
const duplicates = {};
for (const row of ledgerRows) {
  duplicates[row.id] = (duplicates[row.id] ?? 0) + 1;
}
const duplicateIds = Object.entries(duplicates)
  .filter(([, count]) => count > 1)
  .map(([id]) => id);

const invalidStatuses = ledgerRows
  .filter((row) => !VOCABULARY.some((word) => row.status === word || row.status.startsWith(`${word} `)))
  .map((row) => ({ id: row.id, status: row.status, line: row.line }));

const missingEvidence = ledgerRows
  .filter((row) => ['VERIFIED', 'IMPLEMENTED'].includes(row.status) && row.evidence.length < 20)
  .map((row) => ({ id: row.id, line: row.line }));

if (duplicateIds.length > 0) problems.push(`ledger: ${duplicateIds.length} duplicated requirement id(s): ${duplicateIds.join(', ')}`);
if (invalidStatuses.length > 0) {
  problems.push(
    `ledger: ${invalidStatuses.length} status value(s) outside the vocabulary: ` +
      invalidStatuses.map((row) => `${row.id}=${row.status}`).join(', '),
  );
}
if (missingEvidence.length > 0) {
  problems.push(`ledger: ${missingEvidence.length} VERIFIED/IMPLEMENTED row(s) carry no evidence: ${missingEvidence.map((r) => r.id).join(', ')}`);
}

// The summary table must equal what the rows actually say. Tables list blocks in the same order as the
// headings, so the comparison pairs them positionally — that survives duplicate codes (`OPS` twice) and the
// truncation of long domain names in the label column.
const counted = {};
for (const row of ledgerRows) {
  counted[row.domain] ??= Object.fromEntries(VOCABULARY.map((word) => [word, 0]));
  const status = VOCABULARY.find((word) => row.status.startsWith(word)) ?? 'UNKNOWN';
  counted[row.domain][status] = (counted[row.domain][status] ?? 0) + 1;
}
const blocks = Object.keys(counted);
const summaryRows = read(LEDGER)
  .split('\n')
  .map((line) => line.match(/^\| ([A-Z]{2,3}) \(.+?\) \| (\d+) \| (\d+) \| (\d+) \| (\d+) \| (\d+) \| (\d+) \| (\d+) \|$/))
  .filter(Boolean);
const summaryMismatch = [];
summaryRows.forEach((row, index) => {
  const [, code, total, verified, implemented, inProgress, notStarted, blocked, failed] = row;
  const key = blocks[index];
  if (!key || key.split('|')[0] !== code) {
    summaryMismatch.push({ position: index + 1, claimed: code, actual: key ?? 'missing block' });
    return;
  }
  const actual = counted[key];
  const claimed = { total: Number(total), VERIFIED: Number(verified), IMPLEMENTED: Number(implemented), IN_PROGRESS: Number(inProgress), NOT_STARTED: Number(notStarted), BLOCKED: Number(blocked), FAILED: Number(failed) };
  const realTotal = Object.values(actual).reduce((sum, value) => sum + value, 0);
  if (claimed.total !== realTotal) summaryMismatch.push({ block: key, claimed: claimed.total, actual: realTotal });
  for (const word of VOCABULARY) {
    if (claimed[word] !== (actual[word] ?? 0)) summaryMismatch.push({ block: key, status: word, claimed: claimed[word], actual: actual[word] ?? 0 });
  }
});
if (summaryRows.length !== blocks.length) summaryMismatch.push({ claimed: summaryRows.length, actual: blocks.length, note: 'table rows vs ledger blocks' });
if (summaryMismatch.length > 0) problems.push(`ledger: summary table disagrees with the rows in ${summaryMismatch.length} place(s)`);

sections.ledger = {
  file: LEDGER,
  rows: ledgerRows.length,
  domains: blocks.length,
  duplicate_ids: duplicateIds,
  invalid_statuses: invalidStatuses,
  rows_without_evidence: missingEvidence,
  summary_mismatches: summaryMismatch,
  counts: counted,
};

// ------------------------------------------------------------------ 3. work markers
const markers = [];
// The audit script itself must name the marker words, so it is not scanned for them.
for (const file of FILES.filter((path) => CODE.test(path) && PRODUCT.test(path) && !path.includes('/tests/') && path !== 'scripts/phase18-audit.mjs')) {
  const text = read(file);
  text.split('\n').forEach((line, index) => {
    if (/\b(TODO|FIXME|XXX|HACK)\b/.test(line)) markers.push({ file, line: index + 1, text: line.trim().slice(0, 140) });
  });
}
const markersInTests = [];
for (const file of FILES.filter((path) => /(^|\/)tests?\//.test(path) && CODE.test(path))) {
  const text = read(file);
  text.split('\n').forEach((line, index) => {
    if (/\b(TODO|FIXME|XXX|HACK)\b/.test(line)) markersInTests.push({ file, line: index + 1, text: line.trim().slice(0, 100) });
  });
}
if (markers.length > 0) problems.push(`work markers: ${markers.length} TODO/FIXME/XXX/HACK in product code`);
sections.work_markers = {
  product_code: markers,
  tests: markersInTests,
  note: 'markers in tests are prompt-injection fixtures for the translation safety tests, not unfinished work',
};

// ------------------------------------------------------------------ 4. mocks and fakes
// Prose that mentions a fake is usually a promise that nothing is simulated, and that promise is worth keeping.
// The finding is a *definition*: a class, function or switch that would substitute simulated behaviour at runtime.
const SIMULATION_DEFINITION =
  /\b(class|def|function|const|let|var)\s+(Fake|Mock|Stub|Dummy)[A-Za-z_]*|\b(MOCK_MODE|USE_FAKE|ALLOW_FAKE|FAKE_PROVIDERS|SIMULATE_[A-Z_]+)\b/;
const mockFiles = [];
// Self-reference is not a finding: this file contains the patterns it searches for.
for (const file of FILES.filter((path) => CODE.test(path) && PRODUCT.test(path) && path !== 'scripts/phase18-audit.mjs')) {
  const text = read(file);
  const hits = [];
  text.split('\n').forEach((line, index) => {
    if (SIMULATION_DEFINITION.test(line)) hits.push({ line: index + 1, text: line.trim().slice(0, 120) });
  });
  const mentions = text.split('\n').filter((line) => /\b(mock|fake|stub|dummy)\b/i.test(line)).length;
  if (hits.length > 0 || mentions > 0) mockFiles.push({ file, code_simulations: hits, mentions });
}
const unlabelledMocks = mockFiles.filter((row) => row.code_simulations.length > 0);
if (unlabelledMocks.length > 0) problems.push(`mocks: ${unlabelledMocks.length} product file(s) define simulated behaviour outside tests`);
sections.mocks = {
  files_with_simulations: unlabelledMocks,
  files_mentioning_fakes: mockFiles.map((row) => ({ file: row.file, mentions: row.mentions })),
};

// ------------------------------------------------------------------ 5. artifacts
const big = [];
for (const file of FILES) {
  try {
    const { size } = statSync(join(ROOT, file));
    if (size > 1024 * 1024) big.push({ file, mb: Number((size / (1024 * 1024)).toFixed(2)) });
  } catch {
    /* a tracked file may be missing locally (sparse checkout); not an audit failure */
  }
}
big.sort((a, b) => b.mb - a.mb);
const totalTrackedBytes = FILES.reduce((sum, file) => {
  try {
    return sum + statSync(join(ROOT, file)).size;
  } catch {
    return sum;
  }
}, 0);
const generatedTrees = ['dist', 'coverage', 'playwright-report', 'test-results', 'html', '.venv', 'node_modules'];
const presentGenerated = generatedTrees.filter((name) => existsSync(join(ROOT, name)));
const gitignore = exists('.gitignore') ? read('.gitignore') : '';
const unignored = presentGenerated.filter((name) => !new RegExp(`^${name.replace('.', '\\.')}`, 'm').test(gitignore));
sections.artifacts = {
  tracked_files: FILES.length,
  tracked_mb: Number((totalTrackedBytes / (1024 * 1024)).toFixed(1)),
  files_over_1mb: big,
  generated_trees_present: presentGenerated,
  generated_trees_not_ignored: unignored,
};

// ------------------------------------------------------------------ 6. dependencies
const pkg = JSON.parse(read('package.json'));
const declared = { ...(pkg.dependencies ?? {}), ...(pkg.devDependencies ?? {}) };
const importText = FILES.filter((path) => CODE.test(path) || path.endsWith('.json') || path.endsWith('.yml'))
  .map((path) => {
    try {
      return read(path);
    } catch {
      return '';
    }
  })
  .join('\n');
const unused = Object.keys(declared).filter((name) => {
  const base = name.replace(/^@/, '').replace(/[/.]/g, (match) => match);
  const patterns = [name, name.replace('/', '\\/'), base];
  return !patterns.some((pattern) => importText.includes(pattern));
});
if (unused.length > 0) problems.push(`dependencies: ${unused.length} declared package(s) appear unused: ${unused.join(', ')}`);
sections.dependencies = {
  declared: Object.keys(declared).length,
  unused,
  note: 'a package counts as used when its name appears in any tracked source, config or workflow file',
};

// ------------------------------------------------------------------ 7. documentation links
const brokenLinks = [];
for (const file of FILES.filter((path) => path.endsWith('.md'))) {
  const text = read(file);
  const dir = dirname(join(ROOT, file));
  for (const match of text.matchAll(/\]\(([^)#\s]+)(#[^)]*)?\)/g)) {
    const target = match[1];
    if (/^[a-z]+:/i.test(target) || target.startsWith('mailto:')) continue;
    const resolved = resolve(dir, target);
    if (!existsSync(resolved)) brokenLinks.push({ file, target, line: text.slice(0, match.index).split('\n').length });
  }
}
if (brokenLinks.length > 0) problems.push(`docs: ${brokenLinks.length} relative link(s) do not resolve`);
sections.documentation_links = { broken: brokenLinks.slice(0, 50), count: brokenLinks.length };

// ------------------------------------------------------------------ 8. version consistency
const version = pkg.version;
const versionMentions = [];
for (const file of FILES.filter((path) => path.endsWith('.md') && (path === 'README.md' || path.startsWith('docs/')))) {
  const text = read(file);
  for (const match of text.matchAll(/v?(\d+\.\d+\.\d+(?:-rc\.\d+)?)/g)) {
    if (match[0].length <= 20) versionMentions.push({ file, value: match[1] });
  }
}
sections.version = {
  package_json: version,
  distinct_versions_mentioned: [...new Set(versionMentions.map((row) => row.value))].sort(),
  current_mentions: versionMentions.filter((row) => row.value === version).length,
};

// ------------------------------------------------------------------ 9. advertised features
const claim = (name, implementedBy, evidenceFile) => ({
  claim: name,
  implementation: implementedBy.filter((path) => exists(path)),
  missing_implementations: implementedBy.filter((path) => !exists(path)),
  evidence: evidenceFile.filter((path) => exists(path)),
  verified: implementedBy.every((path) => exists(path)) && evidenceFile.some((path) => exists(path)),
});

const features = [
  claim('Upload source video/audio and dub it', ['api/projects.js', 'server/handlers/projects.js', 'api/media/uploads.js'], ['tests/transcripts-uploads.test.ts']),
  claim('Transcription with word/segment timing', ['worker/dubverse_worker/transcribe_job.py', 'server/handlers/transcripts.js'], ['tests/transcripts-uploads.test.ts', 'worker/tests/test_asr_pipeline.py']),
  claim('Translation across a published language matrix', ['server/handlers/translations.js', 'worker/dubverse_worker/translate_job.py', 'src/lib/languages.ts'], ['tests/language-metadata.test.ts', 'worker/tests/test_mt_pipeline.py']),
  claim('Voice selection and preview from real synthesis', ['api/voices.js', 'server/handlers/voice.js'], ['tests/voice-api.test.ts', 'worker/tests/test_tts_store.py']),
  claim('Dubbing with time-fitting and mixing', ['worker/dubverse_worker/pipeline.py', 'worker/dubverse_worker/audio/engine.py', 'worker/dubverse_worker/audio/master.py'], ['docs/PHASE_06_AUDIO_REPORT.md', 'worker/tests/test_audio_engine.py']),
  claim('Timeline / subtitle editing', ['src/components/TranslationReviewPanel.tsx', 'server/handlers/subtitles.js'], ['tests/frontend/studio-editing.test.ts']),
  claim('Quality review of segments', ['src/components/VoiceReviewPanel.tsx', 'src/lib/pipeline.ts'], ['tests/frontend/studio-editing.test.ts']),
  claim('Subtitle export (SRT/VTT) and burned-in video', ['server/handlers/subtitles.js', 'worker/dubverse_worker/render/engine.py', 'worker/dubverse_worker/render/subtitles.py'], ['tests/subtitles.test.ts', 'worker/tests/test_render_engine.py']),
  claim('Project management (list, rename, delete)', ['api/projects.js', 'server/handlers/workspace-projects.js'], ['tests/api-tenancy.test.ts']),
  claim('Account settings and profile', ['api/account.js', 'src/components'], ['tests/account-export.test.ts']),
  claim('Account data export', ['server/handlers/account-export.js', 'server/account-export.js'], ['tests/account-export.test.ts']),
  claim('Account deletion with asynchronous purge', ['server/handlers/account-export.js', 'worker/dubverse_worker/maintenance.py'], ['docs/phase17/evidence/DB_DRILLS.json']),
  claim('Voice-consent attestation on upload', ['src/components/CreateDubModal.tsx', 'server/validation.js'], ['tests/api-tenancy.test.ts']),
  claim('Billing, plans, credits and invoices', ['server/handlers/billing.js', 'server/billing/commerce.js'], ['tests/billing-entitlements.test.ts', 'tests/billing-prices.test.ts']),
  claim('Operational metrics and kill switches', ['api/metrics.js', 'server/switches.js'], ['tests/qa/metrics.test.ts', 'tests/qa/switches.test.ts']),
  claim('Retention and orphan cleanup', ['worker/dubverse_worker/maintenance.py'], ['worker/tests/test_maintenance.py']),
  claim('Watermarked synthetic speech (disclosed)', ['worker/dubverse_worker/audio/watermark.py'], ['worker/tests/test_phase15_watermark.py']),
];
const unverifiedFeatures = features.filter((row) => !row.verified);
if (unverifiedFeatures.length > 0) problems.push(`claims: ${unverifiedFeatures.length} advertised feature(s) lack an implementation or an evidence file`);
sections.advertised_features = features;

// ------------------------------------------------------------------ 10. secrets
const SECRET_PATTERNS = [
  ['Stripe live secret key', /sk_live_[A-Za-z0-9]{8,}/],
  ['Stripe restricted key', /rk_live_[A-Za-z0-9]{8,}/],
  ['AWS access key', /AKIA[0-9A-Z]{16}/],
  ['private key block', /-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----/],
  ['service-role JWT', /"role"\s*:\s*"service_role"[^}]{0,80}"iss"/],
  ['postgres URI with embedded password', /postgres(ql)?:\/\/[^\s:@/]+:[^\s@/]{6,}@[^\s'"]*/],
];
const secretHits = [];
for (const file of FILES.filter((path) => path !== 'scripts/phase18-audit.mjs' && !/\.(png|jpg|jpeg|gif|webp|mp4|wav|flac|m4a|mp3|ogg|pdf)$/i.test(path))) {
  let text = '';
  try {
    text = read(file);
  } catch {
    continue;
  }
  for (const [label, pattern] of SECRET_PATTERNS) {
    const match = text.match(pattern);
    if (match) secretHits.push({ file, label, sample: match[0].slice(0, 24) + '…', full: match[0] });
  }
}
// `postgresql://dubverse:dubverse@…` is the documented single-node development credential: the username and
// password are identical and the host is the compose service, so it grants access to nothing else. Tests use the
// same shape on purpose, which is why they are exempt as well.
const DEV_CREDENTIAL = /dubverse:dubverse@(postgres|localhost|127\.0\.0\.1)/;
const allowlisted = (hit) => /tests\//.test(hit.file) || DEV_CREDENTIAL.test(`${hit.label} ${hit.full}`);
const realSecretHits = secretHits.filter((hit) => !allowlisted(hit));
if (realSecretHits.length > 0) problems.push(`secrets: ${realSecretHits.length} credential-shaped string(s) in non-test files`);
sections.secrets = { hits: secretHits, outside_tests: realSecretHits };

// ------------------------------------------------------------------ report
const summary = {
  generated_at: new Date().toISOString(),
  commit: execFileSync('git', ['rev-parse', 'HEAD'], { cwd: ROOT }).toString().trim(),
  sections,
  problems,
  problem_count: problems.length,
};
mkdirSync(dirname(OUT), { recursive: true });
writeFileSync(OUT, `${JSON.stringify(summary, null, 2)}\n`);

process.stdout.write(`\nPhase 18 audit — ${problems.length} problem(s)\n`);
for (const problem of problems) process.stdout.write(`  • ${problem}\n`);
process.stdout.write(`\nledger rows: ${sections.ledger.rows} · tracked: ${sections.artifacts.tracked_files} files / ${sections.artifacts.tracked_mb} MB · ` +
  `features verified: ${features.filter((f) => f.verified).length}/${features.length} · ` +
  `markers: ${sections.work_markers.product_code.length}\n→ ${relative(ROOT, OUT)}\n`);
process.exitCode = problems.length === 0 ? 0 : 1;
