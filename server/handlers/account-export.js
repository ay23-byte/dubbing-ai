/**
 * `GET /api/account/export` — the account holder's own data, in one document.
 *
 * Boundaries, deliberately:
 *
 *   * **Authenticated and self-scoped.** The only identifier this route uses is `ctx.user.id`, taken from a
 *     verified token. There is no "export user X" and no administrator variant: an operator who needs that
 *     reads the database under audit, not through a product endpoint.
 *   * **Rate limited per user.** An export walks a dozen tables; three per hour is generous for a human and
 *     cheap for the database.
 *   * **Audited.** The export writes an `account.exported` audit row with the row counts, so a data subject
 *     request has a record of when it was served and how much it contained.
 *   * **Never cached.** `Cache-Control: no-store` plus `Content-Disposition: attachment`, so a shared browser
 *     or an intermediary proxy cannot keep a copy.
 */
import { z } from 'zod';
import { notConfigured } from '../http.js';

/** Loose on purpose: the payload is a document, not an API contract a client parses field by field. */
const exportResponse = z.looseObject({
  format: z.string(),
  generated_at: z.string(),
  account: z.looseObject({ id: z.string(), email: z.string() }),
  manifest: z.looseObject({
    row_counts: z.record(z.string(), z.number()),
    truncated: z.array(z.looseObject({ collection: z.string() })),
  }),
});

function store(ctx) {
  if (!ctx.deps?.store) throw notConfigured('Account data');
  return ctx.deps.store;
}

export const accountExportRoute = {
  methods: ['GET'],
  response: exportResponse,
  rateLimit: { name: 'account-export', limit: 3, windowSeconds: 3600, scope: 'user' },

  async run(ctx) {
    const data = store(ctx);
    // `getProfile` refuses a suspended or deleted account, so an export cannot be used to resurrect one.
    const profile = await data.getProfile(ctx.user.id);
    const document = await data.account.collect(ctx.user.id);
    if (!document) throw notConfigured('Account data');

    await data.recordAccountExport(ctx.user.id, document.manifest.row_counts, ctx.requestId);

    const stamp = document.generated_at.slice(0, 10);
    ctx.log.info('account.exported', {
      workspaces: document.workspaces.length,
      projects: document.manifest.row_counts.projects ?? 0,
      truncated: document.manifest.truncated.length,
      account: profile.id,
    });

    return {
      body: document,
      headers: {
        'Cache-Control': 'no-store, no-cache, must-revalidate, private',
        'Content-Disposition': `attachment; filename="dubverse-account-${stamp}.json"`,
        'X-Export-Format': document.format,
        'X-Export-Truncated': document.manifest.truncated.length > 0 ? 'true' : 'false',
      },
    };
  },
};
