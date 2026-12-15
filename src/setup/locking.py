"""
Concurrency control helpers (Optimistic + Pessimistic Locking) for PBAS write paths.

- Pessimistic Row Locking (`apply_row_lock`):
    Acquires PostgreSQL `SELECT ... FOR UPDATE` locks inside the active transaction so
    simultaneous requests (e.g., double-click Submit or concurrent reviewer scoring)
    serialize cleanly instead of interleaving DELETE/INSERT child-table operations.
    Safely becomes a no-op on SQLite (which is single-writer and ignores/disallows FOR UPDATE).

- Optimistic Locking (`verify_optimistic_version`, `bump_version`):
    Prevents "Lost Updates" (e.g., an older browser tab overwriting newer draft/schema edits)
    by checking an optional `expected_version` integer against the row's current `version`.
    When mismatched, raises HTTP 409 Conflict with a clear user-facing message.
    When `expected_version` is omitted (None), preserves 100% backward compatibility with
    older cached clients.
"""

from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession


def apply_row_lock(stmt: Any, db: AsyncSession) -> Any:
    """Attach `.with_for_update()` when connected to PostgreSQL; no-op on SQLite."""
    try:
        bind = db.get_bind()
        dialect_name = getattr(getattr(bind, "dialect", None), "name", "")
        if dialect_name == "postgresql":
            return stmt.with_for_update()
    except Exception:
        pass
    return stmt


def verify_optimistic_version(
    current_version: Optional[int],
    expected_version: Optional[Any],
    resource_name: str = "record",
) -> None:
    """
    Validate optional optimistic lock version.
    Raises HTTP 409 Conflict if the caller holds a stale version.
    """
    if expected_version is None or expected_version == "":
        return
    try:
        expected = int(expected_version)
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="expected_version must be an integer.")

    current = int(current_version or 1)
    if expected != current:
        raise HTTPException(
            status_code=409,
            detail=(
                f"This {resource_name} was updated in another tab or session "
                f"(your copy is version {expected}, latest saved version is {current}). "
                f"Please refresh the page before saving so your newer changes are not overwritten."
            ),
        )


def bump_version(obj: Any) -> int:
    """Increment integer `version` and refresh `updated_at` on an ORM instance."""
    next_ver = int(getattr(obj, "version", 0) or 0) + 1
    obj.version = next_ver
    if hasattr(obj, "updated_at"):
        obj.updated_at = datetime.now(timezone.utc)
    return next_ver
