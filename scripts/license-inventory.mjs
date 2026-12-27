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

function readPythonLock() {
  const lines = readFileSync(PY_LOCK, 'utf8').split('\n');
  return lines
    .map((line) => line.trim())
    .filter((line) => line && !line.startsWith('#'))
    .map((line) => {
      const [name, version] = line.split('==');
      return { name: normalizeName(name), version: (version ?? '').trim() };
    });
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
      violations.push(`${pkg.name}==${pkg.version} — missing from the Python licence inventory`);
      continue;
    }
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

function render(npmPackages, pythonPackages) {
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
  lines.push(`## Summary — ${npmPackages.length} npm packages, ${pythonPackages.length} Python packages`);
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
  lines.push('## Python dependencies (from `worker/requirements.lock.txt`)');
  lines.push('');
  lines.push('| Package | Version | Licence |');
  lines.push('|---|---|---|');
  for (const pkg of pythonPackages.sort((a, b) => a.name.localeCompare(b.name))) {
    lines.push(`| ${pkg.name} | ${pkg.version} | ${PYTHON_LICENSES[pkg.name] ?? 'MISSING'} |`);
  }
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
const pythonPackages = readPythonLock();
const violations = evaluate(npmPackages, pythonPackages);

if (violations.length > 0) {
  console.error('[licenses] denied or unrecorded licences:\n  - ' + violations.join('\n  - '));
  process.exit(1);
}

const rendered = render(npmPackages, pythonPackages);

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
