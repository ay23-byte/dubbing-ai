/**
 * Session handling.
 *
 * Identity is established by Supabase Auth (passwordless e-mail link) and every API call carries
 * the resulting access token. No part of the client may claim to be a user by supplying an e-mail
 * address — the server derives identity from this token alone (SEC-002).
 *
 * When the deployment has no Supabase credentials the app stays readable but says so, instead of
 * pretending to be signed in as a demo user.
 */
import { createClient, type SupabaseClient } from '@supabase/supabase-js';

const SUPABASE_URL = import.meta.env.VITE_SUPABASE_URL as string | undefined;
const SUPABASE_ANON_KEY = import.meta.env.VITE_SUPABASE_ANON_KEY as string | undefined;

export const authConfigured = Boolean(SUPABASE_URL && SUPABASE_ANON_KEY);

let client: SupabaseClient | null = null;

function supabase(): SupabaseClient | null {
  if (!authConfigured) return null;
  if (!client) {
    client = createClient(SUPABASE_URL as string, SUPABASE_ANON_KEY as string, {
      auth: { persistSession: true, autoRefreshToken: true, detectSessionInUrl: true },
    });
  }
  return client;
}

export async function getAccessToken(): Promise<string | null> {
  const sb = supabase();
  if (!sb) return null;
  const { data } = await sb.auth.getSession();
  return data.session?.access_token ?? null;
}

export async function currentUserEmail(): Promise<string | null> {
  const sb = supabase();
  if (!sb) return null;
  const { data } = await sb.auth.getUser();
  return data.user?.email ?? null;
}

export async function sendMagicLink(email: string): Promise<{ ok: boolean; message: string }> {
  const sb = supabase();
  if (!sb) return { ok: false, message: 'Sign-in is not configured on this deployment.' };
  const { error } = await sb.auth.signInWithOtp({
    email,
    options: { emailRedirectTo: window.location.origin + '/studio' },
  });
  return error
    ? { ok: false, message: error.message }
    : { ok: true, message: 'Check your inbox — the sign-in link expires in 10 minutes.' };
}

export async function signOut(): Promise<void> {
  await supabase()?.auth.signOut();
}

export function onAuthStateChange(callback: (email: string | null) => void): () => void {
  const sb = supabase();
  if (!sb) return () => {};
  const { data } = sb.auth.onAuthStateChange((_event, session) => {
    callback(session?.user?.email ?? null);
  });
  return () => data.subscription.unsubscribe();
}
