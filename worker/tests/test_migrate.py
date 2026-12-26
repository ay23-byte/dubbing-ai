from __future__ import annotations

import pytest
from dubverse_worker.errors import MigrationError
from dubverse_worker.migrate import MIGRATIONS_DIR, discover, plan


def test_the_committed_migrations_are_discovered_in_order():
    migrations = discover()

    assert migrations, "db/migrations must contain at least one migration"
    assert [migration.version for migration in migrations] == sorted(migration.version for migration in migrations)
    assert migrations[0].version.startswith("0001")
    assert len(migrations[0].checksum) == 64


def test_the_queue_migration_creates_the_documented_objects():
    """Phase 02 split the schema: tenancy (0001), artefacts (0002), queue (0003), money (0004)."""
    migrations = {migration.path.name: migration for migration in discover()}
    sql = migrations["0003_dubbing_jobs.sql"].sql

    assert "create table if not exists dubbing_jobs" in sql
    assert "create table if not exists job_attempts" in sql
    assert "create table if not exists job_events" in sql
    assert "correlation_id" in sql
    assert "leased_until" in sql
    # Client roles must not be able to read or write the queue at all.
    assert sql.count("enable row level security") == 3
    assert "create policy" not in sql


def test_pending_migrations_are_planned():
    migrations = discover()
    to_apply, drift = plan(migrations, {})

    assert to_apply == migrations
    assert drift == []


def test_applied_migrations_are_not_reapplied():
    migrations = discover()
    applied = {migration.version: migration.checksum for migration in migrations}

    to_apply, drift = plan(migrations, applied)

    assert to_apply == []
    assert drift == []


def test_editing_an_applied_migration_is_drift():
    migrations = discover()
    # Every migration recorded, but the first one's checksum no longer matches the file on disk.
    applied = {migration.version: migration.checksum for migration in migrations}
    applied[migrations[0].version] = "0" * 64

    to_apply, drift = plan(migrations, applied)

    assert to_apply == []
    assert len(drift) == 1
    assert "changed after it was applied" in drift[0]


def test_an_empty_directory_is_an_error(tmp_path):
    with pytest.raises(MigrationError) as error:
        discover(tmp_path)
    assert "no migrations found" in str(error.value)


def test_an_empty_migration_file_is_rejected(tmp_path):
    (tmp_path / "0001_empty.sql").write_text("\n  \n")
    with pytest.raises(MigrationError) as error:
        discover(tmp_path)
    assert "is empty" in str(error.value)


def test_the_default_directory_is_the_repository_one():
    assert MIGRATIONS_DIR.name == "migrations"
    assert (MIGRATIONS_DIR / "0001_identity_and_tenancy.sql").is_file()
    assert (MIGRATIONS_DIR / "0003_dubbing_jobs.sql").is_file()
