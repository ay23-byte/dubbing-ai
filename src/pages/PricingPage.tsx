import { useEffect, useMemo, useState } from 'react';
import { Check, Loader2, Sparkles, Zap } from 'lucide-react';
import {
  billingApi,
  workspaceApi,
  type BillingInvoice,
  type BillingPack,
  type BillingPlan,
} from '../lib/api';
import { useSession } from '../contexts/session-context';
import CheckoutModal, { type CheckoutItem } from '../components/CheckoutModal';

type Billing = 'monthly' | 'yearly';

/** Feature bullets come from the plan row, not from copy kept in this file. */
function bulletsFor(plan: BillingPlan): string[] {
  const bullets = [`${Number(plan.monthly_minutes)} dubbing minutes each month`];
  bullets.push(plan.max_concurrent_jobs > 1 ? `${plan.max_concurrent_jobs} renders at once` : '1 render at a time');
  bullets.push(`Uploads up to ${(Number(plan.max_upload_bytes) / 1024 ** 3).toFixed(1)} GB`);
  if (plan.gpu_rendering) bullets.push('GPU rendering');
  for (const value of Object.values(plan.features ?? {})) {
    if (typeof value === 'string') bullets.push(value);
  }
  return bullets;
}

const POPULAR = 'professional';

/**
 * Pricing.
 *
 * The catalogue and every control here read `/api/billing/catalogue`, the same rows the server
 * enforces entitlements from — so a price or allowance shown to a buyer cannot drift from the one
 * they are sold. Checkout is a redirect to the payment provider (P10): this page never collects
 * card data, and a sandbox deployment says so explicitly instead of pretending a payment happened.
 */
export default function PricingPage() {
  const { wallet, email } = useSession();
  const [plans, setPlans] = useState<BillingPlan[]>([]);
  const [packs, setPacks] = useState<BillingPack[]>([]);
  const [invoices, setInvoices] = useState<BillingInvoice[]>([]);
  const [workspaceId, setWorkspaceId] = useState('');
  const [loading, setLoading] = useState(true);
  const [billing, setBilling] = useState<Billing>('monthly');
  const [checkout, setCheckout] = useState<CheckoutItem | null>(null);
  const [calc, setCalc] = useState(120);

  useEffect(() => {
    let cancelled = false;
    billingApi
      .getCatalogue()
      .then((catalogue) => {
        if (cancelled) return;
        setPlans(catalogue.plans);
        setPacks(catalogue.packs);
      })
      .catch(() => undefined)
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  // Invoices and the default workspace are private: only asked for once an identity exists.
  useEffect(() => {
    if (!email) return undefined;
    let cancelled = false;
    workspaceApi
      .getWorkspaces()
      .then(async (list) => {
        const first = list[0]?.id;
        if (!first || cancelled) return;
        setWorkspaceId(first);
        const result = await billingApi.getInvoices(first).catch(() => ({ invoices: [] }));
        if (!cancelled) setInvoices(result.invoices);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [email]);

  const recommendation = useMemo(() => {
    const covering = plans
      .filter((p) => Number(p.monthly_minutes) >= calc)
      .sort((a, b) => a.price_cents - b.price_cents)[0];
    if (covering) {
      return {
        text: `${covering.name} plan covers it`,
        sub: `${Number(covering.monthly_minutes)} min/mo for $${(covering.price_cents / 100).toFixed(0)}/mo`,
      };
    }
    const biggest = [...plans].sort((a, b) => Number(b.monthly_minutes) - Number(a.monthly_minutes))[0];
    if (!biggest) return { text: '…', sub: '' };
    return {
      text: `${biggest.name} + top-up packs`,
      sub: `Base of ${Number(biggest.monthly_minutes)} min/mo, then packs at ~$${(
        Math.min(...packs.map((p) => p.price_cents / Number(p.minutes)))
      ).toFixed(2)}/min`,
    };
  }, [calc, plans, packs]);

  const monthly = (plan: BillingPlan) =>
    billing === 'yearly' ? plan.price_cents * 0.8 : plan.price_cents;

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
            {plans.length === 0 ? (
              <p className='mx-auto mt-12 max-w-xl rounded-2xl border border-dashed border-white/15 p-8 text-center text-sm text-slate-400'>
                Billing is not configured on this deployment. Nothing can be purchased and nothing is charged.
              </p>
            ) : (
              <div className='mx-auto mt-10 grid max-w-5xl gap-4 md:grid-cols-3'>
                {plans.map((p) => (
                  <div key={p.code} className={'flex flex-col rounded-3xl border p-7 ' + (p.code === POPULAR ? 'border-fuchsia-400/50 bg-gradient-to-b from-fuchsia-500/15 via-[#0d0d1c] to-[#0d0d1c] shadow-xl shadow-fuchsia-500/10' : 'border-white/10 bg-[#0c0c1a]')} data-testid={`plan-card-${p.code}`}>
                    {p.code === POPULAR && <span className='mb-3 inline-block w-fit rounded-full bg-gradient-to-r from-violet-500 to-fuchsia-500 px-3 py-1 text-[11px] font-bold text-white'>MOST POPULAR</span>}
                    <h3 className='font-display text-xl font-bold text-white'>{p.name}</h3>
                    <p className='mt-1 min-h-[2.5rem] text-[13px] text-slate-400'>{bulletsFor(p)[0]}</p>
                    <p className='mt-3 text-4xl font-bold text-white'>${(monthly(p) / 100).toFixed(2)}<span className='text-sm font-medium text-slate-400'>/mo</span></p>
                    <p className='mt-1 text-xs text-slate-500'>{billing === 'yearly' ? `Billed annually ($${((p.price_cents * 12 * 0.8) / 100).toFixed(0)}/yr)` : 'Billed monthly · cancel anytime'}</p>
                    <p className='mt-3 flex items-center gap-1.5 rounded-xl bg-white/5 px-3 py-2 text-sm font-bold text-white'><Zap className='h-4 w-4 text-amber-300' /> {Number(p.monthly_minutes)} minutes / month</p>
                    <ul className='mt-4 flex-1 space-y-2.5'>
                      {bulletsFor(p).map((f) => <li key={f} className='flex items-start gap-2 text-[13px] text-slate-300'><Check className='mt-0.5 h-4 w-4 shrink-0 text-emerald-300' />{f}</li>)}
                    </ul>
                    <button
                      onClick={() =>
                        setCheckout({
                          kind: 'plan',
                          code: p.code,
                          name: `${p.name} plan`,
                          minutes: Number(p.monthly_minutes),
                          price_cents: Math.round(monthly(p)),
                          cycle: billing,
                          workspaceId,
                        })
                      }
                      disabled={!workspaceId}
                      className={'mt-6 w-full rounded-xl py-3 text-sm font-bold transition disabled:opacity-40 ' + (p.code === POPULAR ? 'bg-gradient-to-r from-violet-500 to-fuchsia-500 text-white shadow-lg shadow-fuchsia-500/25 hover:brightness-110' : 'bg-white/10 text-white hover:bg-white/15')}
                    >
                      {workspaceId ? (billing === 'yearly' ? 'Subscribe yearly' : 'Subscribe monthly') : 'Sign in to subscribe'}
                    </button>
                    <p className='mt-2 text-center text-[11px] text-slate-500'>Extra minutes from the top-up packs below</p>
                  </div>
                ))}
              </div>
            )}

            {packs.length > 0 && (
              <div className='mx-auto mt-14 max-w-5xl'>
                <h2 className='text-center font-display text-2xl font-bold text-white'>One-time top-up packs</h2>
                <p className='mt-1 text-center text-sm text-slate-400'>Minutes never expire. Perfect for single videos or busy months.</p>
                <div className='mt-6 grid gap-4 md:grid-cols-3'>
                  {packs.map((pk) => (
                    <div key={pk.code} className='rounded-3xl border border-white/10 bg-white/[0.03] p-6 text-center'>
                      <h3 className='font-display text-lg font-bold text-white'>{pk.name}</h3>
                      <p className='mt-3 text-3xl font-bold text-white'>{Number(pk.minutes)}<span className='text-sm font-medium text-slate-400'> min</span></p>
                      <p className='mt-2 text-xl font-bold text-white'>${(pk.price_cents / 100).toFixed(2)} <span className='text-xs font-medium text-slate-500'>(${(pk.price_cents / 100 / Number(pk.minutes)).toFixed(2)}/min)</span></p>
                      <button
                        onClick={() =>
                          setCheckout({
                            kind: 'pack',
                            code: pk.code,
                            name: pk.name,
                            minutes: Number(pk.minutes),
                            price_cents: pk.price_cents,
                            workspaceId,
                          })
                        }
                        disabled={!workspaceId}
                        className='mt-4 w-full rounded-xl bg-white/10 py-2.5 text-sm font-bold text-white transition hover:bg-white/15 disabled:opacity-40'
                      >
                        {workspaceId ? 'Buy pack' : 'Sign in to buy'}
                      </button>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {plans.length > 0 && (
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
            )}

            <div className='mx-auto mt-14 max-w-5xl'>
              <h2 className='font-display text-xl font-bold text-white'>Billing history</h2>
              {!email ? (
                <p className='mt-3 rounded-2xl border border-dashed border-white/15 p-6 text-center text-sm text-slate-500'>Sign in to see the invoices your workspace has been issued.</p>
              ) : invoices.length === 0 ? (
                <p className='mt-3 rounded-2xl border border-dashed border-white/15 p-6 text-center text-sm text-slate-500'>No invoices yet. Your plan renewals and pack purchases will appear here once the payment provider reports them.</p>
              ) : (
                <div className='mt-3 overflow-hidden rounded-2xl border border-white/10'>
                  {invoices.map((invoice) => (
                    <div key={invoice.id} className='flex items-center justify-between gap-3 border-b border-white/5 bg-white/[0.02] px-4 py-3 text-sm last:border-0 sm:px-5'>
                      <div className='min-w-0'><p className='truncate font-semibold text-white'>{invoice.provider_invoice_id}</p><p className='text-xs text-slate-500'>{new Date(invoice.created_at).toLocaleString('en-US', { month: 'short', day: 'numeric', year: 'numeric' })}</p></div>
                      <div className='flex shrink-0 items-center gap-3'><span className='font-bold text-white'>${(invoice.amount_paid_cents / 100).toFixed(2)}</span><span className='rounded-full bg-emerald-400/15 px-2.5 py-1 text-[11px] font-bold text-emerald-300'>{invoice.status}</span></div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </>
        )}
      </div>
      {checkout && <CheckoutModal open={!!checkout} onClose={() => setCheckout(null)} item={checkout} />}
    </div>
  );
}
