/**
 * Entitlements (P10).
 *
 * A plan is a ceiling, and the ceiling is enforced on the server: the browser cannot raise it, and a
 * request that exceeds it is refused with a code the UI can explain. The values come from `plans`,
 * joined through the workspace's subscription, so changing a plan in the database changes behaviour
 * without a deploy.
 */
import { HttpError, paymentRequired } from './http.js';

export const PLAN_ORDER = ['free', 'creator', 'professional', 'business'];

/** The limits in force for a workspace, with the free tier as the floor. */
export async function entitlementsFor(store, workspaceId) {
  const subscription = await store.billing.getSubscription(workspaceId);
  const row = subscription ?? null;
  return {
    plan_code: row?.plan_code ?? 'free',
    plan_name: row?.plan_name ?? 'Free',
    monthly_minutes: Number(row?.monthly_minutes ?? 30),
    max_concurrent_jobs: Number(row?.max_concurrent_jobs ?? 1),
    gpu_rendering: Boolean(row?.gpu_rendering ?? false),
    allowance_minutes: Number(row?.allowance_minutes ?? 0),
    consumed_minutes: Number(row?.consumed_minutes ?? 0),
    balance_minutes: Number(row?.balance_minutes ?? 0),
    status: row?.status ?? 'inactive',
  };
}

/** 402 so the UI can offer an upgrade instead of a generic error. */
export function quotaExceeded(message, details) {
  return new HttpError(402, 'QUOTA_EXCEEDED', message, details);
}

export async function assertUploadWithinPlan(store, workspaceId, bytes) {
  const plan = await entitlementsFor(store, workspaceId);
  const limits = await store.billing.catalogue();
  const row = limits.plans.find((candidate) => candidate.code === plan.plan_code) ?? limits.plans[0];
  const maxBytes = Number(row?.max_upload_bytes ?? 536870912);
  if (Number(bytes) > maxBytes) {
    throw quotaExceeded(
      `Your ${plan.plan_name} plan accepts uploads up to ${Math.round(maxBytes / (1024 * 1024))} MB. Upgrade to upload this file.`,
      { max_upload_bytes: maxBytes, requested_bytes: Number(bytes), plan: plan.plan_code },
    );
  }
  return maxBytes;
}

/** Minutes available for a new job: allowance left plus purchased balance, minus reservations. */
export async function availableMinutes(store, workspaceId) {
  const plan = await entitlementsFor(store, workspaceId);
  const reserved = await store.billing.reservedMinutes?.(workspaceId);
  const reservedMinutes = Number(reserved ?? 0);
  const allowanceLeft = Math.max(plan.allowance_minutes - plan.consumed_minutes, 0);
  return Math.max(0, allowanceLeft + plan.balance_minutes - reservedMinutes);
}

export async function assertCanStartJob(store, workspaceId, { running, minutes }) {
  const plan = await entitlementsFor(store, workspaceId);
  if (running >= plan.max_concurrent_jobs) {
    throw quotaExceeded(
      `Your ${plan.plan_name} plan allows ${plan.max_concurrent_jobs} job(s) at a time. This job was not charged.`,
      { max_concurrent_jobs: plan.max_concurrent_jobs, running },
    );
  }
  if (plan.status === 'canceled' && plan.plan_code !== 'free') {
    throw paymentRequired('Your subscription has ended; reactivate it to start new jobs');
  }
  return plan;
}
