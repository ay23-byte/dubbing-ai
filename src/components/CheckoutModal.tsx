import { useState } from 'react';
import { AnimatePresence, motion } from 'framer-motion';
import { AlertCircle, CreditCard, Loader2, Lock, X, Zap } from 'lucide-react';
import { ApiError, billingApi, type CheckoutSession } from '../lib/api';

/** What the caller wants to buy, by catalogue code (P10). No numeric legacy ids. */
export interface CheckoutItem {
  kind: 'plan' | 'pack';
  code: string;
  name: string;
  minutes: number;
  price_cents: number;
  cycle?: 'monthly' | 'yearly';
  workspaceId: string;
}

interface Props {
  open: boolean;
  onClose: () => void;
  item: CheckoutItem | null;
}

/**
 * Checkout.
 *
 * This component never collects card data: the payment provider hosts the form (SEC-005). What it
 * returns is a session URL, and in sandbox mode the URL points at a fake provider domain — the
 * dialog says so, because a buyer deserves to know that no money will move.
 */
export default function CheckoutModal({ open, onClose, item }: Props) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const [session, setSession] = useState<CheckoutSession | null>(null);

  if (!open || !item) return null;

  const startCheckout = async () => {
    setPending(true);
    setError('');
    try {
      const created = await billingApi.createCheckout({
        workspace_id: item.workspaceId,
        kind: item.kind,
        code: item.code,
        billing_cycle: item.kind === 'plan' ? item.cycle : undefined,
      });
      setSession(created);
      // A live session redirects; a sandbox session has no hosted page, so it is reported in place.
      if (!created.sandbox) window.location.assign(created.url);
    } catch (cause) {
      setError(
        cause instanceof ApiError
          ? cause.isNotConfigured
            ? 'Payments are not enabled on this deployment yet. Nothing was charged.'
            : cause.message
          : 'Could not start checkout. Nothing was charged.',
      );
    } finally {
      setPending(false);
    }
  };

  return (
    <AnimatePresence>
      <motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} className='fixed inset-0 z-[70] flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm' onClick={onClose}>
        <motion.div role='dialog' aria-modal='true' aria-label={item.name} initial={{ scale: 0.94, y: 16 }} animate={{ scale: 1, y: 0 }} exit={{ scale: 0.94, y: 16 }} onClick={(event) => event.stopPropagation()} className='w-full max-w-md overflow-hidden rounded-3xl border border-white/10 bg-[#0d0d1c] shadow-2xl'>
          <div className='flex items-center justify-between bg-gradient-to-r from-violet-600/30 via-fuchsia-600/20 to-cyan-500/20 px-6 py-5'>
            <div>
              <p className='text-xs font-semibold uppercase tracking-wider text-fuchsia-300'>{item.kind === 'plan' ? 'Subscribe' : 'Buy credits'}</p>
              <h3 className='mt-1 text-xl font-bold text-white'>{item.name}</h3>
            </div>
            <button onClick={onClose} className='rounded-lg p-2 text-slate-400 hover:bg-white/10 hover:text-white' aria-label='Close'><X className='h-5 w-5' /></button>
          </div>

          <div className='space-y-4 px-6 py-6'>
            <div className='flex items-center justify-between rounded-2xl border border-white/10 bg-white/5 px-4 py-3'>
              <span className='flex items-center gap-2 text-sm text-slate-300'><Zap className='h-4 w-4 text-amber-300' />{item.minutes} dubbing minutes</span>
              <span className='text-lg font-bold text-white'>${(item.price_cents / 100).toFixed(2)}</span>
            </div>
            <p className='text-[11px] leading-relaxed text-slate-500'>
              {item.kind === 'plan'
                ? item.cycle === 'yearly'
                  ? 'Billed annually — 20% off. Renews yearly, cancel anytime.'
                  : 'Billed monthly. Renews monthly, cancel anytime.'
                : 'One-time purchase. Minutes are credited by the payment provider’s signed webhook, not by this page.'}
            </p>

            {session && (
              <div role='status' className='rounded-xl border border-indigo-400/30 bg-indigo-400/10 p-3 text-sm text-indigo-100'>
                {session.sandbox
                  ? 'Sandbox mode: the provider created a simulated session and no card was taken. Minutes appear once a signed event is delivered.'
                  : 'Session created — opening the provider’s payment page.'}
                <a className='ml-1 underline' href={session.url} target='_blank' rel='noreferrer'>
                  Open session
                </a>
              </div>
            )}

            {error && (
              <div className='flex items-start gap-2 rounded-xl border border-rose-400/30 bg-rose-400/10 p-3 text-sm text-rose-200'>
                <AlertCircle className='mt-0.5 h-4 w-4 shrink-0' /> {error}
              </div>
            )}

            <button onClick={startCheckout} disabled={pending} className='flex w-full items-center justify-center gap-2 rounded-xl bg-gradient-to-r from-violet-500 to-fuchsia-500 py-3 text-sm font-bold text-white shadow-lg shadow-fuchsia-500/25 transition hover:brightness-110 disabled:opacity-60'>
              {pending ? <Loader2 className='h-4 w-4 animate-spin' /> : <CreditCard className='h-4 w-4' />}
              Continue to secure checkout
            </button>
            <p className='flex items-center justify-center gap-1.5 text-center text-[11px] text-slate-500'>
              <Lock className='h-3.5 w-3.5' /> Card details are entered on the payment provider’s hosted page — never in this app.
            </p>
          </div>
        </motion.div>
      </motion.div>
    </AnimatePresence>
  );
}
