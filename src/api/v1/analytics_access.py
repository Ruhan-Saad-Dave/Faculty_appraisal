from datetime import datetime, timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.core import AnalyticsAccessPolicy
from src.setup.activity_logger import log_admin_action
from src.setup.database import get_db
from src.setup.dependencies import CurrentUser, normalize_role

router = APIRouter(tags=["Analytics Access"])

VALID_SCOPES = ("all", "division", "school", "department")

# Ordered list of leadership/admin roles configurable by Super Admin
MANAGED_ANALYTICS_ROLES = (
    {
        "role": "super_admin",
        "label": "Super Admin",
        "description": "Full platform administrator (permanently enabled so admins cannot lock themselves out).",
        "default_enabled": True,
        "default_scope": "all",
        "locked_on": True,
    },
    {
        "role": "admin",
        "label": "Admin",
        "description": "PBAS portal administrators managing cycles, forms, and reports.",
        "default_enabled": True,
        "default_scope": "all",
        "locked_on": False,
    },
    {
        "role": "hr",
        "label": "HR",
        "description": "Human Resources leadership generating institutional appraisal reports.",
        "default_enabled": True,
        "default_scope": "all",
        "locked_on": False,
    },
    {
        "role": "vc",
        "label": "Vice Chancellor (VC)",
        "description": "University leadership overseeing all schools and final evaluations.",
        "default_enabled": False,
        "default_scope": "all",
        "locked_on": False,
    },
    {
        "role": "registrar",
        "label": "Registrar",
        "description": "Non-teaching and institutional governance oversight.",
        "default_enabled": False,
        "default_scope": "all",
        "locked_on": False,
    },
    {
        "role": "dean",
        "label": "Dean",
        "description": "Division head (Engineering or Non-Engineering schools).",
        "default_enabled": False,
        "default_scope": "division",
        "locked_on": False,
    },
    {
        "role": "director",
        "label": "School Director",
        "description": "Head of a specific school (recommended scope: Own School Only).",
        "default_enabled": False,
        "default_scope": "school",
        "locked_on": False,
    },
    {
        "role": "hod",
        "label": "Head of Department (HOD)",
        "description": "Department head (recommended scope: Own Department Only).",
        "default_enabled": False,
        "default_scope": "department",
        "locked_on": False,
    },
)

MANAGED_ROLE_MAP = {item["role"]: item for item in MANAGED_ANALYTICS_ROLES}
LOCKED_ON_ROLES = frozenset({"super_admin"})
PERMANENTLY_BLOCKED_ROLES = frozenset({"faculty", "non_teaching_staff", "staff", "reporting_officer"})


async def ensure_default_policies(db: AsyncSession) -> dict[str, AnalyticsAccessPolicy]:
    """Ensure every managed role has a row in analytics_access_policies."""
    res = await db.execute(select(AnalyticsAccessPolicy))
    existing = {row.role: row for row in res.scalars().all()}

    inserted = False
    for meta in MANAGED_ANALYTICS_ROLES:
        role = meta["role"]
        if role not in existing:
            row = AnalyticsAccessPolicy(
                role=role,
                enabled=meta["default_enabled"],
                scope=meta["default_scope"],
                updated_by="system_seed",
                updated_at=datetime.now(timezone.utc),
            )
            db.add(row)
            existing[role] = row
            inserted = True

    # Enforce safety invariant: super_admin is never disabled
    if "super_admin" in existing and not existing["super_admin"].enabled:
        existing["super_admin"].enabled = True
        existing["super_admin"].scope = "all"
        inserted = True

    if inserted:
        await db.commit()
    return existing


def _serialize_policy(meta: dict, row: AnalyticsAccessPolicy) -> dict:
    return {
        "role": meta["role"],
        "label": meta["label"],
        "description": meta["description"],
        "enabled": True if meta["locked_on"] else bool(row.enabled),
        "scope": "all" if meta["locked_on"] else (row.scope or meta["default_scope"]),
        "default_scope": meta["default_scope"],
        "locked_on": meta["locked_on"],
        "updated_by": row.updated_by,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _check_admin_read(current_user) -> None:
    if not any(r in current_user.roles for r in ("admin", "super_admin")):
        raise HTTPException(status_code=403, detail="Admin role required")


def _check_super_admin_write(current_user) -> None:
    if "super_admin" not in current_user.roles:
        raise HTTPException(
            status_code=403,
            detail="Only Super Admin can modify Analytics Portal access policies",
        )


class PolicyItemUpdate(BaseModel):
    role: str = Field(..., min_length=1, max_length=50)
    enabled: bool
    scope: str = Field(default="school", min_length=1, max_length=30)


class AnalyticsPolicyUpdateRequest(BaseModel):
    policies: List[PolicyItemUpdate] = Field(..., min_length=1)


# ---------------------------------------------------------------------------
# Self-check endpoint (used by pbas_admin & future Appraisal-form-2.0 buttons)
# ---------------------------------------------------------------------------

@router.get("/analytics-access/me")
async def get_my_analytics_access(
    current_user: CurrentUser,
    db: AsyncSession = Depends(get_db),
):
    """
    Returns whether the currently authenticated user is allowed to launch
    the Analytics Portal and what data scope applies to them.
    """
    policies = await ensure_default_policies(db)
    user_roles = [normalize_role(r) for r in (current_user.roles or [])]

    # Pick the highest-privilege enabled policy matching any of the user's roles
    scope_priority = {"all": 4, "division": 3, "school": 2, "department": 1}
    matched_role: Optional[str] = None
    matched_scope: Optional[str] = None

    for role in user_roles:
        if role in PERMANENTLY_BLOCKED_ROLES:
            continue
        row = policies.get(role)
        if row and (row.enabled or role in LOCKED_ON_ROLES):
            candidate_scope = "all" if role in LOCKED_ON_ROLES else (row.scope or "school")
            if matched_scope is None or scope_priority.get(candidate_scope, 0) > scope_priority.get(matched_scope, 0):
                matched_role = role
                matched_scope = candidate_scope

    primary_role = matched_role or (user_roles[0] if user_roles else "faculty")
    return {
        "allowed": matched_role is not None,
        "role": primary_role,
        "scope": matched_scope,
        "school": current_user.school,
        "department": current_user.department,
    }


# ---------------------------------------------------------------------------
# Admin read & Super Admin write endpoints
# ---------------------------------------------------------------------------

@router.get("/admin/analytics-access")
async def list_analytics_access_policies(
    current_user: CurrentUser,
    db: AsyncSession = Depends(get_db),
):
    """Return the full Analytics Portal access & data-scope policy matrix."""
    _check_admin_read(current_user)
    policies = await ensure_default_policies(db)
    return {
        "policies": [_serialize_policy(meta, policies[meta["role"]]) for meta in MANAGED_ANALYTICS_ROLES],
        "valid_scopes": list(VALID_SCOPES),
        "locked_on": sorted(LOCKED_ON_ROLES),
        "permanently_blocked": ["faculty", "non_teaching_staff"],
        "can_edit": "super_admin" in current_user.roles,
    }


@router.put("/admin/analytics-access")
async def update_analytics_access_policies(
    payload: AnalyticsPolicyUpdateRequest,
    request: Request,
    current_user: CurrentUser,
    db: AsyncSession = Depends(get_db),
):
    """Update role access toggles & data scopes for the Analytics Portal (Super Admin only)."""
    _check_super_admin_write(current_user)
    policies = await ensure_default_policies(db)

    now = datetime.now(timezone.utc)
    changed_summary: list[dict] = []

    for item in payload.policies:
        role = normalize_role(item.role)
        scope = (item.scope or "").strip().lower()

        if role in PERMANENTLY_BLOCKED_ROLES:
            raise HTTPException(
                status_code=400,
                detail=f"Role '{role}' is permanently blocked from accessing confidential HR & institutional analytics.",
            )
        if role not in MANAGED_ROLE_MAP:
            raise HTTPException(
                status_code=400,
                detail=f"Unknown or unmanaged analytics role: '{item.role}'",
            )
        if scope not in VALID_SCOPES:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid scope '{item.scope}'. Must be one of: {', '.join(VALID_SCOPES)}",
            )
        if role in LOCKED_ON_ROLES and not item.enabled:
            raise HTTPException(
                status_code=400,
                detail="Super Admin access cannot be disabled to prevent administrative lockout.",
            )

        row = policies[role]
        new_enabled = True if role in LOCKED_ON_ROLES else bool(item.enabled)
        new_scope = "all" if role in LOCKED_ON_ROLES else scope

        if row.enabled != new_enabled or row.scope != new_scope:
            changed_summary.append({
                "role": role,
                "from": {"enabled": bool(row.enabled), "scope": row.scope},
                "to": {"enabled": new_enabled, "scope": new_scope},
            })
            row.enabled = new_enabled
            row.scope = new_scope
            row.updated_by = current_user.email
            row.updated_at = now

    await db.commit()

    if changed_summary:
        role_names = ", ".join(
            f"{c['role']}={'ON' if c['to']['enabled'] else 'OFF'}({c['to']['scope']})"
            for c in changed_summary
        )
        await log_admin_action(
            type="analytics_access_updated",
            title="Analytics Portal access policy updated",
            detail=f"{current_user.email} updated Analytics access policy: {role_names}",
            actor_email=current_user.email,
            request=request,
            meta={"changes": changed_summary, "actor_role": current_user.appraisal_role},
        )

    return {
        "status": "updated",
        "changed_count": len(changed_summary),
        "policies": [_serialize_policy(meta, policies[meta["role"]]) for meta in MANAGED_ANALYTICS_ROLES],
        "valid_scopes": list(VALID_SCOPES),
        "locked_on": sorted(LOCKED_ON_ROLES),
        "permanently_blocked": ["faculty", "non_teaching_staff"],
        "can_edit": True,
    }
