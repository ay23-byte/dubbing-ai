/**
 * Stripe price ids: where they come from, and when they are allowed to be sold.
 *
 * Phase 10 seeded the catalogue with `price_sandbox_*` ids — honest placeholders that only the sandbox
 * provider accepts. Phase 12's audit recorded them as a partial: nothing in the code stopped a *live*
 * deployment from trying to charge against an id Stripe has never heard of, and nothing told an operator
 * which environment variable would fix it.
 *
 * The rules implemented here:
 *
 *   1. **One resolution point.** `resolvePriceIds` is the only place a price id is chosen, and the checkout
 *      route and the webhook both read the resolved catalogue, so a checkout and its `invoice.paid` event can
 *      never disagree about which plan was bought.
 *   2. **Environment wins, loudly.** `STRIPE_PRICE_<CODE>` overrides the seeded row. A malformed value throws
 *      instead of being ignored: a typo that silently falls back to a sandbox id is how a live deployment
 *      ends up selling nothing.
 *   3. **Live mode refuses placeholders.** In `BILLING_MODE=live`, an item still on a `price_sandbox_` id is
 *      refused at checkout with a 503 whose message names the environment variable, rather than failing
 *      inside Stripe with an opaque error.
 *   4. **The audit is data, not prose.** `priceReport` is what the admin health endpoint and
 *      `scripts/check-billing-config.mjs` read, so "can this deployment take money?" has one answer.
 */

import { HttpError } from '../http.js';

/** Ids the sandbox provider issues. They are valid only in `BILLING_MODE=sandbox`. */
export const SANDBOX_PRICE_PREFIX = 'price_sandbox_';

/** Stripe price ids are `price_` followed by an opaque token. Anything else is a configuration bug. */
const PRICE_ID_SHAPE = /^price_[A-Za-z0-9_]{4,}$/;

/** `pack_60` -> `STRIPE_PRICE_PACK_60`, `professional` -> `STRIPE_PRICE_PROFESSIONAL`. */
export function priceEnvName(code) {
  return `STRIPE_PRICE_${String(code).toUpperCase().replace(/[^A-Z0-9]+/g, '_')}`;
}

export function isSandboxPriceId(priceId) {
  return typeof priceId === 'string' && priceId.startsWith(SANDBOX_PRICE_PREFIX);
}

/**
 * Replace seeded price ids with environment overrides.
 *
 * @param {{plans?: Array<Record<string, any>>, packs?: Array<Record<string, any>>}} catalogue
 * @param {Record<string, string | undefined>} [env]
 */
export function resolvePriceIds(catalogue, env = process.env) {
  const resolve = (rows = []) =>
    rows.map((row) => {
      const envName = priceEnvName(row.code);
      const override = (env[envName] ?? '').trim();
      if (!override) {
        return { ...row, price_source: isSandboxPriceId(row.provider_price_id) ? 'sandbox_seed' : 'catalogue' };
      }
      if (!PRICE_ID_SHAPE.test(override)) {
        throw new HttpError(
          500,
          'PRICE_CONFIG_INVALID',
          `${envName} is not a Stripe price id (expected ${String(PRICE_ID_SHAPE)}).`,
          { variable: envName },
        );
      }
      return { ...row, provider_price_id: override, price_source: 'env' };
    });

  return { plans: resolve(catalogue.plans), packs: resolve(catalogue.packs) };
}

/**
 * Every item that would be sold with a placeholder id, i.e. every item a live deployment cannot charge for.
 *
 * @returns {Array<{kind: 'plan'|'pack', code: string, price_id: string, env: string}>}
 */
export function placeholderItems(catalogue) {
  const items = [];
  for (const [kind, rows] of Object.entries({ plan: catalogue.plans ?? [], pack: catalogue.packs ?? [] })) {
    for (const row of rows) {
      if (isSandboxPriceId(row.provider_price_id)) {
        items.push({ kind, code: row.code, price_id: row.provider_price_id, env: priceEnvName(row.code) });
      }
    }
  }
  return items;
}

/**
 * Refuse to start a checkout for an item whose price id does not exist at the provider in this mode.
 *
 * @param {{kind: 'plan'|'pack', item: Record<string, any>, billingMode?: string}} input
 */
export function assertSellable({ kind, item, billingMode }) {
  if (!item) throw new HttpError(422, 'UNPROCESSABLE', 'That item has no price configured');
  const priceId = item.provider_price_id;
  if (!priceId) {
    throw new HttpError(422, 'UNPROCESSABLE', 'That item has no provider price id; it cannot be sold until the owner creates one');
  }
  if (billingMode === 'live' && isSandboxPriceId(priceId)) {
    throw new HttpError(
      503,
      'PRICE_NOT_CONFIGURED',
      `Billing is live but this ${kind} still uses the sandbox price id ${priceId}. Set ${priceEnvName(item.code)} to the Stripe price id before selling it.`,
      { kind, code: item.code, variable: priceEnvName(item.code) },
    );
  }
}

/**
 * The deployment's commercial readiness, as data.
 *
 * `live_ready` answers the only question an operator cares about: if I flip BILLING_MODE to live right now,
 * can every sellable item actually be charged? It is false while any placeholder survives.
 */
export function priceReport(catalogue, { billingMode = 'off', env = process.env } = {}) {
  const placeholders = placeholderItems(catalogue);
  return {
    mode: billingMode,
    live_ready: placeholders.length === 0,
    placeholders,
    // Named so an operator knows exactly which variables to set, not just how many.
    required_variables: placeholders.map((item) => item.env),
    overridden: [...(catalogue.plans ?? []), ...(catalogue.packs ?? [])]
      .filter((row) => row.price_source === 'env')
      .map((row) => row.code),
    env_seen: Object.keys(env).filter((name) => name.startsWith('STRIPE_PRICE_')).sort(),
  };
}
