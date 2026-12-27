# Pricing model and cost assumptions

Two questions, answered separately because they are different kinds of claim:

1. **What does a dubbed minute cost us?** — measured where possible, assumed where not, with the assumption
   written down.
2. **What do we charge for it?** — a decision, with the margin implied by (1).

Everything below is reproducible from the repository except the infrastructure prices, which are marked
**assumption** and are the first thing to replace with a real invoice.

## 1. Measured unit costs (local engines)

From `docs/PHASE_11_QA_REPORT.md`, commit `b59e360`, 2 vCPU sandbox:

| Quantity | Value | Source |
|---|---|---|
| Real-time factor, 30 s clip | 1.062 – 1.317 | three runs × four conditions |
| Real-time factor, 120 s clip | 0.864 – 1.396 | extended runs |
| Real-time factor, 300 s clip | **1.291** | extended run |
| Peak RSS, 300 s render | **1 744 MB** | extended run |
| Provider fees, local engines | **$0.000 / minute** | no metered provider in the run |
| Delivered artefact size | 4 034 566 B for a 30 s dub (video + audio) | `docs/phase11/artifacts/` |

So one dubbed minute consumes **1.1–1.4 minutes of worker wall time** on the reference machine, and produces
roughly **8–10 MB** of stored media (source + dubbed output + subtitle file).

## 2. Assumed infrastructure prices

These are list prices for commodity cloud capacity at the time of writing. They are **assumptions**, not
invoices; a deployment should replace them with its own bill before quoting a margin to anyone.

| Item | Assumption | Basis |
|---|---|---|
| Worker compute | $0.09 / hour for 2 vCPU + 4 GB | small general-purpose instance |
| Database | $25 / month (2 GB, daily backups) | managed Postgres starter |
| Object storage | $0.021 / GB / month | standard tier |
| Egress to viewer | $0.09 / GB | downloads of rendered video |
| GPU worker (optional) | $0.70 / hour | one entry datacentre GPU |

## 3. Derived cost per dubbed minute

| Component | Calculation | Cost / dubbed minute |
|---|---|---|
| Worker compute | 1.29 min × ($0.09 / 60) | **$0.0019** |
| Storage (first month) | 10 MB × $0.021 / 1024 | $0.00021 |
| Egress (one full download) | ~4 MB × $0.09 / 1024 | $0.00035 |
| **Direct cost, local engines** | | **≈ $0.0025 / minute** |
| Hosted TTS instead of local | provider bills per character; a 1 000-character minute is the unit | **not verified — see §5** |
| GPU render (optional) | 1.29 min × ($0.70 / 60) | $0.015 / minute |

The Phase 11 acceptance threshold was **≤ $0.05 per dubbed minute** and the measured figure was **$0.000**
(no metered provider). The local-engine cost above is compute, not fees; both are far under the threshold.

## 4. Prices and the margin they imply

Catalogue from migration `0013`, enforced by `server/entitlements.js`:

| Plan | Price | Minutes | $/minute | Gross margin at $0.0025/min |
|---|---|---|---|---|
| Free | $0 | 30 | $0 | −$0.075/month (a deliberate acquisition cost) |
| Creator | $19/mo | 300 | $0.0633 | **≈ 96%** |
| Professional | $49/mo | 1 200 | $0.0408 | **≈ 94%** |
| Business | $149/mo | 4 000 | $0.0373 | **≈ 93%** |
| Pack 60 | $29 | 60 | $0.4833 | ≈ 99% |
| Pack 200 | $79 | 200 | $0.3950 | ≈ 99% |

Margin = (price − minutes × $0.0025) / price, excluding fixed costs (database, idle workers, support,
payment fees). Payment processing at ~3% is *not* in these numbers; it moves every row by three points.

Packs are intentionally expensive per minute: they exist for the customer who runs out mid-project, and
pricing them at parity with a subscription would remove the reason to subscribe.

## 5. What is not verified

| Claim | Status | What would verify it |
|---|---|---|
| Hosted-provider cost per minute | **unverified** — no hosted account was used | one month of real usage against the provider's invoice |
| GPU cost per minute | **assumption** — no GPU host was available | a timed render on a rented GPU |
| Egress volume per customer | **assumption** — one download per render | CDN logs |
| Payment fees | **assumption** — ~3% | the first statement |
| Storage growth over a year | **assumption** — retention removes most of it | 90 days of `dubverse_storage_bytes` |

The product must not present §3's numbers as "verified unit economics" until the first two rows are closed.
The pricing page itself only shows catalogue prices, which *are* verified against the database the API uses
(`tests/billing-*.test.ts` assert the UI reads the catalogue, not a hard-coded table).

## 6. Cost controls in the product

| Control | Where | Behaviour |
|---|---|---|
| `MONTHLY_SPEND_CAP_USD` | API config | a job that would cross the cap is refused before it starts; `0` means no cap and the console says so |
| `usage_events.cost_usd` | database | every metered call is recorded with its provider and cost |
| Cost monitor | `/api/admin/usage`, `/admin/health` | 24-hour spend by kind and provider |
| `ProviderSpendSurge` alert | `deploy/alerts/dubverse.rules.yml` | > $5 in an hour pages someone |
| TTS cache | worker | identical text + voice + settings reuses a take, so a re-render does not re-bill |
| Per-plan concurrency | entitlements | a plan cannot fan out past its concurrency and multiply spend |

## 7. Changing a price

Prices live in a migration, not in the UI. Change `db/migrations/0013_billing_commerce.sql`'s successor, run
it, and the catalogue endpoint serves the new value; `tests/billing-sandbox.test.ts` asserts the UI renders
the catalogue it is given. A price that exists only in a React component is a price the billing system will
disagree with.
