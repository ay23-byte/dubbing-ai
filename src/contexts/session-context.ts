import { createContext, useContext } from 'react';
import type { Capabilities, Wallet } from '../lib/api';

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
  signIn: (email: string) => Promise<{ ok: boolean; message: string }>;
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
  signOut: async () => {},
  refreshWallet: async () => {},
});

export const useSession = (): SessionValue => useContext(SessionCtx);
