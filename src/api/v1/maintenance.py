from datetime import datetime, timedelta, timezone
from typing import Optional
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.core import MaintenanceAlert
from src.setup.activity_logger import log_admin_action
from src.setup.database import get_db
from src.setup.dependencies import CurrentUser
from src.setup.read_cache import get_cached, invalidate_namespace, set_cached

router = APIRouter(tags=["Maintenance"])

DEFAULT_MAINTENANCE_MESSAGE = (
    "Scheduled server maintenance will begin shortly. "
    "Please save all your work immediately to prevent data loss."
)


def _check_admin(current_user) -> None:
    if not any(r in current_user.roles for r in ("admin", "super_admin")):
        raise HTTPException(status_code=403, detail="Admin role required")


def _as_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _serialize_alert(alert: Optional[MaintenanceAlert], include_admin_meta: bool = False) -> dict:
    now = datetime.now(timezone.utc)
    if not alert or not alert.is_active:
        payload = {
            "is_active": False,
            "alert_id": alert.alert_id if alert else None,
            "message": (alert.message if alert else DEFAULT_MAINTENANCE_MESSAGE),
            "duration_minutes": (alert.duration_minutes if alert else 10),
            "started_at": None,
            "scheduled_shutdown_at": None,
            "server_time": now.isoformat(),
            "remaining_seconds": 0,
            "ready_for_shutdown": False,
        }
        if include_admin_meta:
            payload["started_by"] = alert.started_by if alert else None
        return payload

    started = _as_utc(alert.started_at)
    shutdown = _as_utc(alert.scheduled_shutdown_at)
    if shutdown is not None:
        remaining = max(0, int((shutdown - now).total_seconds()))
    else:
        remaining = 0

    payload = {
        "is_active": True,
        "alert_id": alert.alert_id,
        "message": alert.message or DEFAULT_MAINTENANCE_MESSAGE,
        "duration_minutes": alert.duration_minutes or 10,
        "started_at": started.isoformat() if started else None,
        "scheduled_shutdown_at": shutdown.isoformat() if shutdown else None,
        "server_time": now.isoformat(),
        "remaining_seconds": remaining,
        "ready_for_shutdown": remaining == 0,
    }
    if include_admin_meta:
        payload["started_by"] = alert.started_by
    return payload


async def _get_singleton(db: AsyncSession) -> Optional[MaintenanceAlert]:
    res = await db.execute(select(MaintenanceAlert).where(MaintenanceAlert.id == 1))
    return res.scalars().first()


class MaintenanceStartRequest(BaseModel):
    duration_minutes: int = Field(default=10, ge=1, le=120)
    duration_seconds: Optional[int] = Field(default=None, ge=5, le=7200)
    message: Optional[str] = Field(default=None, max_length=500)


# ---------------------------------------------------------------------------
# Public lightweight polling endpoint (zero PII)
# ---------------------------------------------------------------------------

@router.get("/maintenance/status")
async def get_public_maintenance_status(db: AsyncSession = Depends(get_db)):
    """Public endpoint polled by online portals to show scheduled maintenance alerts (10s non-confidential cache)."""
    hit, cached_state = get_cached("maintenance_status", "public")
    if hit and isinstance(cached_state, dict):
        now = datetime.now(timezone.utc)
        out = dict(cached_state)
        out["server_time"] = now.isoformat()
        if out.get("is_active") and out.get("scheduled_shutdown_at"):
            try:
                shutdown_dt = _as_utc(datetime.fromisoformat(out["scheduled_shutdown_at"]))
                rem = max(0, int((shutdown_dt - now).total_seconds())) if shutdown_dt else 0
                out["remaining_seconds"] = rem
                out["ready_for_shutdown"] = rem == 0
            except Exception:
                pass
        return out

    alert = await _get_singleton(db)
    payload = _serialize_alert(alert, include_admin_meta=False)
    set_cached("maintenance_status", payload, key="public", ttl_seconds=10)
    return payload


# ---------------------------------------------------------------------------
# Admin controls
# ---------------------------------------------------------------------------

@router.get("/admin/maintenance/status")
async def get_admin_maintenance_status(
    current_user: CurrentUser,
    db: AsyncSession = Depends(get_db),
):
    _check_admin(current_user)
    alert = await _get_singleton(db)
    return _serialize_alert(alert, include_admin_meta=True)


@router.post("/admin/maintenance/start")
async def start_maintenance_alert(
    data: MaintenanceStartRequest,
    request: Request,
    current_user: CurrentUser,
    db: AsyncSession = Depends(get_db),
):
    """Activate a scheduled maintenance countdown broadcast for all online users."""
    _check_admin(current_user)
    now = datetime.now(timezone.utc)
    total_seconds = data.duration_seconds if data.duration_seconds is not None else data.duration_minutes * 60
    shutdown_at = now + timedelta(seconds=total_seconds)
    msg = (data.message or "").strip() or (
        f"Server maintenance will begin in {data.duration_minutes} minute"
        f"{'s' if data.duration_minutes != 1 else ''}. "
        "Please save all your work immediately to avoid losing unsaved changes."
    )

    alert = await _get_singleton(db)
    new_alert_id = uuid.uuid4().hex[:16]
    if alert is None:
        alert = MaintenanceAlert(
            id=1,
            alert_id=new_alert_id,
            is_active=True,
            duration_minutes=data.duration_minutes,
            message=msg,
            started_at=now,
            scheduled_shutdown_at=shutdown_at,
            started_by=current_user.email,
            updated_at=now,
        )
        db.add(alert)
    else:
        alert.alert_id = new_alert_id
        alert.is_active = True
        alert.duration_minutes = data.duration_minutes
        alert.message = msg
        alert.started_at = now
        alert.scheduled_shutdown_at = shutdown_at
        alert.started_by = current_user.email
        alert.updated_at = now

    await db.commit()
    await db.refresh(alert)
    invalidate_namespace("maintenance_status")

    await log_admin_action(
        type="maintenance_scheduled",
        title="Scheduled Maintenance Alert Activated",
        detail=f"{current_user.email} started a {total_seconds}s maintenance countdown: {msg}",
        actor_email=current_user.email,
        request=request,
        meta={
            "alert_id": new_alert_id,
            "duration_minutes": data.duration_minutes,
            "total_seconds": total_seconds,
            "scheduled_shutdown_at": shutdown_at.isoformat(),
        },
    )

    return _serialize_alert(alert, include_admin_meta=True)


@router.post("/admin/maintenance/cancel")
async def cancel_maintenance_alert(
    request: Request,
    current_user: CurrentUser,
    db: AsyncSession = Depends(get_db),
):
    """Cancel or clear the active maintenance alert banner for all users."""
    _check_admin(current_user)
    now = datetime.now(timezone.utc)
    alert = await _get_singleton(db)
    prev_id = alert.alert_id if alert else None

    if alert is not None:
        alert.is_active = False
        alert.updated_at = now
        await db.commit()
        await db.refresh(alert)

    invalidate_namespace("maintenance_status")

    await log_admin_action(
        type="maintenance_cancelled",
        title="Maintenance Alert Cleared",
        detail=f"{current_user.email} cancelled/cleared the active maintenance alert.",
        actor_email=current_user.email,
        request=request,
        meta={"previous_alert_id": prev_id},
    )

    return _serialize_alert(alert, include_admin_meta=True)
