"""
Future-Ready College ERP Auto-Fill Integration API (`/api/v1/erp`).

Endpoints:
  - GET  /api/v1/erp/status                : Secret-free integration status & contract info.
  - POST /api/v1/erp/prefill/push          : Idempotent webhook/push endpoint for the ERP system
                                             (authenticated via `X-ERP-API-Key` == `ERP_WEBHOOK_SECRET`).
  - GET  /api/v1/erp/prefill/my            : Faculty-scoped read endpoint returning ERP-synced
                                             draft/read-only records for the logged-in user only.
  - POST /api/v1/erp/sync/{faculty_email}  : Admin/HR-triggered pull sync via configured `ErpAdapter`.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from typing import Any, Dict, List, Optional
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.core import ErpPrefillRecord
from src.setup.activity_logger import log_admin_action
from src.setup.database import get_db
from src.setup.dependencies import CurrentUser
from src.setup.erp_connector import (
    ErpPrefillItem,
    ErpPrefillPushRequest,
    get_erp_adapter,
    is_erp_sync_enabled,
    verify_erp_webhook_secret,
)

router = APIRouter(prefix="/erp", tags=["ERP Integration (Future-Ready)"])


def _require_erp_enabled() -> None:
    if not is_erp_sync_enabled():
        raise HTTPException(
            status_code=503,
            detail="ERP integration is not enabled yet. Set ERP_SYNC_ENABLED=true when ready.",
        )


async def _upsert_erp_items(db: AsyncSession, items: List[ErpPrefillItem]) -> Dict[str, int]:
    created = 0
    updated = 0
    now_utc = datetime.now(timezone.utc)

    for item in items:
        fac_email = item.faculty_email.strip().lower()
        ay = item.academic_year.strip()
        sec = item.section_code.strip()
        ext_id = item.external_record_id.strip()

        res = await db.execute(
            select(ErpPrefillRecord).where(
                func.lower(ErpPrefillRecord.faculty_email) == fac_email,
                ErpPrefillRecord.academic_year == ay,
                ErpPrefillRecord.section_code == sec,
                ErpPrefillRecord.external_record_id == ext_id,
            )
        )
        existing = res.scalar_one_or_none()
        payload_str = json.dumps(item.fields, default=str)

        if existing is None:
            db.add(
                ErpPrefillRecord(
                    id=str(uuid.uuid4()),
                    faculty_email=fac_email,
                    academic_year=ay,
                    erp_source=item.erp_source.strip(),
                    section_code=sec,
                    external_record_id=ext_id,
                    payload_json=payload_str,
                    is_read_only=bool(item.is_read_only),
                    synced_at=now_utc,
                    created_at=now_utc,
                    updated_at=now_utc,
                )
            )
            created += 1
        else:
            existing.erp_source = item.erp_source.strip()
            existing.payload_json = payload_str
            existing.is_read_only = bool(item.is_read_only)
            existing.synced_at = now_utc
            existing.updated_at = now_utc
            updated += 1

    await db.commit()
    return {"created": created, "updated": updated, "total": created + updated}


@router.get("/status")
async def erp_integration_status():
    """Secret-free status endpoint showing whether ERP integration is active."""
    enabled = is_erp_sync_enabled()
    adapter = get_erp_adapter()
    return {
        "enabled": enabled,
        "adapter": type(adapter).__name__,
        "contract_version": "1.0",
        "supports_dynamic_forms": True,
        "idempotent_upsert": True,
    }


@router.post("/prefill/push")
async def erp_push_prefill(
    payload: ErpPrefillPushRequest,
    request: Request,
    x_erp_api_key: Optional[str] = Header(None, alias="X-ERP-API-Key"),
    db: AsyncSession = Depends(get_db),
):
    """
    Service-to-service idempotent push endpoint for the college ERP.
    Requires `ERP_SYNC_ENABLED=true` and valid `X-ERP-API-Key` matching `ERP_WEBHOOK_SECRET`.
    """
    _require_erp_enabled()
    if not verify_erp_webhook_secret(x_erp_api_key):
        raise HTTPException(status_code=401, detail="Invalid or missing X-ERP-API-Key.")

    stats = await _upsert_erp_items(db, payload.items)
    try:
        await log_admin_action(
            type="erp_prefill_pushed",
            title="ERP Prefill Batch Synced",
            detail=f"Upserted {stats['total']} ERP prefill record(s) (created={stats['created']}, updated={stats['updated']})",
            actor_email="erp-service@system",
            meta=stats,
            request=request,
        )
    except Exception:
        pass
    return {"ok": True, **stats}


@router.get("/prefill/my")
async def get_my_erp_prefills(
    current_user: CurrentUser,
    academic_year: str = Query("2026-2027"),
    section_code: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """
    Returns ERP-synced prefill records strictly for the logged-in user (Anti-IDOR).
    Safe to call even when `ERP_SYNC_ENABLED=false` (returns empty list).
    """
    q = select(ErpPrefillRecord).where(
        func.lower(ErpPrefillRecord.faculty_email) == current_user.email.strip().lower(),
        ErpPrefillRecord.academic_year == academic_year.strip(),
    )
    if section_code and section_code.strip():
        q = q.where(ErpPrefillRecord.section_code == section_code.strip())
    q = q.order_by(ErpPrefillRecord.section_code.asc(), ErpPrefillRecord.synced_at.desc())

    rows = (await db.execute(q)).scalars().all()
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        try:
            fields = json.loads(r.payload_json or "{}")
        except Exception:
            fields = {}
        grouped.setdefault(r.section_code, []).append({
            "id": r.id,
            "erp_source": r.erp_source,
            "section_code": r.section_code,
            "external_record_id": r.external_record_id,
            "fields": fields,
            "is_read_only": bool(r.is_read_only),
            "synced_at": r.synced_at.isoformat() if r.synced_at else None,
        })

    return {
        "erp_enabled": is_erp_sync_enabled(),
        "academic_year": academic_year,
        "total_records": len(rows),
        "sections": grouped,
    }


@router.post("/sync/{faculty_email}")
async def admin_trigger_erp_pull_sync(
    faculty_email: str,
    request: Request,
    current_user: CurrentUser,
    academic_year: str = Query("2026-2027"),
    db: AsyncSession = Depends(get_db),
):
    """Admin/HR-triggered pull sync from the configured college ERP adapter."""
    roles = {str(r).strip().lower() for r in (getattr(current_user, "roles", None) or []) if r}
    if not (roles & {"admin", "super_admin", "hr"}):
        raise HTTPException(status_code=403, detail="Admin or HR role required to trigger ERP sync.")
    _require_erp_enabled()

    adapter = get_erp_adapter()
    items = await adapter.fetch_faculty_records(faculty_email.strip().lower(), academic_year.strip())
    stats = await _upsert_erp_items(db, items) if items else {"created": 0, "updated": 0, "total": 0}

    try:
        await log_admin_action(
            type="erp_sync_triggered",
            title="Admin ERP Pull Sync",
            detail=f"Synced {stats['total']} ERP record(s) for {faculty_email} ({academic_year})",
            actor_email=current_user.email,
            target_email=faculty_email,
            meta=stats,
            academic_year=academic_year,
            request=request,
        )
    except Exception:
        pass
    return {"ok": True, "adapter": type(adapter).__name__, **stats}
