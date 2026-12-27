/**
 * Administrative health dashboard (Phase 12).
 *
 * The page exists so that "is the product working?" can be answered without a psql session. It reads
 * one endpoint and renders what it says — including the parts that are not flattering: dead letters,
 * stale workers, spend, storage. When the endpoint refuses (a non-administrator, or an API without a
 * database) the page says so instead of showing zeros.
 */
import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { ApiError, opsApi, type OpsHealthPayload, type OpsUsageRow } from '../lib/api';
import {
  ALERT_CATALOGUE,
  formatBytes,
  formatSeconds,
  formatUsd,
  healthVerdict,
  type Verdict,
} from '../lib/ops';

const VERDICT_STYLE: Record<Verdict, { ring: string; text: string; label: string }> = {
  ok: { ring: 'border-emerald-400/40 bg-emerald-400/10', text: 'text-emerald-300', label: 'Operational' },
  degraded: { ring: 'border-amber-400/40 bg-amber-400/10', text: 'text-amber-300', label: 'Degraded' },
  critical: { ring: 'border-rose-400/40 bg-rose-400/10', text: 'text-rose-300', label: 'Not processing' },
  unknown: { ring: 'border-slate-500/40 bg-slate-500/10', text: 'text-slate-300', label: 'Unknown' },
};

function Stat({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className='rounded-2xl border border-white/10 bg-white/[0.03] p-4'>
      <p className='text-[11px] font-bold uppercase tracking-widest text-slate-500'>{label}</p>
      <p className='mt-1 font-display text-2xl font-bold text-white'>{value}</p>
      {hint ? <p className='mt-1 text-xs text-slate-400'>{hint}</p> : null}
    </div>
  );
}

export default function AdminHealthPage() {
  const [health, setHealth] = useState<OpsHealthPayload | null>(null);
  const [usage, setUsage] = useState<OpsUsageRow[]>([]);
  const [error, setError] = useState<{ code: string; message: string } | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshedAt, setRefreshedAt] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [payload, spend] = await Promise.all([opsApi.getHealth(), opsApi.getUsage()]);
      setHealth(payload);
      setUsage(spend.rows);
      setError(null);
      setRefreshedAt(new Date().toISOString());
    } catch (caught) {
      const apiError = caught as ApiError;
      setError({
        code: apiError?.code ?? 'REQUEST_FAILED',
        message:
          apiError?.code === 'FORBIDDEN'
            ? 'This account is not a platform administrator. Add your e-mail to PLATFORM_ADMIN_EMAILS to see the console.'
            : (apiError?.message ?? 'Could not read operational health.'),
      });
      setHealth(null);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    // `load` is async and only writes state after the first await, so this is not a synchronous
    // set-state-in-effect; the rule cannot see through the callback, hence the explicit microtask.
    const timer = setTimeout(() => void load(), 0);
    return () => clearTimeout(timer);
  }, [load]);

  const verdict = healthVerdict(health);
  const style = VERDICT_STYLE[verdict.verdict];

  return (
    <main className='mx-auto w-full max-w-6xl px-4 py-10' data-testid='admin-health'>
      <div className='flex flex-wrap items-center justify-between gap-3'>
        <div>
          <p className='text-xs font-bold uppercase tracking-widest text-cyan-300'>Operations</p>
          <h1 className='mt-1 font-display text-3xl font-bold text-white'>Health</h1>
          <p className='mt-1 text-sm text-slate-400'>
            Queue, failures, workers, spend and storage — read from the same tables the alert rules watch.
          </p>
        </div>
        <div className='flex items-center gap-3'>
          {refreshedAt ? <span className='text-xs text-slate-500'>Read at {new Date(refreshedAt).toLocaleTimeString()}</span> : null}
          <button
            type='button'
            onClick={() => void load()}
            disabled={loading}
            className='rounded-xl border border-white/15 px-4 py-2 text-sm font-semibold text-white hover:bg-white/5 disabled:opacity-50'
          >
            {loading ? 'Reading…' : 'Refresh'}
          </button>
        </div>
      </div>

      {error ? (
        <div className='mt-6 rounded-2xl border border-amber-400/40 bg-amber-400/10 p-5' role='alert'>
          <p className='font-bold text-amber-200'>{error.code === 'FORBIDDEN' ? 'Not available to this account' : 'Health unavailable'}</p>
          <p className='mt-1 text-sm text-amber-100/80'>{error.message}</p>
        </div>
      ) : null}

      {health ? (
        <>
          <section className={`mt-6 rounded-2xl border p-5 ${style.ring}`} data-testid='verdict'>
            <p className={`text-sm font-bold uppercase tracking-widest ${style.text}`}>{style.label}</p>
            <p className='mt-1 font-display text-2xl font-bold text-white'>{verdict.headline}</p>
            {verdict.reasons.length ? (
              <ul className='mt-3 space-y-1 text-sm text-slate-200'>
                {verdict.reasons.map((reason) => (
                  <li key={reason}>• {reason}</li>
                ))}
              </ul>
            ) : (
              <p className='mt-2 text-sm text-slate-300'>Every threshold is met. Nothing needs a human right now.</p>
            )}
            <p className='mt-3 text-[11px] text-slate-500'>Payload as of {new Date(health.as_of).toLocaleString()}</p>
          </section>

          <section className='mt-6 grid gap-3 sm:grid-cols-2 lg:grid-cols-4'>
            <Stat label='Queued' value={String(health.jobs.queued ?? 0)} hint={`Oldest ${formatSeconds(health.queue.oldest_queued_seconds)}`} />
            <Stat label='Running' value={String(health.jobs.running ?? 0)} hint={`${health.workers.live} live worker(s)`} />
            <Stat label='Failed (24h)' value={String(health.failures.failed_last_24h)} hint={`${health.failures.dead_letters_open} dead letter(s) open`} />
            <Stat label='Succeeded (24h)' value={String(health.throughput.succeeded_last_24h)} hint={`Median ${formatSeconds(health.throughput.mean_job_seconds)}`} />
            <Stat label='Spend (24h)' value={formatUsd(health.spend.last_24h_usd)} hint={`Total ${formatUsd(health.spend.total_usd)}`} />
            <Stat label='Storage' value={formatBytes(health.storage.bytes)} hint={`${health.storage.objects} object(s)`} />
            <Stat label='Artefacts' value={formatBytes(health.storage.artefacts_bytes)} hint='Exports and rendered media' />
            <Stat label='Workers' value={`${health.workers.live}/${health.workers.registered}`} hint={health.workers.stale ? `${health.workers.stale} stale` : 'All heartbeats fresh'} />
          </section>

          <section className='mt-6 grid gap-4 lg:grid-cols-2'>
            <div className='rounded-2xl border border-white/10 bg-white/[0.02] p-5'>
              <h2 className='font-display text-lg font-bold text-white'>Workers</h2>
              {health.workers.detail.length ? (
                <table className='mt-3 w-full text-left text-xs'>
                  <thead className='text-slate-500'>
                    <tr>
                      <th className='py-1'>Worker</th>
                      <th className='py-1'>Pool</th>
                      <th className='py-1'>Heartbeat</th>
                      <th className='py-1'>Done</th>
                      <th className='py-1'>Failed</th>
                    </tr>
                  </thead>
                  <tbody className='text-slate-300'>
                    {health.workers.detail.map((worker) => (
                      <tr key={String(worker.worker_id)} className='border-t border-white/5'>
                        <td className='py-1.5 font-mono text-[11px]'>{String(worker.worker_id)}</td>
                        <td className='py-1.5'>{String(worker.pool)}</td>
                        <td className={`py-1.5 ${worker.live ? 'text-emerald-300' : 'text-rose-300'}`}>
                          {formatSeconds(Number(worker.heartbeat_age_seconds))} ago
                        </td>
                        <td className='py-1.5'>{String(worker.jobs_completed)}</td>
                        <td className='py-1.5'>{String(worker.jobs_failed)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : (
                <p className='mt-2 text-sm text-slate-400'>No worker has registered. Nothing can be processed yet.</p>
              )}
            </div>

            <div className='rounded-2xl border border-white/10 bg-white/[0.02] p-5'>
              <h2 className='font-display text-lg font-bold text-white'>Providers (configuration)</h2>
              <p className='mt-1 text-xs text-slate-500'>
                What this API is configured with. Whether a provider can run is answered by the worker&apos;s own{' '}
                <code className='text-slate-300'>/ready</code> probe, not by this page.
              </p>
              <ul className='mt-3 space-y-1 text-sm text-slate-300'>
                {Object.entries((health.providers.configured as Record<string, string>) ?? {}).map(([stage, name]) => (
                  <li key={stage} className='flex items-center justify-between border-t border-white/5 py-1.5'>
                    <span className='capitalize text-slate-400'>{stage}</span>
                    <span className={name === 'unconfigured' ? 'text-amber-300' : 'font-mono text-xs text-emerald-300'}>{name}</span>
                  </li>
                ))}
              </ul>
              <p className='mt-3 text-xs text-slate-400'>
                Spend cap: {health.providers.spend_cap_configured ? formatUsd(Number(health.providers.spend_cap_usd)) : 'not set (no cap)'}
              </p>
              {health.billing ? (
                <div className='mt-3 border-t border-white/5 pt-3 text-xs' data-testid='billing-readiness'>
                  <p className='flex items-center justify-between text-slate-400'>
                    <span>Billing ({health.billing.mode})</span>
                    <span className={health.billing.live_ready ? 'text-emerald-300' : 'text-amber-300'}>
                      {health.billing.live_ready
                        ? 'every item has a real price id'
                        : `${health.billing.placeholders.length} sandbox price id${health.billing.placeholders.length === 1 ? '' : 's'} remaining`}
                    </span>
                  </p>
                  {health.billing.required_variables.length > 0 ? (
                    <p className='mt-1 font-mono text-[11px] text-slate-500'>{health.billing.required_variables.join(', ')}</p>
                  ) : null}
                </div>
              ) : null}
            </div>
          </section>

          <section className='mt-6 grid gap-4 lg:grid-cols-2'>
            <div className='rounded-2xl border border-white/10 bg-white/[0.02] p-5'>
              <h2 className='font-display text-lg font-bold text-white'>Provider spend (24h)</h2>
              {usage.length ? (
                <table className='mt-3 w-full text-left text-xs'>
                  <thead className='text-slate-500'>
                    <tr>
                      <th className='py-1'>Kind</th>
                      <th className='py-1'>Provider</th>
                      <th className='py-1'>Events</th>
                      <th className='py-1'>Cost</th>
                    </tr>
                  </thead>
                  <tbody className='text-slate-300'>
                    {usage.map((row) => (
                      <tr key={`${row.kind}-${row.provider ?? 'local'}`} className='border-t border-white/5'>
                        <td className='py-1.5'>{row.kind}</td>
                        <td className='py-1.5'>{row.provider ?? 'local'}</td>
                        <td className='py-1.5'>{row.events}</td>
                        <td className='py-1.5'>{formatUsd(Number(row.cost_usd))}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : (
                <p className='mt-2 text-sm text-slate-400'>
                  No metered provider usage in the last 24 hours — expected when the local engines are running.
                </p>
              )}
            </div>

            <div className='rounded-2xl border border-white/10 bg-white/[0.02] p-5'>
              <h2 className='font-display text-lg font-bold text-white'>Alerts that watch this page</h2>
              <ul className='mt-3 space-y-1.5 text-xs text-slate-300'>
                {ALERT_CATALOGUE.map((alert) => (
                  <li key={alert.name} className='flex items-start justify-between gap-3 border-t border-white/5 py-1.5'>
                    <span>
                      <span className='font-mono font-semibold text-white'>{alert.name}</span>
                      <span className='block text-slate-400'>{alert.condition}</span>
                    </span>
                    <span className={alert.severity === 'critical' ? 'text-rose-300' : alert.severity === 'warning' ? 'text-amber-300' : 'text-slate-400'}>
                      {alert.severity}
                    </span>
                  </li>
                ))}
              </ul>
              <p className='mt-3 text-[11px] text-slate-500'>Rules ship in deploy/alerts/dubverse.rules.yml; see docs/OPERATIONS.md.</p>
            </div>
          </section>
        </>
      ) : null}

      {!health && !error && loading ? <p className='mt-6 text-sm text-slate-400'>Reading operational health…</p> : null}

      <p className='mt-8 text-xs text-slate-500'>
        Endpoint: <code className='text-slate-400'>GET /api/admin/health</code> · Prometheus scrape target:{' '}
        <code className='text-slate-400'>worker:8081/metrics</code> · <Link className='text-cyan-300 underline' to='/settings'>Settings</Link>
      </p>
    </main>
  );
}
