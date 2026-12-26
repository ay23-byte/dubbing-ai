/**
 * Session and identity (SEC-002).
 *
 * Supabase Auth issues every credential; this module is a thin, typed wrapper that never invents an
 * identity. The access token it returns is the *only* thing the API trusts, so nothing here accepts
 * an e-mail address as proof of anything, and no code path falls back to a demo user.
 *
 * Flows covered: password sign-up with e-mail verification, password sign-in, magic link, password
 * reset, password update after a recovery link, sign-out, and session restore/refresh.
 */
import { createClient, type Session, type SupabaseClient } from '@supabase/supabase-js';

const SUPABASE_URL = import.meta.env.VITE_SUPABASE_URL as string | undefined;
const SUPABASE_ANON_KEY = import.meta.env.VITE_SUPABASE_ANON_KEY as string | undefined;

export const authConfigured = Boolean(SUPABASE_URL && SUPABASE_ANON_KEY);

let client: SupabaseClient | null = null;

function supabase(): SupabaseClient | null {
  if (!authConfigured) return null;
  if (!client) {
    client = createClient(SUPABASE_URL as string, SUPABASE_ANON_KEY as string, {
      auth: {
        persistSession: true,
        autoRefreshToken: true,
        detectSessionInUrl: true,
        // PKCE keeps the tokens out of the URL fragment, which survives in browser history.
        flowType: 'pkce',
      },
    });
  }
  return client;
}

export interface AuthResult {
  ok: boolean;
  message: string;
  /** True when the user must confirm their e-mail before a session exists. */
  needsVerification?: boolean;
}

const NOT_CONFIGURED: AuthResult = {
  ok: false,
  message: 'Sign-in is not configured on this deployment.',
};

function translateError(message: string): string {
  if (/invalid login credentials/i.test(message)) return 'That e-mail and password combination is not correct.';
  if (/email not confirmed/i.test(message)) return 'Confirm your e-mail address first — check your inbox for the link.';
  if (/user already registered/i.test(message)) return 'An account already exists for that address. Sign in instead.';
  if (/password should be at least/i.test(message)) return 'Choose a password with at least 8 characters.';
  if (/rate limit|too many/i.test(message)) return 'Too many attempts. Wait a minute and try again.';
  if (/invalid or has expired/i.test(message)) return 'That link has expired. Request a new one.';
  return message;
}

export async function getAccessToken(): Promise<string | null> {
  const sb = supabase();
  if (!sb) return null;
  const { data } = await sb.auth.getSession();
  return data.session?.access_token ?? null;
}

export async function getSession(): Promise<Session | null> {
  const sb = supabase();
  if (!sb) return null;
  const { data } = await sb.auth.getSession();
  return data.session ?? null;
}

export async function currentUserEmail(): Promise<string | null> {
  const sb = supabase();
  if (!sb) return null;
  const { data } = await sb.auth.getUser();
  return data.user?.email ?? null;
}

/** Registration with e-mail + password. Supabase sends the verification link. */
export async function signUp(email: string, password: string, displayName?: string): Promise<AuthResult> {
  const sb = supabase();
  if (!sb) return NOT_CONFIGURED;
  if (password.length < 8) return { ok: false, message: 'Choose a password with at least 8 characters.' };

  const { data, error } = await sb.auth.signUp({
    email,
    password,
    options: {
      emailRedirectTo: `${window.location.origin}/studio`,
      data: displayName ? { full_name: displayName } : undefined,
    },
  });
  if (error) return { ok: false, message: translateError(error.message) };

  // With "confirm email" enabled Supabase returns a user but no session.
  const needsVerification = !data.session;
  return {
    ok: true,
    needsVerification,
    message: needsVerification
      ? 'Check your inbox to verify the address, then sign in.'
      : 'Account created. You are signed in.',
  };
}

export async function signInWithPassword(email: string, password: string): Promise<AuthResult> {
  const sb = supabase();
  if (!sb) return NOT_CONFIGURED;
  const { error } = await sb.auth.signInWithPassword({ email, password });
  if (error) return { ok: false, message: translateError(error.message) };
  return { ok: true, message: 'Signed in.' };
}

export async function sendMagicLink(email: string): Promise<AuthResult> {
  const sb = supabase();
  if (!sb) return NOT_CONFIGURED;
  const { error } = await sb.auth.signInWithOtp({
    email,
    options: { emailRedirectTo: `${window.location.origin}/studio` },
  });
  return error
    ? { ok: false, message: translateError(error.message) }
    : { ok: true, message: 'Check your inbox — the sign-in link expires in 10 minutes.' };
}

/** Sends a recovery link. The user then lands on the app with a `type=recovery` token. */
export async function requestPasswordReset(email: string): Promise<AuthResult> {
  const sb = supabase();
  if (!sb) return NOT_CONFIGURED;
  const { error } = await sb.auth.resetPasswordForEmail(email, {
    redirectTo: `${window.location.origin}/?reset=1`,
  });
  // Always report success: telling an anonymous caller whether an address exists is account
  // enumeration (SEC-004).
  if (error) return { ok: true, message: 'If that address has an account, a reset link is on its way.' };
  return { ok: true, message: 'If that address has an account, a reset link is on its way.' };
}

/** Completes a recovery link: the session must already exist (detectSessionInUrl). */
export async function updatePassword(password: string): Promise<AuthResult> {
  const sb = supabase();
  if (!sb) return NOT_CONFIGURED;
  if (password.length < 8) return { ok: false, message: 'Choose a password with at least 8 characters.' };
  const { error } = await sb.auth.updateUser({ password });
  return error ? { ok: false, message: translateError(error.message) } : { ok: true, message: 'Password updated.' };
}

export async function resendVerification(email: string): Promise<AuthResult> {
  const sb = supabase();
  if (!sb) return NOT_CONFIGURED;
  const { error } = await sb.auth.resend({
    type: 'signup',
    email,
    options: { emailRedirectTo: `${window.location.origin}/studio` },
  });
  return error
    ? { ok: false, message: translateError(error.message) }
    : { ok: true, message: 'Verification e-mail sent.' };
}

/** Signs out locally and revokes the refresh token on the server. */
export async function signOut(): Promise<void> {
  const sb = supabase();
  if (!sb) return;
  await sb.auth.signOut({ scope: 'global' });
}

/** Revoke every other device's refresh token while keeping this one. */
export async function signOutOtherDevices(): Promise<AuthResult> {
  const sb = supabase();
  if (!sb) return NOT_CONFIGURED;
  const { error } = await sb.auth.signOut({ scope: 'others' });
  return error ? { ok: false, message: translateError(error.message) } : { ok: true, message: 'Other sessions revoked.' };
}

export function onAuthStateChange(callback: (email: string | null) => void): () => void {
  const sb = supabase();
  if (!sb) return () => {};
  const { data } = sb.auth.onAuthStateChange((_event, session) => {
    callback(session?.user?.email ?? null);
  });
  return () => data.subscription.unsubscribe();
}

/** True when the current URL is a password-recovery or e-mail-confirmation landing. */
export function pendingAuthAction(search: string = window.location.search): 'recovery' | 'confirm' | null {
  const params = new URLSearchParams(search);
  if (params.get('reset') === '1') return 'recovery';
  const type = params.get('type');
  if (type === 'recovery') return 'recovery';
  if (type === 'signup' || params.has('code')) return 'confirm';
  return null;
}
