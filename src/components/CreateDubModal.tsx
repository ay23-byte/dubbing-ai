import { useMemo, useState } from 'react';
import { AnimatePresence, motion } from 'framer-motion';
import {
  AlertCircle,
  Check,
  ChevronLeft,
  ChevronRight,
  Loader2,
  ShieldCheck,
  X,
} from 'lucide-react';
import { workspaceApi, ApiError, type Language, type Project, type Voice } from '../lib/api';
import { uploadPrivateSource } from '../lib/privateUpload';
import { LANGUAGE_META } from '../lib/languages';


interface Props {
  open: boolean;
  onClose: () => void;
  onCreated: (project: Project) => void;
  languages: Language[];
  voices: Voice[];
  preselectedVoiceId?: number | null;
}

const STEPS = ['Source', 'Language', 'Voice', 'Review'];

/**
 * Create-dub flow.
 *
 * What changed in Phase 02 (see docs/AUDIT_PHASE_01.md):
 *   - no canned transcript, no fabricated subtitles, no client-side credit deduction;
 *   - uploads are withheld until ingest hardening lands (Phase 04) rather than shipping a path that
 *     bypasses validation;
 *   - the media ownership attestation is required before a job can be created;
 *   - a rejected job shows the server's reason (for example PIPELINE_NOT_CONFIGURED) instead of
 *     pretending to start.
 */
export default function CreateDubModal({ open, onClose, onCreated, languages, voices, preselectedVoiceId }: Props) {
  const preselected = voices.find((voice) => voice.id === preselectedVoiceId) ?? null;

  const [step, setStep] = useState(0);
  const [title, setTitle] = useState('');
  const [file, setFile] = useState<File | null>(null);
  const [sourceLanguage, setSourceLanguage] = useState('en');
  const [uploadProgress, setUploadProgress] = useState(0);
  const [target, setTarget] = useState(preselected?.language_code ?? 'hi');
  const [attested, setAttested] = useState(false);
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState('');

  const targets = useMemo(() => languages.filter((language) => language.code !== sourceLanguage), [languages, sourceLanguage]);

  if (!open) return null;

  const validFile = Boolean(file && file.size > 0 && file.size <= 2 * 1024 * 1024 * 1024);
  const canContinue = () => {
    if (step === 0) return validFile;
    if (step === 1) return target.length > 0 && target !== sourceLanguage;
    if (step === 2) return true;
    return title.trim().length > 1 && attested;
  };

  const create = async () => {
    if (!canContinue() || creating) return;
    setCreating(true);
    setError('');
    setUploadProgress(0);
    try {
      if (!file) throw new Error('Choose a source file.');
      const accountWorkspaces = await workspaceApi.getWorkspaces();
      const workspace = accountWorkspaces.find((item) => ['owner', 'admin', 'editor'].includes(item.role ?? ''));
      if (!workspace) throw new Error('Create or join an editable workspace first.');
      const project = await workspaceApi.createPrivateProject({
        workspace_id: workspace.id, title: title.trim(), source_language: sourceLanguage,
        target_language: target, consent_attested: true,
      });
      const uploaded = await uploadPrivateSource(project.id, file, setUploadProgress);
      await workspaceApi.startPrivateDub(project.id, uploaded.asset.id);
      onCreated(project);
      onClose();
    } catch (cause) {
      setError(
        cause instanceof ApiError
          ? cause.isNotConfigured
            ? `${cause.message} If a draft was saved, reopen it to retry the upload or start dubbing.`
            : cause.message
          : cause instanceof Error ? cause.message : 'Could not create the project.',
      );
    } finally {
      setCreating(false);
    }
  };

  return (
    <AnimatePresence>
      <motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} className='fixed inset-0 z-[60] flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm' onClick={onClose}>
        <motion.div initial={{ scale: 0.95, y: 20 }} animate={{ scale: 1, y: 0 }} exit={{ scale: 0.95, y: 20 }} onClick={(event) => event.stopPropagation()} className='flex max-h-[92vh] w-full max-w-3xl flex-col overflow-hidden rounded-3xl border border-white/10 bg-[#0d0d1c] shadow-2xl'>
          <div className='flex items-center justify-between border-b border-white/10 px-6 py-4'>
            <div>
              <h3 className='text-lg font-bold text-white'>Create a new dub</h3>
              <div className='mt-2 flex items-center gap-1.5'>
                {STEPS.map((label, index) => (
                  <div key={label} className='flex items-center gap-1.5'>
                    <span className={'flex h-6 w-6 items-center justify-center rounded-full text-[11px] font-bold ' + (index < step ? 'bg-emerald-400 text-slate-900' : index === step ? 'bg-gradient-to-r from-violet-500 to-fuchsia-500 text-white' : 'bg-white/10 text-slate-400')}>
                      {index < step ? <Check className='h-3.5 w-3.5' /> : index + 1}
                    </span>
                    <span className={'text-xs font-medium ' + (index === step ? 'text-white' : 'text-slate-500')}>{label}</span>
                    {index < STEPS.length - 1 && <span className='mx-1 h-px w-4 bg-white/15 sm:w-8' />}
                  </div>
                ))}
              </div>
            </div>
            <button onClick={onClose} className='rounded-lg p-2 text-slate-400 hover:bg-white/10 hover:text-white' aria-label='Close'><X className='h-5 w-5' /></button>
          </div>

          <div className='flex-1 overflow-y-auto px-6 py-5'>
            {error && (
              <div className='mb-4 flex items-start gap-2 rounded-xl border border-rose-400/30 bg-rose-400/10 p-3 text-sm text-rose-200'>
                <AlertCircle className='mt-0.5 h-4 w-4 shrink-0' /> {error}
              </div>
            )}

            {step === 0 && (
              <div className='space-y-4'>
                <label className='block text-xs font-semibold text-slate-300'>Source video file</label>
                <input type='file' accept='.mp4,.mov,.webm,.mkv' onChange={(event) => setFile(event.target.files?.[0] ?? null)} className='w-full rounded-xl border border-white/10 bg-white/5 p-3 text-sm text-white' />
                <label className='block text-xs font-semibold text-slate-300'>Source language</label>
                <select value={sourceLanguage} onChange={(event) => { setSourceLanguage(event.target.value); if (target === event.target.value) setTarget(''); }} className='w-full rounded-xl border border-white/10 bg-slate-900 p-3 text-sm text-white'>
                  {languages.map((language) => <option key={language.code} value={language.code}>{language.name}</option>)}
                </select>
                <p className='text-xs text-slate-400'>Your file is uploaded to private storage. Remote URL import is not supported.</p>
              </div>
            )}

            {step === 1 && (
              <div className='grid grid-cols-2 gap-3 sm:grid-cols-3'>
                {targets.map((language) => (
                  <button key={language.code} onClick={() => setTarget(language.code)} className={'rounded-2xl border p-4 text-left transition ' + (target === language.code ? 'border-fuchsia-400/70 bg-fuchsia-500/10' : 'border-white/10 bg-white/[0.03] hover:border-white/25')}>
                    <span className='text-2xl'>{language.flag}</span>
                    <p className='mt-1.5 text-sm font-bold text-white'>{language.name}</p>
                    <p className='text-xs text-slate-400'>{language.native_name}</p>
                  </button>
                ))}
              </div>
            )}

            {step === 2 && (
              <p className='rounded-xl border border-white/10 bg-white/5 p-4 text-sm text-slate-300'>
                The worker selects a supported preset voice for the target language. Custom voice selection is not enabled on this verified delivery path.
              </p>
            )}

            {step === 3 && (
              <div className='space-y-4'>
                <div>
                  <label className='mb-1.5 block text-xs font-semibold text-slate-300'>Project title</label>
                  <input value={title} onChange={(event) => setTitle(event.target.value)} placeholder='e.g. Launch video — Hindi dub' className='w-full rounded-xl border border-white/10 bg-white/5 px-4 py-3 text-sm text-white outline-none placeholder:text-slate-500 focus:border-fuchsia-400/60' />
                </div>
                <div className='overflow-hidden rounded-2xl border border-white/10'>
                  <div className='flex items-center justify-between bg-white/5 px-4 py-3 text-sm'><span className='text-slate-400'>Source</span><span className='max-w-[60%] truncate font-semibold text-white'>{file?.name ?? 'No file selected'}</span></div>
                  <div className='flex items-center justify-between px-4 py-3 text-sm'><span className='text-slate-400'>Route</span><span className='font-semibold text-white'>🇺🇸 English → {LANGUAGE_META[target]?.flag} {LANGUAGE_META[target]?.name}</span></div>
                  <div className='flex items-center justify-between bg-white/5 px-4 py-3 text-sm'><span className='text-slate-400'>Voice</span><span className='font-semibold text-white'>Automatic preset</span></div>
                  <div className='flex items-center justify-between px-4 py-3 text-sm'><span className='text-slate-400'>Billing</span><span className='font-semibold text-white'>Against the measured duration, after the job completes</span></div>
                </div>

                <label className='flex items-start gap-2.5 rounded-2xl border border-emerald-400/25 bg-emerald-400/[0.07] p-4 text-[13px] leading-relaxed text-emerald-100'>
                  <input type='checkbox' checked={attested} onChange={(event) => setAttested(event.target.checked)} className='mt-0.5 h-4 w-4 accent-emerald-400' />
                  <span>
                    <span className='flex items-center gap-1.5 font-semibold text-white'><ShieldCheck className='h-4 w-4 text-emerald-300' /> I own this media or am authorized to dub it</span>
                    This attestation is stored with the project. Dubbing third-party content without permission may infringe copyright or personality rights.
                  </span>
                </label>
              </div>
            )}
          </div>

          <div className='flex items-center justify-between border-t border-white/10 px-6 py-4'>
            <button onClick={() => (step === 0 ? onClose() : setStep(step - 1))} className='flex items-center gap-1.5 rounded-xl px-4 py-2.5 text-sm font-semibold text-slate-300 transition hover:bg-white/10 hover:text-white'>
              {step === 0 ? 'Cancel' : <><ChevronLeft className='h-4 w-4' /> Back</>}
            </button>
            {step < 3 ? (
              <button onClick={() => canContinue() && setStep(step + 1)} disabled={!canContinue()} className='flex items-center gap-1.5 rounded-xl bg-gradient-to-r from-violet-500 to-fuchsia-500 px-6 py-2.5 text-sm font-bold text-white shadow-lg shadow-fuchsia-500/25 transition hover:brightness-110 disabled:cursor-not-allowed disabled:opacity-40'>Continue <ChevronRight className='h-4 w-4' /></button>
            ) : (
              <button onClick={create} disabled={!canContinue() || creating} className='flex items-center gap-2 rounded-xl bg-gradient-to-r from-violet-500 to-fuchsia-500 px-6 py-2.5 text-sm font-bold text-white shadow-lg shadow-fuchsia-500/25 transition hover:brightness-110 disabled:cursor-not-allowed disabled:opacity-40'>
                {creating ? <><Loader2 className='h-4 w-4 animate-spin' /> Uploading… {uploadProgress}%</> : <>Queue the dub</>}
              </button>
            )}
          </div>
        </motion.div>
      </motion.div>
    </AnimatePresence>
  );
}
