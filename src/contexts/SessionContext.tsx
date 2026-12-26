import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react';
import { api, ApiError, type Capabilities, type Wallet } from '../lib/api';
import {
  authConfigured,
  currentUserEmail,
  onAuthStateChange,
  requestPasswordReset as requestPasswordResetLink,
  sendMagicLink,
  signInWithPassword as passwordSignIn,
  signOut as signOutOfSession,
  signUp,
  updatePassword as setPassword,
} from '../lib/auth';
import { SessionCtx, type SessionValue } from './session-context';

function messageOf(error: unknown, fallback: string): string {
  if (error instanceof ApiError) return error.message;
  if (error instanceof Error) return error.message;
  return fallback;
}

/**
 * Session provider: deployment capabilities, the signed-in identity and the (read-only) wallet.
 *
 * The wallet is read-only by contract — there is no code path here that can change a balance, so a
 * compromised frontend cannot mint dubbing minutes (BIL-003).
 */
export function SessionProvider({ children }: { children: ReactNode }) {
  const [email, setEmail] = useState<string | null>(null);
  const [ready, setReady] = useState(false);
  const [capabilities, setCapabilities] = useState<Capabilities | null>(null);
  const [capabilitiesError, setCapabilitiesError] = useState<string | null>(null);
  const [wallet, setWallet] = useState<Wallet | null>(null);
  // Loaded-for e-mail is stored with the balance so "loading" is derived from data, not written
  // from inside an effect (react-hooks/set-state-in-effect).
  const [walletFor, setWalletFor] = useState<string | null>(null);
  const [walletError, setWalletError] = useState<string | null>(null);
  const walletLoading = Boolean(email) && walletFor !== email;

  useEffect(() => {
    let cancelled = false;

    api
      .getSystemStatus()
      .then((status) => {
        if (!cancelled) setCapabilities(status.capabilities);
      })
      .catch((error: unknown) => {
        if (!cancelled) setCapabilitiesError(messageOf(error, 'Could not read deployment capabilities'));
      });

    currentUserEmail()
      .then((value) => {
        if (!cancelled) {
          setEmail(value);
          setReady(true);
        }
      })
      .catch(() => {
        if (!cancelled) setReady(true);
      });

    const unsubscribe = onAuthStateChange((value) => setEmail(value));
    return () => {
      cancelled = true;
      unsubscribe();
    };
  }, []);

  useEffect(() => {
    if (!email) return undefined;
    let cancelled = false;
    api
      .getWallet()
      .then((value) => {
        if (cancelled) return;
        setWallet(value);
        setWalletFor(email);
        setWalletError(null);
      })
      .catch((error: unknown) => {
        if (cancelled) return;
        setWalletError(messageOf(error, 'Could not load your balance'));
        setWalletFor(email);
      });
    return () => {
      cancelled = true;
    };
  }, [email]);

  const refreshWallet = useCallback(async () => {
    if (!email) return;
    try {
      const value = await api.getWallet();
      setWallet(value);
      setWalletFor(email);
      setWalletError(null);
    } catch (error) {
      setWalletError(messageOf(error, 'Could not load your balance'));
    }
  }, [email]);

  const signIn = useCallback(async (address: string) => sendMagicLink(address), []);
  const signInWithPassword = useCallback(async (address: string, password: string) => passwordSignIn(address, password), []);
  const register = useCallback(async (address: string, password: string, name?: string) => signUp(address, password, name), []);
  const requestPasswordReset = useCallback(async (address: string) => requestPasswordResetLink(address), []);
  const updatePassword = useCallback(async (password: string) => setPassword(password), []);

  const signOut = useCallback(async () => {
    await signOutOfSession();
    setWallet(null);
    setWalletFor(null);
    setEmail(null);
  }, []);

  const value = useMemo<SessionValue>(
    () => ({
      authConfigured,
      email,
      ready,
      capabilities,
      capabilitiesError,
      wallet: email ? wallet : null,
      walletLoading,
      walletError,
      signIn,
      signInWithPassword,
      register,
      requestPasswordReset,
      updatePassword,
      signOut,
      refreshWallet,
    }),
    [
      email,
      ready,
      capabilities,
      capabilitiesError,
      wallet,
      walletLoading,
      walletError,
      signIn,
      signInWithPassword,
      register,
      requestPasswordReset,
      updatePassword,
      signOut,
      refreshWallet,
    ],
  );

  return <SessionCtx.Provider value={value}>{children}</SessionCtx.Provider>;
}
