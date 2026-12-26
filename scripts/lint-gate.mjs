#!/usr/bin/env node
/**
 * Lint ratchet.
 *
 * ESLint is enforced through a committed budget (docs/lint-baseline.json) instead of being ignored:
 *   - adding any new error/warning fails the build (no new debt),
 *   - the budget may only be lowered,
 *   - the budget must reach zero in Phase 08, after which this file enforces a clean tree.
 *
 * Why a budget and not a plain `eslint .`: the current violations are one pattern
 * (`react-hooks/set-state-in-effect` on the data-loading layer) spread over six screens that
 * Phase 02/08 rewrite. Fixing them twice would be wasted work; allowing silent growth would be
 * worse. A ratchet is the honest middle ground and is tracked as FND-006 in the ledger.
 *
 * Usage:
 *   node scripts/lint-gate.mjs            # verify against the budget (CI)
 *   node scripts/lint-gate.mjs --update   # lower/extend the budget (reviewed change only)
 */
import { ESLint } from 'eslint';
import { readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

const ROOT = new URL('..', import.meta.url).pathname;
const BASELINE_PATH = join(ROOT, 'docs', 'lint-baseline.json');
const update = process.argv.includes('--update');

const eslint = new ESLint();
const results = await eslint.lintFiles(['.']);

const offending = results.filter((r) => r.errorCount > 0 || r.warningCount > 0);
const totals = offending.reduce(
  (acc, r) => ({ errors: acc.errors + r.errorCount, warnings: acc.warnings + r.warningCount }),
  { errors: 0, warnings: 0 },
);

const byRule = {};
for (const result of offending) {
  for (const message of result.messages) {
    const key = `${message.severity === 2 ? 'error' : 'warning'}:${message.ruleId ?? 'unknown'}`;
    byRule[key] = (byRule[key] ?? 0) + 1;
  }
}

if (update) {
  writeFileSync(
    BASELINE_PATH,
    JSON.stringify(
      {
        generatedAt: new Date().toISOString(),
        note: 'Lint debt budget. May only shrink; reaches zero in Phase 08 (FND-006). Regenerate with: node scripts/lint-gate.mjs --update',
        ...totals,
        byRule,
      },
      null,
      2,
    ) + '\n',
  );
  console.log(`[lint-gate] budget updated: ${totals.errors} error(s), ${totals.warnings} warning(s)`);
  process.exit(0);
}

const baseline = JSON.parse(readFileSync(BASELINE_PATH, 'utf8'));
const regressions = [];

if (totals.errors > baseline.errors) {
  regressions.push(`errors ${baseline.errors} -> ${totals.errors}`);
}
if (totals.warnings > baseline.warnings) {
  regressions.push(`warnings ${baseline.warnings} -> ${totals.warnings}`);
}
for (const [rule, count] of Object.entries(byRule)) {
  const budgeted = baseline.byRule[rule] ?? 0;
  if (count > budgeted) regressions.push(`${rule}: ${budgeted} -> ${count}`);
}

if (regressions.length > 0) {
  console.error('[lint-gate] FAILED — lint debt increased:\n  ' + regressions.join('\n  '));
  for (const result of offending) {
    for (const message of result.messages) {
      const file = result.filePath.replace(ROOT, '');
      console.error(`  ${file}:${message.line}:${message.column}  ${message.ruleId}  ${message.message.split('\n')[0]}`);
    }
  }
  console.error('\nFix the new violations (rule R11: do not raise the budget to pass).');
  process.exit(1);
}

const remaining = totals.errors + totals.warnings;
if (remaining === 0) {
  console.log('[lint-gate] clean: 0 errors, 0 warnings.');
} else if (remaining < baseline.errors + baseline.warnings) {
  console.log(
    `[lint-gate] ok — debt reduced to ${totals.errors} error(s)/${totals.warnings} warning(s) ` +
      `(budget ${baseline.errors}/${baseline.warnings}). Lower the budget: node scripts/lint-gate.mjs --update`,
  );
} else {
  console.log(
    `[lint-gate] ok — within budget: ${totals.errors} error(s), ${totals.warnings} warning(s) ` +
      `(tracked as FND-006, must reach 0 in Phase 08).`,
  );
}
