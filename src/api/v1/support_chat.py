"""
Multi-Portal PBAS Customer Support & Marked Auto-Fill Chatbot API (`/api/v1/support-chat`).

Endpoints:
  - GET    /api/v1/support-chat/status          : Live LLM availability, voice/upload flags, user's active form scope.
  - GET    /api/v1/support-chat/quick-help      : Strictly scoped live-schema Quick-Help FAQs (works even offline).
  - GET    /api/v1/support-chat/session         : Load caller's cross-session persisted PII-scrubbed chat history.
  - DELETE /api/v1/support-chat/session         : Permanently clear caller's persisted chat history from DB.
  - POST   /api/v1/support-chat/chat            : Send text/voice message (+ optional ephemeral PDF/DOCX/TXT) ->
                                                  grounded guidance + validated marked auto-fill suggestion.
  - POST   /api/v1/support-chat/verify-byok     : Ephemeral session BYOK key test (Staging / Admin testing only).
  - POST   /api/v1/support-chat/autofill-event  : Audit telemetry when user applies/confirms/undoes an AI-filled draft.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
import time
from typing import Any, Dict, List, Optional
import uuid

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.core import AiCopilotSession
from src.setup.activity_logger import log_admin_action, log_security_event
from src.setup.database import get_db
from src.setup.dependencies import CurrentUser
from src.setup.document_extractor import extract_rubric_text
from src.setup.llm_client import (
    LlmUnavailableError,
    UNAVAILABLE_USER_MESSAGE,
    build_byok_config,
    get_llm_status,
    verify_byok_key,
)
from src.setup.llm_guardrails import (
    DEFAULT_FRIENDLY_ERROR,
    check_llm_rate_limit,
)
from src.setup.support_chat_engine import (
    ADMIN_ROLES,
    MAX_ATTACHMENT_BYTES,
    MAX_ATTACHMENT_CHARS,
    build_scoped_quick_help,
    generate_support_chat_response,
    prepare_scrubbed_history_entry,
    resolve_authorized_support_context,
)

router = APIRouter(prefix="/support-chat", tags=["Support AI Chatbot"])

MAX_PERSISTED_SUPPORT_MESSAGES = 20


def _is_doc_upload_enabled() -> bool:
    return os.getenv("SUPPORT_CHAT_ALLOW_DOC_UPLOAD", "true").strip().lower() in ("1", "true", "yes")


def _session_portal_key(portal: str) -> str:
    p = (portal or "faculty").strip().lower()
    if p in ("admin", "reviewer", "faculty"):
        return f"support_{p}"
    return "support_faculty"


def _can_use_byok(current_user: CurrentUser, llm_status: Dict[str, Any]) -> bool:
    if not llm_status.get("byok_allowed"):
        return False
    # In staging/non-prod with LLM_ALLOW_BYOK=true, allow Admins & staging testers
    roles = {str(r).strip().lower() for r in (getattr(current_user, "roles", None) or []) if r}
    primary = str(getattr(current_user, "appraisal_role", "") or "").strip().lower()
    if primary:
        roles.add(primary)
    if roles & ADMIN_ROLES:
        return True
    env = os.getenv("ENVIRONMENT", "development").strip().lower()
    return env != "production"


async def _get_or_load_session_row(
    db: AsyncSession,
    owner_email: str,
    portal: str,
    form_family: str,
) -> Optional[AiCopilotSession]:
    pkey = _session_portal_key(portal)
    res = await db.execute(
        select(AiCopilotSession)
        .where(
            AiCopilotSession.owner_email == owner_email.strip().lower(),
            AiCopilotSession.portal == pkey,
            AiCopilotSession.form_name == form_family,
        )
        .order_by(desc(AiCopilotSession.updated_at))
        .limit(1)
    )
    return res.scalar_one_or_none()


def _parse_messages(raw_json: Optional[str]) -> List[Dict[str, Any]]:
    try:
        data = json.loads(raw_json or "[]")
        return data if isinstance(data, list) else []
    except Exception:
        return []


class AutofillEventRequest(BaseModel):
    portal: str = Field(default="faculty", max_length=32)
    section_code: Optional[str] = Field(default=None, max_length=120)
    action: str = Field(..., pattern="^(applied|confirmed|undone)$")
    fields_count: int = Field(default=0, ge=0, le=50)
    target_kind: str = Field(default="table_row", max_length=40)


class SupportByokVerifyRequest(BaseModel):
    provider: str = Field(..., min_length=2, max_length=32)
    api_key: str = Field(..., min_length=8, max_length=256)
    model: Optional[str] = Field(default=None, max_length=120)


@router.get("/status")
async def support_chat_status(
    current_user: CurrentUser,
    portal: str = Query("faculty"),
    academic_year: str = Query("2026-2027"),
    target_faculty_email: Optional[str] = Query(None),
    refresh: bool = Query(False),
    db: AsyncSession = Depends(get_db),
):
    """Live availability probe + caller's authorized form scope + feature flags."""
    ctx = await resolve_authorized_support_context(
        db=db,
        current_user=current_user,
        portal=portal,
        academic_year=academic_year,
        target_faculty_email=target_faculty_email,
    )
    status = await get_llm_status(force_refresh=refresh)
    byok_ok = _can_use_byok(current_user, status)
    return {
        "available": bool(status.get("available")),
        "reason": None if status.get("available") else UNAVAILABLE_USER_MESSAGE,
        "provider": status.get("provider"),
        "model": status.get("model"),
        "byok_allowed": byok_ok,
        "byok_providers": status.get("byok_providers", []) if byok_ok else [],
        "doc_upload_enabled": _is_doc_upload_enabled(),
        "voice_input_supported": True,
        "portal": ctx.portal,
        "role_mode": ctx.role_mode,
        "form_family": ctx.form_family,
        "form_label": ctx.form_label,
        "is_dynamic_form": ctx.is_dynamic_form,
    }


@router.get("/quick-help")
async def support_chat_quick_help(
    current_user: CurrentUser,
    portal: str = Query("faculty"),
    academic_year: str = Query("2026-2027"),
    section_code: Optional[str] = Query(None),
    target_faculty_email: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """Live-schema-backed static Quick-Help FAQs for the user's authorized form (always available offline)."""
    ctx = await resolve_authorized_support_context(
        db=db,
        current_user=current_user,
        portal=portal,
        academic_year=academic_year,
        target_faculty_email=target_faculty_email,
    )
    return build_scoped_quick_help(ctx, active_section_code=section_code)


@router.get("/session")
async def get_support_chat_session(
    current_user: CurrentUser,
    portal: str = Query("faculty"),
    academic_year: str = Query("2026-2027"),
    target_faculty_email: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """Fetch caller's persisted, PII-scrubbed chat session for cross-device continuity."""
    ctx = await resolve_authorized_support_context(
        db=db,
        current_user=current_user,
        portal=portal,
        academic_year=academic_year,
        target_faculty_email=target_faculty_email,
    )
    row = await _get_or_load_session_row(db, current_user.email, ctx.portal, ctx.form_family)
    if row is None:
        return {
            "session_id": None,
            "portal": ctx.portal,
            "form_family": ctx.form_family,
            "form_label": ctx.form_label,
            "messages": [],
            "updated_at": None,
        }
    return {
        "session_id": row.id,
        "portal": ctx.portal,
        "form_family": ctx.form_family,
        "form_label": ctx.form_label,
        "messages": _parse_messages(row.messages_json),
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


@router.delete("/session")
async def clear_support_chat_session(
    request: Request,
    current_user: CurrentUser,
    portal: str = Query("faculty"),
    academic_year: str = Query("2026-2027"),
    target_faculty_email: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """Permanently delete caller's persisted chat session ('Clear Chat' button)."""
    ctx = await resolve_authorized_support_context(
        db=db,
        current_user=current_user,
        portal=portal,
        academic_year=academic_year,
        target_faculty_email=target_faculty_email,
    )
    pkey = _session_portal_key(ctx.portal)
    res = await db.execute(
        select(AiCopilotSession).where(
            AiCopilotSession.owner_email == current_user.email.strip().lower(),
            AiCopilotSession.portal == pkey,
            AiCopilotSession.form_name == ctx.form_family,
        )
    )
    rows = res.scalars().all()
    deleted = 0
    for r in rows:
        await db.delete(r)
        deleted += 1
    await db.commit()

    try:
        await log_admin_action(
            type="support_chat_cleared",
            title="Support Chat History Cleared",
            detail=f"Cleared {deleted} persisted support chat session(s) for {ctx.portal}:{ctx.form_family}",
            actor_email=current_user.email,
            meta={"portal": ctx.portal, "form_family": ctx.form_family, "deleted_sessions": deleted},
            academic_year=academic_year,
            request=request,
        )
    except Exception:
        pass

    return {"cleared": True, "deleted_sessions": deleted}


@router.post("/verify-byok")
async def support_chat_verify_byok(
    payload: SupportByokVerifyRequest,
    request: Request,
    current_user: CurrentUser,
    db: AsyncSession = Depends(get_db),
):
    """Verify an ephemeral session BYOK API key (zero DB persistence)."""
    status = await get_llm_status(force_refresh=False)
    if not _can_use_byok(current_user, status):
        raise HTTPException(status_code=403, detail="Personal BYOK keys are not enabled for this workspace.")
    try:
        result = await verify_byok_key(
            provider=payload.provider,
            api_key=payload.api_key,
            model=payload.model,
        )
        await log_admin_action(
            type="support_chat_byok_verified",
            title="Support Chat BYOK Verified",
            detail=f"Verified ephemeral session BYOK provider '{payload.provider.lower()}'",
            actor_email=current_user.email,
            meta={"provider": payload.provider.lower(), "ok": True},
            request=request,
        )
        return result
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=400, detail="Could not verify the provided API key.")


@router.post("/chat")
async def support_chat_turn(
    request: Request,
    current_user: CurrentUser,
    message: str = Form(..., min_length=1, max_length=1500),
    portal: str = Form("faculty"),
    academic_year: str = Form("2026-2027"),
    section_code: Optional[str] = Form(None),
    column_key: Optional[str] = Form(None),
    target_faculty_email: Optional[str] = Form(None),
    route_path: Optional[str] = Form(None),
    voice_used: bool = Form(False),
    attachment: Optional[UploadFile] = File(None),
    x_llm_byok_provider: Optional[str] = Header(None, alias="X-LLM-BYOK-Provider"),
    x_llm_byok_key: Optional[str] = Header(None, alias="X-LLM-BYOK-Key"),
    x_llm_byok_model: Optional[str] = Header(None, alias="X-LLM-BYOK-Model"),
    db: AsyncSession = Depends(get_db),
):
    """
    Core Support & Marked Auto-Fill Chatbot endpoint.
    - Strictly resolves the caller's authorized form schema live from PostgreSQL.
    - Supports optional ephemeral PDF/DOCX/TXT attachment (in-memory only, never stored).
    - Scrubs PII & secrets before saving chat history to PostgreSQL.
    - Logs anonymized monitoring telemetry to `activity_logs`.
    """
    started = time.perf_counter()
    ctx = await resolve_authorized_support_context(
        db=db,
        current_user=current_user,
        portal=portal,
        academic_year=academic_year,
        target_faculty_email=target_faculty_email,
    )

    # Rate limit check
    allowed, retry_after = check_llm_rate_limit(current_user.email)
    if not allowed:
        try:
            await log_security_event(
                type="support_chat_rate_limited",
                title="Support Chat Rate Limited",
                detail=f"Rate limit hit on {ctx.portal} support chatbot (retry after {retry_after}s)",
                actor_email=current_user.email,
                meta={"portal": ctx.portal, "retry_after": retry_after},
                request=request,
            )
        except Exception:
            pass
        raise HTTPException(
            status_code=429,
            detail=f"You are sending messages too quickly. Please wait {retry_after} seconds and try again.",
        )

    # Optional BYOK override (zero persistence)
    byok_cfg = None
    if x_llm_byok_provider and x_llm_byok_key:
        llm_status = await get_llm_status(force_refresh=False)
        if not _can_use_byok(current_user, llm_status):
            raise HTTPException(status_code=403, detail="Personal BYOK keys are not enabled for this workspace.")
        byok_cfg = build_byok_config(
            provider=x_llm_byok_provider,
            api_key=x_llm_byok_key,
            model=x_llm_byok_model,
        )

    # Optional Ephemeral Document Attachment (NEVER persisted to disk or DB!)
    attachment_text = ""
    has_attachment = False
    if attachment is not None and attachment.filename:
        if not _is_doc_upload_enabled():
            raise HTTPException(status_code=403, detail="Document attachment upload is currently disabled by administrator.")
        raw_bytes = await attachment.read(MAX_ATTACHMENT_BYTES + 1)
        if len(raw_bytes) > MAX_ATTACHMENT_BYTES:
            raise HTTPException(status_code=400, detail="Attachment exceeds the 2 MB limit for chat extraction.")
        extracted, _ = extract_rubric_text(attachment.filename, raw_bytes)
        attachment_text = extracted[:MAX_ATTACHMENT_CHARS]
        has_attachment = True

    # Load existing scrubbed conversation history for continuity
    session_row = await _get_or_load_session_row(db, current_user.email, ctx.portal, ctx.form_family)
    history = _parse_messages(session_row.messages_json) if session_row else []

    try:
        result, provider_mode = await generate_support_chat_response(
            message=message,
            history=history,
            ctx=ctx,
            active_section_code=section_code,
            active_column_key=column_key,
            attachment_text=attachment_text,
            byok_config=byok_cfg,
            byok_provider_key=x_llm_byok_provider,
        )
    except HTTPException as exc:
        if exc.status_code == 400:
            try:
                await log_security_event(
                    type="support_chat_guardrail_blocked",
                    title="Support Chat Guardrail Blocked",
                    detail=f"Blocked unsafe prompt on {ctx.portal}:{ctx.form_family}",
                    actor_email=current_user.email,
                    meta={"portal": ctx.portal, "form_family": ctx.form_family},
                    request=request,
                )
            except Exception:
                pass
        raise
    except LlmUnavailableError:
        raise HTTPException(status_code=503, detail=UNAVAILABLE_USER_MESSAGE)
    except Exception:
        raise HTTPException(status_code=502, detail=DEFAULT_FRIENDLY_ERROR)

    # Persist STRICTLY PII-scrubbed turn to DB (NEVER store attachment text or BYOK keys!)
    user_display_msg = message + (" [Attached academic document for ephemeral extraction]" if has_attachment else "")
    new_user_entry = prepare_scrubbed_history_entry("user", user_display_msg, {"voice_used": bool(voice_used)})
    new_assistant_entry = prepare_scrubbed_history_entry(
        "assistant",
        result.reply,
        {
            "status": result.status,
            "guidance_points": result.guidance_points,
            "has_autofill": bool(result.autofill),
        },
    )
    updated_messages = (history + [new_user_entry, new_assistant_entry])[-MAX_PERSISTED_SUPPORT_MESSAGES:]

    now_utc = datetime.now(timezone.utc)
    if session_row is None:
        session_row = AiCopilotSession(
            id=str(uuid.uuid4()),
            owner_email=current_user.email.strip().lower(),
            portal=_session_portal_key(ctx.portal),
            title=f"{ctx.form_label} Support Chat"[:160],
            form_name=ctx.form_family,
            mode=ctx.role_mode,
            messages_json=json.dumps(updated_messages),
            latest_result_json=None,
            rubric_file_name=None,
            rubric_context_text=None,  # Strictly NEVER persist uploaded document text!
            turn_count=1,
            status=result.status,
            created_at=now_utc,
            updated_at=now_utc,
        )
        db.add(session_row)
    else:
        session_row.messages_json = json.dumps(updated_messages)
        session_row.rubric_file_name = None
        session_row.rubric_context_text = None
        session_row.turn_count = int(session_row.turn_count or 0) + 1
        session_row.status = result.status
        session_row.updated_at = now_utc

    await db.commit()

    latency_ms = int((time.perf_counter() - started) * 1000)
    try:
        await log_admin_action(
            type="support_chat_turn",
            title="Support Chatbot Interaction",
            detail=f"{ctx.display_role} support turn on {ctx.portal}:{ctx.form_family} ({result.status})",
            actor_email=current_user.email,
            meta={
                "portal": ctx.portal,
                "role_mode": ctx.role_mode,
                "form_family": ctx.form_family,
                "section_code": section_code or "",
                "status": result.status,
                "has_autofill": bool(result.autofill),
                "autofill_target": result.autofill.target_kind if result.autofill else "none",
                "voice_used": bool(voice_used),
                "has_attachment": has_attachment,
                "provider_mode": provider_mode,
                "latency_ms": latency_ms,
                "route_path": (route_path or "")[:120],
            },
            academic_year=academic_year,
            request=request,
        )
    except Exception:
        pass

    return {
        "session_id": session_row.id,
        "portal": ctx.portal,
        "role_mode": ctx.role_mode,
        "form_family": ctx.form_family,
        "form_label": ctx.form_label,
        "status": result.status,
        "reply": result.reply,
        "guidance_points": result.guidance_points,
        "autofill": result.autofill.model_dump() if result.autofill else None,
        "follow_up_prompts": result.follow_up_prompts,
        "provider_mode": provider_mode,
        "latency_ms": latency_ms,
        "messages": updated_messages,
    }


@router.post("/autofill-event")
async def record_autofill_event(
    payload: AutofillEventRequest,
    request: Request,
    current_user: CurrentUser,
    db: AsyncSession = Depends(get_db),
):
    """Monitoring telemetry when a user applies, confirms, or undoes an AI-filled draft."""
    try:
        await log_admin_action(
            type="support_chat_autofill_event",
            title="Support Chat Auto-Fill Action",
            detail=f"User {payload.action} AI auto-fill on {payload.portal}:{payload.section_code or 'general'}",
            actor_email=current_user.email,
            meta={
                "portal": payload.portal,
                "section_code": payload.section_code or "",
                "action": payload.action,
                "fields_count": payload.fields_count,
                "target_kind": payload.target_kind,
            },
            request=request,
        )
    except Exception:
        pass
    return {"recorded": True}
