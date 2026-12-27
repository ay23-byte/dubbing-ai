# Phase 10 — billing, entitlements and usage metering

**Status: executed in sandbox mode. `npm run verify` green (311 tests / 22 files), worker 468 passed,
billing suites 97/97. No live payment is enabled and none can be enabled by this repository alone.**

Every number below is produced by `node scripts/phase10-evidence.mjs`, which writes
`docs/phase10/{schema.json,catalogue.json,tests.json,worker-tests.json,EVIDENCE.md}` from a real
migration run and a real test run. If a figure is not in those files, it is not in this report.

```bash
node scripts/db-migrate.mjs --target=pglite --allow-drift   # 13 migrations, schema_health below
node scripts/phase10-evidence.mjs                           # regenerates everything in docs/phase10/
npx vitest run tests/billing-sandbox.test.ts tests/billing-entitlements.test.ts
worker/.venv/bin/python -m pytest tests                     # the worker settles through the same SQL
node scripts/e2e-server.mjs                                 # harness, BILLING_MODE=sandbox
npx playwright test tests/e2e/billing.spec.ts               # browser tests (CI only in this sandbox)
```

## 1. What replaced what

| Old behaviour (defect) | Now |
| --- | --- |
| `POST /api/billing/checkout` returned a fake `url` and the UI declared success (D-05) | The provider creates the session. Sandbox returns `cs_sandbox_*` with `livemode: false` and the UI says "no card was taken"; live mode returns a hosted URL and nothing else (`server/billing/provider.js`) |
| A checkout dialog that collected a card number | `src/components/CheckoutModal.tsx` has no card input at all; it is a redirect plus a sandbox notice. `tests/e2e/billing.spec.ts` asserts the dialog contains no card field |
| Credits granted by any client-controlled path | Only `app.create_workspace` (signup grant) and the signature-verified webhook grant minutes; `credit_ledger` stays append-only, and RLS grants no insert/update/delete to `authenticated` |
| Prices and allowances duplicated in the UI | `plans` and `credit_packs` are the only source; `/api/billing/catalogue`, the pricing page, the settings panel and the server's entitlement checks all read them |
| Job start assumed the balance was fine | `POST /api/workspace/projects` checks the plan's concurrency ceiling and available minutes, then writes the hold with `app.reserve_credits` inside the same statement |

## 2. The money path

1. **Catalogue.** `plans` (free 30 min, creator 300/`$19`, professional 1200/`$49`, business 4000/`$149`)
   and `credit_packs` (`pack_60` `$29`, `pack_200` `$79`) each carry a `provider_price_id`. Measured
   values: `docs/phase10/catalogue.json`.
2. **Checkout.** `POST /api/billing/checkout` requires `editor` on the workspace, refuses the free plan,
   creates a provider session and stores it in `checkout_sessions` with `livemode = false` in sandbox.
   No card field exists in any request schema or in the SPA.
3. **Webhook.** `POST /api/billing/webhook` reads the **raw body** (`server/kernel.js` bypasses JSON
   parsing for this path), verifies `t=…,v1=…` HMAC-SHA256 with a 300 s tolerance, and records the event
   in `payment_events` keyed `(provider, id)`. A second delivery returns `{duplicate: true, applied: false}`.
4. **Grants.** `invoice.paid` grants the plan's minutes keyed by the invoice id; the unique index
   `credit_ledger_reference_once` (workspace, reason, reference) means a replayed invoice cannot credit twice.
5. **Reservation.** `app.reserve_credits(workspace, job, minutes)` takes an advisory lock on the
   workspace, sums reserve-minus-refund **in the same statement**, and refuses (SQLSTATE `check_violation`)
   rather than going negative. Both the API (project creation) and the Python worker use this function.
6. **Settlement.** `app.settle_credits` releases the hold and writes the measured `job_consumption`;
   `credit_ledger_job_once` makes the consumption row unique per job, and a settled job short-circuits, so a
   retried settlement cannot charge again.
7. **Release.** `app.release_credits` returns the hold for failed or cancelled jobs — no consumption row.
8. **Reconciliation.** `billing_reconciliation` joins paid invoices to granted minutes per workspace;
   `/api/admin/reconciliation` and `/api/admin/billing-report` expose it to `PLATFORM_ADMIN_EMAILS` only.

## 3. Acceptance criteria → evidence

| Criterion | Evidence |
| --- | --- |
| Successful sandbox payment | `tests/billing-sandbox.test.ts` "grants the plan's minutes when the provider confirms payment" — 201 checkout, `invoice.paid` → `plan_granted`, +1200 min, invoice `paid` |
| Failed payment | same file, "payment_failed": subscription `past_due`, invoice `void`, **no grant** |
| Cancelled payment | "subscription.deleted": `canceled`, no clawback of already-granted minutes |
| Duplicate event | "replayed event": second delivery `{duplicate: true, applied: false}`, balance unchanged |
| Forged webhook rejected | 4 tests: missing signature, wrong secret, tampered body, stale timestamp → 400 `SIGNATURE_INVALID`, `payment_events` count unchanged |
| Users cannot manipulate balances | ledger UPDATE/DELETE raise (`append-only`), `authenticated` insert rejected, no grant route exists (`/api/wallet`, `/api/credits/grant`, `/api/billing/grant` are read-only or absent) |
| Concurrent jobs cannot overspend | `app.reserve_credits` concurrency test admits exactly one of two jobs that together need more than the balance; the route-level test proves the second project is refused 402 with **no row created** |
| Provider-hosted checkout, no card data | checkout response has `id/url/provider/livemode/mode/amount_cents/currency/sandbox` only; browser test asserts no card input |

## 4. Plan configuration and lifecycle

* Four plans are rows, not code: changing `plans.monthly_minutes` changes the allowance on the next check.
* Upgrade: `POST /api/billing/subscription {action: 'upgrade', plan_code}` → `202 pending_provider` plus a
  `subscription_changes` row; the plan changes when the provider's webhook says so, not when the request returns.
* Downgrade and cancel are the same route (`202`, `pending_provider`). Cancellation sets
  `cancel_at_period_end` and never retro-charges.
* Quota enforcement: upload ceiling (`assertUploadWithinPlan`, 402), concurrency ceiling and available
  minutes at job creation (`assertCanStartJob` + `availableMinutes`, 402), and a cancelled subscription is
  refused new jobs with `402 PAYMENT_REQUIRED` unless it fell back to free.

## 5. Commercial safeguards

* **No live payments.** `BILLING_MODE` is `off | sandbox | live`; `live` additionally requires
  `BILLING_LIVE_OWNER_APPROVED=true`. Without both, the config loader refuses to start in live mode.
  `/api/system/status` reports `billingMode`, so a deployment can be checked without reading env vars.
* **No real charges in tests.** The sandbox provider is a local HMAC signer
  (`createSandboxProvider`) — it makes no network call. The tests sign payloads themselves and never touch
  a provider API key.
* **No card data stored.** There is no column for a PAN, no request field, and no UI input. The provider's
  hosted page is the only place a card is entered.
* **Provider verification not bypassed.** Sandbox does not emulate verification: live mode requires a real
  provider account whose owner has completed age/identity/business verification. This repository cannot and
  does not satisfy that step (BIL-008 stays `BLOCKED`).

### Tax

Handled by the provider, not here: prices are stored in minor units with a currency, and `invoices` records
`amount_due_cents`/`amount_paid_cents`/`amount_refunded_cents` as the provider reports them. Tax calculation,
registration and remittance (VAT/GST/sales tax) are **not implemented** and must be configured in the
provider account before live activation. Nothing in this application computes tax, and an invoice rendered
here is a copy of the provider's, not a tax document.

### Refunds

Refunds are provider-initiated. `invoice.payment_failed` and refund events update `invoices` and never remove
already-granted minutes (`customer.subscription.deleted` explicitly does not claw back). A refund that
should revoke minutes needs a policy decision and a new event handler — **not implemented**, and stated as
such so nobody assumes it happens.

### Compliance

* Chargeback/dispute flow: provider-hosted, out of scope for this application; `payment_events` keeps the
  signed payload for audit.
* PCI DSS scope: reduced to SAQ A by never touching card data; no card field exists anywhere in the code.
* Consumer-protection (auto-renewal disclosure): the pricing page states monthly/annual renewal and
  cancellation, and cancellation is a single request that never requires a support ticket.
* Data retention: `payment_events` and `credit_ledger` are append-only by trigger, so billing history cannot
  be silently rewritten.

## 6. What is not delivered

* **No live payment activation.** No provider account, price IDs or webhook secret for live mode exist here;
  `price_sandbox_*` ids are placeholders that only the sandbox provider accepts.
* **No real FFmpeg/ffprobe in the product image** (unchanged from earlier phases) — so a job cannot run to
  completion in the harness, which is why settlement is evidenced at the SQL/worker layer rather than
  through a finished dub.
* **No tax computation, no automatic refund-driven clawback** (see above).
* **No customer-facing invoice PDF** — `hosted_invoice_url` is stored and linked when the provider supplies one.
* **No visual lip-sync** (unchanged; audio timing only).
* Browser tests for billing run in CI (Playwright). This sandbox has no browser, so the local evidence is the
  API/SQL layer plus `node scripts/e2e-server.mjs` smoke requests.

## 7. Gates that failed before they passed

A gate that has never failed is not a gate. These were observed red during this phase:

* `subscriptions_provider_check` rejected `'stripe_sandbox'` → widened in `0013`.
* `credit_ledger` `ON CONFLICT` against a **partial** unique index raised `42P10` until the `where reason in (…)`
  predicate was repeated in the statement.
* `settle_credits` twice on one job hit `credit_ledger_job_once` → settlement now treats the net reservation as
  zero and short-circuits; re-settling returns `settled = false`.
* A forged, tampered, stale and unsigned webhook each returned 400 with `payment_events` unchanged — the
  signature gate was proven to reject, not merely to exist.
* `tests/db/schema.test.ts` failed 34 vs 41 tables; `tests/security/authz.test.ts` failed on the removed
  `501 CHECKOUT_NOT_IMPLEMENTED`; the foundation route-contract test failed until every Phase 10 route
  declared a `response` schema. All three are green now.
* The worker's reservation was a bare insert with no balance guard; switching it to
  `app.reserve_credits`/`settle_credits`/`release_credits` kept all 468 worker tests green, including the
  duplicate-request and concurrency scenarios against a real Postgres harness.
