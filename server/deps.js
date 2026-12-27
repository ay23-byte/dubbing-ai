/**
 * Production dependency wiring (SEC-002, SEC-008).
 *
 * Tests never import this module: they build their own dependencies, which keeps fakes impossible to
 * reach from a production path (rule R2). Everything here is lazy — a deployment without database
 * credentials still serves the read-only catalogue endpoints, and the tenancy routes fail closed with
 * 503 instead of inventing data.
 */
import { createClient } from '@supabase/supabase-js';
import pg from 'pg';
import { createSupabaseRepository } from './repository.js';
import { createPostgresStore } from './store-postgres.js';
import { createSupabaseStorage } from './storage.js';
import { verifierFromConfig } from './jwt.js';
import { createBillingProvider } from './billing/provider.js';
import { createLogger } from './log.js';

const CLIENT_OPTIONS = {
  auth: { persistSession: false, autoRefreshToken: false, detectSessionInUrl: false },
  global: { headers: { 'x-application': 'dubbing-ai-api' } },
};

export function createProductionDeps(config) {
  let adminClient = null;
  let publicClient = null;
  let pool = null;
  let store = null;
  let storage = null;
  let verifier = null;
  let billingProvider;
  const logger = createLogger({ service: 'dubbing-ai-api' });

  const admin = () => {
    if (!config.databaseConfigured) throw new Error('Supabase admin client requested but SUPABASE_* is not configured');
    if (!adminClient) adminClient = createClient(config.supabaseUrl, config.serviceRoleKey, CLIENT_OPTIONS);
    return adminClient;
  };

  const publicReader = () => {
    if (!config.supabaseUrl || !config.anonKey) throw new Error('Supabase public client requested but configuration is missing');
    if (!publicClient) publicClient = createClient(config.supabaseUrl, config.anonKey, CLIENT_OPTIONS);
    return publicClient;
  };

  return {
    /** One provider instance per process: sandbox or live, resolved from config (never both). */
    get billingProvider() {
      if (billingProvider === undefined) billingProvider = createBillingProvider(config, logger);
      return billingProvider;
    },

    repository: createSupabaseRepository({ adminClient: admin, publicClient: publicReader }),

    /**
     * Local JWT verification: signature, expiry, audience and issuer are checked against the
     * project's keys in-process, so an expired token costs no network round-trip. The Supabase
     * `getUser` call remains the fallback when no signing secret is configured.
     */
    verifyToken: async (token) => {
      if (!verifier && config.jwtSecret && config.supabaseUrl) {
        verifier = verifierFromConfig({ ...config, jwtSecret: config.jwtSecret });
      }
      if (verifier) return verifier(token);
      const { data, error } = await admin().auth.getUser(token);
      if (error || !data?.user) return null;
      return { id: data.user.id, email: data.user.email ?? null };
    },

    get store() {
      if (!config.tenancyConfigured) return null;
      if (!store) {
        const { Pool } = pg;
        pool = new Pool({
          connectionString: config.databaseUrl,
          ssl: config.databaseUrl.includes('sslmode=disable') ? false : { rejectUnauthorized: true },
          max: Number(process.env.DATABASE_POOL_SIZE ?? 10),
          idleTimeoutMillis: 30_000,
          connectionTimeoutMillis: 5_000,
        });
        // An idle-client error must be logged, not thrown into an unhandled rejection that kills the
        // process (node-postgres emits it on the pool, not on a query).
        pool.on('error', (error) => {
          process.stderr.write(`${JSON.stringify({ level: 'error', event: 'db.pool_error', message: error.message })}\n`);
        });
        store = createPostgresStore({ query: (sql, params) => pool.query(sql, params) });
      }
      return store;
    },

    get storage() {
      if (!config.storageConfigured) return null;
      if (!storage) storage = createSupabaseStorage({ supabaseUrl: config.supabaseUrl, serviceRoleKey: config.serviceRoleKey });
      return storage;
    },
  };
}
