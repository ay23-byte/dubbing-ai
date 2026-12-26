/**
 * Wallet: strictly read-only for clients.
 *
 * The previous API accepted `delta` or an absolute `credits_minutes` from the browser, so anyone
 * could mint unlimited dubbing minutes (D-06). Balances will be derived from an append-only ledger
 * written only by verified billing events (Phase 07, DAT-003/BIL-003).
 */
import { walletSchema } from '../contracts.js';
import { HttpError, notConfigured } from '../http.js';

export const walletRoute = {
  methods: ['GET', 'POST', 'PUT', 'DELETE'],
  response: walletSchema,

  async run(ctx) {
    const { req, repo, config, ownerEmail } = ctx;
    if (!config.databaseConfigured) throw notConfigured('Wallet');

    if (req.method !== 'GET') {
      throw new HttpError(
        405,
        'WALLET_READ_ONLY',
        'Balances can only change through a verified billing event. There is no client-writable credit path.',
      );
    }

    const wallet = await repo.getWallet(ownerEmail);
    return {
      body: wallet ?? {
        email: ownerEmail,
        credits_minutes: 0,
        plan_id: null,
        provisioned: false,
        note: 'No wallet exists for this account yet. Balances are created by billing, never by the client.',
      },
    };
  },
};
