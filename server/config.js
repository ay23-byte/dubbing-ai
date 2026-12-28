/**
 * Runtime configuration, validated once at boot (FND-004).
 *
 * Rules enforced here (see docs/SECURITY.md §4):
 *   - A secret must never be reachable from the client bundle, so any secret-looking variable that
 *     carries a public prefix (`VITE_`, `NEXT_PUBLIC_`) is a hard configuration error, not a warning.
 *   - CORS is an explicit allow-list. `*` is rejected.
 *   - Missing optional integrations are not "errors that crash the site": they disable the feature
 *     and the API fails closed with `503 FEATURE_NOT_CONFIGURED` (rule R3).
 */

export class ConfigError extends Error {
  constructor(problems) {
    super('Invalid server configuration:\n  - ' + problems.join('\n  - '));
    this.name = 'ConfigError';
    this.problems = problems;
    this.fatal = true;
  }
}

/** Variables that must never be exposed to the browser. */
export const SECRET_ENV_NAMES = [
  'SUPABASE_SERVICE_ROLE_KEY',
  'SUPABASE_JWT_SECRET',
  'DATABASE_URL',
  'STRIPE_SECRET_KEY',
  'STRIPE_WEBHOOK_SECRET',
];

const PUBLIC_PREFIXES = ['VITE_', 'NEXT_PUBLIC_'];

function csv(value) {
  return String(value ?? '')
    .split(',')
    .map((entry) => entry.trim())
    .filter(Boolean);
}

//: The three deployment profiles. A profile is not a nickname for NODE_ENV: it is the set of rules this
//: process enforces at boot, and the production profile deliberately refuses to start on a guess.
export const PROFILES = ['development', 'staging', 'production'];

const HTTPS_ORIGIN = /^https:\/\/[^/\s]+$/;

export function resolveProfile(env = process.env) {
  // `APP_ENV` wins; `NODE_ENV` is the fallback every PaaS sets. An unset profile is treated as development,
  // but a *production* process must say so, because the production rules are the ones that stop a leak.
  const raw = (env.APP_ENV ?? env.NODE_ENV ?? '').trim().toLowerCase();
  if (!raw) return 'development';
  if (raw === 'prod') return 'production';
  if (raw === 'dev' || raw === 'test') return 'development';
  return PROFILES.includes(raw) ? raw : 'invalid';
}

export function loadConfig(env = process.env) {
  /** Problems that must stop the process/request. */
  const problems = [];

  const profile = resolveProfile(env);
  if (profile === 'invalid') {
    problems.push(`APP_ENV must be one of ${PROFILES.join(', ')}, got "${env.APP_ENV ?? env.NODE_ENV}"`);
  }

  for (const secret of SECRET_ENV_NAMES) {
    for (const prefix of PUBLIC_PREFIXES) {
      if (env[prefix + secret]) {
        problems.push(
          `${prefix}${secret} is a client-visible variable but contains a server secret. ` +
            `Rename it to ${secret} (server-only).`,
        );
      }
    }
  }

  const allowedOrigins = csv(env.ALLOWED_ORIGINS);
  if (allowedOrigins.length === 0) {
    problems.push('ALLOWED_ORIGINS is required and must list at least one origin, e.g. https://app.example.com');
  }
  if (allowedOrigins.includes('*')) {
    problems.push('ALLOWED_ORIGINS may not contain "*" — credentials are sent to this API (SEC-001).');
  }
  for (const origin of allowedOrigins) {
    if (!/^https?:\/\/[^/\s]+$/.test(origin)) {
      problems.push(`ALLOWED_ORIGINS entry "${origin}" must be an origin such as https://app.example.com (no path).`);
    }
  }

  const stripeSecretKey = (env.STRIPE_SECRET_KEY ?? '').trim();
  const stripeWebhookSecret = (env.STRIPE_WEBHOOK_SECRET ?? '').trim();
  const billingMode = (env.BILLING_MODE ?? 'off').trim().toLowerCase();
  const billingLiveApproved = (env.BILLING_LIVE_OWNER_APPROVED ?? '').trim() === 'true';
  const sandboxWebhookSecret = (env.BILLING_SANDBOX_WEBHOOK_SECRET ?? '').trim();
  const adminEmails = (env.PLATFORM_ADMIN_EMAILS ?? '')
    .split(',')
    .map((value) => value.trim().toLowerCase())
    .filter(Boolean);

  if (!['off', 'sandbox', 'live'].includes(billingMode)) {
    problems.push(`BILLING_MODE must be "off", "sandbox" or "live", got "${billingMode}"`);
  }
  // Commercial safeguard (COM-001): no live charge without an eligible, explicitly approving owner.
  if (billingMode === 'live' && !billingLiveApproved) {
    problems.push('BILLING_MODE=live requires BILLING_LIVE_OWNER_APPROVED=true from the authorised account owner');
  }
  if (billingMode === 'live' && !stripeSecretKey) {
    problems.push('BILLING_MODE=live requires STRIPE_SECRET_KEY');
  }
  if (billingMode === 'sandbox' && !sandboxWebhookSecret && env.NODE_ENV === 'production') {
    problems.push('BILLING_MODE=sandbox in production requires BILLING_SANDBOX_WEBHOOK_SECRET');
  }

  // --- profile rules -------------------------------------------------------------------------------
  // Production and staging must be deployable-without-surprises: an API that starts with no database,
  // no identity provider and no metrics token looks healthy and is not usable, and the mistake is only
  // discovered by a customer. Each rule below is a fact an operator can fix in one line.
  const metricsToken = (env.METRICS_TOKEN ?? '').trim();
  const spendCapRaw = (env.MONTHLY_SPEND_CAP_USD ?? '').trim();
  const databaseUrlValue = (env.DATABASE_URL ?? '').trim();
  const jwtSecretValue = (env.SUPABASE_JWT_SECRET ?? '').trim();
  const supabasePair = Boolean((env.SUPABASE_URL ?? '').trim() && (env.SUPABASE_SERVICE_ROLE_KEY ?? '').trim());
  const authModeValue = (env.AUTH_MODE ?? '').trim();

  if (profile === 'production' || profile === 'staging') {
    if (!databaseUrlValue) problems.push(`APP_ENV=${profile} requires DATABASE_URL (tenancy, jobs and billing all live in SQL)`);
    if (!supabasePair) {
      problems.push(`APP_ENV=${profile} requires SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY (storage and identity)`);
    }
    if (!jwtSecretValue) {
      problems.push(
        `APP_ENV=${profile} requires SUPABASE_JWT_SECRET so tokens are verified in-process; without it every request ` +
          'needs a network round-trip to the auth server',
      );
    }
    if (!authModeValue) problems.push(`APP_ENV=${profile} requires AUTH_MODE to be stated explicitly ("supabase")`);
    if (!metricsToken) problems.push(`APP_ENV=${profile} requires METRICS_TOKEN so /api/metrics is not world-readable`);
    for (const origin of allowedOrigins) {
      if (!HTTPS_ORIGIN.test(origin)) {
        problems.push(`APP_ENV=${profile} requires https origins; "${origin}" is not one`);
      }
    }
    if (spendCapRaw === '') {
      problems.push(
        `APP_ENV=${profile} requires MONTHLY_SPEND_CAP_USD, even when it is 0 — an unset cap is not a cap (SEC-014)`,
      );
    }
    if (profile === 'staging' && billingMode === 'live') {
      problems.push('APP_ENV=staging may not run BILLING_MODE=live; staging bills in sandbox or not at all');
    }
  }

  if (problems.length > 0) throw new ConfigError(problems);

  const supabaseUrl = (env.SUPABASE_URL ?? '').trim();
  const serviceRoleKey = (env.SUPABASE_SERVICE_ROLE_KEY ?? '').trim();
  const anonKey = (env.SUPABASE_ANON_KEY ?? env.VITE_SUPABASE_ANON_KEY ?? '').trim();

  const jwtSecret = (env.SUPABASE_JWT_SECRET ?? '').trim();
  const databaseUrl = (env.DATABASE_URL ?? '').trim();

  const providers = {
    asr: (env.ASR_PROVIDER ?? '').trim(),
    mt: (env.MT_PROVIDER ?? '').trim(),
    tts: (env.TTS_PROVIDER ?? '').trim(),
    separation: (env.SEPARATION_PROVIDER ?? '').trim(),
  };

  const spendCapUsd = Number(env.MONTHLY_SPEND_CAP_USD ?? 0);

  const authMode = (env.AUTH_MODE ?? '').trim();
  if (authMode && !['supabase', 'disabled'].includes(authMode)) {
    problems.push(`AUTH_MODE must be "supabase" or "disabled", got "${authMode}"`);
  }
  if (authMode === 'disabled' && env.NODE_ENV === 'production' && env.ALLOW_DISABLED_AUTH !== 'true') {
    problems.push('AUTH_MODE=disabled is refused in production without ALLOW_DISABLED_AUTH=true (SEC-002)');
  }

  return {
    profile,
    // Whether this process is allowed to take money. Computed once, at boot, from the profile and the
    // owner approval, so no request handler has to re-derive it.
    liveFinancialOperations: profile !== 'development' && billingMode === 'live' && billingLiveApproved,
    metricsToken,
    authMode,
    allowedOrigins,
    supabaseUrl,
    serviceRoleKey,
    anonKey,
    jwtSecret,
    databaseUrl,
    // Capabilities: what this deployment can actually do right now.
    authConfigured: Boolean(supabaseUrl && serviceRoleKey && anonKey),
    databaseConfigured: Boolean(supabaseUrl && serviceRoleKey),
    // TLS decision, in one place. `DATABASE_SSL=false` is what the migration/backup scripts honour and what a
    // socket or localhost deployment needs; requiring `sslmode=disable` in the URL meant the API failed with
    // "the database rejected the operation" against a server the scripts had just migrated (Phase 17.24).
    databaseSsl: !(env.DATABASE_SSL === 'false' || /[?&]sslmode=disable/.test(databaseUrl)),
    // The tenancy API needs a real SQL connection: Supabase's REST surface cannot run the
    // transaction-scoped functions in db/migrations/0005.
    tenancyConfigured: Boolean(databaseUrl),
    storageConfigured: Boolean(supabaseUrl && serviceRoleKey),
    // Billing is usable when a provider is selected; live additionally needs the owner approval above.
    billingConfigured: billingMode !== 'off',
    billingMode,
    billingLiveApproved,
    stripeSecretKey,
    stripeWebhookSecret,
    sandboxWebhookSecret,
    adminEmails,
    resendConfigured: Boolean(env.RESEND_API_KEY),
    providers,
    // A dubbing job may only be accepted when every stage has a provider (DUB-012, rule R3).
    pipelineConfigured: Boolean(providers.asr && providers.mt && providers.tts),
    spendCapUsd: Number.isFinite(spendCapUsd) && spendCapUsd >= 0 ? spendCapUsd : 0,
    maxConcurrentJobsPerUser: Number(env.MAX_CONCURRENT_JOBS_PER_USER ?? 2) || 2,
  };
}

/** Human-readable capability summary used by /api/system/status. */
export function describeCapabilities(config) {
  return {
    auth: config.authConfigured,
    database: config.databaseConfigured,
    billing: config.billingConfigured,
    billingMode: config.billingMode ?? 'off',
    pipeline: config.pipelineConfigured,
    providers: config.providers,
    spendCapUsd: config.spendCapUsd,
    limits: { maxConcurrentJobsPerUser: config.maxConcurrentJobsPerUser },
  };
}
