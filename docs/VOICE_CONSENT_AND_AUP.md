# Voice consent and acceptable use policy

The service turns text into speech in a **licensed stock voice**. This policy covers what that means for the
person dubbing, what the product enforces in code, and what it refuses to do.

## 1. What the product does with voices

| Capability | Status | Enforcement |
|---|---|---|
| Choose a licensed stock voice for a project | supported | the voice must exist in the catalogue and be enabled for the target language |
| Per-project consent attestation ("I have the right to dub this content") | required for upload | `projects.consent_attested`; the upload fails without it |
| Pronunciation overrides, per-project glossary | supported | stored per workspace, versioned |
| Cloned voice (`voices.kind = 'cloned'`) | **engine + schema support, operator-only** | a render is refused unless a verified, unrevoked, unexpired consent record covers the language, project and purpose (`worker/dubverse_worker/tts/consent.py`); the row must carry a non-empty `disclosure` |
| Impersonating anyone other than the consenting person | **refused** | `assert_impersonation_allowed()` compares the requested speaker with the record's owner |
| Self-service "upload a sample and clone it" in the UI | **not available** | no endpoint takes a speaker sample from a customer; cloning is an operator action with a signed consent record |
| Imitation of a named real person without consent | **refused** | same check; the catalogue contains no such voice |

So the accurate statement is: **the product can use a cloned voice, and it cannot do so without a consent
record that a human created on purpose.** There is no customer-facing cloning flow in this release. The
landing page and `docs/USER_GUIDE.md` say exactly that, and `tests/qa/marketing-claims.test.ts` fails if the
copy drifts back to a stronger claim.

## 2. Acceptable use

You may dub content you have the rights to, including your own videos, content you have licensed, and content
whose licence permits derivative works (check the licence: "viewable" is not "dubbable").

You may **not**:

1. dub a real person's voice to make them appear to say something they did not say;
2. create audio of a public figure for political, financial or reputational purposes;
3. dub third-party broadcasts, films, songs or audiobooks without a licence;
4. produce harassment, fraud, or content that impersonates a person or organisation;
5. use the output to deceive someone about whether a human or a machine spoke.

## 3. What the operator must do

* Keep the stock-voice licences on file and respect their terms (some forbid use in certain content
  categories). `docs/DEPENDENCY_LICENSES.md` lists the models and their licences.
* Display the AI-generated nature of the audio where the output is published. Rendered video carries a
  synthetic-media disclosure in the container metadata (`comment`/`description`, written by
  `render/commands.py`); it is a tag, not a watermark — a tool that re-encodes and drops tags removes it, so
  the disclosure requirement sits on the publisher, not only on the file.
* Act on a credible complaint about impersonation: suspend the account, preserve the audit trail, and preserve
  the affected media for the complainant's or law enforcement's use.
* Not enable a hosted provider whose terms allow training on customer content without disclosure.

## 4. Consent record

For a project, the record is:

```json
{
  "consent_attested": true,
  "attested_by": "<profile id>",
  "attested_at": "<timestamp>",
  "voice_id": "<catalogue id>",
  "voice_licence": "<licence identifier>"
}
```

For a cloned voice there is a second, stronger record in `voice_consents`: who consented, their name, the
verification method (written / recorded), the languages, projects and purposes it covers, an expiry of at
most 730 days, and a revocation timestamp. The worker refuses the render if any of those checks fails.

This is an attestation by the uploader, not a verification of rights. The product cannot verify that you own a
video; it can only record that you said so, and make the record attributable.

## 5. Enforcement

| Situation | Action |
|---|---|
| Upload without attestation | rejected before any compute |
| Reported impersonation | account suspended pending review; media preserved |
| Repeat breach | termination; data retained as required by law |
| Request from law enforcement | handled per the operator's legal process; the audit log is the record |

## 6. Reporting

Report a suspected impersonation or misuse to [ABUSE EMAIL] with the project link or the exported file. We
aim to acknowledge within two business days.
