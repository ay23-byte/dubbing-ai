import { api, ApiError } from './api';

/** A signed PUT uploads the actual file; progress is observed from the network, never inferred from reading it. */
export async function uploadPrivateSource(projectId: number, file: File, progress: (percent: number) => void) {
  const session = await api.createUpload({ project_id: projectId, filename: file.name, mime_type: file.type || undefined, bytes: file.size });
  const target = session.upload?.url;
  if (!target) throw new ApiError(503, 'STORAGE_NOT_CONFIGURED', 'Private storage is not configured. No file was uploaded.');
  await new Promise<void>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('PUT', target);
    for (const [name, value] of Object.entries(session.upload?.headers ?? {})) xhr.setRequestHeader(name, value);
    xhr.upload.onprogress = (event) => { if (event.lengthComputable) progress(Math.min(95, Math.round(event.loaded / event.total * 95))); };
    xhr.onerror = () => reject(new Error('Storage connection failed.'));
    xhr.onabort = () => reject(new Error('Upload cancelled.'));
    xhr.onload = () => xhr.status >= 200 && xhr.status < 300 ? resolve() : reject(new Error(`Storage rejected the upload (HTTP ${xhr.status}).`));
    xhr.send(file);
  });
  await api.reportUploadProgress({ session_id: session.id, received_bytes: file.size });
  const result = await api.completeUpload({ session_id: session.id, bytes: file.size, detected_mime: file.type || undefined });
  progress(100);
  return result;
}
