"""Minimal, honest migration runner.

  * `db/migrations/NNNN_name.sql` files are applied in filename order inside one transaction each;
  * applied versions are recorded in `schema_migrations` with a SHA-256 checksum;
  * editing an already-applied migration is a hard error (drift), not a silent no-op.

This exists because the repository previously had no schema at all (ledger DAT-001), which made the
database impossible to reproduce. It is intentionally tiny: ordering, checksums and transactions are
the parts that must be correct.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from .errors import MigrationError

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "db" / "migrations"

BOOTSTRAP_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version    text PRIMARY KEY,
    checksum   text NOT NULL,
    applied_at timestamptz NOT NULL DEFAULT now()
);
"""


@dataclass(frozen=True)
class Migration:
    version: str
    path: Path
    checksum: str
    sql: str


def discover(directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    """Return migrations sorted by filename, with their checksums."""
    if not directory.is_dir():
        raise MigrationError(f"migration directory {directory} does not exist")

    migrations: list[Migration] = []
    for path in sorted(directory.glob("*.sql")):
        raw = path.read_bytes()
        if not raw.strip():
            raise MigrationError(f"migration {path.name} is empty")
        migrations.append(
            Migration(
                version=path.stem,
                path=path,
                checksum=hashlib.sha256(raw).hexdigest(),
                sql=raw.decode("utf-8"),
            )
        )
    if not migrations:
        raise MigrationError(f"no migrations found in {directory}")
    return migrations


def plan(migrations: list[Migration], applied: dict[str, str]) -> tuple[list[Migration], list[str]]:
    """Split into (to_apply, drift). Drift = applied checksum differs from the file on disk."""
    to_apply: list[Migration] = []
    drift: list[str] = []
    for migration in migrations:
        recorded = applied.get(migration.version)
        if recorded is None:
            to_apply.append(migration)
        elif recorded != migration.checksum:
            drift.append(
                f"{migration.version} changed after it was applied "
                f"(recorded {recorded[:12]}…, now {migration.checksum[:12]}…)"
            )
    return to_apply, drift


def apply(dsn: str, *, directory: Path = MIGRATIONS_DIR, log=None) -> list[str]:
    """Apply pending migrations. Returns the versions applied, in order."""
    import psycopg

    migrations = discover(directory)
    applied_versions: list[str] = []

    with psycopg.connect(dsn, connect_timeout=10) as connection:
        with connection.cursor() as cursor:
            cursor.execute(BOOTSTRAP_SQL)
            cursor.execute("SELECT version, checksum FROM schema_migrations ORDER BY version")
            applied = {row[0]: row[1] for row in cursor.fetchall()}
        connection.commit()

        to_apply, drift = plan(migrations, applied)
        if drift:
            raise MigrationError(
                "applied migrations were modified:\n  - " + "\n  - ".join(drift),
                details={"drift": drift},
            )

        for migration in to_apply:
            try:
                with connection.cursor() as cursor:
                    cursor.execute(migration.sql)
                    cursor.execute(
                        "INSERT INTO schema_migrations (version, checksum) VALUES (%s, %s)",
                        (migration.version, migration.checksum),
                    )
                connection.commit()
            except Exception as error:
                connection.rollback()
                raise MigrationError(
                    f"migration {migration.version} failed: {error}",
                    details={"version": migration.version},
                ) from error
            applied_versions.append(migration.version)
            if log:
                log.info("migration.applied", version=migration.version)

    return applied_versions
