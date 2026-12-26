import { createContext, useContext } from 'react';
import type { Capabilities, Wallet } from '../lib/api';

export interface AuthOutcome {
  ok: boolean;
  message: string;
  needsVerification?: boolean;
}

export interface SessionValue {
  /** True when Supabase auth is configured on this deployment. */
  authConfigured: boolean;
  /** Signed-in e-mail, or null. Identity for the API comes from the session token, not this value. */
  email: string | null;
  ready: boolean;
  capabilities: Capabilities | null;
  capabilitiesError: string | null;
  wallet: Wallet | null;
  walletLoading: boolean;
  walletError: string | null;
  /** Passwordless sign-in (kept as the default path). */
  signIn: (email: string) => Promise<{ ok: boolean; message: string }>;
  /** E-mail + password sign-in. */
  signInWithPassword: (email: string, password: string) => Promise<AuthOutcome>;
  /** Registration; returns `needsVerification` when a confirmation e-mail was sent. */
  register: (email: string, password: string, displayName?: string) => Promise<AuthOutcome>;
  requestPasswordReset: (email: string) => Promise<AuthOutcome>;
  updatePassword: (password: string) => Promise<AuthOutcome>;
  signOut: () => Promise<void>;
  refreshWallet: () => Promise<void>;
}

export const SessionCtx = createContext<SessionValue>({
  authConfigured: false,
  email: null,
  ready: false,
  capabilities: null,
  capabilitiesError: null,
  wallet: null,
  walletLoading: false,
  walletError: null,
  signIn: async () => ({ ok: false, message: 'Sign-in is unavailable' }),
  signInWithPassword: async () => ({ ok: false, message: 'Sign-in is unavailable' }),
  register: async () => ({ ok: false, message: 'Registration is unavailable' }),
  requestPasswordReset: async () => ({ ok: false, message: 'Password reset is unavailable' }),
  updatePassword: async () => ({ ok: false, message: 'Password update is unavailable' }),
  signOut: async () => {},
  refreshWallet: async () => {},
});

export const useSession = (): SessionValue => useContext(SessionCtx);
