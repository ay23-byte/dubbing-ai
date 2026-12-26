import { describe, expect, it } from 'vitest';
import { createTokenVerifier, CLOCK_SKEW_SECONDS } from '../../server/jwt.js';
import { TokenRejected } from '../../server/auth.js';
import { signToken, TEST_ISSUER, TEST_JWT_SECRET } from '../support/tokens';

/**
 * Access-token verification (SEC-002): "expired or invalid sessions are rejected".
 *
 * These are the exact classes of token an attacker or a stale tab will present. Each one must fail
 * for the right reason, and a valid one must pass — otherwise the tests prove nothing.
 */

const USER_ID = '6b1f8a1e-3d47-4b1a-9d8e-2f6a5c4b9e10';

const verifier = createTokenVerifier({ secret: TEST_JWT_SECRET, issuer: TEST_ISSUER, audience: 'authenticated' });

describe('valid tokens', () => {
  it('accepts a correctly signed, unexpired user token', async () => {
    const identity = await verifier(signToken({ sub: USER_ID, email: 'a@example.com' }));
    expect(identity).toMatchObject({ id: USER_ID, email: 'a@example.com', role: 'authenticated' });
  });

  it('tolerates the documented clock skew at expiry', async () => {
    const token = signToken({ sub: USER_ID, expiresInSeconds: -Math.floor(CLOCK_SKEW_SECONDS / 2) });
    await expect(verifier(token)).resolves.toMatchObject({ id: USER_ID });
  });
});

describe('expired sessions', () => {
  it('rejects an expired token with TOKEN_EXPIRED so the client knows to refresh', async () => {
    const token = signToken({ sub: USER_ID, expiresInSeconds: -CLOCK_SKEW_SECONDS - 60 });
    await expect(verifier(token)).rejects.toMatchObject({ code: 'TOKEN_EXPIRED' });
  });

  it('rejects a token without an expiry claim', async () => {
    const token = signToken({ sub: USER_ID });
    const [header, payload, signature] = token.split('.');
    const claims = JSON.parse(Buffer.from(payload, 'base64url').toString('utf8'));
    delete claims.exp;
    const forged = `${header}.${Buffer.from(JSON.stringify(claims)).toString('base64url')}.${signature}`;
    await expect(verifier(forged)).rejects.toBeInstanceOf(TokenRejected);
  });
});

describe('invalid sessions', () => {
  it('rejects a token signed with the wrong secret', async () => {
    const token = signToken({ sub: USER_ID, secret: 'attacker-secret' });
    await expect(verifier(token)).rejects.toThrow(/Invalid token signature/);
  });

  it('rejects a tampered payload', async () => {
    const token = signToken({ sub: USER_ID });
    const [header, payload, signature] = token.split('.');
    const claims = JSON.parse(Buffer.from(payload, 'base64url').toString('utf8'));
    claims.sub = '00000000-0000-4000-8000-000000000000';
    const forged = `${header}.${Buffer.from(JSON.stringify(claims)).toString('base64url')}.${signature}`;
    await expect(verifier(forged)).rejects.toThrow(/Invalid token signature/);
  });

  it('rejects `alg: none`', async () => {
    const [, payload] = signToken({ sub: USER_ID }).split('.');
    const header = Buffer.from(JSON.stringify({ alg: 'none', typ: 'JWT' })).toString('base64url');
    await expect(verifier(`${header}.${payload}.`)).rejects.toThrow(/Unsupported token algorithm/);
  });

  it('rejects an empty signature', async () => {
    const [header, payload] = signToken({ sub: USER_ID }).split('.');
    await expect(verifier(`${header}.${payload}.`)).rejects.toThrow(/Invalid token signature/);
  });

  it('refuses an asymmetric token when only an HMAC secret is configured (algorithm confusion)', async () => {
    const token = signToken({ sub: USER_ID, alg: 'RS256' });
    await expect(verifier(token)).rejects.toThrow(/Unsupported token algorithm/);
  });

  it('rejects a token minted for another project', async () => {
    const token = signToken({ sub: USER_ID, issuer: 'https://someone-else.supabase.co/auth/v1' });
    await expect(verifier(token)).rejects.toThrow(/issuer mismatch/);
  });

  it('rejects a token for another audience', async () => {
    const token = signToken({ sub: USER_ID, audience: 'service_role' });
    await expect(verifier(token)).rejects.toThrow(/audience mismatch/);
  });

  it('refuses to treat a service-role token as a user session', async () => {
    const token = signToken({ sub: USER_ID, role: 'service_role' });
    await expect(verifier(token)).rejects.toThrow(/not a user session/);
  });

  it('rejects a token that is not yet valid', async () => {
    const token = signToken({ sub: USER_ID, nbfOffsetSeconds: 600 });
    await expect(verifier(token)).rejects.toThrow(/not yet valid/);
  });

  it('rejects a subject that is not a uuid', async () => {
    await expect(verifier(signToken({ sub: 'not-a-uuid' }))).rejects.toThrow(/usable subject/);
  });

  it('rejects garbage instead of throwing an unexpected error type', async () => {
    for (const candidate of ['', 'abc', 'a.b.c', '...']) {
      await expect(verifier(candidate)).rejects.toBeInstanceOf(TokenRejected);
    }
  });
});
