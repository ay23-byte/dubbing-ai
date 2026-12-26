/**
 * Invitation tokens (SEC-003).
 *
 * The token is a 256-bit random value shown exactly once — in the invitation e-mail/link. Only its
 * SHA-256 hash is stored, so a database leak does not hand an attacker working invitation links, and
 * a token cannot be guessed: 256 bits is not enumerable, and each attempt is rate limited.
 *
 * The token is *not* an identity: accepting an invite still requires a verified session, and the
 * invite's e-mail must match the profile's verified e-mail (see `app.accept_invite`).
 */
import { createHash, randomBytes } from 'node:crypto';

export const INVITE_TOKEN_BYTES = 32;

export function createInviteToken(now = Date.now) {
  const token = randomBytes(INVITE_TOKEN_BYTES).toString('base64url');
  return { token, createdAt: new Date(now()).toISOString() };
}

export function hashInviteToken(token) {
  if (typeof token !== 'string' || token.length < 32) {
    throw new Error('Invite token is malformed');
  }
  return createHash('sha256').update(token, 'utf8').digest('hex');
}

export function inviteExpiryFromNow(hours, now = Date.now) {
  const bounded = Math.min(Math.max(Number(hours) || 72, 1), 336);
  return new Date(now() + bounded * 3600 * 1000).toISOString();
}

/** Mask an invited address in API responses/logs: `a***@example.com`. */
export function maskEmail(email) {
  const [local, domain] = String(email).split('@');
  if (!domain) return '***';
  const head = local.slice(0, 1);
  return `${head}${'*'.repeat(Math.max(local.length - 1, 1))}@${domain}`;
}
