import { readFileSync, readdirSync, statSync, writeFileSync } from 'node:fs';
import { join, relative, sep } from 'node:path';
import { describe, expect, it } from 'vitest';

/**
 * Guard test: production code must contain no simulated output (mission rule R1/R2).
 *
 * Phase 01 records the current amount of simulated behaviour in a committed budget
 * (`tests/fixtures/simulation-debt.json`). The gate fails when NEW simulated behaviour is added.
 * Phase 02 must drive every count to zero and delete this baseline file entirely.
 *
 * Regenerate the budget after removing (never after adding) simulated behaviour:
 *   UPDATE_DEBT_BASELINE=1 npx vitest run tests/simulation-debt.test.ts
 */

const ROOT = join(import.meta.dirname, '..');
const BASELINE_PATH = join(ROOT, 'tests', 'fixtures', 'simulation-debt.json');
const SCANNED_DIRS = ['src', 'api'];
const SCANNED_EXTENSIONS = ['.ts', '.tsx', '.js', '.mjs'];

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
];

interface Finding {
  id: string;
  file: string;
  count: number;
}

interface Baseline {
  generatedAt: string;
  note: string;
  findings: Finding[];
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

function scan(): Finding[] {
  const findings: Finding[] = [];
  for (const file of SCANNED_DIRS.flatMap((dir) => listSourceFiles(dir))) {
    const relativePath = relative(ROOT, file).split(sep).join('/');
    const source = readFileSync(file, 'utf8');
    for (const rule of RULES) {
      const matches = source.match(rule.pattern);
      if (matches && matches.length > 0) {
        findings.push({ id: rule.id, file: relativePath, count: matches.length });
      }
    }
  }
  return findings.sort((a, b) => a.id.localeCompare(b.id) || a.file.localeCompare(b.file));
}

const actual = scan();

describe('simulated-output debt budget', () => {
  it('adds no new simulated behaviour to production code', () => {
    const updating = process.env.UPDATE_DEBT_BASELINE === '1';

    if (updating) {
      writeFileSync(
        BASELINE_PATH,
        JSON.stringify(
          {
            generatedAt: new Date().toISOString(),
            note: 'Simulated-output budget. May only shrink. Regenerate with UPDATE_DEBT_BASELINE=1.',
            findings: actual,
          },
          null,
          2,
        ) + '\n',
      );
      return;
    }

    const baseline: Baseline = JSON.parse(readFileSync(BASELINE_PATH, 'utf8'));

    const budget = new Map(baseline.findings.map((f) => [`${f.id}:${f.file}`, f.count]));
    const regressions = actual.filter((f) => f.count > (budget.get(`${f.id}:${f.file}`) ?? 0));
    const ruleFor = (id: string) => RULES.find((r) => r.id === id);

    expect(
      regressions.map(
        (r) => `${r.id} (${ruleFor(r.id)?.description}) in ${r.file}: ${r.count} occurrence(s)`,
      ),
      'New simulated behaviour was introduced. Production code may not fake output (rule R1).',
    ).toEqual([]);
  });

  it('records a budget that matches the defect register', () => {
    const baseline: Baseline = JSON.parse(readFileSync(BASELINE_PATH, 'utf8'));
    const budgetedIds = new Set(baseline.findings.map((f) => f.id));

    // Every rule that currently fires must be represented in the budget, so nothing is silently
    // untracked, and the baseline cannot be emptied while the debt remains.
    for (const finding of actual) {
      expect(budgetedIds.has(finding.id), `${finding.id} missing from budget`).toBe(true);
    }

    const remaining = actual.reduce((sum, f) => sum + f.count, 0);
    if (remaining > 0) {
      // Deliberately informational: P02 shrinks this to zero and deletes the budget.
      console.warn(`[simulation-debt] ${remaining} simulated-behaviour occurrence(s) still tracked.`);
    }
  });
});
