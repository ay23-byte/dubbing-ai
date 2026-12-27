#!/usr/bin/env node
/**
 * Commercial configuration audit — the offline half of "can this deployment take money?".
 *
 * It reads the price ids committed to `db/migrations/0013_billing_commerce.sql`, applies the same
 * `STRIPE_PRICE_*` overrides the API applies at runtime, and fails when the configuration would either
 * leak a real price id into git or let a live deployment attempt to charge against a sandbox placeholder.
 *
 *   node scripts/check-billing-config.mjs            # human summary, exit 1 on any problem
 *   node scripts/check-billing-config.mjs --json     # machine summary
 *   node scripts/check-billing-config.mjs --strict-env  # also fail on STRIPE_PRICE_* for unknown codes
 *
 * Deliberately offline: no database, no Stripe key, no network. The runtime behaviour it mirrors is covered
 * by `tests/billing-prices.test.ts`.
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { priceEnvName, priceReport, resolvePriceIds, SANDBOX_PRICE_PREFIX } from '../server/billing/prices.js';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const MIGRATION = join(ROOT, 'db/migrations/0013_billing_commerce.sql');

const args = process.argv.slice(2);
const asJson = args.includes('--json');
const strictEnv = args.includes('--strict-env');

/** Read the seeded catalogue straight out of the migration: the ids git actually ships. */
export function seededCatalogue(sql) {
  const plans = [];
  const packs = [];
  let section = null;
  for (const line of sql.split('\n')) {
    if (/insert into\s+plans/i.test(line)) section = plans;
    else if (/insert into\s+credit_packs/i.test(line)) section = packs;
    if (!section) continue;
    const match = /^\s*\('([a-z0-9_]+)'.*?'(price_[A-Za-z0-9_]+)'/.exec(line);
    if (match) section.push({ code: match[1], provider_price_id: match[2] });
  }
  return { plans, packs };
}

export function auditBilling({ catalogue, env = process.env }) {
  const problems = [];
  const notices = [];

  for (const row of [...catalogue.plans, ...catalogue.packs]) {
    if (!row.provider_price_id.startsWith(SANDBOX_PRICE_PREFIX)) {
      problems.push(
        `${row.code}: a non-sandbox price id (${row.provider_price_id}) is committed to the migration. Price ids belong in the environment, not in git.`,
      );
    }
  }

  const resolved = resolvePriceIds(catalogue, env);
  const report = priceReport(resolved, { billingMode: (env.BILLING_MODE ?? 'off').trim().toLowerCase(), env });
  const mode = report.mode;

  if (!['off', 'sandbox', 'live'].includes(mode)) problems.push(`BILLING_MODE must be off, sandbox or live (got "${mode}")`);
  if (mode === 'live' && report.placeholders.length > 0) {
    problems.push(
      `BILLING_MODE=live but ${report.placeholders.length} item(s) still use sandbox price ids: set ${report
        .required_variables.join(', ')}`,
    );
  }
  if (mode !== 'live' && report.placeholders.length > 0) {
    notices.push(`${report.placeholders.length} item(s) use sandbox price ids — expected unless BILLING_MODE=live`);
  }

  const known = new Set([...catalogue.plans, ...catalogue.packs].map((row) => priceEnvName(row.code)));
  for (const name of report.env_seen) {
    if (!known.has(name) && (strictEnv || mode === 'live')) {
      problems.push(`${name} is set but does not match any sellable code — a typo here silently sells the wrong thing`);
    }
  }

  return { mode, problems, notices, report, resolved };
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  const catalogue = seededCatalogue(readFileSync(MIGRATION, 'utf8'));
  const { mode, problems, notices, report, resolved } = auditBilling({ catalogue });

  if (asJson) {
    process.stdout.write(
      `${JSON.stringify({ billingMode: mode, liveReady: report.live_ready, placeholders: report.placeholders, problems, notices, items: [...resolved.plans, ...resolved.packs].map((row) => ({ code: row.code, price_id: row.provider_price_id, source: row.price_source })) }, null, 2)}\n`,
    );
  } else {
    for (const row of [...resolved.plans, ...resolved.packs]) {
      console.log(`  ${row.code.padEnd(14)} ${String(row.provider_price_id).padEnd(34)} ${row.price_source}`);
    }
    for (const notice of notices) console.log(`[billing] note: ${notice}`);
    for (const problem of problems) console.log(`[billing] PROBLEM: ${problem}`);
    console.log(
      problems.length === 0
        ? `[billing] ${mode} mode, ${report.live_ready ? 'every item has a real price id' : `live-ready: no (${report.required_variables.length} variable(s) required)`}`
        : `[billing] ${problems.length} problem(s)`,
    );
  }
  process.exit(problems.length === 0 ? 0 : 1);
}
