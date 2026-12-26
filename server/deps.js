/**
 * Production dependency wiring. Tests never import this module: they build their own dependencies
 * (see tests/fakes/), which keeps fakes impossible to reach from a production code path (rule R2).
 */
import { createClient } from '@supabase/supabase-js';
import { createSupabaseRepository } from './repository.js';

const CLIENT_OPTIONS = {
  auth: { persistSession: false, autoRefreshToken: false, detectSessionInUrl: false },
  global: { headers: { 'x-application': 'dubbing-ai-api' } },
};

export function createProductionDeps(config) {
  let adminClient = null;
  let publicClient = null;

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
    repository: createSupabaseRepository({ adminClient: admin, publicClient: publicReader }),
    /** Verifies a Supabase access token server-side and returns the caller's identity. */
    verifyToken: async (token) => {
      const { data, error } = await admin().auth.getUser(token);
      if (error || !data?.user) return null;
      return { id: data.user.id, email: data.user.email ?? null };
    },
  };
}
