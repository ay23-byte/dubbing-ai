/**
 * Purchases: read-only history for the authenticated user.
 *
 * A purchase is proof that money moved. It may only be written by a signature-verified payment
 * webhook (Phase 07, BIL-002) — the old API accepted `status: 'completed'` from the browser (D-05).
 */
import { arrayOf, purchaseSchema } from '../contracts.js';
import { HttpError, notConfigured } from '../http.js';

export const purchasesRoute = {
  methods: ['GET', 'POST'],
  response: arrayOf(purchaseSchema),

  async run(ctx) {
    const { req, repo, config, ownerEmail } = ctx;
    if (!config.databaseConfigured) throw notConfigured('Purchases');

    if (req.method !== 'GET') {
      throw new HttpError(
        405,
        'PURCHASES_SERVER_ONLY',
        'Purchases are recorded by the payment provider webhook. A client cannot create or complete a purchase.',
      );
    }

    return { body: await repo.listPurchases(ownerEmail) };
  },
};
