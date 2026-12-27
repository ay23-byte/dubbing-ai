/**
 * Administrative health endpoint (Phase 12): `GET /api/admin/health`.
 *
 * The console an on-call engineer opens first. It answers, in one round trip: is anything queued and
 * stuck, what failed in the last day, are workers alive, how much are we spending, how much are we
 * storing, and which providers is this deployment configured with.
 *
 * Two boundaries are deliberate:
 *
 *   * **Platform administrators only**, the same `PLATFORM_ADMIN_EMAILS` list as billing reports. A
 *     workspace owner has no business reading the global queue depth, and an empty admin list fails
 *     closed with 403 rather than opening the door.
 *   * **No mutations.** A health endpoint that can retry jobs is a health endpoint that will one day
 *     retry a thousand of them while someone is debugging. Redrive stays an explicit action.
 */
import { z } from 'zod';
import { forbidden, notConfigured } from '../http.js';
import { priceReport } from '../billing/prices.js';

const healthResponse = z.object({
  as_of: z.string(),
  jobs: z.record(z.string(), z.number()),
  queue: z.object({
    oldest_queued_seconds: z.number(),
    queued_stuck: z.number(),
    healthy: z.boolean(),
  }),
  failures: z.object({
    failed_last_24h: z.number(),
    dead_lettered: z.number(),
    dead_letters_open: z.number(),
  }),
  throughput: z.object({
    succeeded_last_24h: z.number(),
    mean_job_seconds: z.number(),
    worst_job_seconds: z.number(),
  }),
  workers: z.object({
    registered: z.number(),
    live: z.number(),
    stale: z.number(),
    by_pool: z.record(z.string(), z.number()),
    detail: z.array(z.record(z.string(), z.unknown())),
  }),
  spend: z.object({ last_24h_usd: z.number(), total_usd: z.number() }),
  storage: z.object({
    bytes: z.number(),
    objects: z.number(),
    media_bytes: z.number(),
    artefacts_bytes: z.number(),
  }),
  providers: z.record(z.string(), z.unknown()),
  // Present only when the billing catalogue is readable. Absence is reported as absence, not as "fine".
  billing: z
    .object({
      mode: z.string(),
      live_ready: z.boolean(),
      placeholders: z.array(z.object({ kind: z.string(), code: z.string(), price_id: z.string(), env: z.string() })),
      required_variables: z.array(z.string()),
    })
    .optional(),
});

function requirePlatformAdmin(ctx) {
  const admins = ctx.config.adminEmails ?? [];
  const email = String(ctx.ownerEmail ?? '').toLowerCase();
  if (!email || !admins.includes(email)) {
    throw forbidden('Operational health is limited to platform administrators');
  }
}

function store(ctx) {
  if (!ctx.deps?.store?.ops) throw notConfigured('Operational health');
  return ctx.deps.store;
}

/**
 * What this API process is configured to use. It is not a liveness probe: the worker's `/ready` is the
 * authority on whether a provider can actually run. Saying so in the payload stops a green dashboard
 * from being read as "dubbing works".
 */
function providerStatus(ctx) {
  const providers = ctx.config.providers ?? {};
  const configured = Object.fromEntries(
    Object.entries(providers).map(([stage, name]) => [stage, name || 'unconfigured']),
  );
  const missing = Object.entries(configured)
    .filter(([, name]) => name === 'unconfigured')
    .map(([stage]) => stage);

  return {
    note: 'Configuration only. Whether a provider can actually run is reported by the worker /ready probe.',
    configured,
    missing,
    pipeline_configured: Boolean(ctx.config.pipelineConfigured),
    storage_configured: Boolean(ctx.config.storageConfigured),
    billing_mode: ctx.config.billingMode ?? 'off',
    // A spend cap of zero means "no cap", which is a decision an operator should see rather than infer.
    spend_cap_usd: Number(ctx.config.spendCapUsd ?? 0),
    spend_cap_configured: Number(ctx.config.spendCapUsd ?? 0) > 0,
  };
}

/**
 * Commercial readiness, as data: how many sellable items still carry a sandbox price id, and which
 * environment variable would fix each one. A deployment in `live` mode with placeholders cannot take money
 * honestly, and that is something an operator should see on the page they open first.
 */
async function billingStatus(data, ctx) {
  if (!data.billing?.catalogue) return undefined;
  try {
    const catalogue = await data.billing.catalogue();
    const report = priceReport(catalogue, { billingMode: ctx.config.billingMode ?? 'off' });
    return {
      mode: report.mode,
      live_ready: report.live_ready,
      placeholders: report.placeholders,
      required_variables: report.required_variables,
    };
  } catch {
    // A catalogue read failure is reported by the rest of the payload; it must not turn health into a 500.
    return undefined;
  }
}

export const adminHealthRoute = {
  methods: ['GET'],
  response: healthResponse,
  async run(ctx) {
    requirePlatformAdmin(ctx);
    const data = store(ctx);
    const body = await data.ops.health({ providerStatus: async () => providerStatus(ctx) });
    const billing = await billingStatus(data, ctx);
    if (billing) body.billing = billing;
    ctx.log.info('ops.health_read', {
      queued: body.jobs.queued,
      running: body.jobs.running,
      liveWorkers: body.workers.live,
      deadLettersOpen: body.failures.dead_letters_open,
    });
    return { body };
  },
};

export const adminUsageRoute = {
  methods: ['GET'],
  response: z.object({ window: z.string(), rows: z.array(z.record(z.string(), z.unknown())) }),
  async run(ctx) {
    requirePlatformAdmin(ctx);
    const data = store(ctx);
    return {
      body: {
        window: '24h',
        rows: await data.ops.usageWindow(),
      },
    };
  },
};
