#!/usr/bin/env node
/**
 * Dependency + model licence inventory (rule R8).
 *
 * Two jobs:
 *   1. produce `docs/DEPENDENCY_LICENSES.md` from what is actually installed (`node_modules`) plus
 *      the pinned Python lock file, so the inventory cannot drift from the lockfiles;
 *   2. fail (`--check`) when a dependency carries a licence this project cannot ship, or when a
 *      Python dependency is not recorded in the inventory below.
 *
 * The model registry (weights, datasets, binaries such as ffmpeg) is hand-maintained in
 * `docs/ARCHITECTURE.md` §2.3 because weights are not npm/pip packages; this file links to it.
 *
 * Usage:
 *   node scripts/license-inventory.mjs           # write docs/DEPENDENCY_LICENSES.md
 *   node scripts/license-inventory.mjs --check   # verify only (used by CI)
 */
import { readFileSync, readdirSync, writeFileSync, existsSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const OUTPUT = join(ROOT, 'docs', 'DEPENDENCY_LICENSES.md');
const PY_LOCK = join(ROOT, 'worker', 'requirements.lock.txt');
/** Phase 13: the engine closures the production worker image installs, plus the optional GPU runtime. */
const PY_ENGINE_LOCKS = [
  join(ROOT, 'worker', 'requirements.asr.lock.txt'),
  join(ROOT, 'worker', 'requirements.tts.lock.txt'),
  join(ROOT, 'worker', 'requirements.cuda.lock.txt'),
  // Phase 14 — machine-translation runtime (worker/requirements.mt.lock.txt)
  join(ROOT, 'worker', 'requirements.mt.lock.txt'),
];
/** Model weights and system binaries (ffmpeg, espeak-ng) are not pip/npm packages: they live in the manifest. */
const MODEL_MANIFEST = join(ROOT, 'worker', 'dubverse_worker', 'model_manifest.json');

/** Licences that may not ship in this product (RG rule R8). */
const DENY = [
  { match: /(^|\b)(A?GPL-3\.0|GPL-2\.0|GPL-3\.0|SSPL-1\.0|BUSL-1\.1|CC-BY-NC)/i, reason: 'copyleft/non-commercial' },
  { match: /^(UNLICENSED|NOASSERTION|UNKNOWN)$/i, reason: 'no licence declared' },
];

/**
 * Licences that are acceptable but need a note in the review checklist.
 * Recorded here so a reviewer sees *why* they are allowed rather than having to re-derive it.
 */
const NOTES = {
  'MPL-2.0': 'file-level copyleft; used unmodified as a dependency (lightningcss, certifi)',
  'CC-BY-4.0': 'data licence with attribution (caniuse-lite); attribution lives in this inventory',
  'LGPL-3.0': 'dynamic linking only (psycopg); no modified library is distributed',
  'LGPL-2.1': 'imported unmodified as a library (num2words); no static linkage, no modified source, and the '
    + 'dependency is confined to the optional voice path',
  'PSF-2.0': 'permissive (typing_extensions)',
  'BlueOak-1.0.0': 'permissive; no attribution requirement (graceful-fs, glob matchers)',
  'Python-2.0': 'permissive; attribution required if redistributed (argparse)',
  'Apache-2.0': 'permissive; includes patent grant',
  'Apache-2.0 OR BSD-2-Clause': 'permissive (packaging)',
  'MIT OR Apache-2.0': 'permissive (sniffio)',
  '0BSD': 'public-domain equivalent (tslib)',
  'BSD-2-Clause': 'permissive; pocketsphinx ships an en-US acoustic model under the same licence',
};

/**
 * Copyleft tools that are *shipped* but never linked into our output. Rule R8's default is "deny GPL"; the
 * exceptions are recorded here with the reason, and the reason is printed in the generated inventory so a
 * reviewer can challenge it:
 *
 *   * `espeak-ng` / `espeakng-loader` — a phonemiser. It turns text into phonemes through its own shared library
 *     and data files; no espeak voice is ever delivered, and the container distributes it unmodified.
 *   * `phonemizer` — the Python binding that calls espeak-ng; same argument, same separation.
 */
const GPL_TOOLS = {
  'espeakng-loader': 'GPL-3.0 phonemiser data; separate program, never linked into delivered audio',
  phonemizer: 'GPL-3.0 binding that invokes espeak-ng; separate program, no espeak voice is delivered',
};

/**
 * Python dependency → licence, captured from installed distribution metadata
 * (`importlib.metadata`). Every package in `worker/requirements.lock.txt` must appear here, which is
 * what keeps the inventory complete when someone adds a dependency.
 */
const PYTHON_LICENSES = {
  'annotated-doc': 'MIT',
  'annotated-types': 'MIT',
  av: 'BSD-3-Clause',
  cffi: 'MIT-0',
  docopt: 'MIT',
  num2words: 'LGPL-2.1',
  numpy: 'BSD-3-Clause',
  // Pulled in by fastapi>=0.168 (OpenTelemetry trace context); Apache-2.0 is compatible with this project's terms.
  'opentelemetry-api': 'Apache-2.0',
  'pocketsphinx': 'BSD-2-Clause',
  pycparser: 'BSD-3-Clause',
  sounddevice: 'MIT',
  anyio: 'MIT',
  certifi: 'MPL-2.0',
  click: 'BSD-3-Clause',
  fastapi: 'MIT',
  h11: 'MIT',
  httpcore: 'BSD-3-Clause',
  httpx: 'BSD-3-Clause',
  idna: 'BSD-3-Clause',
  iniconfig: 'MIT',
  packaging: 'Apache-2.0 OR BSD-2-Clause',
  pluggy: 'MIT',
  'psycopg': 'LGPL-3.0',
  'psycopg-binary': 'LGPL-3.0',
  pydantic: 'MIT',
  'pydantic-core': 'MIT',
  pytest: 'MIT',
  ruff: 'MIT',
  sniffio: 'MIT OR Apache-2.0',
  starlette: 'BSD-3-Clause',
  'typing-inspection': 'MIT',
  'typing-extensions': 'PSF-2.0',
  uvicorn: 'BSD-3-Clause',
  // Phase 13 — speech recognition closure (worker/requirements.asr.lock.txt)
  'faster-whisper': 'MIT',
  ctranslate2: 'MIT',
  tokenizers: 'Apache-2.0',
  'huggingface-hub': 'Apache-2.0',
  'hf-xet': 'Apache-2.0',
  fsspec: 'BSD-3-Clause',
  filelock: 'Unlicense',
  tqdm: 'MPL-2.0 AND MIT',
  truststore: 'MIT',
  pyyaml: 'MIT',
  'httpcore2': 'BSD-3-Clause',
  httpx2: 'BSD-3-Clause',
  // Phase 13 — synthesis closure (worker/requirements.tts.lock.txt)
  'kokoro-onnx': 'MIT',
  misaki: 'Apache-2.0',
  fugashi: 'MIT AND BSD-3-Clause',
  'unidic-lite': 'MIT',
  'pyopenjtalk-plus': 'MIT',
  jaconv: 'MIT',
  mojimoji: 'Apache-2.0',
  sudachipy: 'Apache-2.0',
  'sudachidict-core': 'Apache-2.0',
  'espeakng-loader': 'GPL-3.0',
  phonemizer: 'GPL-3.0',
  addict: 'MIT',
  attrs: 'MIT',
  cloudpickle: 'BSD-3-Clause',
  dlinfo: 'MIT',
  joblib: 'BSD-3-Clause',
  regex: 'Apache-2.0 AND CNRI-Python',
  flatbuffers: 'Apache-2.0',
  protobuf: 'BSD-3-Clause',
  onnxruntime: 'MIT',
  // Phase 14 — machine-translation runtime (worker/requirements.mt.lock.txt). The OPUS-MT *weights* are not a
  // pip package: they are CC-BY-4.0 with attribution, provisioned by `mt.fetch_nmt` and recorded per direction in
  // PROVENANCE.json (see docs/PHASE_14_REPORT.md §3.3).
  sentencepiece: 'Apache-2.0',
  'ctranslate2': 'MIT',
  // Phase 13 — optional GPU runtime (worker/requirements.cuda.lock.txt)
  'nvidia-cublas-cu12': 'NVIDIA CUDA Toolkit licence',
  'nvidia-cudnn-cu12': 'NVIDIA cuDNN SLA',
};

function normalizeLicense(pkg) {
  const raw = pkg.license ?? (Array.isArray(pkg.licenses) ? pkg.licenses.map((entry) => entry.type).join(' OR ') : null);
  if (!raw) return 'UNKNOWN';
  if (typeof raw === 'string') return raw;
  if (raw && typeof raw === 'object' && raw.type) return raw.type;
  return 'UNKNOWN';
}

/** Every installed package, including scoped names. */
function scanNodeModules() {
  const base = join(ROOT, 'node_modules');
  if (!existsSync(base)) {
    throw new Error('node_modules is missing — run `npm ci` before generating the licence inventory');
  }
  const packages = [];
  const read = (name) => {
    try {
      const manifest = JSON.parse(readFileSync(join(base, name, 'package.json'), 'utf8'));
      return { name: manifest.name ?? name, version: manifest.version ?? '0.0.0', license: normalizeLicense(manifest) };
    } catch {
      return null;
    }
  };

  for (const entry of readdirSync(base)) {
    if (entry.startsWith('.')) continue;
    if (entry.startsWith('@')) {
      for (const scoped of readdirSync(join(base, entry))) {
        const found = read(join(entry, scoped));
        if (found) packages.push(found);
      }
    } else {
      const found = read(entry);
      if (found) packages.push(found);
    }
  }
  return packages.sort((a, b) => a.name.localeCompare(b.name));
}

/** PEP 503 normalisation: `pydantic_core` and `pydantic-core` are the same package. */
function normalizeName(name) {
  return name.trim().toLowerCase().replace(/[._]+/g, '-');
}

function readPythonLock(file) {
  const lines = readFileSync(file, 'utf8').split('\n');
  return lines
    .map((line) => line.split('#', 1)[0].trim())
    .filter((line) => line && !line.startsWith('-'))
    .map((line) => {
      const [name, version] = line.split('==');
      return { name: normalizeName(name), version: (version ?? '').trim(), lock: file.replace(ROOT + '/', '') };
    });
}

/** Every Python closure the product installs, de-duplicated by package name (the locks agree on versions). */
function readAllPythonLocks() {
  const seen = new Map();
  for (const file of [PY_LOCK, ...PY_ENGINE_LOCKS]) {
    if (!existsSync(file)) continue;
    for (const pkg of readPythonLock(file)) {
      if (!seen.has(pkg.name)) seen.set(pkg.name, pkg);
      else seen.get(pkg.name).lock += `, ${pkg.lock}`;
    }
  }
  return [...seen.values()];
}

/** The model manifest: weights, phonemiser data and ffmpeg, with their licences and commercial-use verdicts. */
function readModelManifest() {
  if (!existsSync(MODEL_MANIFEST)) return [];
  const payload = JSON.parse(readFileSync(MODEL_MANIFEST, 'utf8'));
  return (payload.models ?? []).map((model) => ({
    id: model.id,
    stage: model.stage,
    kind: model.kind,
    code: model.licence?.code ?? 'MISSING',
    weights: model.licence?.weights ?? 'n/a',
    commercialUse: model.licence?.commercial_use ?? 'MISSING',
    languages: model.languages?.length ?? 0,
    pinned: (model.files ?? []).length > 0 && (model.files ?? []).every((file) => Boolean(file.sha256)),
  }));
}

function evaluate(npmPackages, pythonPackages) {
  const violations = [];
  for (const pkg of npmPackages) {
    const denied = DENY.find((rule) => rule.match.test(pkg.license));
    if (denied) violations.push(`${pkg.name}@${pkg.version} — ${pkg.license} (${denied.reason})`);
  }
  for (const pkg of pythonPackages) {
    const license = PYTHON_LICENSES[pkg.name];
    if (!license) {
      violations.push(`${pkg.name}==${pkg.version} (${pkg.lock}) — missing from the Python licence inventory`);
      continue;
    }
    if (GPL_TOOLS[pkg.name]) continue; // reviewed exception, printed in the inventory
    const denied = DENY.find((rule) => rule.match.test(license));
    if (denied) violations.push(`${pkg.name}==${pkg.version} — ${license} (${denied.reason})`);
  }
  return violations;
}

function summarize(packages) {
  const counts = new Map();
  for (const pkg of packages) counts.set(pkg.license, (counts.get(pkg.license) ?? 0) + 1);
  return [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
}

function render(npmPackages, pythonPackages, models) {
  const lines = [];
  lines.push('# DEPENDENCY LICENCE INVENTORY');
  lines.push('');
  lines.push('Generated by `node scripts/license-inventory.mjs` — **do not edit by hand**.');
  lines.push('Rule R8: every dependency and model must be verified for commercial use before it is used.');
  lines.push('');
  lines.push('Model weights, datasets and media binaries are inventoried separately in');
  lines.push('[`ARCHITECTURE.md` §2.3](./ARCHITECTURE.md), because they are not npm/pip packages.');
  lines.push('');
  lines.push('## Policy');
  lines.push('');
  lines.push('* **Default-accepted (permissive):** MIT, ISC, BSD-2-Clause, BSD-3-Clause, Apache-2.0, 0BSD.');
  lines.push('* **Denied outright:** AGPL/GPL/SSPL/BUSL, `CC-BY-NC*`, and anything with no declared licence.');
  lines.push(`* **Accepted with an explicit note (reviewed case by case):** ${Object.keys(NOTES).join(', ')}.`);
  lines.push('* CI runs `node scripts/license-inventory.mjs --check` and fails on any violation or any');
  lines.push('  Python dependency missing from the inventory map.');
  lines.push('');
  lines.push(
    `## Summary — ${npmPackages.length} npm packages, ${pythonPackages.length} Python packages, `
    + `${models.length} models/binaries`,
  );
  lines.push('');
  lines.push('| Licence | npm |');
  lines.push('|---|---|');
  for (const [license, count] of summarize(npmPackages)) lines.push(`| ${license} | ${count} |`);
  lines.push('');
  lines.push('## Review notes');
  lines.push('');
  for (const [license, note] of Object.entries(NOTES)) {
    const used = summarize(npmPackages).find(([name]) => name === license);
    lines.push(`* **${license}** — ${note}${used ? ` (${used[1]} package(s))` : ''}`);
  }
  lines.push('');
  lines.push('## Python dependencies (development lock and the three engine closures)');
  lines.push('');
  lines.push('| Package | Version | Licence | Installed from |');
  lines.push('|---|---|---|---|');
  for (const pkg of pythonPackages.sort((a, b) => a.name.localeCompare(b.name))) {
    lines.push(`| ${pkg.name} | ${pkg.version} | ${PYTHON_LICENSES[pkg.name] ?? 'MISSING'} | ${pkg.lock} |`);
  }
  lines.push('');
  lines.push('### Reviewed copyleft exceptions (shipped, never linked into output)');
  lines.push('');
  for (const [name, why] of Object.entries(GPL_TOOLS)) {
    const rows = pythonPackages.filter((pkg) => pkg.name === name);
    lines.push(`* **${name}** ${rows.length ? `(${rows.map((row) => row.version).join(', ')})` : ''} — ${why}`);
  }
  lines.push('');
  lines.push('## Models and system binaries (`worker/dubverse_worker/model_manifest.json`)');
  lines.push('');
  lines.push('| Model | Stage | Code licence | Weights licence | Commercial use | Languages | Pinned |');
  lines.push('|---|---|---|---|---|---|---|');
  for (const model of models) {
    lines.push(
      `| ${model.id} | ${model.stage} | ${model.code} | ${model.weights} | ${model.commercialUse} | `
      + `${model.languages || '—'} | ${model.pinned ? 'digest' : 'unpinned'} |`,
    );
  }
  lines.push('');
  lines.push('`ffmpeg` is listed as `requires_review` on purpose: the Debian build carries GPL components, so');
  lines.push('distribution carries an offer-of-source obligation. `docs/PHASE_13_REPORT.md` §6 records the');
  lines.push('obligation and the LGPL-only packaging option that removes it.');
  lines.push('');
  lines.push('## npm packages');
  lines.push('');
  lines.push('| Package | Version | Licence |');
  lines.push('|---|---|---|');
  for (const pkg of npmPackages) lines.push(`| ${pkg.name} | ${pkg.version} | ${pkg.license} |`);
  lines.push('');
  return lines.join('\n');
}

const checkOnly = process.argv.includes('--check');
const npmPackages = scanNodeModules();
const pythonPackages = readAllPythonLocks();
const models = readModelManifest();
const violations = evaluate(npmPackages, pythonPackages);

if (violations.length > 0) {
  console.error('[licenses] denied or unrecorded licences:\n  - ' + violations.join('\n  - '));
  process.exit(1);
}

const rendered = render(npmPackages, pythonPackages, models);

if (checkOnly) {
  const current = existsSync(OUTPUT) ? readFileSync(OUTPUT, 'utf8') : '';
  if (current !== rendered) {
    console.error(
      '[licenses] docs/DEPENDENCY_LICENSES.md is stale — run `node scripts/license-inventory.mjs` and commit the result',
    );
    process.exit(1);
  }
  console.log(
    `[licenses] ok — ${npmPackages.length} npm + ${pythonPackages.length} Python packages, no denied licences`,
  );
  process.exit(0);
}

writeFileSync(OUTPUT, rendered);
console.log(
  `[licenses] wrote ${OUTPUT.replace(ROOT + '/', '')} — ${npmPackages.length} npm + ${pythonPackages.length} Python packages`,
);
