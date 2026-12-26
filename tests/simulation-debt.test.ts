import { existsSync, readFileSync, readdirSync, statSync } from 'node:fs';
import { join, relative, sep } from 'node:path';
import { describe, expect, it } from 'vitest';

/**
 * Guard test: production code must contain no simulated output (mission rules R1/R2).
 *
 * Phase 01 tracked this debt in `tests/fixtures/simulation-debt.json` because the counts were
 * non-zero. Phase 02 removed every occurrence, so the budget file is gone and the gate is now
 * absolute: a single occurrence fails the suite. Phase 08 keeps it that way.
 */

const ROOT = join(import.meta.dirname, '..');
const SCANNED_DIRS = ['src', 'api', 'server'];
const SCANNED_EXTENSIONS = ['.ts', '.tsx', '.js', '.mjs'];
const LEGACY_MODULES = ['src/lib/dubEngine.ts', 'src/contexts/WalletContext.tsx'];

interface Rule {
  id: string;
  description: string;
  req: string;
  pattern: RegExp;
}

const RULES: Rule[] = [
  {
    id: 'SIM-001',
    description: 'Hardcoded demo identity used as the authenticated user',
    req: 'SEC-002',
    pattern: /demo@dubverse\.ai/g,
  },
  {
    id: 'SIM-002',
    description: 'Client-side job progress/completion simulator',
    req: 'UI-001',
    pattern: /\bsimulate\b/g,
  },
  {
    id: 'SIM-003',
    description: 'Canned transcript/translation lookup presented as ASR/MT output',
    req: 'DUB-003/DUB-005',
    pattern: /\bTRANSLATIONS\b|\btranslateSegments\b|\bSOURCE_SEGMENTS\b/g,
  },
  {
    id: 'SIM-004',
    description: 'Fabricated quality metrics',
    req: 'UI-003',
    pattern: /\b98\.2%|\b99\.1%|\b4\.8\/5/g,
  },
  {
    id: 'SIM-005',
    description: 'Demo checkout that pretends a payment succeeded',
    req: 'BIL-001',
    pattern: /Demo checkout/g,
  },
  {
    id: 'SIM-006',
    description: 'Raw card-number / CVC capture in application code',
    req: 'SEC-005',
    pattern: /\bfmtCard\b|\bcvc\b|\bCVC\b/g,
  },
  {
    id: 'SIM-007',
    description: 'Non-deterministic randomness in production progress/pricing',
    req: 'UI-001',
    pattern: /Math\.random\(\)/g,
  },
  {
    id: 'SIM-008',
    description: 'Reintroduced demo identity constant or the retired client-side engine module',
    req: 'SEC-002/R1',
    pattern: /\bDEMO_EMAIL\b|[\\/]dubEngine['"]/g,
  },
];

interface Finding {
  id: string;
  file: string;
  count: number;
  sample: string;
}

function listSourceFiles(dir: string): string[] {
  const absolute = join(ROOT, dir);
  const out: string[] = [];
  const walk = (current: string) => {
    for (const entry of readdirSync(current)) {
      const path = join(current, entry);
      const stats = statSync(path);
      if (stats.isDirectory()) walk(path);
      else if (SCANNED_EXTENSIONS.some((ext) => entry.endsWith(ext))) out.push(path);
    }
  };
  walk(absolute);
  return out;
}

const scannedFiles = SCANNED_DIRS.flatMap((dir) => listSourceFiles(dir));

function scan(): Finding[] {
  const findings: Finding[] = [];
  for (const file of scannedFiles) {
    const relativePath = relative(ROOT, file).split(sep).join('/');
    const source = readFileSync(file, 'utf8');
    for (const rule of RULES) {
      const matches = source.match(rule.pattern);
      if (!matches) continue;
      const first = source.slice(Math.max(0, source.search(rule.pattern) - 40), source.search(rule.pattern) + 60);
      findings.push({ id: rule.id, file: relativePath, count: matches.length, sample: first.replace(/\s+/g, ' ') });
    }
  }
  return findings.sort((a, b) => a.id.localeCompare(b.id) || a.file.localeCompare(b.file));
}

describe('no simulated output in production code', () => {
  it('scans the production source tree (guards against a vacuous pass)', () => {
    expect(scannedFiles.length).toBeGreaterThanOrEqual(40);
    const relativePaths = scannedFiles.map((file) => relative(ROOT, file).split(sep).join('/'));
    expect(relativePaths).toContain('src/lib/api.ts');
    expect(relativePaths.some((path) => path.startsWith('api/'))).toBe(true);
    expect(relativePaths.some((path) => path.startsWith('server/handlers/'))).toBe(true);
  });

  it('finds no simulated behaviour anywhere in src/ or api/', () => {
    const findings = scan();
    const ruleFor = (id: string) => RULES.find((rule) => rule.id === id);
    expect(
      findings.map((finding) => `${finding.id} (${ruleFor(finding.id)?.description}) in ${finding.file} ×${finding.count}: …${finding.sample}…`),
      'Production code may not fake output (rule R1). Simulated behaviour belongs in a clearly identified test double.',
    ).toEqual([]);
  });

  it('keeps the retired simulation modules deleted', () => {
    for (const module of LEGACY_MODULES) {
      expect(existsSync(join(ROOT, module)), `${module} was deleted in Phase 02 and must not return`).toBe(false);
    }
  });
});
