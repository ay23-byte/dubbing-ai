import { useEffect, useState } from 'react';
import { ApiError, workspaceApi, type ExportRecord } from '../lib/api';

const isAvailable = (record: ExportRecord) => record.status === 'verified' && Boolean(record.verified_at)
  && Date.parse(record.expires_at) > Date.now() + 30_000;

/** A render artifact is never inferred from project status or the original upload URL. */
export default function VerifiedExports({ projectId }: { projectId: number }) {
  const [records, setRecords] = useState<ExportRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [selected, setSelected] = useState<{ record: ExportRecord; url: string; expires: string } | null>(null);
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    let cancelled = false;
    workspaceApi.getExports(projectId).then((result) => {
      if (!cancelled) { setRecords(result); setError(''); }
    }).catch((cause: unknown) => {
      if (!cancelled) { setRecords([]); setError(cause instanceof ApiError ? cause.message : 'Could not load render exports.'); }
    }).finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [projectId, refresh]);

  useEffect(() => {
    if (!selected) return;
    const timer = window.setTimeout(() => setSelected(null), Math.max(0, Date.parse(selected.expires) - Date.now()));
    return () => window.clearTimeout(timer);
  }, [selected]);

  const open = async (record: ExportRecord) => {
    if (busy || !isAvailable(record)) return;
    setBusy(true); setError(''); setSelected(null);
    try {
      const signed = await workspaceApi.signExport(record.id);
      setSelected({ record, url: signed.url, expires: signed.expires_at });
    } catch (cause) {
      setError(cause instanceof ApiError ? cause.message : 'Could not create a private export link.');
    } finally { setBusy(false); }
  };

  return <section aria-label='Rendered exports' className='space-y-3 rounded-2xl border border-white/10 p-4'>
    <div className='flex items-center justify-between gap-2'>
      <h3 className='text-sm font-bold text-white'>Rendered exports</h3>
      <button type='button' disabled={loading || busy} onClick={() => { setLoading(true); setSelected(null); setRecords([]); setRefresh((n) => n + 1); }} className='text-xs text-fuchsia-300 disabled:opacity-40'>Refresh exports</button>
    </div>
    {loading && <p role='status' className='text-xs text-slate-400'>Checking for rendered files…</p>}
    {error && <p role='alert' className='text-xs text-rose-300'>{error}</p>}
    {!loading && !error && !records.some(isAvailable) && <p role='status' className='text-xs text-slate-400'>No available verified rendered files. The original upload is not a dubbed export.</p>}
    {records.map((record) => <div key={record.id} className='flex items-center justify-between gap-2 rounded-lg bg-white/5 p-2'>
      <span className='min-w-0 text-xs text-slate-200'>{record.kind.toUpperCase()} {record.language ?? ''} · {isAvailable(record) ? 'verified' : record.status === 'verified' ? 'expired' : record.status}</span>
      <button type='button' disabled={busy || loading || !isAvailable(record)} onClick={() => void open(record)} className='shrink-0 rounded bg-white/10 px-2 py-1 text-xs text-white disabled:opacity-40'>Open {record.kind}</button>
    </div>)}
    {selected && <div className='space-y-2'>
      {selected.record.kind === 'video' && <video aria-label='Dubbed video export' src={selected.url} controls playsInline className='w-full' />}
      {['audio', 'wav', 'mp3'].includes(selected.record.kind) && <audio aria-label='Dubbed audio export' src={selected.url} controls className='w-full' />}
      <a href={selected.url} target='_blank' rel='noopener noreferrer' className='text-xs font-bold text-fuchsia-300'>Open verified file in a new tab</a>
      <p className='text-xs text-slate-400'>Private link expires shortly. Open the export again for a new link.</p>
    </div>}
  </section>;
}
