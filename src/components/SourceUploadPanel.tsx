/** Private source upload with real network progress. */
import { useRef, useState } from 'react';
import { AlertTriangle, Check, Loader2, Upload } from 'lucide-react';
import { ApiError } from '../lib/api';
import { uploadPrivateSource } from '../lib/privateUpload';

interface Props {
  projectId: number;
  onUploaded: () => void;
}

export default function SourceUploadPanel({ projectId, onUploaded }: Props) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState(0);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');

  const upload = async (file: File) => {
    setBusy(true);
    setError('');
    setMessage('');
    setProgress(0);

    try {
      await uploadPrivateSource(projectId, file, setProgress);
      setMessage(`${file.name} uploaded (${(file.size / 1_048_576).toFixed(1)} MiB).`);
      setProgress(100);
      onUploaded();
    } catch (cause) {
      setError(cause instanceof ApiError ? cause.message : cause instanceof Error ? cause.message : 'Upload failed');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className='space-y-3'>
      <div className='rounded-2xl border border-white/10 bg-white/[0.03] p-4'>
        <p className='text-xs font-bold uppercase tracking-wider text-slate-500'>Source media</p>
        <p className='mt-1.5 text-xs leading-relaxed text-slate-400'>
          MP4, MOV, WebM, MKV, MP3, WAV or M4A, up to 60 minutes. The file is transferred to private storage before processing.
        </p>

        <input
          ref={inputRef}
          type='file'
          accept='.mp4,.mov,.m4a,.webm,.mkv,.mp3,.wav'
          className='hidden'
          onChange={(event) => {
            const file = event.target.files?.[0];
            if (file) void upload(file);
          }}
        />

        <button
          onClick={() => inputRef.current?.click()}
          disabled={busy}
          className='mt-3 flex w-full items-center justify-center gap-2 rounded-xl bg-white/10 py-2.5 text-sm font-bold text-white transition hover:bg-white/15 disabled:opacity-50'
        >
          {busy ? <Loader2 className='h-4 w-4 animate-spin' /> : <Upload className='h-4 w-4' />}
          {busy ? `Uploading… ${progress}%` : 'Choose a file'}
        </button>

        {busy && (
          <div className='mt-3 h-1.5 overflow-hidden rounded-full bg-white/10'>
            <div className='h-full rounded-full bg-gradient-to-r from-violet-500 to-cyan-400 transition-all' style={{ width: `${progress}%` }} />
          </div>
        )}
      </div>

      {message && (
        <p className='flex items-start gap-2 rounded-xl border border-emerald-400/25 bg-emerald-400/10 p-3 text-xs text-emerald-200'>
          <Check className='mt-0.5 h-4 w-4 shrink-0' /> {message}
        </p>
      )}
      {error && (
        <p className='flex items-start gap-2 rounded-xl border border-rose-400/30 bg-rose-400/10 p-3 text-xs text-rose-200'>
          <AlertTriangle className='mt-0.5 h-4 w-4 shrink-0' /> {error}
        </p>
      )}
    </div>
  );
}
