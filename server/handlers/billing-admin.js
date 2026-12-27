/**
 * Administrative billing and usage reports (P10).
 *
 * Access is limited to the e-mails listed in `PLATFORM_ADMIN_EMAILS`. When that list is empty the
 * endpoints answer 403 — there is no implicit "first user is an admin" fallback, and no way for a
 * workspace owner to read another workspace's revenue.
 */
import { z } from 'zod';
import { forbidden, notConfigured, unprocessable } from '../http.js';

const reportResponse = z.record(z.string(), z.unknown());

function store(ctx) {
  if (!ctx.deps?.store?.billing) throw notConfigured('Billing reporting');
  return ctx.deps.store;
}

function requirePlatformAdmin(ctx) {
  const admins = ctx.config.adminEmails ?? [];
  const email = String(ctx.ownerEmail ?? '').toLowerCase();
  if (!email || !admins.includes(email)) throw forbidden('Billing reports are limited to platform administrators');
}

function windowFrom(ctx) {
  const from = ctx.query.from ? String(ctx.query.from) : null;
  const to = ctx.query.to ? String(ctx.query.to) : null;
  for (const value of [from, to]) {
    if (value && Number.isNaN(Date.parse(value))) throw unprocessable('from/to must be ISO timestamps');
  }
  return { from, to };
}

export const billingReportRoute = {
  response: reportResponse,
  methods: ['GET'],
  async run(ctx) {
    requirePlatformAdmin(ctx);
    const data = store(ctx);
    return { body: await data.billing.billingReport(windowFrom(ctx)) };
  },
};

export const reconciliationRoute = {
  response: reportResponse,
  methods: ['GET'],
  async run(ctx) {
    requirePlatformAdmin(ctx);
    const data = store(ctx);
    const workspaceId = ctx.query.workspace_id ? String(ctx.query.workspace_id) : null;
    return { body: await data.billing.reconciliation(workspaceId) };
  },
};

export const billingEventsRoute = {
  response: reportResponse,
  methods: ['GET'],
  async run(ctx) {
    requirePlatformAdmin(ctx);
    const data = store(ctx);
    return { body: { events: await data.billing.recentEvents(Number(ctx.query.limit ?? 50)) } };
  },
};
