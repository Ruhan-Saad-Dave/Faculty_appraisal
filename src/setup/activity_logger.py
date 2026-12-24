import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.core import ActivityLog, AppraisalConfig
from src.setup.database import AsyncSessionLocal

logger = logging.getLogger(__name__)

# Event type -> canonical category mapping (used for both new writes and legacy rows)
SECURITY_TYPES = frozenset({
    "login_failed",
    "mfa_failed",
    "unauthorized",
    "forbidden",
    "rate_limited",
    "forgot_password",
    "password_reset",
    "password_changed",
    "ai_guardrail_blocked",
    "ai_rate_limited",
    "support_chat_guardrail_blocked",
    "support_chat_rate_limited",
})

ADMIN_TYPES = frozenset({
    "admin_login",
    "user_created",
    "users_bulk_imported",
    "user_updated",
    "user_activated",
    "user_deactivated",
    "user_deleted",
    "user_progress_reset",
    "school_created",
    "school_updated",
    "school_deleted",
    "school_force_delete",
    "department_created",
    "department_deleted",
    "role_assigned",
    "role_revoked",
    "form_section_created",
    "form_section_updated",
    "form_section_deleted",
    "form_family_archived",
    "form_family_deleted",
    "cycle_created",
    "cycle_updated",
    "cycle_deleted",
    "cycle_transitioned",
    "cycle_reverted",
    "transition_executed",
    "revert_executed",
    "module_config_updated",
    "announcement_created",
    "announcement_updated",
    "announcement_deleted",
    "config_updated",
    "nt_designation_changed",
    "nt_workflow_changed",
    "research_verification_run",
    "document_flagged",
    "document_flag_resolved",
    "feedback_updated",
    "backup_restored",
    "report_exported",
    "maintenance_started",
    "maintenance_stopped",
    "analytics_access_updated",
    "ai_form_draft_generated",
    "ai_form_copilot_turn",
    "ai_chart_copilot_turn",
    "ai_byok_verified",
    "support_chat_turn",
    "support_chat_autofill_event",
    "support_chat_cleared",
    "support_chat_byok_verified",
    "erp_prefill_pushed",
    "erp_sync_triggered",
})

# Verbose non-critical events that can be paused when AUDIT_LOGGING=false
VERBOSE_TYPES = frozenset({"save", "nt_save"})


def infer_category(log_type: str, meta: Optional[dict] = None) -> str:
    """Resolve canonical category ('security' | 'admin' | 'faculty') for any log row."""
    if isinstance(meta, dict):
        cat = str(meta.get("category") or "").strip().lower()
        if cat in ("security", "admin", "faculty"):
            return cat
    t = (log_type or "").strip().lower()
    if t in SECURITY_TYPES:
        return "security"
    if t in ADMIN_TYPES or t.startswith((
        "user_", "school_", "department_", "role_", "form_", "cycle_",
        "announcement_", "config_", "nt_designation", "nt_workflow",
        "backup_", "transition_", "revert_", "module_config",
    )):
        return "admin"
    return "faculty"


def extract_client_ip(request: Optional[Request]) -> Optional[str]:
    """Safely extract client IP address (respecting reverse proxy X-Forwarded-For)."""
    if request is None:
        return None
    try:
        xff = request.headers.get("x-forwarded-for")
        if xff:
            first = xff.split(",")[0].strip()
            if first:
                return first
        if request.client and request.client.host:
            return request.client.host
    except Exception:
        pass
    return None


async def log_activity(
    db: Optional[AsyncSession] = None,
    type: str = "general",
    title: str = "",
    detail: str = "",
    meta: Optional[dict[str, Any]] = None,
    academic_year: Optional[str] = None,
    category: Optional[str] = None,
    actor_email: Optional[str] = None,
    target_email: Optional[str] = None,
    request: Optional[Request] = None,
):
    """
    Persist an immutable activity/audit log row to `activity_logs` in an isolated
    database session so failures or outer rollbacks never interfere with logging.
    """
    try:
        # Honor AUDIT_LOGGING=false only for verbose draft saves; always keep security & audit trails
        if os.getenv("AUDIT_LOGGING", "true").strip().lower() == "false" and type in VERBOSE_TYPES:
            return

        enriched_meta: dict[str, Any] = dict(meta or {})
        resolved_category = category or infer_category(type, enriched_meta)
        enriched_meta["category"] = resolved_category

        if actor_email:
            enriched_meta.setdefault("actor_email", actor_email.strip().lower())
        if target_email:
            enriched_meta.setdefault("target_email", target_email.strip().lower())

        ip = extract_client_ip(request)
        if ip:
            enriched_meta.setdefault("ip", ip)

        async with AsyncSessionLocal() as session:
            if not academic_year:
                active_res = await session.execute(
                    select(AppraisalConfig.academic_year)
                    .where(AppraisalConfig.is_open == True)
                    .limit(1)
                )
                academic_year = active_res.scalar_one_or_none()
                if not academic_year:
                    latest_res = await session.execute(
                        select(AppraisalConfig.academic_year)
                        .order_by(AppraisalConfig.academic_year.desc())
                        .limit(1)
                    )
                    academic_year = latest_res.scalar_one_or_none()

            log = ActivityLog(
                id=uuid.uuid4(),
                type=type,
                title=title or type.replace("_", " ").title(),
                detail=detail or "",
                meta=enriched_meta,
                academic_year=academic_year,
                created_at=datetime.now(timezone.utc),
            )
            session.add(log)
            await session.commit()
    except Exception as e:
        logger.error(f"Error writing activity log: {e}", exc_info=True)


async def log_admin_action(
    type: str,
    title: str,
    detail: str,
    actor_email: Optional[str] = None,
    target_email: Optional[str] = None,
    meta: Optional[dict[str, Any]] = None,
    academic_year: Optional[str] = None,
    request: Optional[Request] = None,
):
    """Convenience helper for recording admin actions in PostgreSQL/SQLite."""
    await log_activity(
        type=type,
        title=title,
        detail=detail,
        meta=meta,
        academic_year=academic_year,
        category="admin",
        actor_email=actor_email,
        target_email=target_email,
        request=request,
    )


async def log_security_event(
    type: str,
    title: str,
    detail: str,
    actor_email: Optional[str] = None,
    meta: Optional[dict[str, Any]] = None,
    request: Optional[Request] = None,
):
    """Convenience helper for recording server-side security events."""
    await log_activity(
        type=type,
        title=title,
        detail=detail,
        meta=meta,
        category="security",
        actor_email=actor_email,
        request=request,
    )
