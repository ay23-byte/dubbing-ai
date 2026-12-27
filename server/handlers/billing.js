/**
 * Billing (P10).
 *
 * The rule this module enforces is narrow and absolute: **money changes only when the provider says
 * so, through a signature-verified event, exactly once.** There is no endpoint a browser can call to
 * add credits, mark an invoice paid or upgrade a plan for free — checkout creates a hosted session,
 * and everything after that arrives as a webhook.
 *
 * Provider selection (sandbox or live) happens in `createBillingProvider`; live mode is refused at
 * config load unless the authorised owner has recorded approval (COM-001).
 */
import { createHash } from 'node:crypto';
import { z } from 'zod';
import { HttpError, notConfigured, notFound, unprocessable, forbidden } from '../http.js';
import { assertSellable } from '../billing/prices.js';
import { parse } from '../validation.js';
import { assertOnlyKeys } from '../validation.js';
import { createBillingProvider, verifySignature } from '../billing/provider.js';


// Response contracts (the kernel checks them on every response, so a handler cannot drift silently).
const checkoutResponse = z.object({
  id: z.string(),
  url: z.string(),
  provider: z.string(),
  livemode: z.boolean(),
  mode: z.string(),
  amount_cents: z.number(),
  currency: z.string(),
  sandbox: z.boolean(),
});

const catalogueResponse = z.object({
  plans: z.array(z.object({ code: z.string(), name: z.string(), monthly_minutes: z.union([z.number(), z.string()]), price_cents: z.number() }).loose()),
  packs: z.array(z.object({ code: z.string(), name: z.string(), minutes: z.union([z.number(), z.string()]), price_cents: z.number() }).loose()),
});

const subscriptionResponse = z.union([
  z.object({ subscription: z.record(z.string(), z.unknown()).nullable(), allowance_minutes: z.union([z.number(), z.string()]), consumed_minutes: z.union([z.number(), z.string()]), balance_minutes: z.union([z.number(), z.string()]) }),
  z.object({ change: z.record(z.string(), z.unknown()), status: z.literal('pending_provider'), message: z.string() }),
]);

const invoicesResponse = z.object({ invoices: z.array(z.record(z.string(), z.unknown())) });

const webhookResponse = z.object({ received: z.literal(true), duplicate: z.boolean() }).loose();

const sandboxResponse = z.record(z.string(), z.unknown());

const checkoutRequestSchema = z.object({
  workspace_id: z.string().uuid(),
  kind: z.enum(['plan', 'pack']),
  code: z.string().min(1).max(64),
  billing_cycle: z.enum(['monthly', 'yearly']).default('monthly'),
});
const CLIENT_KEYS = ['workspace_id', 'kind', 'code', 'billing_cycle'];

const subscriptionRequestSchema = z.object({
  workspace_id: z.string().uuid(),
  action: z.enum(['upgrade', 'downgrade', 'cancel', 'resume']),
  plan_code: z.string().min(1).max(64).optional(),
  note: z.string().max(500).optional(),
});

function store(ctx) {
  if (!ctx.deps?.store?.billing) throw notConfigured('Billing');
  return ctx.deps.store;
}

function providerFor(ctx) {
  if (ctx.deps.billingProvider !== undefined) return ctx.deps.billingProvider;
  return createBillingProvider(ctx.config, ctx.log);
}

function requireProvider(ctx) {
  const provider = providerFor(ctx);
  if (!provider) throw notConfigured('Payments');
  return provider;
}

/** Owners and admins may spend the workspace's money; editors and viewers may not. */
async function requireBillingRole(ctx, workspaceId) {
  const membership = await ctx.deps.store.getMembership(ctx.user?.id, workspaceId);
  if (!membership || !['owner', 'admin'].includes(membership.role)) {
    throw forbidden('Only workspace owners and admins can manage billing');
  }
  return membership;
}

// ------------------------------------------------------------------ checkout

export const checkoutRoute = {
  response: checkoutResponse,
  methods: ['POST'],
  async run(ctx) {
    const data = store(ctx);
    const provider = requireProvider(ctx);
    assertOnlyKeys(ctx.body, CLIENT_KEYS);
    const request = parse(checkoutRequestSchema, ctx.body);
    await requireBillingRole(ctx, request.workspace_id);

    const catalogue = await data.billing.catalogue();
    const item =
      request.kind === 'plan'
        ? catalogue.plans.find((plan) => plan.code === request.code)
        : catalogue.packs.find((pack) => pack.code === request.code);
    if (!item) throw notFound(`${request.kind === 'plan' ? 'Plan' : 'Credit pack'} ${request.code} does not exist`);

    // Last gate before money moves: in live mode a placeholder id is refused here, with the variable name,
    // instead of failing inside the provider with an opaque error the operator has to decode.
    assertSellable({ kind: request.kind, item, billingMode: ctx.config.billingMode });

    const amountCents = Number(item.price_cents);
    if (amountCents < 0) throw unprocessable('That item has no price configured');
    const priceId = item.provider_price_id;
    if (amountCents === 0) {
      throw unprocessable('The free plan does not need a checkout session');
    }

    const session = await provider.createCheckoutSession({
      workspaceId: request.workspace_id,
      kind: request.kind,
      code: request.code,
      priceId: priceId ?? item.provider_price_id,
      amountCents,
      currency: item.currency ?? 'usd',
      billingCycle: request.billing_cycle,
      email: ctx.ownerEmail,
      returnUrl: `${(ctx.config.allowedOrigins ?? [])[0] ?? ''}/settings`,
    });

    await data.billing.createCheckoutSession({
      workspaceId: request.workspace_id,
      provider: provider.name,
      mode: session.mode,
      kind: request.kind,
      code: request.code,
      billingCycle: request.billing_cycle,
      amountCents,
      currency: session.currency,
      sessionId: session.id,
      url: session.url,
      createdBy: ctx.user?.id ?? null,
      expiresAt: new Date(Date.now() + 30 * 60 * 1000).toISOString(),
    });

    return {
      status: 201,
      body: {
        id: session.id,
        url: session.url,
        provider: provider.name,
        livemode: provider.livemode,
        mode: session.mode,
        amount_cents: amountCents,
        currency: session.currency,
        sandbox: provider.name === 'stripe_sandbox',
      },
    };
  },
};

// ------------------------------------------------------------------ catalogue, subscription, invoices

export const catalogueRoute = {
  response: catalogueResponse,
  methods: ['GET'],
  // The price list is public: it holds no workspace data and the marketing site renders it too.
  auth: false,
  async run(ctx) {
    const data = store(ctx);
    return { body: await data.billing.catalogue() };
  },
};

export const subscriptionRoute = {
  response: subscriptionResponse,
  methods: ['GET', 'POST'],
  async run(ctx) {
    const data = store(ctx);
    if (ctx.req.method === 'GET') {
      const workspaceId = ctx.query.workspace_id;
      if (!workspaceId) throw unprocessable('workspace_id is required');
      const membership = await ctx.deps.store.getMembership(ctx.user?.id, workspaceId);
      if (!membership) throw forbidden('You are not a member of that workspace');
      const subscription = await data.billing.getSubscription(workspaceId);
      return {
        body: {
          subscription: subscription ?? null,
          allowance_minutes: subscription?.allowance_minutes ?? 0,
          consumed_minutes: subscription?.consumed_minutes ?? 0,
          balance_minutes: subscription?.balance_minutes ?? 0,
        },
      };
    }

    const request = parse(subscriptionRequestSchema, ctx.body);
    await requireBillingRole(ctx, request.workspace_id);
    const provider = requireProvider(ctx);
    const current = await data.billing.getSubscription(request.workspace_id);
    if (!current) throw notFound('This workspace has no subscription to change');

    const catalogue = await data.billing.catalogue();
    const target = request.plan_code ? catalogue.plans.find((plan) => plan.code === request.plan_code) : null;
    if (request.action !== 'cancel' && request.action !== 'resume' && !target) {
      throw unprocessable('plan_code is required for an upgrade or a downgrade');
    }

    const order = ['free', 'creator', 'professional', 'business'];
    const fromRank = order.indexOf(current.plan_code);
    const toRank = target ? order.indexOf(target.code) : fromRank;
    if (request.action === 'upgrade' && toRank <= fromRank) throw unprocessable('That plan is not an upgrade');
    if (request.action === 'downgrade' && toRank >= fromRank) throw unprocessable('That plan is not a downgrade');

    if (target) {
      await provider.changeSubscription({
        subscriptionId: current.provider_subscription_id,
        priceId: target.provider_price_id ?? null,
        prorate: request.action === 'upgrade',
      });
    }
    if (request.action === 'cancel') {
      await provider.cancelSubscription({ subscriptionId: current.provider_subscription_id, atPeriodEnd: true });
    }

    // The provider is the source of truth for status; this writes the intent and the audit trail, and
    // the resulting `customer.subscription.updated` webhook applies it. Until then the response says
    // `pending_provider` rather than pretending the change already happened.
    const change = await data.billing.recordSubscriptionChange({
      workspaceId: request.workspace_id,
      fromPlan: current.plan_code,
      toPlan: target?.code ?? current.plan_code,
      action: request.action,
      actor: ctx.user?.id ?? null,
      note: request.note ?? null,
    });

    return {
      status: 202,
      body: {
        change,
        status: 'pending_provider',
        message:
          provider.name === 'stripe_sandbox'
            ? 'Sandbox: the change is recorded and will be applied when the provider sends the subscription event.'
            : 'The provider will apply the change and send the subscription event.',
      },
    };
  },
};

export const invoicesRoute = {
  response: invoicesResponse,
  methods: ['GET'],
  async run(ctx) {
    const data = store(ctx);
    const workspaceId = ctx.query.workspace_id;
    if (!workspaceId) throw unprocessable('workspace_id is required');
    const membership = await ctx.deps.store.getMembership(ctx.user?.id, workspaceId);
    if (!membership) throw forbidden('You are not a member of that workspace');
    return { body: { invoices: await data.billing.listInvoices(workspaceId) } };
  },
};

// ------------------------------------------------------------------ webhook

function customerWorkspace(event) {
  const object = event?.data?.object ?? {};
  return object?.metadata?.workspace_id ?? object?.subscription_details?.metadata?.workspace_id ?? null;
}

/**
 * Apply one verified event.
 *
 * Every branch is written so it can run twice without changing the outcome: inserts use
 * `on conflict do nothing`, grants are keyed by the invoice id, and the subscription upsert sets
 * absolute values rather than incrementing anything.
 */
async function applyEvent(ctx, provider, event) {
  const data = store(ctx);
  const object = event?.data?.object ?? {};
  const type = event.type;

  if (type === 'checkout.session.completed') {
    const session = await data.billing.checkoutSessionByProviderId(provider.name, object.id);
    if (!session) return { applied: false, reason: 'unknown_checkout_session' };
    await data.billing.completeCheckoutSession(provider.name, object.id);
    if (object.customer) {
      await data.billing.ensureCustomer({
        workspaceId: session.workspace_id,
        provider: provider.name,
        customerId: String(object.customer),
        email: object.customer_email ?? null,
      });
    }
    return { applied: true, action: 'checkout_completed', workspace_id: session.workspace_id };
  }

  if (type === 'invoice.paid') {
    const workspaceId = customerWorkspace(event) ?? (await data.billing.workspaceForCustomer(provider.name, String(object.customer)))?.workspace_id;
    if (!workspaceId) return { applied: false, reason: 'unknown_workspace' };
    const invoice = await data.billing.upsertInvoice({
      workspaceId,
      provider: provider.name,
      invoiceId: String(object.id),
      status: 'paid',
      amountDueCents: Number(object.amount_due ?? 0),
      amountPaidCents: Number(object.amount_paid ?? 0),
      currency: object.currency ?? 'usd',
      periodStart: object.period_start ? new Date(object.period_start * 1000).toISOString() : null,
      periodEnd: object.period_end ? new Date(object.period_end * 1000).toISOString() : null,
      hostedUrl: object.hosted_invoice_url ?? null,
      paidAt: new Date((object.status_transitions?.paid_at ?? Math.floor(Date.now() / 1000)) * 1000).toISOString(),
    });

    // What did they buy? The invoice lines name the price; the catalogue maps price → plan or pack.
    const lines = Array.isArray(object.lines?.data) ? object.lines.data : [];
    const priceId = lines[0]?.price?.id ?? object?.lines?.data?.[0]?.price?.id ?? null;
    const catalogue = await data.billing.catalogue();
    const plan = priceId ? catalogue.plans.find((row) => row.provider_price_id === priceId) : null;
    const pack = priceId ? catalogue.packs.find((row) => row.provider_price_id === priceId) : null;

    let grant = { granted: false };
    if (plan) {
      grant = await data.billing.grantMinutes({
        workspaceId,
        minutes: Number(plan.monthly_minutes),
        reason: 'subscription_grant',
        referenceType: 'invoice',
        referenceId: String(object.id),
        note: `${plan.code} allowance for the period beginning ${invoice?.period_start ?? 'now'}`,
      });
      await data.billing.upsertSubscription({
        workspaceId,
        provider: provider.name,
        planCode: plan.code,
        status: 'active',
        customerId: String(object.customer),
        subscriptionId: typeof object.subscription === 'string' ? object.subscription : null,
        periodStart: invoice?.period_start ?? null,
        periodEnd: invoice?.period_end ?? null,
      });
    } else if (pack) {
      grant = await data.billing.grantMinutes({
        workspaceId,
        minutes: Number(pack.minutes),
        reason: 'pack_purchase',
        referenceType: 'invoice',
        referenceId: String(object.id),
        note: `credit pack ${pack.code}`,
      });
    } else {
      return { applied: false, reason: 'unknown_price', invoice: invoice?.id ?? null };
    }
    return { applied: true, action: plan ? 'plan_granted' : 'pack_granted', grant, workspace_id: workspaceId };
  }

  if (type === 'invoice.payment_failed') {
    const workspaceId = customerWorkspace(event) ?? (await data.billing.workspaceForCustomer(provider.name, String(object.customer)))?.workspace_id;
    if (!workspaceId) return { applied: false, reason: 'unknown_workspace' };
    await data.billing.upsertInvoice({
      workspaceId,
      provider: provider.name,
      invoiceId: String(object.id),
      status: 'void',
      amountDueCents: Number(object.amount_due ?? 0),
      amountPaidCents: 0,
      currency: object.currency ?? 'usd',
    });
    // Past due, not cancelled: the customer keeps read access and the allowance already granted.
    await data.billing.upsertSubscription({
      workspaceId,
      provider: provider.name,
      planCode: null,
      status: 'past_due',
      customerId: String(object.customer),
      subscriptionId: typeof object.subscription === 'string' ? object.subscription : null,
    });
    return { applied: true, action: 'payment_failed', workspace_id: workspaceId };
  }

  if (type === 'charge.refunded') {
    const workspaceId = (await data.billing.workspaceForCustomer(provider.name, String(object.customer)))?.workspace_id;
    if (!workspaceId) return { applied: false, reason: 'unknown_workspace' };
    const invoiceId = typeof object.invoice === 'string' ? object.invoice : object.invoice?.id;
    if (!invoiceId) return { applied: false, reason: 'missing_invoice' };
    const invoice = await data.billing.upsertInvoice({
      workspaceId,
      provider: provider.name,
      invoiceId,
      status: 'refunded',
      amountPaidCents: Number(object.amount ?? 0),
      amountRefundedCents: Number(object.amount_refunded ?? object.amount ?? 0),
      currency: object.currency ?? 'usd',
    });
    return { applied: true, action: 'refunded', invoice: invoice?.id ?? null, workspace_id: workspaceId };
  }

  if (type === 'customer.subscription.updated' || type === 'customer.subscription.deleted') {
    const workspaceId = customerWorkspace(event) ?? (await data.billing.workspaceForCustomer(provider.name, String(object.customer)))?.workspace_id;
    if (!workspaceId) return { applied: false, reason: 'unknown_workspace' };
    const catalogue = await data.billing.catalogue();
    const priceId = object.items?.data?.[0]?.price?.id ?? null;
    const plan = priceId ? catalogue.plans.find((row) => row.provider_price_id === priceId) : null;
    const status = type === 'customer.subscription.deleted'
      ? 'canceled'
      : String(object.status ?? 'active').replace('canceled', 'canceled');
    const updated = await data.billing.upsertSubscription({
      workspaceId,
      provider: provider.name,
      planCode: plan?.code ?? null,
      status: ['active', 'trialing', 'past_due', 'canceled', 'inactive'].includes(status) ? status : 'active',
      customerId: String(object.customer),
      subscriptionId: String(object.id),
      periodStart: object.current_period_start ? new Date(object.current_period_start * 1000).toISOString() : null,
      periodEnd: object.current_period_end ? new Date(object.current_period_end * 1000).toISOString() : null,
      cancelAtPeriodEnd: Boolean(object.cancel_at_period_end),
      billingCycle: object.items?.data?.[0]?.price?.recurring?.interval === 'year' ? 'yearly' : 'monthly',
    });
    // Cancellation does not claw back minutes already granted; it stops the next grant.
    return { applied: true, action: status === 'canceled' ? 'subscription_canceled' : 'subscription_updated', plan: updated?.plan_code ?? null, workspace_id: workspaceId };
  }

  return { applied: false, reason: `unhandled_event_type:${type}` };
}

export const webhookRoute = {
  response: webhookResponse,
  methods: ['POST'],
  auth: false,
  rawBody: true,
  async run(ctx) {
    const provider = requireProvider(ctx);
    const secret = provider.webhookSecret ?? ctx.config.sandboxWebhookSecret ?? 'sandbox-webhook-secret';
    const header = ctx.req.headers['stripe-signature'] ?? ctx.req.headers['x-signature'];
    const payload = ctx.rawBody ?? '';

    const verdict = verifySignature({ secret, header, payload });
    if (!verdict.ok) {
      // A forged or stale event is refused before anything is written. The 400 body names the reason
      // so an operator can tell a misconfigured secret from an attack.
      throw new HttpError(400, 'SIGNATURE_INVALID', `Webhook signature rejected: ${verdict.reason}`);
    }

    let event;
    try {
      event = JSON.parse(payload);
    } catch {
      throw new HttpError(400, 'INVALID_EVENT', 'Webhook body is not JSON');
    }
    if (!event?.id || !event?.type) throw new HttpError(400, 'INVALID_EVENT', 'Webhook body has no id/type');

    // Sandbox events must never move a live subscription, and live events must never be replayed in
    // sandbox mode: the mode is part of the identity of the event.
    if (provider.livemode === false && event.livemode === true) {
      throw new HttpError(400, 'LIVEMODE_MISMATCH', 'A live event was sent to a sandbox deployment; nothing was applied');
    }

    const data = store(ctx);
    const payloadHash = createHash('sha256').update(payload).digest('hex');
    const recorded = await data.billing.recordEvent({
      provider: provider.name,
      event,
      payload: event,
      payloadHash,
      signatureAge: verdict.age,
    });
    if (recorded.duplicate) {
      // Idempotency: the provider replayed an event we have already stored.
      return { status: 200, body: { received: true, duplicate: true, applied: false } };
    }

    try {
      const outcome = await applyEvent(ctx, provider, event);
      if (outcome.applied || outcome.reason?.startsWith('unhandled_event_type')) {
        await data.billing.markEventHandled({ provider: provider.name, id: event.id });
      } else {
        await data.billing.markEventHandled({ provider: provider.name, id: event.id, error: outcome.reason });
      }
      return { status: 200, body: { received: true, duplicate: false, ...outcome } };
    } catch (error) {
      await data.billing.markEventHandled({
        provider: provider.name,
        id: event.id,
        error: error instanceof Error ? error.message : 'handler failed',
      });
      // Return 500 so the provider retries; the row records the failure for reconciliation.
      throw new HttpError(500, 'WEBHOOK_HANDLER_FAILED', 'The event was stored but could not be applied; the provider will retry');
    }
  },
};

/**
 * Sandbox delivery tool.
 *
 * Exists so the lifecycle can be exercised without a provider account: it builds an event, signs it
 * with the sandbox secret and applies it through the *same* handler. It refuses to run in live mode,
 * which is what keeps it from being a way to print credits in production.
 */
export const sandboxEventRoute = {
  response: sandboxResponse,
  methods: ['POST'],
  async run(ctx) {
    const provider = requireProvider(ctx);
    if (provider.name !== 'stripe_sandbox') {
      throw forbidden('Sandbox events are only available when BILLING_MODE=sandbox');
    }
    if (!ctx.config.adminEmails?.includes(String(ctx.ownerEmail ?? '').toLowerCase())) {
      throw forbidden('Sandbox delivery is limited to the configured platform administrators');
    }
    const type = String(ctx.body?.type ?? '');
    if (!type) throw unprocessable('type is required');
    const object = ctx.body?.object ?? {};
    const signed = provider.event({ type, object, id: ctx.body?.id });
    const verdict = verifySignature({ secret: provider.webhookSecret ?? ctx.config.sandboxWebhookSecret, header: signed.header, payload: signed.payload });
    if (!verdict.ok) throw new HttpError(500, 'SANDBOX_SIGNING_FAILED', 'the sandbox could not sign its own event');

    // Apply in-process with the same function the HTTP route uses.
    const data = store(ctx);
    const payloadHash = createHash('sha256').update(signed.payload).digest('hex');
    const recorded = await data.billing.recordEvent({
      provider: provider.name,
      event: signed.event,
      payload: signed.event,
      payloadHash,
      signatureAge: verdict.age,
    });
    if (recorded.duplicate) return { status: 200, body: { duplicate: true, applied: false, event: signed.event.id } };
    const outcome = await applyEvent(ctx, provider, signed.event);
    await data.billing.markEventHandled({ provider: provider.name, id: signed.event.id, error: outcome.applied ? null : outcome.reason ?? null });
    return { status: 200, body: { duplicate: false, signature: signed.header, ...outcome, event: signed.event.id } };
  },
};
