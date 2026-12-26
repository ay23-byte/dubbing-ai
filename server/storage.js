/**
 * Private media access (SEC-008).
 *
 * Files live in private buckets. A browser never receives a permanent URL: the API checks the
 * caller's role on the owning workspace, then issues a short-lived signed URL. The TTL is bounded
 * here, because a signed URL is a bearer token — a 30-day link is a public link with extra steps.
 *
 * Uploads are authorised the same way: the API returns a signed upload URL for an exact object key
 * it has itself validated against the workspace prefix, so a client cannot overwrite another
 * tenant's object by guessing a key.
 */

export const DEFAULT_SIGNED_URL_TTL_SECONDS = 300;
export const MIN_TTL_SECONDS = 30;
export const MAX_TTL_SECONDS = 900;

/** Object keys are `<workspaceId>/<projectId>/<kind>/<uuid>.<ext>`; nothing else is addressable. */
export function isNamespacedKey(workspaceId, objectKey) {
  if (typeof objectKey !== 'string' || typeof workspaceId !== 'string') return false;
  if (!objectKey.startsWith(`${workspaceId}/`)) return false;
  if (objectKey.includes('..') || objectKey.includes('//') || objectKey.startsWith('/')) return false;
  return /^[0-9a-f-]{36}\/[0-9a-zA-Z_-]+\/[a-z_]+\/[0-9a-zA-Z._-]+$/.test(objectKey);
}

export function clampTtl(seconds) {
  const value = Number(seconds);
  if (!Number.isFinite(value)) return DEFAULT_SIGNED_URL_TTL_SECONDS;
  return Math.min(Math.max(Math.round(value), MIN_TTL_SECONDS), MAX_TTL_SECONDS);
}

/**
 * @param {{
 *   supabaseUrl: string,
 *   serviceRoleKey: string,
 *   fetch?: typeof fetch,
 *   now?: () => number,
 * }} config
 */
export function createSupabaseStorage({ supabaseUrl, serviceRoleKey, fetch: fetchImpl = globalThis.fetch, now = Date.now }) {
  if (!supabaseUrl || !serviceRoleKey) throw new Error('Storage requires SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY');
  const base = supabaseUrl.replace(/\/$/, '');
  const authHeaders = {
    authorization: `Bearer ${serviceRoleKey}`,
    apikey: serviceRoleKey,
    'content-type': 'application/json',
  };

  async function call(path, init) {
    const response = await fetchImpl(`${base}/storage/v1${path}`, { ...init, headers: { ...authHeaders, ...init.headers } });
    const text = await response.text();
    let body = {};
    try {
      body = text ? JSON.parse(text) : {};
    } catch {
      body = { raw: text.slice(0, 200) };
    }
    if (!response.ok) {
      const error = new Error(`Storage request failed (${response.status})`);
      error.status = response.status;
      error.body = body;
      throw error;
    }
    return body;
  }

  return {
    /**
     * @returns {Promise<{url: string, expiresAt: string, ttlSeconds: number}>}
     */
    async signDownload({ bucket, objectKey, ttlSeconds = DEFAULT_SIGNED_URL_TTL_SECONDS }) {
      const ttl = clampTtl(ttlSeconds);
      const body = await call(`/object/sign/${encodeURIComponent(bucket)}/${objectKey}`, {
        method: 'POST',
        body: JSON.stringify({ expiresIn: ttl }),
      });
      if (!body?.signedURL) throw new Error('Storage did not return a signed URL');
      return {
        url: `${base}/storage/v1${body.signedURL}`,
        expiresAt: new Date(now() + ttl * 1000).toISOString(),
        ttlSeconds: ttl,
      };
    },

    async signUpload({ bucket, objectKey, ttlSeconds = DEFAULT_SIGNED_URL_TTL_SECONDS }) {
      const ttl = clampTtl(ttlSeconds);
      const body = await call(`/object/upload/sign/${encodeURIComponent(bucket)}/${objectKey}`, {
        method: 'POST',
        body: JSON.stringify({ expiresIn: ttl }),
      });
      if (!body?.url) throw new Error('Storage did not return an upload URL');
      return {
        url: `${base}/storage/v1${body.url}`,
        token: body.token,
        expiresAt: new Date(now() + ttl * 1000).toISOString(),
        ttlSeconds: ttl,
      };
    },

    async remove({ bucket, objectKeys }) {
      return call(`/object/${encodeURIComponent(bucket)}`, {
        method: 'DELETE',
        body: JSON.stringify({ prefixes: objectKeys }),
      });
    },
  };
}
