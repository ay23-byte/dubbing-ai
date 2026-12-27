/**
 * Payment provider adapter (P10, BIL-001).
 *
 * Two implementations behind one interface:
 *
 *   * `stripe`  — the authorised provider, called over HTTPS with a secret key. It is only selectable
 *                 when `BILLING_MODE=live`, and the config refuses live mode without an explicit,
 *                 recorded owner approval (see `server/config.js`). Nothing here bypasses the
 *                 provider's own age/identity/business verification: the account is created by the
 *                 owner in the provider's dashboard, and this code merely uses it.
 *   * `sandbox` — the same interface, no network. It produces deterministic session/subscription ids
 *                 and *signs its own webhook events* with a sandbox secret so the whole lifecycle can
 *                 be exercised (success, failure, cancellation, replay, forgery) without charging
 *                 anybody. A sandbox event is clearly marked `livemode: false` and can never mark a
 *                 live subscription.
 *
 * The application never sees card data: the only browser-facing value is `url`, which is the
 * provider's own hosted page. There is no field for a card number anywhere in this codebase.
 */
import { createHmac, randomUUID, timingSafeEqual } from 'node:crypto';

export const SIGNATURE_TOLERANCE_SECONDS = 300;

export class ProviderError extends Error {
  constructor(code, message, status = 502) {
    super(message);
    this.name = 'ProviderError';
    this.code = code;
    this.status = status;
  }
}

function cents(value) {
  if (!Number.isInteger(value) || value < 0) throw new ProviderError('INVALID_AMOUNT', 'amount must be integer cents');
  return value;
}

/** `t=<unix>,v1=<hmac>` — the scheme Stripe uses, verified with a constant-time compare. */
export function signPayload(secret, timestamp, payload) {
  const signature = createHmac('sha256', secret).update(`${timestamp}.${payload}`).digest('hex');
  return `t=${timestamp},v1=${signature}`;
}

export function verifySignature({ secret, header, payload, tolerance = SIGNATURE_TOLERANCE_SECONDS, now = Date.now() }) {
  if (typeof header !== 'string' || !header.includes('t=')) {
    return { ok: false, reason: 'missing_signature_header' };
  }
  const parts = Object.fromEntries(
    header
      .split(',')
      .map((piece) => piece.split('='))
      .filter((pair) => pair.length === 2),
  );
  const timestamp = Number(parts.t);
  if (!Number.isFinite(timestamp)) return { ok: false, reason: 'bad_timestamp' };
  const age = Math.abs(Math.floor(now / 1000) - timestamp);
  if (age > tolerance) return { ok: false, reason: 'timestamp_out_of_tolerance', age };
  const expected = createHmac('sha256', secret).update(`${parts.t}.${payload}`).digest('hex');
  const provided = String(parts.v1 ?? '');
  if (provided.length !== expected.length) return { ok: false, reason: 'signature_mismatch' };
  const ok = timingSafeEqual(Buffer.from(expected), Buffer.from(provided));
  return ok ? { ok: true, age } : { ok: false, reason: 'signature_mismatch' };
}

const SANDBOX_BASE = 'https://sandbox.dubbing-ai.invalid/billing';

export function createSandboxProvider({ secret }) {
  if (!secret) throw new ProviderError('SANDBOX_SECRET_MISSING', 'the sandbox webhook secret is required');
  return {
    name: 'stripe_sandbox',
    livemode: false,
    hostedCheckout: true,

    async createCheckoutSession({ workspaceId, kind, code, priceId, amountCents, currency, billingCycle, email, returnUrl }) {
      const id = `cs_sandbox_${randomUUID().replace(/-/g, '').slice(0, 24)}`;
      // A real provider returns its own hosted URL. In sandbox there is no provider account to host a
      // page, so the URL points at the harness that owns this session — and says so.
      return {
        id,
        url: `${SANDBOX_BASE}/checkout/${id}`,
        mode: kind === 'plan' ? 'subscription' : 'payment',
        amountCents: cents(amountCents),
        currency,
        priceId,
        billingCycle,
        customerEmail: email,
        returnUrl,
        metadata: { workspace_id: workspaceId, kind, code },
      };
    },

    async createPortalSession({ customerId, returnUrl }) {
      return { url: `${SANDBOX_BASE}/portal/${customerId}?return=${encodeURIComponent(returnUrl)}` };
    },

    async changeSubscription({ subscriptionId, priceId, prorate = true }) {
      return { id: subscriptionId, priceId, prorate, status: 'active' };
    },

    async cancelSubscription({ subscriptionId, atPeriodEnd = true }) {
      return { id: subscriptionId, atPeriodEnd, status: atPeriodEnd ? 'active' : 'canceled' };
    },

    /** Used by the sandbox harness and the tests: build a *signed* event exactly as the provider would. */
    /**
     * @param {{ type: string, object: Record<string, any>, id?: string, createdAt?: number }} input
     */
    event({ type, object, id, createdAt = Math.floor(Date.now() / 1000) }) {
      const event = {
        id: id ?? `evt_sandbox_${randomUUID().replace(/-/g, '').slice(0, 20)}`,
        type,
        livemode: false,
        api_version: '2024-06-20',
        created: createdAt,
        data: { object },
      };
      const payload = JSON.stringify(event);
      return { payload, event, header: signPayload(secret, createdAt, payload) };
    },
  };
}

export function createStripeProvider({ secretKey, webhookSecret, apiBase = 'https://api.stripe.com' }) {
  if (!secretKey) throw new ProviderError('STRIPE_KEY_MISSING', 'STRIPE_SECRET_KEY is required for live mode');

  const call = async (path, params) => {
    const body = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
      if (value !== undefined && value !== null) body.append(key, String(value));
    }
    const response = await fetch(`${apiBase}${path}`, {
      method: 'POST',
      headers: {
        authorization: `Bearer ${secretKey}`,
        'content-type': 'application/x-www-form-urlencoded',
      },
      body,
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new ProviderError(payload?.error?.code ?? 'PROVIDER_ERROR', payload?.error?.message ?? 'provider rejected the request');
    }
    return payload;
  };

  return {
    name: 'stripe',
    livemode: true,
    hostedCheckout: true,
    webhookSecret,

    async createCheckoutSession({ workspaceId, kind, code, priceId, amountCents, currency, billingCycle, email, returnUrl }) {
      const session = await call('/v1/checkout/sessions', {
        mode: kind === 'plan' ? 'subscription' : 'payment',
        'line_items[0][price]': priceId,
        'line_items[0][quantity]': 1,
        success_url: returnUrl,
        cancel_url: returnUrl,
        customer_email: email,
        'metadata[workspace_id]': workspaceId,
        'metadata[kind]': kind,
        'metadata[code]': code,
        'metadata[billing_cycle]': billingCycle,
      });
      return {
        id: session.id,
        url: session.url,
        mode: session.mode,
        amountCents: cents(amountCents),
        currency,
        priceId,
        billingCycle,
        customerEmail: email,
        returnUrl,
        metadata: session.metadata ?? {},
      };
    },

    async createPortalSession({ customerId, returnUrl }) {
      const session = await call('/v1/billing_portal/sessions', { customer: customerId, return_url: returnUrl });
      return { url: session.url };
    },

    async changeSubscription({ subscriptionId, priceId, prorate = true }) {
      return call(`/v1/subscriptions/${subscriptionId}`, { 'items[0][price]': priceId, prorate: String(prorate) });
    },

    async cancelSubscription({ subscriptionId, atPeriodEnd = true }) {
      return subscriptionId && atPeriodEnd
        ? call(`/v1/subscriptions/${subscriptionId}`, { cancel_at_period_end: 'true' })
        : call(`/v1/subscriptions/${subscriptionId}`, {});
    },
  };
}

/**
 * Resolve the provider this deployment may use.
 *
 * Live mode requires the authorised owner's explicit approval flag; without it the sandbox is used
 * (or nothing at all), never a live charge. This is the guard the commercial safeguards ask for.
 */
export function createBillingProvider(config, logger) {
  const mode = config.billingMode ?? 'off';
  if (mode === 'live') {
    if (!config.billingLiveApproved) {
      logger?.warn?.('billing.live_refused', { reason: 'owner approval not recorded' });
      return null;
    }
    if (!config.stripeSecretKey || !config.stripeWebhookSecret) return null;
    return createStripeProvider({ secretKey: config.stripeSecretKey, webhookSecret: config.stripeWebhookSecret });
  }
  if (mode === 'sandbox') {
    // Deterministic secret: sandbox signatures are verifiable, and a forged one is still rejected.
    return createSandboxProvider({ secret: config.sandboxWebhookSecret || 'sandbox-webhook-secret' });
  }
  return null;
}
