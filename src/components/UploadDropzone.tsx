/**
 * Drag-and-drop media import with real transfer progress (P09).
 *
 * Validation happens before a single byte is sent (type, size, and the project the file belongs to),
 * and the progress bar reflects the upload session the API recorded — `reportUploadProgress` is what
 * moves it, so a stalled network shows a stalled bar rather than a fake one.
 */
import { useCallback, useRef, useState } from 'react';
import { ApiError, type UploadSession } from '../lib/api';
import { uploadPrivateSource } from '../lib/privateUpload';

const ACCEPTED = ['video/mp4', 'video/webm', 'video/quicktime', 'audio/mpeg', 'audio/wav', 'audio/x-wav', 'audio/mp4'];
const MAX_BYTES = 2 * 1024 * 1024 * 1024;

export interface UploadDropzoneProps {
  projectId: number | null;
  /** Called after the API accepted the upload; the caller refreshes the project. */
  onUploaded?: (session: UploadSession, assetId: string) => void;
  disabled?: boolean;
}

interface Failure {
  code: string;
  message: string;
}

export default function UploadDropzone({ projectId, onUploaded, disabled }: UploadDropzoneProps) {
  const [dragging, setDragging] = useState(false);
  const [file, setFile] = useState<File | null>(null);
  const [progress, setProgress] = useState(0);
  const [phase, setPhase] = useState<'idle' | 'validating' | 'uploading' | 'done' | 'error'>('idle');
  const [failure, setFailure] = useState<Failure | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);

  const validate = (candidate: File): Failure | null => {
    const type = candidate.type || 'application/octet-stream';
    if (!ACCEPTED.includes(type)) {
      return { code: 'UNSUPPORTED_TYPE', message: `${type || 'unknown type'} is not accepted. Use MP4, WebM, MOV, MP3, WAV or M4A.` };
    }
    if (candidate.size === 0) return { code: 'EMPTY_FILE', message: 'That file is empty.' };
    if (candidate.size > MAX_BYTES) return { code: 'TOO_LARGE', message: 'Files above 2 GB are not accepted.' };
    if (projectId === null) return { code: 'NO_PROJECT', message: 'Choose a project before uploading.' };
    return null;
  };

  const pick = useCallback((candidate: File) => {
    setFile(candidate);
    setPhase('validating');
    setProgress(0);
    const problem = validate(candidate);
    if (problem) {
      setFailure(problem);
      setPhase('error');
      return;
    }
    setFailure(null);
    setPhase('idle');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);

  const upload = async () => {
    if (!file || projectId === null) return;
    const problem = validate(file);
    if (problem) {
      setFailure(problem);
      setPhase('error');
      return;
    }
    setPhase('uploading');
    try {
      const result = await uploadPrivateSource(projectId, file, setProgress);
      setPhase('done');
      onUploaded?.(result.session, result.asset.id);
    } catch (cause) {
      setFailure(
        cause instanceof ApiError
          ? { code: cause.code, message: cause.message }
          : { code: 'UPLOAD_FAILED', message: 'Upload failed. Retry to upload the file again.' },
      );
      setPhase('error');
    }
  };

  return (
    <section aria-labelledby="upload-heading" data-testid="upload-dropzone" className="space-y-2">
      <h2 id="upload-heading" className="text-sm font-semibold text-slate-800">
        Import media
      </h2>
      <div
        role="button"
        tabIndex={0}
        aria-describedby="upload-help"
        aria-disabled={disabled}
        data-testid="dropzone"
        data-state={dragging ? 'dragging' : phase}
        className={`rounded border-2 border-dashed p-6 text-center text-sm ${dragging ? 'border-indigo-500 bg-indigo-50' : 'border-slate-300'}`}
        onClick={() => inputRef.current?.click()}
        onKeyDown={(event) => {
          if (event.key === 'Enter' || event.key === ' ') {
            event.preventDefault();
            inputRef.current?.click();
          }
        }}
        onDragOver={(event) => {
          event.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(event) => {
          event.preventDefault();
          setDragging(false);
          const dropped = event.dataTransfer.files?.[0];
          if (dropped) pick(dropped);
        }}
      >
        <p>{file ? file.name : 'Drop a video or audio file here, or press Enter to browse'}</p>
        <p id="upload-help" className="mt-1 text-xs text-slate-500">
          MP4, WebM, MOV, MP3, WAV, M4A · up to 2 GB · validated before upload starts
        </p>
        <input
          ref={inputRef}
          data-testid="file-input"
          type="file"
          className="sr-only"
          accept={ACCEPTED.join(',')}
          disabled={disabled}
          onChange={(event) => {
            const chosen = event.target.files?.[0];
            if (chosen) pick(chosen);
          }}
        />
      </div>

      {file && phase !== 'done' && (
        <div className="space-y-1">
          <button
            type="button"
            className="rounded bg-slate-900 px-3 py-1 text-xs text-white disabled:opacity-40"
            disabled={phase === 'uploading' || phase === 'error'}
            onClick={() => void upload()}
          >
            {phase === 'uploading' ? 'Uploading…' : 'Start upload'}
          </button>
          {phase === 'uploading' && (
            <div
              role="progressbar"
              aria-valuenow={progress}
              aria-valuemin={0}
              aria-valuemax={100}
              aria-label="Upload progress"
              data-testid="upload-progress"
              className="h-2 w-full rounded bg-slate-200"
            >
              <div className="h-2 rounded bg-indigo-600" style={{ width: `${progress}%` }} />
            </div>
          )}
        </div>
      )}

      {failure && (
        <p role="alert" data-testid="upload-error" className="rounded border border-red-300 bg-red-50 p-2 text-xs text-red-900">
          {failure.code}: {failure.message}
        </p>
      )}
      {phase === 'done' && (
        <p role="status" className="rounded border border-emerald-300 bg-emerald-50 p-2 text-xs text-emerald-900">
          Upload complete — the file is registered with the project and queued for validation.
        </p>
      )}
    </section>
  );
}
