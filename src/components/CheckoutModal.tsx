import { useEffect, useState } from 'react';
import { AnimatePresence, motion } from 'framer-motion';
import { BadgeCheck, Check, CreditCard, Loader2, Lock, X, Zap } from 'lucide-react';
import { api, DEMO_EMAIL, type CreditPack, type Plan } from '../lib/api';
import { useWallet } from '../contexts/WalletContext';

interface Props {
  open: boolean;
  onClose: () => void;
  kind: 'plan' | 'pack';
  item: Plan | CreditPack | null;
  billing?: 'monthly' | 'yearly';
  onSuccess?: () => void;
}

export default function CheckoutModal({ open, onClose, kind, item, billing = 'monthly', onSuccess }: Props) {
  const { addCredits } = useWallet();
  const [name, setName] = useState('');
  const [card, setCard] = useState('');
  const [expiry, setExpiry] = useState('');
  const [cvc, setCvc] = useState('');
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [phase, setPhase] = useState<'form' | 'processing' | 'success' | 'error'>('form');
  const [errorMsg, setErrorMsg] = useState('');

  useEffect(() => {
    if (open) { setPhase('form'); setErrors({}); setErrorMsg(''); }
  }, [open, item]);

  if (!open || !item) return null;

  const isPlan = kind === 'plan';
  const plan = item as Plan;
  const pack = item as CreditPack;
  const price = isPlan ? (billing === 'yearly' ? plan.price_monthly * 12 * 0.8 : plan.price_monthly) : pack.price;
  const minutes = isPlan ? plan.credits_per_month : pack.minutes + (pack.bonus_minutes || 0);
  const title = isPlan ? plan.name + ' plan' : pack.name;

  const fmtCard = (v: string) => v.replace(/\D/g, '').slice(0, 16).replace(/(.{4})/g, '$1 ').trim();
  const fmtExpiry = (v: string) => {
    const d = v.replace(/\D/g, '').slice(0, 4);
    if (d.length <= 2) return d;
    return d.slice(0, 2) + '/' + d.slice(2);
  };

  const validate = () => {
    const e: Record<string, string> = {};
    if (name.trim().length < 2) e.name = 'Enter the name on card';
    if (card.replace(/\s/g, '').length !== 16) e.card = 'Card number must be 16 digits';
    const m = expiry.match(/^(0[1-9]|1[0-2])\/\d{2}$/);
    if (!m) e.expiry = 'Use MM/YY';
    if (!/^\d{3,4}$/.test(cvc)) e.cvc = '3–4 digits';
    setErrors(e);
    return Object.keys(e).length === 0;
  };

  const pay = async () => {
    if (!validate()) return;
    setPhase('processing');
    try {
      await new Promise((r) => setTimeout(r, 1400));
      await api.createPurchase({ user_email: DEMO_EMAIL, type: kind, item_name: title + (isPlan && billing === 'yearly' ? ' (yearly)' : ''), amount: Number(Number(price).toFixed(2)), credits: minutes, status: 'completed' });
      await addCredits(minutes, isPlan ? plan.id : undefined);
      setPhase('success');
      if (onSuccess) onSuccess();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Payment failed');
      setPhase('error');
    }
  };

  return (
    <AnimatePresence>
      <motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} className='fixed inset-0 z-[70] flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm' onClick={onClose}>
        <motion.div initial={{ scale: 0.94, y: 16 }} animate={{ scale: 1, y: 0 }} exit={{ scale: 0.94, y: 16 }} onClick={(e) => e.stopPropagation()} className='w-full max-w-md overflow-hidden rounded-3xl border border-white/10 bg-[#0d0d1c] shadow-2xl'>
          <div className='flex items-center justify-between bg-gradient-to-r from-violet-600/30 via-fuchsia-600/20 to-cyan-500/20 px-6 py-5'>
            <div>
              <p className='text-xs font-semibold uppercase tracking-wider text-fuchsia-300'>{isPlan ? 'Subscribe' : 'Buy credits'}</p>
              <h3 className='mt-1 text-xl font-bold text-white'>{title}</h3>
            </div>
            <button onClick={onClose} className='rounded-lg p-2 text-slate-400 hover:bg-white/10 hover:text-white' aria-label='Close'><X className='h-5 w-5' /></button>
          </div>
          {phase === 'form' && (
            <div className='space-y-4 px-6 py-6'>
              <div className='flex items-center justify-between rounded-2xl border border-white/10 bg-white/5 px-4 py-3'>
                <span className='flex items-center gap-2 text-sm text-slate-300'><Zap className='h-4 w-4 text-amber-300' />{minutes} dubbing minutes</span>
                <span className='text-lg font-bold text-white'>${Number(price).toFixed(2)}</span>
              </div>
              <p className='text-[11px] text-slate-500'>{isPlan ? (billing === 'yearly' ? 'Billed annually — 20% off. Renews yearly, cancel anytime.' : 'Billed monthly. Renews monthly, cancel anytime. Unused minutes roll over 60 days.') : 'One-time purchase. Minutes never expire.'}</p>
              <div>
                <label className='mb-1.5 block text-xs font-semibold text-slate-300'>Name on card</label>
                <input value={name} onChange={(e) => setName(e.target.value)} placeholder='Ava Kapoor' className='w-full rounded-xl border border-white/10 bg-white/5 px-4 py-2.5 text-sm text-white outline-none placeholder:text-slate-500 focus:border-fuchsia-400/60' />
                {errors.name && <p className='mt-1 text-xs text-rose-400'>{errors.name}</p>}
              </div>
              <div>
                <label className='mb-1.5 block text-xs font-semibold text-slate-300'>Card number</label>
                <div className='relative'>
                  <CreditCard className='absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-500' />
                  <input value={card} onChange={(e) => setCard(fmtCard(e.target.value))} placeholder='4242 4242 4242 4242' inputMode='numeric' className='w-full rounded-xl border border-white/10 bg-white/5 py-2.5 pl-10 pr-4 text-sm text-white outline-none placeholder:text-slate-500 focus:border-fuchsia-400/60' />
                </div>
                {errors.card && <p className='mt-1 text-xs text-rose-400'>{errors.card}</p>}
              </div>
              <div className='grid grid-cols-2 gap-3'>
                <div>
                  <label className='mb-1.5 block text-xs font-semibold text-slate-300'>Expiry</label>
                  <input value={expiry} onChange={(e) => setExpiry(fmtExpiry(e.target.value))} placeholder='MM/YY' inputMode='numeric' className='w-full rounded-xl border border-white/10 bg-white/5 px-4 py-2.5 text-sm text-white outline-none placeholder:text-slate-500 focus:border-fuchsia-400/60' />
                  {errors.expiry && <p className='mt-1 text-xs text-rose-400'>{errors.expiry}</p>}
                </div>
                <div>
                  <label className='mb-1.5 block text-xs font-semibold text-slate-300'>CVC</label>
                  <input value={cvc} onChange={(e) => setCvc(e.target.value.replace(/\D/g, '').slice(0, 4))} placeholder='123' inputMode='numeric' className='w-full rounded-xl border border-white/10 bg-white/5 px-4 py-2.5 text-sm text-white outline-none placeholder:text-slate-500 focus:border-fuchsia-400/60' />
                  {errors.cvc && <p className='mt-1 text-xs text-rose-400'>{errors.cvc}</p>}
                </div>
              </div>
              <button onClick={pay} className='flex w-full items-center justify-center gap-2 rounded-xl bg-gradient-to-r from-violet-500 to-fuchsia-500 py-3 text-sm font-bold text-white shadow-lg shadow-fuchsia-500/25 transition hover:brightness-110'>
                <Lock className='h-4 w-4' /> Pay ${Number(price).toFixed(2)}
              </button>
              <p className='text-center text-[11px] text-slate-500'>Demo checkout — no real charge is made.</p>
            </div>
          )}
          {phase === 'processing' && (
            <div className='flex flex-col items-center px-6 py-14 text-center'>
              <Loader2 className='h-10 w-10 animate-spin text-fuchsia-400' />
              <h4 className='mt-4 text-lg font-bold text-white'>Processing payment…</h4>
              <p className='mt-1 text-sm text-slate-400'>Adding {minutes} minutes to your wallet</p>
            </div>
          )}
          {phase === 'success' && (
            <div className='flex flex-col items-center px-6 py-12 text-center'>
              <motion.span initial={{ scale: 0 }} animate={{ scale: 1 }} transition={{ type: 'spring', stiffness: 260, damping: 16 }} className='flex h-16 w-16 items-center justify-center rounded-full bg-gradient-to-br from-emerald-400 to-cyan-500 shadow-lg shadow-emerald-500/30'>
                <Check className='h-8 w-8 text-white' />
              </motion.span>
              <h4 className='mt-4 text-xl font-bold text-white'>Payment successful</h4>
              <p className='mt-1 flex items-center gap-1.5 text-sm text-slate-300'><BadgeCheck className='h-4 w-4 text-emerald-300' /> {minutes} minutes added to your wallet</p>
              <button onClick={onClose} className='mt-6 w-full rounded-xl bg-gradient-to-r from-violet-500 to-fuchsia-500 py-3 text-sm font-bold text-white transition hover:brightness-110'>Start creating</button>
            </div>
          )}
          {phase === 'error' && (
            <div className='flex flex-col items-center px-6 py-12 text-center'>
              <h4 className='text-lg font-bold text-white'>Something went wrong</h4>
              <p className='mt-1 text-sm text-rose-300'>{errorMsg}</p>
              <button onClick={() => setPhase('form')} className='mt-6 w-full rounded-xl bg-white/10 py-3 text-sm font-bold text-white transition hover:bg-white/15'>Try again</button>
            </div>
          )}
        </motion.div>
      </motion.div>
    </AnimatePresence>
  );
}
