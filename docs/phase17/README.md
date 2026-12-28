# Phase 17 evidence

Machine-generated artefacts. Each file is the output of a script in this repository, produced by executing it
— not written by hand. Regenerate any of them with the command named below; the results in this directory are
from the branch tip, with a PostgreSQL 16.2 server running on a socket at `/tmp/p17pg`.

| File | Command | Result |
|---|---|---|
| `DB_DRILLS.json` | `node scripts/phase17-drills.mjs --force` | 6/6 steps: seed, isolation, backup, restore, retention, orphans |
| `DRILL_RUNS.json` | the same command, three consecutive times | 6/6 · 6/6 · 6/6, unchanged code |
| `API_SMOKE.json` | `node scripts/phase17-smoke.mjs` | 10/10 checks (production profile, liveness, readiness honesty, metrics auth, kill switch, SIGTERM) |
| `ALERT_DELIVERY.json` | `node scripts/test-alert-delivery.mjs` | 6/6 checks (9 rules, runbook anchors, Prometheus wiring, webhook delivery, retry) |
| `ROLLBACK.json` | `node scripts/deploy-rollback.mjs --drill --backup /tmp/p17drill/backup.json` | 2/2 checks (plan + restore drill: 19 tables, 58 rows, 67 policies) |
| `LOAD_TEST.json` | `node scripts/load-test.mjs` | 5/5 checks (41 988 requests, p95 60 ms, 0 errors, limiter exact) |

Required environment for the database-backed scripts:

```bash
export DATABASE_URL="postgresql://postgres@/postgres?host=/tmp/p17pg"
export DATABASE_SSL=false
export DRILL_RESTORE_URL="postgresql://postgres@/drill_restore?host=/tmp/p17pg"
```

The drills refuse to run against a database holding more than one profile unless `--force` is passed: a drill
that can delete production is a drill nobody should run twice.

Read `docs/PHASE_17_REPORT.md` for what each artefact proves and `docs/SECURITY_AUDIT_PHASE_17.md` for the
defects the drills found.
