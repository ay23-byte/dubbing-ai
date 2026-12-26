/**
 * Billing entry point.
 *
 * The application must never see card data (SEC-005). Checkout is therefore delegated to a
 * provider-hosted session. Until the provider is configured and Phase 07 lands, this endpoint
 * refuses honestly instead of simulating a successful payment (D-05).
 */
import { checkoutSessionSchema } from '../contracts.js';
import { HttpError, notConfigured } from '../http.js';
import { assertOnlyKeys } from '../validation.js';
import { z } from 'zod';
import { parse } from '../validation.js';

const checkoutRequestSchema = z.object({
  kind: z.enum(['plan', 'pack']),
  item_id: z.number().int().positive(),
  billing_cycle: z.enum(['monthly', 'yearly']).optional(),
});

const CLIENT_KEYS = ['kind', 'item_id', 'billing_cycle'];

export const checkoutRoute = {
  methods: ['POST'],
  response: checkoutSessionSchema,

  async run({ config, deps, body, ownerEmail }) {
    if (!config.billingConfigured) {
      throw notConfigured('Payments');
    }

    assertOnlyKeys(body, CLIENT_KEYS);
    const request = parse(checkoutRequestSchema, body);

    if (typeof deps.billing?.createCheckoutSession !== 'function') {
      throw new HttpError(
        501,
        'CHECKOUT_NOT_IMPLEMENTED',
        'Payments are configured but provider checkout is not implemented yet (Phase 07). Nothing was charged.',
      );
    }

    const session = await deps.billing.createCheckoutSession({
      ownerEmail,
      kind: request.kind,
      itemId: request.item_id,
      billingCycle: request.billing_cycle ?? 'monthly',
    });
    return { status: 201, body: session };
  },
};
