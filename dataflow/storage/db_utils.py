"""Shared SQLite and DuckDB table-check and migration helpers."""

from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Any

MigrationAction = Callable[[Any], Any] | str | None


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def sqlite_table_exists(db: Any, name: str) -> bool:
    """Return whether ``name`` exists as a table in the SQLite connection."""
    return (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (name,),
        ).fetchone()
        is not None
    )


def duckdb_table_exists(db: Any, name: str) -> bool:
    """Return whether ``name`` exists in DuckDB ``information_schema.tables``."""
    return (
        db.execute(
            "SELECT 1 FROM information_schema.tables WHERE table_name = ?",
            [name],
        ).fetchone()
        is not None
    )


def ensure_sqlite_migrations(
    db: Any,
    migrations: Iterable[tuple[str, MigrationAction]],
) -> list[str]:
    """Idempotently apply and record SQLite migrations inside the caller's transaction."""
    db.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations "
        "(migration_id TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    applied = {
        row[0] for row in db.execute("SELECT migration_id FROM schema_migrations").fetchall()
    }
    newly_applied: list[str] = []
    for migration_id, action in migrations:
        if migration_id in applied:
            continue
        if callable(action):
            action(db)
        elif isinstance(action, str):
            if action.strip():
                db.execute(action)
        elif action is not None:
            raise TypeError(f"Unsupported migration action for {migration_id!r}.")
        db.execute(
            "INSERT INTO schema_migrations (migration_id, applied_at) VALUES (?, ?)",
            (migration_id, _utc_now()),
        )
        applied.add(migration_id)
        newly_applied.append(migration_id)
    return newly_applied


def ensure_duckdb_migrations(
    db: Any,
    migrations: Iterable[tuple[str, MigrationAction]],
) -> list[str]:
    """Idempotently apply and record DuckDB migrations."""
    db.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations "
        "(migration_id VARCHAR PRIMARY KEY, applied_at VARCHAR NOT NULL)"
    )
    applied = {
        row[0] for row in db.execute("SELECT migration_id FROM schema_migrations").fetchall()
    }
    newly_applied: list[str] = []
    for migration_id, action in migrations:
        if migration_id in applied:
            continue
        if callable(action):
            action(db)
        elif isinstance(action, str):
            if action.strip():
                db.execute(action)
        elif action is not None:
            raise TypeError(f"Unsupported migration action for {migration_id!r}.")
        db.execute(
            "INSERT INTO schema_migrations (migration_id, applied_at) VALUES (?, ?)",
            [migration_id, _utc_now()],
        )
        applied.add(migration_id)
        newly_applied.append(migration_id)
    return newly_applied
