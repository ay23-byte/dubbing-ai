/**
 * Upload policy: what this API will accept as a source file, decided from declarations it can check.
 *
 * Division of responsibility, stated so it is not mistaken for a gap:
 *
 *   - **here**: filename extension, declared MIME family and declared size. These are cheap checks that
 *     reject the obviously wrong request before a byte is stored or a byte is charged for.
 *   - **worker** (`worker/dubverse_worker/media/`): the authoritative check. Magic numbers, real codec
 *     probing, duration limits and decode all happen against the actual bytes, before any ASR runs.
 *
 * A declaration that disagrees with the bytes is therefore still caught — just by the stage that can see
 * the bytes — and the job fails with `MEDIA_UNSUPPORTED_CONTAINER` / `MEDIA_MIME_MISMATCH` rather than
 * producing a transcript from something that is not media.
 */

/** Hard ceiling per object, matching the private bucket limit and the worker's `HARD_MAX_BYTES`. */
export const MAX_UPLOAD_BYTES = 2 * 1024 * 1024 * 1024;
/** Product duration ceiling (60 minutes) times a generous bitrate; the worker enforces the exact limit. */
export const MAX_DURATION_MINUTES = 60;

/** Container families the pipeline decodes, keyed by extension. */
export const ALLOWED_UPLOADS = Object.freeze({
  '.mp4': ['video/mp4', 'video/quicktime', 'audio/mp4'],
  '.mov': ['video/quicktime', 'video/mp4'],
  '.m4a': ['audio/mp4', 'audio/x-m4a', 'video/mp4'],
  '.webm': ['video/webm', 'audio/webm'],
  '.mkv': ['video/x-matroska', 'audio/x-matroska'],
  '.mp3': ['audio/mpeg', 'audio/mp3'],
  '.wav': ['audio/wav', 'audio/x-wav', 'audio/wave'],
});

const GENERIC_MIME = new Set(['', 'application/octet-stream', 'binary/octet-stream']);

export class UploadPolicyError extends Error {
  constructor(message, { code, details } = {}) {
    super(message);
    this.name = 'UploadPolicyError';
    this.status = 422;
    this.code = code ?? 'UPLOAD_REJECTED';
    this.details = details ?? {};
  }
}

export function extensionOf(filename) {
  const match = /\.[a-z0-9]{1,8}$/i.exec(String(filename ?? ''));
  return match ? match[0].toLowerCase() : '';
}

/**
 * Validate a client's declaration. Returns the normalised `{ extension, mimeType }` to persist.
 */
export function assertUploadDeclaration({ filename, mimeType, bytes }) {
  const extension = extensionOf(filename);
  const allowedMimes = ALLOWED_UPLOADS[extension];

  if (!allowedMimes) {
    throw new UploadPolicyError('That file type is not supported for dubbing', {
      code: 'UPLOAD_UNSUPPORTED_TYPE',
      details: { filename, accepted: Object.keys(ALLOWED_UPLOADS) },
    });
  }

  const mime = String(mimeType ?? '').split(';')[0].trim().toLowerCase();
  if (!GENERIC_MIME.has(mime) && !allowedMimes.includes(mime)) {
    throw new UploadPolicyError('The declared content type does not match the file extension', {
      code: 'UPLOAD_MIME_MISMATCH',
      details: { filename, declared: mime, accepted: allowedMimes },
    });
  }

  if (!Number.isInteger(bytes) || bytes <= 0) {
    throw new UploadPolicyError('The declared file size must be a positive integer', {
      code: 'UPLOAD_INVALID_SIZE',
    });
  }

  if (bytes > MAX_UPLOAD_BYTES) {
    throw new UploadPolicyError('The file is larger than this deployment accepts', {
      code: 'UPLOAD_TOO_LARGE',
      details: { bytes, max_bytes: MAX_UPLOAD_BYTES },
    });
  }

  return { extension, mimeType: mime || allowedMimes[0] };
}

/**
 * Object key for a source upload: `<workspace_id>/<project_id>/source/<uuid><ext>`.
 *
 * The workspace prefix is what the storage policies parse, so a key can never point into another
 * tenant's tree even if a row is wrong.
 */
export function sourceObjectKey({ workspaceId, projectId, extension, uuid }) {
  if (!/^[0-9a-f-]{36}$/i.test(String(workspaceId))) {
    throw new UploadPolicyError('workspace_id must be a uuid', { code: 'UPLOAD_INVALID_WORKSPACE' });
  }
  if (!/^\d+$/.test(String(projectId))) {
    throw new UploadPolicyError('project_id must be numeric', { code: 'UPLOAD_INVALID_PROJECT' });
  }
  if (!ALLOWED_UPLOADS[extension]) {
    throw new UploadPolicyError('unsupported extension', { code: 'UPLOAD_UNSUPPORTED_TYPE' });
  }
  return `${workspaceId}/${projectId}/source/${uuid}${extension}`;
}
