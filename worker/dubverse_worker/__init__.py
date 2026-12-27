"""DubVerse media worker.

Separate process from the API (requirement: frontend / API / database / providers / workers are
distinct deployables). It consumes dubbing jobs from the durable Postgres queue and is the **only**
component allowed to advance a job's stage or progress (rule R1, ledger UI-001).
"""

__version__ = "0.12.0-rc.2"
SERVICE_NAME = "dubbing-ai-worker"
