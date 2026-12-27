/**
 * Stripe price configuration (the Phase 12 partial, closed).
 *
 * The rules under test are the ones that decide whether money can be taken honestly:
 *   - an environment override wins, and the checkout and webhook paths read the same resolved catalogue;
 *   - a malformed override fails closed instead of silently falling back to a sandbox id;
 *   - a live deployment refuses to start a checkout for an item that still carries a placeholder;
 *   - the offline audit fails when a real price id is committed, or when live mode has placeholders.
 */
import { describe, expect, it } from 'vitest';
import { createBillingStore } from '../server/billing/commerce.js';
import {
  assertSellable,
  isSandboxPriceId,
  placeholderItems,
  priceEnvName,
  priceReport,
  resolvePriceIds,
} from '../server/billing/prices.js';
import { auditBilling, seededCatalogue } from '../scripts/check-billing-config.mjs';
import { readFileSync } from 'node:fs';

const catalogue = {
  plans: [
    { code: 'creator', price_cents: 1900, provider_price_id: 'price_sandbox_creator_monthly' },
    { code: 'professional', price_cents: 4900, provider_price_id: 'price_sandbox_professional_monthly' },
  ],
  packs: [{ code: 'pack_60', price_cents: 2900, provider_price_id: 'price_sandbox_pack_60' }],
};

describe('price id resolution', () => {
  it('derives the environment variable name from the code', () => {
    expect(priceEnvName('creator')).toBe('STRIPE_PRICE_CREATOR');
    expect(priceEnvName('pack_60')).toBe('STRIPE_PRICE_PACK_60');
    expect(priceEnvName('hi-Latn')).toBe('STRIPE_PRICE_HI_LATN');
  });

  it('uses the seeded id when the environment says nothing', () => {
    const resolved = resolvePriceIds(catalogue, {});
    expect(resolved.plans[0].provider_price_id).toBe('price_sandbox_creator_monthly');
    expect(resolved.plans[0].price_source).toBe('sandbox_seed');
    expect(placeholderItems(resolved)).toHaveLength(3);
  });

  it('lets the environment override a seeded id', () => {
    const resolved = resolvePriceIds(catalogue, { STRIPE_PRICE_CREATOR: 'price_1QcreatorLive' });
    const creator = resolved.plans.find((plan) => plan.code === 'creator');
    expect(creator?.provider_price_id).toBe('price_1QcreatorLive');
    expect(creator?.price_source).toBe('env');
    // The pack is untouched and still a placeholder.
    expect(placeholderItems(resolved).map((item) => item.code)).toEqual(['professional', 'pack_60']);
  });

  it('fails closed on a malformed override rather than falling back to the sandbox id', () => {
    expect(() => resolvePriceIds(catalogue, { STRIPE_PRICE_CREATOR: 'creator-monthly' })).toThrow(
      /STRIPE_PRICE_CREATOR is not a Stripe price id/,
    );
    expect(() => resolvePriceIds(catalogue, { STRIPE_PRICE_CREATOR: 'pk_live_abc' })).toThrow(/not a Stripe price id/);
  });
});

describe('selling is refused when the price does not exist', () => {
  it('refuses a live checkout of a sandbox-priced item, naming the variable to set', () => {
    const item = catalogue.plans[0];
    expect(() => assertSellable({ kind: 'plan', item, billingMode: 'live' })).toThrow(/STRIPE_PRICE_CREATOR/);
    try {
      assertSellable({ kind: 'plan', item, billingMode: 'live' });
    } catch (error) {
      expect((error as { status: number }).status).toBe(503);
      expect((error as { code: string }).code).toBe('PRICE_NOT_CONFIGURED');
    }
  });

  it('allows sandbox mode and live mode with a real id', () => {
    expect(() => assertSellable({ kind: 'plan', item: catalogue.plans[0], billingMode: 'sandbox' })).not.toThrow();
    expect(() =>
      assertSellable({ kind: 'plan', item: { ...catalogue.plans[0], provider_price_id: 'price_1QcreatorLive' }, billingMode: 'live' }),
    ).not.toThrow();
  });

  it('refuses an item with no price id at all', () => {
    expect(() => assertSellable({ kind: 'pack', item: { code: 'pack_60', provider_price_id: null }, billingMode: 'off' })).toThrow(
      /no provider price id/,
    );
  });
});

describe('the readiness report', () => {
  it('is not live-ready while any placeholder survives, and lists the variables', () => {
    const report = priceReport(resolvePriceIds(catalogue, {}), { billingMode: 'live', env: {} });
    expect(report.live_ready).toBe(false);
    expect(report.required_variables).toEqual([
      'STRIPE_PRICE_CREATOR',
      'STRIPE_PRICE_PROFESSIONAL',
      'STRIPE_PRICE_PACK_60',
    ]);
  });

  it('is live-ready when every item has a real id', () => {
    const resolved = resolvePriceIds(catalogue, {
      STRIPE_PRICE_CREATOR: 'price_1QcreatorLive',
      STRIPE_PRICE_PROFESSIONAL: 'price_1QproLive',
      STRIPE_PRICE_PACK_60: 'price_1Qpack60Live',
    });
    const report = priceReport(resolved, { billingMode: 'live', env: {} });
    expect(report.live_ready).toBe(true);
    expect(report.required_variables).toEqual([]);
  });

  it('recognises the sandbox prefix and nothing else', () => {
    expect(isSandboxPriceId('price_sandbox_creator_monthly')).toBe(true);
    expect(isSandboxPriceId('price_1QcreatorLive')).toBe(false);
    expect(isSandboxPriceId(null)).toBe(false);
  });
});

describe('the store reads the resolved catalogue, so checkout and webhook agree', () => {
  const rows = [
    { code: 'creator', name: 'Creator', monthly_minutes: 300, price_cents: 1900, currency: 'usd', provider_price_id: 'price_sandbox_creator_monthly', features: {} },
  ];

  it('applies STRIPE_PRICE_* to both the plans and the packs query', async () => {
    const seen: string[] = [];
    const store = createBillingStore(
      async (sql: string) => {
        seen.push(sql);
        return sql.includes('from plans') ? rows : [{ code: 'pack_60', price_cents: 2900, provider_price_id: 'price_sandbox_pack_60' }];
      },
      { env: { STRIPE_PRICE_CREATOR: 'price_1QcreatorLive' } },
    );

    const result = await store.catalogue();
    expect(result.plans[0].provider_price_id).toBe('price_1QcreatorLive');
    expect(result.packs[0].price_source).toBe('sandbox_seed');
    expect(seen.some((sql) => sql.includes('from credit_packs'))).toBe(true);
  });
});

describe('the offline audit', () => {
  const sql = readFileSync(new URL('../db/migrations/0013_billing_commerce.sql', import.meta.url), 'utf8');

  it('reads the seeded catalogue out of the migration', () => {
    const seeded = seededCatalogue(sql);
    expect(seeded.plans.map((plan) => plan.code)).toEqual(['creator', 'professional', 'business']);
    expect(seeded.packs.map((pack) => pack.code)).toEqual(['pack_60', 'pack_200']);
    expect(seeded.plans.every((plan) => plan.provider_price_id.startsWith('price_sandbox_'))).toBe(true);
  });

  it('passes in sandbox mode and fails in live mode while placeholders remain', () => {
    const seeded = seededCatalogue(sql);
    expect(auditBilling({ catalogue: seeded, env: {} }).problems).toEqual([]);
    const live = auditBilling({ catalogue: seeded, env: { BILLING_MODE: 'live' } });
    expect(live.problems.join(' ')).toMatch(/BILLING_MODE=live but 5 item\(s\) still use sandbox price ids/);
    expect(live.problems.join(' ')).toMatch(/STRIPE_PRICE_CREATOR/);
  });

  it('fails when a real price id is committed to git', () => {
    const seeded = seededCatalogue(sql);
    seeded.plans[0].provider_price_id = 'price_1QcreatorLive';
    const result = auditBilling({ catalogue: seeded, env: {} });
    expect(result.problems.join(' ')).toMatch(/non-sandbox price id .* is committed to the migration/);
  });

  it('fails when a live deployment has a STRIPE_PRICE_ variable for a code that does not exist', () => {
    const seeded = seededCatalogue(sql);
    const result = auditBilling({ catalogue: seeded, env: { BILLING_MODE: 'live', STRIPE_PRICE_CREATR: 'price_1Qtypo' } });
    expect(result.problems.join(' ')).toMatch(/STRIPE_PRICE_CREATR is set but does not match any sellable code/);
  });
});
