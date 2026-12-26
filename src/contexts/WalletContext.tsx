import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from 'react';
import { api, DEMO_EMAIL, type Wallet } from '../lib/api';

interface WalletCtx {
  wallet: Wallet | null;
  loading: boolean;
  refresh: () => Promise<void>;
  deduct: (minutes: number) => Promise<boolean>;
  addCredits: (minutes: number, planId?: number | null) => Promise<void>;
}

const Ctx = createContext<WalletCtx>({ wallet: null, loading: true, refresh: async () => {}, deduct: async () => false, addCredits: async () => {} });

export function WalletProvider({ children }: { children: ReactNode }) {
  const [wallet, setWallet] = useState<Wallet | null>(null);
  const [loading, setLoading] = useState(true);

  const refresh = useCallback(async () => {
    try {
      const w = await api.getWallet(DEMO_EMAIL);
      setWallet(w);
    } catch (e) {
      console.error('wallet fetch failed', e);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { refresh(); }, [refresh]);

  const deduct = useCallback(async (minutes: number) => {
    try {
      const w = await api.updateWallet({ email: DEMO_EMAIL, delta: -Math.abs(minutes) });
      setWallet(w);
      return true;
    } catch (e) {
      console.error('deduct failed', e);
      return false;
    }
  }, []);

  const addCredits = useCallback(async (minutes: number, planId?: number | null) => {
    const payload: { email: string; delta: number; plan_id?: number | null } = { email: DEMO_EMAIL, delta: minutes };
    if (planId !== undefined) payload.plan_id = planId;
    const w = await api.updateWallet(payload);
    setWallet(w);
  }, []);

  return <Ctx.Provider value={{ wallet, loading, refresh, deduct, addCredits }}>{children}</Ctx.Provider>;
}

export const useWallet = () => useContext(Ctx);
