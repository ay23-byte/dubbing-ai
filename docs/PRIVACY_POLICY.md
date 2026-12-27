# Privacy policy (draft)

> **Draft, not legal advice.** This document is written to be reviewed by a lawyer and adapted to the
> operator's jurisdiction, entity and sub-processors. It describes what the software actually does — that is
> the part engineering can vouch for. Placeholders are marked `[OPERATOR]`.

**Status:** draft for review · **Last updated:** [DATE] · **Applies to:** the DubVerse deployment operated by
[OPERATOR] at [DOMAIN].

## 1. Who we are

[OPERATOR] ("we") operates DubVerse ("the service"), a dubbing tool that turns English video into a video with
a translated voice track. Contact: [PRIVACY EMAIL]. Postal address: [ADDRESS].

## 2. What we process

| Data | Why | Legal basis (GDPR) | Kept |
|---|---|---|---|
| Account: e-mail, display name, locale, avatar URL | to identify you and personalise the product | contract | until deletion |
| Content: your uploaded media, transcripts, translations, rendered media | to provide the dubbing service | contract | until you delete it |
| Voice selection and consent attestation | to prove a voice was used with permission | legal obligation / contract | with the project |
| Usage metering: minutes consumed, characters synthesised, job durations | to bill correctly and to enforce plan limits | contract | 7 years (financial) |
| Payment records: invoices, credit ledger, provider event ids | accounting, refunds, dispute handling | legal obligation | 7 years |
| Security logs: request ids, IP address, user agent, audit trail | to protect the service and its users | legitimate interest | 30 days (logs), 12 months (audit) |
| Support correspondence | to answer you | legitimate interest | 24 months |

We do **not** process: special-category data (health, biometrics, political opinions), data about children
(the service is not directed at under-16s), or advertising identifiers.

## 3. Voice and likeness

The service uses **licensed stock voices**. It does not clone a user's voice, and it does not generate a
voice that imitates a real identifiable person. If a future version adds voice cloning, it will require an
explicit, recorded consent from the speaker, and this policy will change before that feature ships. See
`docs/VOICE_CONSENT_AND_AUP.md`.

## 4. Sub-processors

| Sub-processor | Purpose | Location | Safeguard |
|---|---|---|---|
| [HOSTING PROVIDER] | application hosting | [REGION] | DPA |
| Supabase (or [DATABASE PROVIDER]) | database, authentication, object storage | [REGION] | DPA, SCCs where needed |
| Stripe | payments (when billing is live) | [REGION] | DPA |
| [AI PROVIDER, if configured] | speech recognition / translation / voice synthesis | [REGION] | DPA; only the audio or text of a job is sent |
| [LOG PROVIDER] | structured logs | [REGION] | DPA |

If the deployment uses **only local engines**, no content leaves the operator's infrastructure. Whether a
hosted provider is configured is a deployment decision, and the service reports it at
`/api/system/status` (`providers`).

## 5. Where data goes

Data is stored in [REGION]. If we transfer data outside the EEA/UK, we rely on adequacy decisions or Standard
Contractual Clauses, and we record the transfer in our processing register.

## 6. Your rights

Access, rectification, erasure, restriction, portability and objection. In the product:

* **access / portability** — `Settings → Account → Download my data` (or `GET /api/account/export`) produces one
  JSON document containing your profile, the workspaces you belong to, their projects, media listing, transcripts,
  subtitles, jobs, invoices, credit history and your own audit trail. Media files are listed with their storage
  keys and are downloadable individually with signed links; other members' names and e-mail addresses are not
  included, and the document's `manifest` states both facts. Exports are rate limited to three per hour and
  recorded in the audit log. If you need something this document does not carry, ask [PRIVACY EMAIL];
* **rectification** — `PATCH /api/account`, and editing in the transcript/translation views;
* **erasure** — `DELETE /api/account`, which removes content and pseudonymises what must be kept for
  accounting. See `docs/DATA_RETENTION.md` for exactly what survives and why.

You can complain to a supervisory authority ([AUTHORITY]). We would rather you contacted us first.

## 7. Security

Encryption in transit (TLS 1.2+ with HSTS), private object storage with short-lived signed URLs, per-workspace
tenant isolation enforced by row-level security **and** application checks, hashed credentials handled by the
authentication provider, least-privilege database roles, audit logging of privileged actions, and no secrets in
the browser bundle. Details: `docs/SECURITY.md`.

## 8. Retention

`docs/DATA_RETENTION.md` is the authoritative table. Short version: content lives until you delete it;
financial records live 7 years; logs 30 days; backups 35 days.

## 9. Cookies and tracking

The service sets a session cookie (or uses a bearer token) for authentication. It does **not** use advertising
cookies, third-party analytics or tracking pixels. The marketing page loads no external scripts.

## 10. Changes

We will post changes here and, for material changes, e-mail account holders. The date at the top is the date of
the last change; the git history of this file is the full change log.
