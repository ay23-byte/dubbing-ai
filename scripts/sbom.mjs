#!/usr/bin/env node
/**
 * Software bill of materials (task 18.22).
 *
 *   npm run sbom            # writes docs/phase18/SBOM.cdx.json
 *   npm run sbom -- --check # exits non-zero if the committed SBOM is stale
 *
 * CycloneDX 1.5 JSON, built from what is actually installed and pinned rather than from a wish list:
 * `package-lock.json` for every npm package (licence read from the package's own manifest), and the worker's
 * `requirements*.lock.txt` files for every Python package. A buyer can diff two SBOMs to see exactly what changed
 * between releases, and an auditor can answer "is CVE-xxxx in this build" without reading a lockfile by hand.
 */
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';

const ROOT = resolve(dirname(new URL(import.meta.url).pathname), '..');
const OUT = join(ROOT, 'docs/phase18/SBOM.cdx.json');
const root = JSON.parse(readFileSync(join(ROOT, 'package.json'), 'utf8'));

const components = new Map();

function licenceOf(name) {
  try {
    const manifest = JSON.parse(readFileSync(join(ROOT, 'node_modules', name, 'package.json'), 'utf8'));
    const licence = manifest.license ?? manifest.licenses?.[0];
    if (typeof licence === 'string') return [{ license: { id: licence } }];
    if (licence?.type) return [{ license: { id: licence.type } }];
    if (Array.isArray(manifest.licenses) && manifest.licenses[0]?.type) return [{ license: { id: manifest.licenses[0].type } }];
    return undefined;
  } catch {
    return undefined;
  }
}

// ---------------------------------------------------------------- npm
const lock = JSON.parse(readFileSync(join(ROOT, 'package-lock.json'), 'utf8'));
for (const [path, meta] of Object.entries(lock.packages ?? {})) {
  if (!path.startsWith('node_modules/')) continue;
  const name = meta.name ?? path.slice(path.lastIndexOf('node_modules/') + 'node_modules/'.length);
  const version = meta.version;
  if (!name || !version) continue;
  const key = `npm:${name}@${version}`;
  if (components.has(key)) continue;
  components.set(key, {
    type: 'library',
    name,
    version,
    purl: `pkg:npm/${name.replace('@', '%40')}@${version}`,
    scope: meta.dev ? 'optional' : 'required',
    ...(licenceOf(name) ? { licenses: licenceOf(name) } : {}),
    properties: [{ name: 'dubverse:ecosystem', value: 'npm' }],
  });
}

// ---------------------------------------------------------------- python
const LOCKFILES = [
  'requirements.lock.txt',
  'requirements.runtime.lock.txt',
  'requirements.asr.lock.txt',
  'requirements.mt.lock.txt',
  'requirements.tts.lock.txt',
  'requirements.cuda.lock.txt',
];
const pythonSeen = new Set();
for (const file of LOCKFILES) {
  const path = join(ROOT, 'worker', file);
  if (!existsSync(path)) continue;
  for (const line of readFileSync(path, 'utf8').split('\n')) {
    const match = line.trim().match(/^([A-Za-z0-9_.-]+)==([^\s;]+)/);
    if (!match) continue;
    const [, name, version] = match;
    const key = `pypi:${name}@${version}`;
    pythonSeen.add(name.toLowerCase());
    if (components.has(key)) {
      components.get(key).properties.push({ name: 'dubverse:lockfile', value: `worker/${file}` });
      continue;
    }
    components.set(key, {
      type: 'library',
      name,
      version,
      purl: `pkg:pypi/${name.toLowerCase().replace(/_/g, '-')}@${version}`,
      scope: 'required',
      properties: [
        { name: 'dubverse:ecosystem', value: 'pypi' },
        { name: 'dubverse:lockfile', value: `worker/${file}` },
      ],
    });
  }
}

const sbom = {
  bomFormat: 'CycloneDX',
  specVersion: '1.5',
  version: 1,
  metadata: {
    timestamp: new Date().toISOString(),
    tools: [{ vendor: 'Dubverse', name: 'scripts/sbom.mjs', version: '1' }],
    component: { type: 'application', name: root.name, version: root.version, purl: `pkg:npm/${root.name}@${root.version}` },
    properties: [
      { name: 'dubverse:commit', value: process.env.GIT_COMMIT ?? 'working-tree' },
      { name: 'dubverse:scope', value: 'npm runtime+dev (from package-lock.json), Python runtime (from worker/requirements*.lock.txt)' },
    ],
  },
  components: [...components.values()].sort((a, b) => a.name.localeCompare(b.name)),
};

const body = `${JSON.stringify(sbom, null, 2)}\n`;
const npm = sbom.components.filter((c) => c.properties.some((p) => p.value === 'npm')).length;
const pypi = sbom.components.length - npm;

if (process.argv.includes('--check')) {
  const existing = existsSync(OUT) ? readFileSync(OUT, 'utf8') : '';
  const normalise = (text) => (text ? JSON.stringify({ ...JSON.parse(text), metadata: { ...JSON.parse(text).metadata, timestamp: 0 } }) : '');
  if (normalise(existing) !== normalise(body)) {
    console.error('SBOM is stale — run `npm run sbom` and commit the result.');
    process.exit(1);
  }
  console.log(`SBOM current: ${npm} npm + ${pypi} Python components`);
  process.exit(0);
}

mkdirSync(dirname(OUT), { recursive: true });
writeFileSync(OUT, body);
console.log(`SBOM: ${sbom.components.length} components (${npm} npm, ${pypi} Python) → docs/phase18/SBOM.cdx.json`);
