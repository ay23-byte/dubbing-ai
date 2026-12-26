/**
 * Supabase-compatible access-token verification (SEC-002).
 *
 * Supabase signs user access tokens with the project's JWT secret (HS256) on the legacy path, or
 * with an asymmetric key (RS256/ES256) when "JWT signing keys" are enabled. Both are supported here
 * because guessing wrong means either a security hole (accepting `alg: none`) or an outage (rejecting
 * every valid session).
 *
 * Rules, each of which is covered by a test:
 *   - the algorithm must be one we expect for the chosen key material; `alg: none` and `HS256`
 *     keys used to "verify" an RSA token are rejected (algorithm confusion);
 *   - `exp` must be present and in the future, `nbf`/`iat` must not be in the future;
 *   - `aud` must include `authenticated` and `iss` must match the configured project;
 *   - the signature is compared with a constant-time comparison.
 *
 * Deliberately absent: a network call per request. Key discovery happens once per minute at most,
 * and the result is cached in memory.
 */

import { createHmac, createPublicKey, timingSafeEqual, verify as verifySignature } from 'node:crypto';
import { TokenRejected } from './auth.js';

const ALLOWED_HMAC = new Set(['HS256']);
const ALLOWED_ASYMMETRIC = new Set(['RS256', 'ES256']);

/** Clock skew tolerance, in seconds. Supabase's own verifiers allow a small window. */
export const CLOCK_SKEW_SECONDS = 30;

function decodeSegment(segment) {
  try {
    return JSON.parse(Buffer.from(segment, 'base64url').toString('utf8'));
  } catch {
    throw new TokenRejected('Malformed token');
  }
}

/** @param {string} token */
export function decodeJwt(token) {
  const parts = token.split('.');
  if (parts.length !== 3) throw new TokenRejected('Malformed token');
  const [header, payload, signature] = parts;
  return {
    header: decodeSegment(header),
    payload: decodeSegment(payload),
    signature: Buffer.from(signature, 'base64url'),
    signingInput: Buffer.from(`${header}.${payload}`),
  };
}

function assertClaims(payload, { audience, issuer, now }) {
  const nowSeconds = Math.floor(now / 1000);

  if (typeof payload.exp !== 'number') throw new TokenRejected('Token has no expiry');
  if (payload.exp + CLOCK_SKEW_SECONDS <= nowSeconds) {
    throw Object.assign(new TokenRejected('Session expired'), { code: 'TOKEN_EXPIRED' });
  }
  if (typeof payload.nbf === 'number' && payload.nbf - CLOCK_SKEW_SECONDS > nowSeconds) {
    throw new TokenRejected('Token is not yet valid');
  }
  if (typeof payload.iat === 'number' && payload.iat - CLOCK_SKEW_SECONDS > nowSeconds) {
    throw new TokenRejected('Token issued in the future');
  }
  if (typeof payload.sub !== 'string' || !/^[0-9a-f-]{36}$/i.test(payload.sub)) {
    throw new TokenRejected('Token has no usable subject');
  }
  if (audience) {
    const audiences = Array.isArray(payload.aud) ? payload.aud : [payload.aud];
    if (!audiences.includes(audience)) throw new TokenRejected('Token audience mismatch');
  }
  if (issuer && payload.iss !== issuer) throw new TokenRejected('Token issuer mismatch');
}

/**
 * @param {{
 *   secret?: string,
 *   issuer?: string,
 *   audience?: string,
 *   jwks?: () => Promise<{keys: any[]}>,
 *   now?: () => number,
 * }} options
 */
export function createTokenVerifier({ secret, issuer, audience = 'authenticated', jwks, now = Date.now } = {}) {
  if (!secret && !jwks) {
    throw new Error('createTokenVerifier requires a JWT secret or a JWKS source');
  }

  let keyCache = { keys: [], fetchedAt: 0 };
  const JWKS_TTL_MS = 60_000;

  async function signingKey(header) {
    if (secret && ALLOWED_HMAC.has(header.alg)) {
      // Algorithm confusion guard: an HS256 token is only accepted against an HMAC secret, never
      // against a public key.
      return { type: 'hmac', material: secret };
    }
    if (!jwks) {
      throw new TokenRejected(`Unsupported token algorithm: ${header.alg}`);
    }
    if (!ALLOWED_ASYMMETRIC.has(header.alg)) {
      throw new TokenRejected(`Unsupported token algorithm: ${header.alg}`);
    }
    if (now() - keyCache.fetchedAt > JWKS_TTL_MS) {
      keyCache = { keys: (await jwks()).keys ?? [], fetchedAt: now() };
    }
    const jwk = keyCache.keys.find((candidate) => candidate.kid === header.kid);
    if (!jwk) throw new TokenRejected('Unknown signing key');
    return { type: 'public', material: createPublicKey({ key: jwk, format: 'jwk' }) };
  }

  /** @returns {Promise<{id: string, email: string|null, role: string|null, claims: any}>} */
  return async function verify(token) {
    const { header, payload, signature, signingInput } = decodeJwt(token);
    if (!header.alg) throw new TokenRejected('Token has no algorithm');

    const key = await signingKey(header);
    const signed =
      key.type === 'hmac'
        ? createHmac('sha256', key.material).update(signingInput).digest()
        : null;

    const ok =
      signed !== null
        ? signed.length === signature.length && timingSafeEqual(signed, signature)
        : verifySignature('sha256', signingInput, key.material, signature);

    if (!ok) throw new TokenRejected('Invalid token signature');

    assertClaims(payload, { audience, issuer, now: now() });

    if (payload.role && payload.role !== 'authenticated') {
      // A service-role JWT must never be usable as a user session.
      throw new TokenRejected('Token is not a user session');
    }

    return {
      id: payload.sub,
      email: typeof payload.email === 'string' ? payload.email : null,
      role: payload.role ?? null,
      claims: payload,
    };
  };
}

/**
 * Build a verifier from configuration. Returns null when the deployment has no auth credentials, so
 * routes fail closed with 503 rather than inventing an identity.
 *
 * @param {{ supabaseUrl: string, jwtSecret?: string, anonKey?: string }} config
 * @param {{ fetch?: typeof fetch, now?: () => number }} [deps]
 */
export function verifierFromConfig(config, deps = {}) {
  const jwtSecret = config.jwtSecret || config.serviceRoleKey || '';
  const issuer = config.supabaseUrl ? `${config.supabaseUrl.replace(/\/$/, '')}/auth/v1` : undefined;

  if (!config.supabaseUrl) return null;

  const fetchImpl = deps.fetch ?? globalThis.fetch;
  const jwksUrl = `${config.supabaseUrl.replace(/\/$/, '')}/auth/v1/.well-known/jwks.json`;

  return createTokenVerifier({
    // The service-role JWT is signed with the same secret as user tokens on legacy projects, which
    // is why the `role` claim is checked as well: a service token is rejected as a session.
    secret: jwtSecret || undefined,
    issuer,
    jwks: fetchImpl
      ? async () => {
          const response = await fetchImpl(jwksUrl, { headers: { accept: 'application/json' } });
          if (!response.ok) throw new TokenRejected('Unable to load signing keys');
          return response.json();
        }
      : undefined,
    now: deps.now,
  });
}
