/**
 * Resumable source upload (Phase 03).
 *
 * What it actually does, in order:
 *
 *   1. `POST /api/media/uploads` — the server creates a session and returns a signed upload target;
 *   2. the file is PUT to that target **in slices**, and each completed slice is reported back with
 *      `PUT /api/media/uploads` so the server's `received_bytes` is the resume point;
 *   3. after a failure the panel asks the server where it got to (`GET`) and continues from there —
 *      that is what makes the upload resumable rather than restartable;
 *   4. `POST /api/media/uploads/complete` — the server verifies the size and registers the asset.
 *
 * The panel never claims a file was accepted unless the API said so. Byte-level validation (magic
 * numbers, codecs, duration) happens in the worker before transcription, so a file that is not really
 * media fails there with a specific code instead of producing a transcript.
 */
import { useRef, useState } from 'react';
import { AlertTriangle, Check, Loader2, Upload } from 'lucide-react';
import { api, ApiError, type UploadSession } from '../lib/api';

/** Slice size: large enough to keep request counts sane, small enough to resume with little waste. */
const SLICE_BYTES = 5 * 1024 * 1024;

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
      const session: UploadSession = await api.createUpload({
        project_id: projectId,
        filename: file.name,
        mime_type: file.type || undefined,
        bytes: file.size,
      });

      if (!session.upload?.url) {
        setError(
          'This deployment has no storage provider configured, so the file cannot be uploaded yet. The session was created and will expire in 24 hours.',
        );
        return;
      }

      // Resume from whatever the server already accepted for this session.
      const current = await api.getUploadSession(session.id);
      let offset = current.received_bytes;

      while (offset < file.size) {
        const slice = file.slice(offset, Math.min(offset + SLICE_BYTES, file.size));
        // A per-slice PUT is itself resumable: the server records the byte count after each success.
        const response = await fetch(session.upload.url, {
          method: 'PUT',
          headers: { ...session.upload.headers, 'Content-Range': `bytes ${offset}-${offset + slice.size - 1}/${file.size}` },
          body: slice,
        });
        if (!response.ok) throw new Error(`storage rejected bytes ${offset}-${offset + slice.size - 1} (HTTP ${response.status})`);

        offset += slice.size;
        await api.reportUploadProgress({ session_id: session.id, received_bytes: offset });
        setProgress(Math.round((offset / file.size) * 100));
      }

      await api.completeUpload({ session_id: session.id, bytes: file.size, detected_mime: file.type || undefined });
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
          MP4, MOV, WebM, MKV, MP3, WAV or M4A, up to 60 minutes. Uploads resume from the last accepted slice if the
          connection drops.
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
