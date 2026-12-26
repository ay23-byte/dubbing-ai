/**
 * Authentication: identity comes from a verified bearer token, never from the request body or a
 * query parameter (defect D-07). The verifier is injected so tests can exercise the API without a
 * provider, while production always uses Supabase Auth's server-side token validation.
 */

export const SESSION_COOKIE = 'dubverse_session';

export function bearerToken(req) {
  const header = req.headers?.authorization ?? req.headers?.Authorization;
  if (typeof header === 'string') {
    const match = /^Bearer\s+(\S+)$/i.exec(header.trim());
    if (match) return match[1];
  }
  return null;
}

export class TokenRejected extends Error {}

/**
 * @param {{ verifyToken: (token: string) => Promise<{id: string, email?: string}|null> }} deps
 */
export function createAuthenticator({ verifyToken }) {
  return async function authenticate(req) {
    const token = bearerToken(req);
    if (!token) throw new TokenRejected('Missing bearer token');

    let identity;
    try {
      identity = await verifyToken(token);
    } catch (error) {
      // Preserve the machine-readable reason (`TOKEN_EXPIRED` vs a generic rejection) so the kernel
      // can tell the client to refresh a session instead of sending the user back to sign in.
      const rejected = new TokenRejected(error?.message ?? 'Token verification failed');
      rejected.code = error?.code;
      throw rejected;
    }

    if (!identity || typeof identity.id !== 'string' || identity.id.length === 0) {
      throw new TokenRejected('Invalid session');
    }
    return { id: identity.id, email: identity.email ?? null };
  };
}

/** Only the authenticated user's own e-mail may be used as an ownership key (legacy schema). */
export function requireIdentityEmail(user) {
  if (!user?.email) {
    throw new TokenRejected('Authenticated user has no e-mail address; ownership cannot be proven');
  }
  return user.email;
}
