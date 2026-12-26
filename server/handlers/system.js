import { healthSchema, readinessSchema, systemStatusSchema } from '../contracts.js';
/**
 * Operational endpoints: capability report, liveness and readiness.
 *
 * Liveness (`/api/health`) answers "is this process serving?" and must never depend on a downstream
 * system — a load balancer that restarts a healthy process because Postgres blipped is worse than
 * the blip. Readiness (`/api/ready`) answers "can this process do its job right now?" and returns
 * 503 with the failing checks, so orchestration never routes traffic to an API that cannot serve
 * (FND-004, rule R3).
 */
import { describeCapabilities } from '../config.js';

const SERVICE = 'dubbing-ai';

function version() {
  return process.env.npm_package_version ?? '0.1.0';
}

export const systemStatusRoute = {
  methods: ['GET'],
  auth: false,
  response: systemStatusSchema,
  async run({ config }) {
    return {
      body: {
        service: SERVICE,
        version: version(),
        time: new Date().toISOString(),
        capabilities: describeCapabilities(config),
      },
    };
  },
};

export const healthRoute = {
  methods: ['GET'],
  auth: false,
  response: healthSchema,
  async run() {
    return {
      body: {
        status: 'ok',
        service: SERVICE,
        version: version(),
        uptimeSeconds: Number(process.uptime().toFixed(3)),
        time: new Date().toISOString(),
      },
    };
  },
};

/**
 * @param {(name: string, fn: () => Promise<unknown>) => Promise<{ok: boolean, detail: string}>} probe
 */
async function runCheck(name, required, fn) {
  try {
    const detail = await fn();
    return { name, required, ok: true, detail: typeof detail === 'string' ? detail : 'ok' };
  } catch (error) {
    return { name, required, ok: false, detail: error?.message ?? 'check failed' };
  }
}

export const readyRoute = {
  methods: ['GET'],
  auth: false,
  response: readinessSchema,
  async run({ config, deps, repo }) {
    const results = [];

    results.push(
      await runCheck('database', true, async () => {
        if (!config.databaseConfigured) throw new Error('SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY are not set');
        await repo.ping();
        return 'reachable';
      }),
    );

    results.push(
      await runCheck('queue', true, async () => {
        if (!config.databaseConfigured) throw new Error('no database configured');
        const present = await repo.queueReady();
        if (!present) {
          throw new Error('the jobs table is missing — apply db/migrations (see docs/DEPLOYMENT.md §3)');
        }
        return 'jobs table present';
      }),
    );

    results.push(
      await runCheck('auth', true, async () => {
        if (!config.authConfigured) throw new Error('SUPABASE_ANON_KEY is not set, sign-in cannot be verified');
        return 'token verification configured';
      }),
    );

    // Informational: the API can serve reads without these, but it cannot accept new jobs.
    results.push(
      await runCheck('pipeline', false, async () => {
        if (!config.pipelineConfigured) {
          throw new Error('ASR_PROVIDER/MT_PROVIDER/TTS_PROVIDER not fully configured — job creation returns 503');
        }
        return 'all stages configured';
      }),
    );
    results.push(
      await runCheck('billing', false, async () => {
        if (!config.billingConfigured) throw new Error('Stripe is not configured — checkout returns 503');
        return 'checkout configured';
      }),
    );

    const blocking = results.filter((result) => result.required);
    const ready = blocking.every((result) => result.ok);
    const checks = Object.fromEntries(
      results.map((result) => [result.name, { ok: result.ok, detail: result.detail, required: result.required }]),
    );

    return {
      status: ready ? 200 : 503,
      body: {
        status: ready ? 'ready' : 'not_ready',
        service: SERVICE,
        version: version(),
        checks,
        time: new Date().toISOString(),
      },
      headers: { 'Cache-Control': 'no-store' },
    };
  },
};
