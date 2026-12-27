# Support and feedback

## Channels

| Channel | Use for | Response target |
|---|---|---|
| [SUPPORT EMAIL] | anything about your account, a failed render, billing | 1 business day (paid plans), 2 (free) |
| In-app **Send feedback** (project view) | a bug with the current project attached automatically | 2 business days |
| GitHub issues (this repository) | reproducible defects, deployment problems | best effort |
| [STATUS PAGE] | planned maintenance and incidents | updated within 30 minutes of an incident being confirmed |

There is no phone support and no live chat in this release. Do not claim otherwise on the marketing pages.

## Reporting a bug: what to include

The five facts that turn a two-day investigation into a twenty-minute one:

1. the **job id** or project link (the job view shows it);
2. the **error code** shown by the product, verbatim;
3. what you expected and what happened;
4. whether it reproduces, and if it is intermittent roughly how often;
5. the browser and OS, or for API use the request time and the `X-Request-Id` response header.

Do **not** send: passwords, API keys, or the content of a video you do not want support to see. Support can
read job metadata without reading your media.

## What support can and cannot do

| Can | Cannot |
|---|---|
| redrive a dead-lettered job once the cause is fixed | make a failed quality gate pass |
| refund minutes for a failed render (idempotent, ledgered) | recover media deleted past the retention window |
| read job stage timings and error codes | listen to your audio without your explicit request |
| change your plan or apply an account credit | restore a deleted workspace from a backup without a formal request |

## Feedback that is actually useful

The product's quality is bounded by measurable things, so feedback that names one is worth ten that names a
feeling:

* "the name *X* is pronounced wrong in Hindi" → a glossary entry can fix it, and we can add it to the fixture;
* "the dub is 0.5 s ahead of the video at 03:12" → an alignment sample we can measure;
* "the translation of *this sentence* is wrong" → a translation pair for the evaluation set.

Feedback like "quality is bad" is recorded, but it cannot be reproduced and therefore cannot be fixed.

## Incidents

If the service is down, the status page is updated within 30 minutes and the incident is described afterwards
in plain language: what broke, who was affected, what we changed. The post-incident note is published even when
the cause was embarrassing — that is the point of publishing it.

## Feature requests

Requests are tracked, not promised. Something is "planned" only when it appears in
`docs/CHANGELOG.md` or the roadmap with a milestone; anything else is a request. The product's limitations are
listed in `docs/SUPPORTED_LANGUAGES.md` and the README, so a request against a known limitation gets an honest
answer rather than a roadmap date.
