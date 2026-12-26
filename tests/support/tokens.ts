/**
 * Test JWT signer. Produces tokens shaped exactly like Supabase's user access tokens, so the
 * verifier under test sees realistic input — including the ways a token can be wrong.
 */
import { createHmac } from 'node:crypto';

export const TEST_PROJECT_URL = 'https://test.supabase.co';
export const TEST_JWT_SECRET = 'test-jwt-secret-not-a-real-key';
export const TEST_ISSUER = `${TEST_PROJECT_URL}/auth/v1`;

export interface TokenOptions {
  sub: string;
  email?: string | null;
  role?: string;
  /** Seconds from now; negative means expired. */
  expiresInSeconds?: number;
  issuer?: string | null;
  audience?: string | string[] | null;
  secret?: string;
  alg?: string;
  issuedAtOffsetSeconds?: number;
  nbfOffsetSeconds?: number | null;
}

function base64url(value: object | string) {
  return Buffer.from(typeof value === 'string' ? value : JSON.stringify(value)).toString('base64url');
}

export function signToken({
  sub,
  email = 'user@example.com',
  role = 'authenticated',
  expiresInSeconds = 3600,
  issuer = TEST_ISSUER,
  audience = 'authenticated',
  secret = TEST_JWT_SECRET,
  alg = 'HS256',
  issuedAtOffsetSeconds = 0,
  nbfOffsetSeconds = null,
}: TokenOptions): string {
  const now = Math.floor(Date.now() / 1000);
  const payload: Record<string, unknown> = {
    sub,
    role,
    aud: audience,
    iat: now + issuedAtOffsetSeconds,
    exp: now + expiresInSeconds,
  };
  if (email !== null) payload.email = email;
  if (issuer) payload.iss = issuer;
  if (nbfOffsetSeconds !== null) payload.nbf = now + nbfOffsetSeconds;

  const header = { alg, typ: 'JWT' };
  const signingInput = `${base64url(header)}.${base64url(payload)}`;
  const signature = createHmac('sha256', secret).update(signingInput).digest('base64url');
  return `${signingInput}.${signature}`;
}
