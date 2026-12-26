import { useEffect, useMemo, useState } from 'react';
import { Check, Loader2, Sparkles, Zap } from 'lucide-react';
import { api, type CreditPack, type Plan, type Purchase } from '../lib/api';
import { useSession } from '../contexts/session-context';
import CheckoutModal from '../components/CheckoutModal';

type Billing = 'monthly' | 'yearly';

export default function PricingPage() {
  const { wallet, email } = useSession();
  const [plans, setPlans] = useState<Plan[]>([]);
  const [packs, setPacks] = useState<CreditPack[]>([]);
  const [purchases, setPurchases] = useState<Purchase[]>([]);
  const [loading, setLoading] = useState(true);
  const [billing, setBilling] = useState<Billing>('monthly');
  const [checkout, setCheckout] = useState<{ kind: 'plan' | 'pack'; item: Plan | CreditPack } | null>(null);
  const [calc, setCalc] = useState(120);

  useEffect(() => {
    let cancelled = false;
    Promise.all([api.getPlans(), api.getPacks()])
      .then(([planList, packList]) => {
        if (cancelled) return;
        setPlans(planList);
        setPacks(packList);
      })
      .catch(() => undefined)
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  // Purchase history is private data: it is only requested once an identity exists.
  useEffect(() => {
    if (!email) return undefined;
    let cancelled = false;
    api
      .getPurchases()
      .then((list) => {
        if (!cancelled) setPurchases(list);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [email]);

  const recommendation = useMemo(() => {
    const covering = plans.filter((p) => p.credits_per_month >= calc).sort((a, b) => a.price_monthly - b.price_monthly)[0];
    if (covering) return { text: covering.name + ' plan covers it', sub: covering.credits_per_month + ' min/mo for $' + covering.price_monthly + '/mo' };
    const big = [...plans].sort((a, b) => b.credits_per_month - a.credits_per_month)[0];
    if (!big) return { text: '…', sub: '' };
    return { text: big.name + ' + top-up packs', sub: 'Base of ' + big.credits_per_month + ' min/mo, then packs at ~$0.50/min' };
  }, [calc, plans]);

  const planPrice = (p: Plan) => (billing === 'yearly' ? (p.price_monthly * 0.8).toFixed(2) : Number(p.price_monthly).toFixed(2));

  return (
    <div className='min-h-screen bg-[#07070f]'>
      <div className='mx-auto max-w-7xl px-4 py-12 sm:px-6'>
        <div className='text-center'>
          <p className='inline-flex items-center gap-1.5 rounded-full border border-fuchsia-400/30 bg-fuchsia-500/10 px-3.5 py-1.5 text-xs font-bold text-fuchsia-200'><Sparkles className='h-3.5 w-3.5' /> 1 credit = 1 dubbed minute · subtitles always included</p>
          <h1 className='mt-4 font-display text-3xl font-bold text-white sm:text-5xl'>Pay per minute.<br className='sm:hidden' /> Subscribe to scale.</h1>
          <p className='mx-auto mt-3 max-w-xl text-[15px] text-slate-400'>
            {email
              ? <>Your balance: <span className='font-bold text-amber-300'>{wallet ? Number(wallet.credits_minutes) : '…'} min</span> — top up or subscribe when your global audience takes off.</>
              : <>Sign in to see your balance. Minutes are billed against the measured duration of each completed dub.</>}
          </p>
          <div className='mt-6 inline-flex rounded-2xl bg-white/5 p-1 text-sm font-bold'>
            <button onClick={() => setBilling('monthly')} className={'rounded-xl px-6 py-2.5 transition ' + (billing === 'monthly' ? 'bg-white text-slate-900' : 'text-slate-400')}>Monthly</button>
            <button onClick={() => setBilling('yearly')} className={'rounded-xl px-6 py-2.5 transition ' + (billing === 'yearly' ? 'bg-white text-slate-900' : 'text-slate-400')}>Yearly <span className='ml-1 rounded-full bg-emerald-400/20 px-2 py-0.5 text-[11px] text-emerald-300'>−20%</span></button>
          </div>
        </div>

        {loading ? (
          <div className='flex justify-center py-20'><Loader2 className='h-8 w-8 animate-spin text-fuchsia-400' /></div>
        ) : (
          <>
            <div className='mx-auto mt-10 grid max-w-5xl gap-4 md:grid-cols-3'>
              {plans.map((p) => (
                <div key={p.id} className={'flex flex-col rounded-3xl border p-7 ' + (p.popular ? 'border-fuchsia-400/50 bg-gradient-to-b from-fuchsia-500/15 via-[#0d0d1c] to-[#0d0d1c] shadow-xl shadow-fuchsia-500/10' : 'border-white/10 bg-[#0c0c1a]')}>
                  {p.popular && <span className='mb-3 inline-block w-fit rounded-full bg-gradient-to-r from-violet-500 to-fuchsia-500 px-3 py-1 text-[11px] font-bold text-white'>MOST POPULAR</span>}
                  <h3 className='font-display text-xl font-bold text-white'>{p.name}</h3>
                  <p className='mt-1 min-h-[2.5rem] text-[13px] text-slate-400'>{p.description}</p>
                  <p className='mt-3 text-4xl font-bold text-white'>${planPrice(p)}<span className='text-sm font-medium text-slate-400'>/mo</span></p>
                  <p className='mt-1 text-xs text-slate-500'>{billing === 'yearly' ? 'Billed annually ($' + (p.price_monthly * 12 * 0.8).toFixed(0) + '/yr)' : 'Billed monthly · cancel anytime'}</p>
                  <p className='mt-3 flex items-center gap-1.5 rounded-xl bg-white/5 px-3 py-2 text-sm font-bold text-white'><Zap className='h-4 w-4 text-amber-300' /> {p.credits_per_month} minutes / month</p>
                  <ul className='mt-4 flex-1 space-y-2.5'>
                    {p.features.map((f, i) => <li key={i} className='flex items-start gap-2 text-[13px] text-slate-300'><Check className='mt-0.5 h-4 w-4 shrink-0 text-emerald-300' />{f}</li>)}
                  </ul>
                  <button onClick={() => setCheckout({ kind: 'plan', item: p })} className={'mt-6 w-full rounded-xl py-3 text-sm font-bold transition ' + (p.popular ? 'bg-gradient-to-r from-violet-500 to-fuchsia-500 text-white shadow-lg shadow-fuchsia-500/25 hover:brightness-110' : 'bg-white/10 text-white hover:bg-white/15')}>{p.cta}</button>
                  <p className='mt-2 text-center text-[11px] text-slate-500'>Extra minutes at ${Number(p.overage_rate).toFixed(2)}/min</p>
                </div>
              ))}
            </div>

            <div className='mx-auto mt-14 max-w-5xl'>
              <h2 className='text-center font-display text-2xl font-bold text-white'>One-time top-up packs</h2>
              <p className='mt-1 text-center text-sm text-slate-400'>Minutes never expire. Perfect for single videos or busy months.</p>
              <div className='mt-6 grid gap-4 md:grid-cols-3'>
                {packs.map((pk) => (
                  <div key={pk.id} className={'rounded-3xl border p-6 text-center ' + (pk.popular ? 'border-cyan-300/40 bg-cyan-400/[0.07]' : 'border-white/10 bg-white/[0.03]')}>
                    {pk.popular && <span className='mb-2 inline-block rounded-full bg-cyan-400/20 px-3 py-0.5 text-[11px] font-bold text-cyan-200'>BEST VALUE</span>}
                    <h3 className='font-display text-lg font-bold text-white'>{pk.name}</h3>
                    <p className='mt-1 text-sm text-slate-400'>{pk.description}</p>
                    <p className='mt-3 text-3xl font-bold text-white'>{pk.minutes + (pk.bonus_minutes || 0)}<span className='text-sm font-medium text-slate-400'> min</span></p>
                    {pk.bonus_minutes > 0 && <p className='text-xs font-semibold text-emerald-300'>includes {pk.bonus_minutes} bonus minutes</p>}
                    <p className='mt-2 text-xl font-bold text-white'>${Number(pk.price).toFixed(2)} <span className='text-xs font-medium text-slate-500'>(${Number(pk.per_minute).toFixed(2)}/min)</span></p>
                    <button onClick={() => setCheckout({ kind: 'pack', item: pk })} className='mt-4 w-full rounded-xl bg-white/10 py-2.5 text-sm font-bold text-white transition hover:bg-white/15'>Buy pack</button>
                  </div>
                ))}
              </div>
            </div>

            <div className='mx-auto mt-14 grid max-w-5xl gap-5 rounded-3xl border border-white/10 bg-[#0c0c1a] p-6 sm:p-8 lg:grid-cols-2'>
              <div>
                <h3 className='font-display text-xl font-bold text-white'>How much do you publish?</h3>
                <p className='mt-1 text-sm text-slate-400'>Drag the slider — we will point you at the cheapest way to dub it.</p>
                <p className='mt-5 font-display text-4xl font-bold text-white'>{calc} <span className='text-base font-medium text-slate-400'>min / month</span></p>
                <input type='range' min={10} max={500} step={10} value={calc} onChange={(e) => setCalc(Number(e.target.value))} className='mt-4 w-full accent-fuchsia-500' />
                <div className='mt-1 flex justify-between text-[11px] text-slate-500'><span>10 min</span><span>500 min</span></div>
              </div>
              <div className='flex flex-col justify-center rounded-2xl border border-fuchsia-400/25 bg-fuchsia-500/10 p-6 text-center'>
                <p className='text-xs font-bold uppercase tracking-widest text-fuchsia-300'>Recommended for you</p>
                <p className='mt-2 font-display text-2xl font-bold text-white'>{recommendation.text}</p>
                <p className='mt-1 text-sm text-slate-300'>{recommendation.sub}</p>
              </div>
            </div>

            <div className='mx-auto mt-14 max-w-5xl'>
              <h2 className='font-display text-xl font-bold text-white'>Purchase history</h2>
              {purchases.length === 0 ? (
                <p className='mt-3 rounded-2xl border border-dashed border-white/15 p-6 text-center text-sm text-slate-500'>No purchases yet — your plan renewals and pack top-ups will appear here.</p>
              ) : (
                <div className='mt-3 overflow-hidden rounded-2xl border border-white/10'>
                  {purchases.map((pu) => (
                    <div key={pu.id} className='flex items-center justify-between gap-3 border-b border-white/5 bg-white/[0.02] px-4 py-3 text-sm last:border-0 sm:px-5'>
                      <div className='min-w-0'><p className='truncate font-semibold text-white'>{pu.item_name}</p><p className='text-xs text-slate-500'>{new Date(pu.created_at).toLocaleString('en-US', { month: 'short', day: 'numeric', year: 'numeric' })} · {pu.type === 'plan' ? 'Subscription' : 'Top-up pack'}</p></div>
                      <div className='flex shrink-0 items-center gap-3'><span className='text-xs font-bold text-amber-300'>+{pu.credits} min</span><span className='font-bold text-white'>${Number(pu.amount).toFixed(2)}</span><span className='rounded-full bg-emerald-400/15 px-2.5 py-1 text-[11px] font-bold text-emerald-300'>{pu.status}</span></div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </>
        )}
      </div>
      {checkout && <CheckoutModal open={!!checkout} onClose={() => setCheckout(null)} kind={checkout.kind} item={checkout.item} billing={billing} />}
    </div>
  );
}
