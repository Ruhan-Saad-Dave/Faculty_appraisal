"""
Automated Research & Proof Document Verification + Higher-Authority Flagging API:
  - GET  /api/v1/verification/faculty  : List all reviewable research entries & attached proofs
                                         for a faculty member + year, merged with confidence scores & flags.
  - POST /api/v1/verification/run      : Run automated verification (Crossref + OpenAlex + PDF/DOCX proof
                                         cross-check) on 1 entry or all entries for a faculty member.
  - POST /api/v1/verification/flag     : Higher authority flags a specific document/entry with reason & note.
  - POST /api/v1/verification/unflag   : Higher authority resolves/clears a document flag.

Security Guarantees:
  - Strictly restricted to authorized reviewers (`hod`, `center_head`, `director`, `dean`, `vc`,
    `registrar`, `admin`, `super_admin`). Regular `faculty`/`staff` receive `HTTP 403`.
  - Anti-IDOR hierarchy enforcement: HODs & Directors can only inspect/verify/flag faculty within
    their own assigned school (and department for HODs).
  - Every verification run, flag, and resolution is permanently logged to `activity_logs`.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from typing import Any, Optional
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.core import (
    AppraisalDocument,
    AppraisalSnapshot,
    CustomSectionRow,
    FacultyProfile,
    ResearchVerification,
)
from src.models.part_b import (
    Award,
    BookPublication,
    Conference,
    ExternalResearchProject,
    JournalPublication,
    Patent,
    ResearchProject,
)
from src.setup.activity_logger import log_admin_action
from src.setup.database import get_db
from src.setup.dependencies import CurrentUser
from src.setup.research_verifier import verify_research_entry

router = APIRouter(prefix="/verification", tags=["Research & Proof Verification"])

REVIEWER_ROLES = frozenset({
    "hod", "center_head", "director", "dean", "vc", "registrar", "admin", "super_admin",
})
INSTITUTIONAL_ROLES = frozenset({"dean", "vc", "registrar", "admin", "super_admin"})

FLAG_REASON_OPTIONS = [
    "Attachment Mismatch",
    "Unverified Publication",
    "Author Not Listed",
    "Suspected Predatory / Unlisted Venue",
    "Missing or Corrupt Proof",
    "Duplicate Entry",
    "Other",
]


def _get_caller_roles(current_user: CurrentUser) -> set[str]:
    roles = {str(r).strip().lower() for r in (getattr(current_user, "roles", None) or []) if r}
    primary = str(getattr(current_user, "appraisal_role", "") or "").strip().lower()
    if primary:
        roles.add(primary)
    return roles


async def _require_reviewer_for_faculty(
    current_user: CurrentUser,
    db: AsyncSession,
    faculty_email: str,
) -> tuple[FacultyProfile, FacultyProfile, str]:
    """Verify caller is a higher-authority reviewer permitted to review `faculty_email`."""
    caller_roles = _get_caller_roles(current_user)
    allowed_roles = caller_roles & REVIEWER_ROLES
    if not allowed_roles:
        raise HTTPException(
            status_code=403,
            detail="Only reviewing authorities (HOD, Director, Dean, VC, Registrar, or Admin) can verify or flag documents.",
        )

    res_caller = await db.execute(
        select(FacultyProfile).where(func.lower(FacultyProfile.email) == current_user.email.strip().lower())
    )
    caller_profile = res_caller.scalar_one_or_none()

    res_fac = await db.execute(
        select(FacultyProfile).where(func.lower(FacultyProfile.email) == faculty_email.strip().lower())
    )
    faculty_profile = res_fac.scalar_one_or_none()
    if faculty_profile is None:
        raise HTTPException(status_code=404, detail="Faculty member not found.")

    # Scope / Anti-IDOR enforcement for school/department-level reviewers
    if not (caller_roles & INSTITUTIONAL_ROLES):
        caller_school = (caller_profile.school if caller_profile else "").strip().lower() if caller_profile and caller_profile.school else ""
        fac_school = (faculty_profile.school or "").strip().lower()
        if caller_school and fac_school and caller_school != fac_school:
            raise HTTPException(
                status_code=403,
                detail="Access denied: this faculty member is outside your school review scope.",
            )
        if "hod" in allowed_roles and "director" not in allowed_roles:
            caller_dept = (caller_profile.department or "").strip().lower() if caller_profile else ""
            fac_dept = (faculty_profile.department or "").strip().lower()
            if caller_dept and fac_dept and caller_dept != fac_dept:
                raise HTTPException(
                    status_code=403,
                    detail="Access denied: this faculty member is outside your department review scope.",
                )

    # Pick highest display role label
    for role_pref in ("super_admin", "admin", "vc", "registrar", "dean", "director", "center_head", "hod"):
        if role_pref in allowed_roles:
            return caller_profile or faculty_profile, faculty_profile, role_pref
    return caller_profile or faculty_profile, faculty_profile, next(iter(allowed_roles))


def _safe_json(raw: Optional[str], default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def _match_document(
    docs: list[AppraisalDocument],
    *,
    doc_key_prefixes: tuple[str, ...],
    section_keywords: tuple[str, ...],
    row_index: int,
) -> Optional[AppraisalDocument]:
    # 1. Exact doc_key match (e.g., `jour-0`, `book-1`, `pat-0`, `conf-2`)
    for pref in doc_key_prefixes:
        target = f"{pref}-{row_index}".lower()
        for d in docs:
            if (d.doc_key or "").strip().lower() == target:
                return d
    # 2. Section + row_no match
    for d in docs:
        sec_low = f"{d.section or ''} {d.section_title or ''}".lower()
        if any(k in sec_low for k in section_keywords) and d.row_no in (row_index, row_index + 1):
            return d
    return None


async def _collect_faculty_verifiable_entries(
    db: AsyncSession,
    faculty_email: str,
    academic_year: str,
) -> list[dict[str, Any]]:
    """
    Collect all reviewable research entries & attached proof documents for (faculty_email, academic_year)
    across built-in Part B tables, AppraisalSnapshot fallback, Dynamic CustomSectionRows, and AppraisalDocuments.
    """
    em_low = faculty_email.strip().lower()
    ay = academic_year.strip()

    docs_res = await db.execute(
        select(AppraisalDocument).where(
            func.lower(AppraisalDocument.faculty_email) == em_low,
            AppraisalDocument.academic_year == ay,
        )
    )
    docs = list(docs_res.scalars().all())
    matched_doc_ids: set[str] = set()

    entries: list[dict[str, Any]] = []

    def _add_entry(
        *,
        entry_type: str,
        entry_key: str,
        title: str,
        venue: str,
        identifier: str,
        doc: Optional[AppraisalDocument],
    ) -> None:
        if doc is not None:
            matched_doc_ids.add(str(doc.id))
        entries.append({
            "entry_type": entry_type,
            "entry_key": entry_key,
            "title": (title or "").strip()[:400],
            "venue_or_publisher": (venue or "").strip()[:300],
            "identifier": (identifier or "").strip()[:200],
            "attachment_name": doc.file_name if doc else None,
            "attachment_doc_key": doc.doc_key if doc else None,
            "attachment_file_url": doc.file_url if doc else None,
            "attachment_storage_path": doc.storage_path if doc else None,
        })

    # 1. Built-in Part B SQL tables
    table_specs = [
        (JournalPublication, "journal", ("jour", "journal", "journals"), ("journal", "publication"), lambda r: (r.title or "", r.journal or "", r.issn or "")),
        (BookPublication, "book", ("book", "books"), ("book",), lambda r: (r.title or r.book or "", r.publisher or r.book or "", r.isbn or r.issn or "")),
        (Conference, "conference", ("conf", "conference", "conferences"), ("conference",), lambda r: (r.title or "", r.organization or r.type or "", r.level or "")),
        (Patent, "patent", ("pat", "patent", "patents"), ("patent", "ipr"), lambda r: (r.title or "", r.scope or r.type or "", r.file_no or "")),
        (ResearchProject, "project", ("proj", "project", "projects"), ("project",), lambda r: (r.title or "", r.agency or "", r.project_status or "")),
        (ExternalResearchProject, "project", ("extproj", "external_project"), ("external", "funded"), lambda r: (r.title or "", r.agency or "", r.project_status or "")),
        (Award, "award", ("award", "awards"), ("award",), lambda r: (r.title or "", r.agency or "", r.level or "")),
    ]

    for model_cls, e_type, prefixes, sec_kws, extractor in table_specs:
        res = await db.execute(
            select(model_cls).where(
                func.lower(model_cls.faculty_email) == em_low,
                model_cls.academic_year == ay,
            ).order_by(model_cls.row_no)
        )
        rows = list(res.scalars().all())
        for idx, row in enumerate(rows):
            title, venue, ident = extractor(row)
            if not (title.strip() or venue.strip() or ident.strip()):
                continue
            r_idx = row.row_no if row.row_no is not None else idx
            doc = _match_document(docs, doc_key_prefixes=prefixes, section_keywords=sec_kws, row_index=r_idx)
            _add_entry(
                entry_type=e_type,
                entry_key=f"{e_type}:{row.id}",
                title=title,
                venue=venue,
                identifier=ident,
                doc=doc,
            )

    # 2. Snapshot Part B fallback (if Part B rows were stored inside AppraisalSnapshot payload JSON)
    if not entries:
        snap_res = await db.execute(
            select(AppraisalSnapshot).where(
                func.lower(AppraisalSnapshot.faculty_email) == em_low,
                AppraisalSnapshot.academic_year == ay,
            ).order_by(AppraisalSnapshot.updated_at.desc())
        )
        snap = snap_res.scalars().first()
        payload = snap.payload if snap and isinstance(snap.payload, dict) else {}
        form_data = payload.get("form") if isinstance(payload.get("form"), dict) else payload
        snap_lists = [
            ("journals", "journal", ("jour", "journal"), ("journal",), lambda r: (r.get("title") or "", r.get("journal") or "", r.get("issn") or r.get("doi") or "")),
            ("books", "book", ("book",), ("book",), lambda r: (r.get("title") or r.get("book") or "", r.get("publisher") or "", r.get("isbn") or r.get("issn") or "")),
            ("confs", "conference", ("conf",), ("conference",), lambda r: (r.get("title") or "", r.get("organization") or "", r.get("level") or "")),
            ("patents", "patent", ("pat",), ("patent",), lambda r: (r.get("title") or "", r.get("scope") or "", r.get("fileNo") or r.get("file_no") or "")),
        ]
        for list_key, e_type, prefixes, sec_kws, extractor in snap_lists:
            arr = form_data.get(list_key) if isinstance(form_data, dict) else None
            if not isinstance(arr, list):
                continue
            for idx, item in enumerate(arr):
                if not isinstance(item, dict):
                    continue
                title, venue, ident = extractor(item)
                if not (str(title).strip() or str(venue).strip() or str(ident).strip()):
                    continue
                doc = _match_document(docs, doc_key_prefixes=prefixes, section_keywords=sec_kws, row_index=idx)
                _add_entry(
                    entry_type=e_type,
                    entry_key=f"snap_{e_type}:{idx}",
                    title=str(title),
                    venue=str(venue),
                    identifier=str(ident),
                    doc=doc,
                )

    # 3. Dynamic Form CustomSectionRow entries (that contain research/publication or proof fields)
    csr_res = await db.execute(
        select(CustomSectionRow).where(
            func.lower(CustomSectionRow.faculty_email) == em_low,
            CustomSectionRow.academic_year == ay,
        ).order_by(CustomSectionRow.section_code, CustomSectionRow.row_no)
    )
    for row in csr_res.scalars().all():
        vals = row.custom_fields if isinstance(row.custom_fields, dict) else {}
        if not vals:
            continue
        title = ""
        venue = ""
        ident = ""
        for k, v in vals.items():
            if not v or not isinstance(v, (str, int, float)):
                continue
            sv = str(v).strip()
            kl = str(k).lower()
            if not title and any(w in kl for w in ("title", "paper", "publication", "project", "patent", "activity", "name", "topic")):
                title = sv
            elif not venue and any(w in kl for w in ("journal", "publisher", "agency", "organization", "indexing", "venue")):
                venue = sv
            elif not ident and any(w in kl for w in ("doi", "issn", "isbn", "file", "grant", "year")):
                ident = sv
        if not title:
            continue
        sec_low = f"{row.section_code or ''} {row.section_title or ''}".lower()
        e_type = (
            "journal" if any(w in sec_low for w in ("journal", "publication", "paper"))
            else ("book" if "book" in sec_low
                  else ("patent" if "patent" in sec_low
                        else ("conference" if "conference" in sec_low else "dynamic_row")))
        )
        doc = None
        for d in docs:
            if (d.doc_key or "").startswith(f"{row.section_code}-") and d.doc_key.endswith(f"-{row.row_no}"):
                doc = d
                break
        if doc is None:
            doc = _match_document(docs, doc_key_prefixes=(row.section_code or "custom",), section_keywords=(sec_low[:20],), row_index=row.row_no or 0)
        _add_entry(
            entry_type=e_type,
            entry_key=f"dyn:{row.id}",
            title=title,
            venue=venue,
            identifier=ident,
            doc=doc,
        )

    # 4. Any remaining standalone uploaded AppraisalDocuments not already linked above (so EVERY document can be verified & flagged!)
    for doc in docs:
        if str(doc.id) in matched_doc_ids:
            continue
        _add_entry(
            entry_type="document",
            entry_key=f"doc:{doc.id}",
            title=doc.section_title or doc.section or doc.file_name,
            venue=doc.section or "",
            identifier=doc.doc_key or "",
            doc=doc,
        )

    return entries


def _serialize_verification_row(
    entry: dict[str, Any],
    saved: Optional[ResearchVerification],
) -> dict[str, Any]:
    return {
        "entry_type": entry["entry_type"],
        "entry_key": entry["entry_key"],
        "title": entry["title"] or (saved.title if saved else ""),
        "venue_or_publisher": entry["venue_or_publisher"] or (saved.venue_or_publisher if saved else ""),
        "identifier": entry["identifier"] or (saved.identifier if saved else ""),
        "attachment_name": entry["attachment_name"] or (saved.attachment_name if saved else None),
        "attachment_doc_key": entry["attachment_doc_key"] or (saved.attachment_doc_key if saved else None),
        "attachment_file_url": entry.get("attachment_file_url"),
        "status": saved.status if saved else "pending",
        "confidence_score": int(saved.confidence_score) if saved else 0,
        "checks": _safe_json(saved.checks_json, []) if saved else [],
        "registry_source": saved.registry_source if saved else None,
        "registry_match": _safe_json(saved.registry_match_json, None) if saved else None,
        "verified_at": saved.verified_at.isoformat() if (saved and saved.verified_at) else None,
        "verified_by": saved.verified_by if saved else None,
        "is_flagged": bool(saved.is_flagged) if saved else False,
        "flag_reason": saved.flag_reason if saved else None,
        "flag_note": saved.flag_note if saved else None,
        "flagged_by": saved.flagged_by if saved else None,
        "flagged_by_role": saved.flagged_by_role if saved else None,
        "flagged_at": saved.flagged_at.isoformat() if (saved and saved.flagged_at) else None,
        "flag_resolved_by": saved.flag_resolved_by if saved else None,
        "flag_resolved_at": saved.flag_resolved_at.isoformat() if (saved and saved.flag_resolved_at) else None,
    }


def _build_summary(items: list[dict[str, Any]]) -> dict[str, Any]:
    verified = sum(1 for x in items if x["status"] == "verified")
    partial = sum(1 for x in items if x["status"] == "partial_match")
    unverified = sum(1 for x in items if x["status"] == "unverified")
    pending = sum(1 for x in items if x["status"] == "pending")
    flagged = sum(1 for x in items if x["is_flagged"])
    scored = [x["confidence_score"] for x in items if x["status"] != "pending"]
    avg_conf = round(sum(scored) / len(scored), 1) if scored else 0.0
    return {
        "total_entries": len(items),
        "verified_count": verified,
        "partial_count": partial,
        "unverified_count": unverified,
        "pending_count": pending,
        "flagged_count": flagged,
        "avg_confidence": avg_conf,
    }


async def _load_saved_map(
    db: AsyncSession,
    faculty_email: str,
    academic_year: str,
) -> dict[tuple[str, str], ResearchVerification]:
    res = await db.execute(
        select(ResearchVerification).where(
            func.lower(ResearchVerification.faculty_email) == faculty_email.strip().lower(),
            ResearchVerification.academic_year == academic_year.strip(),
        )
    )
    return {(r.entry_type, r.entry_key): r for r in res.scalars().all()}


class RunVerificationRequest(BaseModel):
    faculty_email: str = Field(..., min_length=3, max_length=255)
    academic_year: str = Field(..., min_length=4, max_length=32)
    entry_type: Optional[str] = Field(default=None, max_length=40)
    entry_key: Optional[str] = Field(default=None, max_length=160)
    verify_all: bool = False


class FlagDocumentRequest(BaseModel):
    faculty_email: str = Field(..., min_length=3, max_length=255)
    academic_year: str = Field(..., min_length=4, max_length=32)
    entry_type: str = Field(..., min_length=2, max_length=40)
    entry_key: str = Field(..., min_length=2, max_length=160)
    flag_reason: str = Field(..., min_length=2, max_length=120)
    flag_note: Optional[str] = Field(default="", max_length=1000)


class UnflagDocumentRequest(BaseModel):
    faculty_email: str = Field(..., min_length=3, max_length=255)
    academic_year: str = Field(..., min_length=4, max_length=32)
    entry_type: str = Field(..., min_length=2, max_length=40)
    entry_key: str = Field(..., min_length=2, max_length=160)
    resolution_note: Optional[str] = Field(default="", max_length=500)


@router.get("/faculty")
async def get_faculty_verifications(
    current_user: CurrentUser,
    faculty_email: str = Query(..., min_length=3, max_length=255),
    academic_year: str = Query(..., min_length=4, max_length=32),
    db: AsyncSession = Depends(get_db),
):
    """Return all verifiable research entries & uploaded proofs for a faculty member with confidence scores & flags."""
    _, fac_profile, caller_role = await _require_reviewer_for_faculty(current_user, db, faculty_email)
    entries = await _collect_faculty_verifiable_entries(db, fac_profile.email, academic_year)
    saved_map = await _load_saved_map(db, fac_profile.email, academic_year)
    items = [_serialize_verification_row(e, saved_map.get((e["entry_type"], e["entry_key"]))) for e in entries]
    return {
        "faculty_email": fac_profile.email,
        "faculty_name": fac_profile.full_name,
        "academic_year": academic_year,
        "reviewer_role": caller_role,
        "flag_reason_options": FLAG_REASON_OPTIONS,
        "summary": _build_summary(items),
        "items": items,
    }


@router.post("/run")
async def run_automated_verification(
    payload: RunVerificationRequest,
    request: Request,
    current_user: CurrentUser,
    db: AsyncSession = Depends(get_db),
):
    """Run automated verification (Crossref + OpenAlex + uploaded attachment cross-check) on 1 or all entries."""
    _, fac_profile, caller_role = await _require_reviewer_for_faculty(current_user, db, payload.faculty_email)
    entries = await _collect_faculty_verifiable_entries(db, fac_profile.email, payload.academic_year)

    if payload.verify_all or (not payload.entry_key):
        targets = entries
    else:
        targets = [
            e for e in entries
            if e["entry_key"] == payload.entry_key and (not payload.entry_type or e["entry_type"] == payload.entry_type)
        ]
        if not targets:
            raise HTTPException(status_code=404, detail="Matching research entry or proof document not found.")

    saved_map = await _load_saved_map(db, fac_profile.email, payload.academic_year)
    now = datetime.now(timezone.utc)

    for entry in targets:
        result = await verify_research_entry(
            entry_type=entry["entry_type"],
            faculty_name=fac_profile.full_name,
            faculty_email=fac_profile.email,
            academic_year=payload.academic_year,
            title=entry["title"],
            venue_or_publisher=entry["venue_or_publisher"],
            identifier=entry["identifier"],
            attachment_name=entry["attachment_name"],
            attachment_storage_path=entry["attachment_storage_path"],
            attachment_file_url=entry["attachment_file_url"],
        )

        key = (entry["entry_type"], entry["entry_key"])
        row = saved_map.get(key)
        if row is None:
            row = ResearchVerification(
                id=str(uuid.uuid4()),
                faculty_email=fac_profile.email.strip().lower(),
                academic_year=payload.academic_year.strip(),
                entry_type=entry["entry_type"],
                entry_key=entry["entry_key"],
                created_at=now,
            )
            db.add(row)
            saved_map[key] = row

        row.title = entry["title"]
        row.venue_or_publisher = entry["venue_or_publisher"]
        row.identifier = result.get("detected_doi") or entry["identifier"]
        row.attachment_name = entry["attachment_name"]
        row.attachment_doc_key = entry["attachment_doc_key"]
        row.status = result["status"]
        row.confidence_score = int(result["confidence_score"])
        row.checks_json = json.dumps(result["checks"])
        row.registry_source = result["registry_source"]
        row.registry_match_json = json.dumps(result["registry_match"]) if result.get("registry_match") else None
        row.verified_at = now
        row.verified_by = current_user.email
        row.updated_at = now

    await db.commit()

    items = [_serialize_verification_row(e, saved_map.get((e["entry_type"], e["entry_key"]))) for e in entries]
    summary = _build_summary(items)

    await log_admin_action(
        type="research_verification_run",
        title="Automated Research & Proof Verification Run",
        detail=(
            f"{current_user.email} ({caller_role}) verified {len(targets)} entr{'y' if len(targets) == 1 else 'ies'} "
            f"for {fac_profile.email} ({payload.academic_year}) — avg confidence {summary['avg_confidence']}%"
        ),
        actor_email=current_user.email,
        academic_year=payload.academic_year,
        request=request,
        meta={
            "faculty_email": fac_profile.email,
            "reviewer_role": caller_role,
            "entries_verified": len(targets),
            "avg_confidence": summary["avg_confidence"],
            "verified_count": summary["verified_count"],
            "unverified_count": summary["unverified_count"],
        },
    )

    return {
        "faculty_email": fac_profile.email,
        "faculty_name": fac_profile.full_name,
        "academic_year": payload.academic_year,
        "reviewer_role": caller_role,
        "flag_reason_options": FLAG_REASON_OPTIONS,
        "summary": summary,
        "items": items,
    }


@router.post("/flag")
async def flag_document_entry(
    payload: FlagDocumentRequest,
    request: Request,
    current_user: CurrentUser,
    db: AsyncSession = Depends(get_db),
):
    """Higher authority flags a specific research entry or proof document with a reason and reviewer note."""
    _, fac_profile, caller_role = await _require_reviewer_for_faculty(current_user, db, payload.faculty_email)
    entries = await _collect_faculty_verifiable_entries(db, fac_profile.email, payload.academic_year)
    match_entry = next(
        (e for e in entries if e["entry_type"] == payload.entry_type and e["entry_key"] == payload.entry_key),
        None,
    )
    if match_entry is None:
        raise HTTPException(status_code=404, detail="Target research entry or document not found.")

    saved_map = await _load_saved_map(db, fac_profile.email, payload.academic_year)
    key = (payload.entry_type, payload.entry_key)
    now = datetime.now(timezone.utc)

    row = saved_map.get(key)
    if row is None:
        row = ResearchVerification(
            id=str(uuid.uuid4()),
            faculty_email=fac_profile.email.strip().lower(),
            academic_year=payload.academic_year.strip(),
            entry_type=payload.entry_type,
            entry_key=payload.entry_key,
            title=match_entry["title"],
            venue_or_publisher=match_entry["venue_or_publisher"],
            identifier=match_entry["identifier"],
            attachment_name=match_entry["attachment_name"],
            attachment_doc_key=match_entry["attachment_doc_key"],
            status="pending",
            confidence_score=0,
            checks_json="[]",
            created_at=now,
        )
        db.add(row)
        saved_map[key] = row

    row.is_flagged = True
    row.flag_reason = payload.flag_reason.strip()[:120]
    row.flag_note = (payload.flag_note or "").strip()[:1000]
    row.flagged_by = current_user.email
    row.flagged_by_role = caller_role
    row.flagged_at = now
    row.flag_resolved_by = None
    row.flag_resolved_at = None
    row.updated_at = now
    await db.commit()

    await log_admin_action(
        type="document_flagged",
        title="Reviewer Flagged Research / Proof Document",
        detail=(
            f"{current_user.email} ({caller_role}) flagged '{match_entry['title'][:80]}' "
            f"for {fac_profile.email} — Reason: {row.flag_reason}"
        ),
        actor_email=current_user.email,
        academic_year=payload.academic_year,
        request=request,
        meta={
            "faculty_email": fac_profile.email,
            "reviewer_role": caller_role,
            "entry_type": payload.entry_type,
            "entry_key": payload.entry_key,
            "flag_reason": row.flag_reason,
            "attachment_name": match_entry["attachment_name"],
        },
    )

    items = [_serialize_verification_row(e, saved_map.get((e["entry_type"], e["entry_key"]))) for e in entries]
    return {
        "flagged": True,
        "item": _serialize_verification_row(match_entry, row),
        "summary": _build_summary(items),
        "items": items,
    }


@router.post("/unflag")
async def unflag_document_entry(
    payload: UnflagDocumentRequest,
    request: Request,
    current_user: CurrentUser,
    db: AsyncSession = Depends(get_db),
):
    """Higher authority resolves/clears a flag on a specific research entry or proof document."""
    _, fac_profile, caller_role = await _require_reviewer_for_faculty(current_user, db, payload.faculty_email)
    saved_map = await _load_saved_map(db, fac_profile.email, payload.academic_year)
    row = saved_map.get((payload.entry_type, payload.entry_key))
    if row is None:
        raise HTTPException(status_code=404, detail="Flagged document record not found.")

    now = datetime.now(timezone.utc)
    prev_reason = row.flag_reason
    row.is_flagged = False
    row.flag_resolved_by = current_user.email
    row.flag_resolved_at = now
    if payload.resolution_note and payload.resolution_note.strip():
        row.flag_note = f"{row.flag_note or ''}\n[Resolved by {current_user.email}]: {payload.resolution_note.strip()}".strip()[:1000]
    row.updated_at = now
    await db.commit()

    await log_admin_action(
        type="document_flag_resolved",
        title="Reviewer Resolved Document Flag",
        detail=(
            f"{current_user.email} ({caller_role}) cleared flag ('{prev_reason}') on "
            f"'{(row.title or row.entry_key)[:80]}' for {fac_profile.email}"
        ),
        actor_email=current_user.email,
        academic_year=payload.academic_year,
        request=request,
        meta={
            "faculty_email": fac_profile.email,
            "reviewer_role": caller_role,
            "entry_type": payload.entry_type,
            "entry_key": payload.entry_key,
            "previous_reason": prev_reason,
        },
    )

    entries = await _collect_faculty_verifiable_entries(db, fac_profile.email, payload.academic_year)
    items = [_serialize_verification_row(e, saved_map.get((e["entry_type"], e["entry_key"]))) for e in entries]
    return {
        "flagged": False,
        "summary": _build_summary(items),
        "items": items,
    }
