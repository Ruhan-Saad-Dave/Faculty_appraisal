"""
Admin-only Pluggable Local LLM Endpoints:
  - GET  /api/v1/admin/llm/status      : Connection & configuration status (no secrets).
  - POST /api/v1/admin/llm/draft-form  : Draft a validated Dynamic Form schema from a
                                         prompt and/or uploaded PDF/DOCX/TXT rubric.
                                         NEVER mutates the live DB — returns a draft
                                         for Admin review & preview in DynamicFormPage!
"""
from __future__ import annotations

import json
import re
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from src.setup.activity_logger import log_admin_action
from src.setup.database import get_db
from src.setup.dependencies import CurrentUser
from src.setup.document_extractor import extract_rubric_text
from src.setup.llm_client import (
    LlmUnavailableError,
    UNAVAILABLE_USER_MESSAGE,
    generate_structured_json,
    get_llm_status,
)

router = APIRouter(prefix="/admin/llm", tags=["Admin AI / Local LLM"])

ALLOWED_COLUMN_TYPES = (
    "text",
    "textarea",
    "number",
    "integer",
    "date",
    "dropdown",
    "conditionalText",
    "checkbox",
    "file",
)

ALLOWED_COLORS = ("#3b82f6", "#a78bfa", "#34d399", "#fbbf24", "#fb923c", "#f472b6", "#22d3ee", "#818cf8")
ALLOWED_ICONS = ("doc", "edit", "chat", "idea", "star", "layers", "workflow", "badge", "list", "gear")


def _require_admin(current_user) -> None:
    if not any(r in current_user.roles for r in ("admin", "super_admin")):
        raise HTTPException(status_code=403, detail="Admin role required for AI Form Builder tools.")


# ---------------------------------------------------------------------------
# Strict Pydantic Contract for AI-Generated Dynamic Form Drafts
# ---------------------------------------------------------------------------

class DraftColumn(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    type: Literal[
        "text", "textarea", "number", "integer", "date", "dropdown", "conditionalText", "checkbox", "file"
    ] = "text"
    options: List[str] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def _clean_name(cls, v: str) -> str:
        return " ".join((v or "").split()).strip() or "Column"


class DraftTable(BaseModel):
    label: str = Field(..., min_length=2, max_length=120)
    max_marks: int = Field(default=20, ge=1, le=500)
    columns: List[DraftColumn] = Field(..., min_length=1, max_length=10)

    @field_validator("label")
    @classmethod
    def _clean_label(cls, v: str) -> str:
        return " ".join((v or "").split()).strip()


class DraftPart(BaseModel):
    name: str = Field(..., min_length=2, max_length=100)
    guideline: str = Field(default="", max_length=400)
    tables: List[DraftTable] = Field(..., min_length=1, max_length=12)

    @field_validator("name")
    @classmethod
    def _clean_part_name(cls, v: str) -> str:
        return " ".join((v or "").split()).strip()


class AiFormDraftSchema(BaseModel):
    form_name: str = Field(..., min_length=2, max_length=120)
    description: str = Field(default="", max_length=400)
    color: str = Field(default="#3b82f6")
    icon_name: str = Field(default="doc")
    parts: List[DraftPart] = Field(..., min_length=1, max_length=8)

    @field_validator("color")
    @classmethod
    def _valid_color(cls, v: str) -> str:
        return v if v in ALLOWED_COLORS else "#3b82f6"

    @field_validator("icon_name")
    @classmethod
    def _valid_icon(cls, v: str) -> str:
        return v if v in ALLOWED_ICONS else "doc"


FORM_DRAFTER_SYSTEM_PROMPT = """You are an institutional academic appraisal architect for PBAS (Performance Based Appraisal System).
Convert the administrator's instructions and/or uploaded appraisal rubric document into a clean, structured JSON Dynamic Form draft.

Return ONLY a single valid JSON object matching this exact schema (no markdown, no explanation):
{
  "form_name": "Short clear form title (e.g., School of Law Appraisal Form)",
  "description": "1-2 sentence summary of who uses this form",
  "color": "#3b82f6",
  "icon_name": "doc",
  "parts": [
    {
      "name": "Part A: Teaching & Pedagogy",
      "guideline": "Optional short scoring instructions for this part",
      "tables": [
        {
          "label": "Courses Taught & Pedagogical Innovation",
          "max_marks": 40,
          "columns": [
            {"name": "Course Title", "type": "text", "options": []},
            {"name": "Semester", "type": "dropdown", "options": ["Odd", "Even"]},
            {"name": "Supporting Proof", "type": "file", "options": []}
          ]
        }
      ]
    }
  ]
}

Rules:
- Allowed column types: "text", "textarea", "number", "integer", "date", "dropdown", "conditionalText", "checkbox", "file".
- Do NOT include a "Faculty Score" or "Self Score" column in `columns` — the platform appends the locked Faculty Score column automatically using `max_marks`.
- Ensure every table has a positive integer `max_marks` matching the rubric.
- Keep column counts practical (2 to 6 columns per table) and include a `file` proof column where evidence is normally required.
"""


# ---------------------------------------------------------------------------
# Smart Local Heuristic Parser (powers Mock / Standby mode before VM is live)
# ---------------------------------------------------------------------------

def _guess_columns_for_topic(title: str) -> list[dict]:
    t = title.lower()
    if any(k in t for k in ("publication", "journal", "paper", "research", "book", "patent")):
        return [
            {"name": "Title / Topic", "type": "text", "options": []},
            {"name": "Indexing / Publisher", "type": "dropdown", "options": ["Scopus", "Web of Science", "UGC-CARE", "Peer Reviewed", "Other"]},
            {"name": "Year", "type": "integer", "options": []},
            {"name": "Proof Document", "type": "file", "options": []},
        ]
    if any(k in t for k in ("teach", "course", "lecture", "pedagog", "class", "curriculum", "lab")):
        return [
            {"name": "Course / Subject", "type": "text", "options": []},
            {"name": "Semester", "type": "dropdown", "options": ["Odd", "Even", "Annual"]},
            {"name": "Innovation / Outcome", "type": "textarea", "options": []},
            {"name": "Supporting Proof", "type": "file", "options": []},
        ]
    if any(k in t for k in ("moot", "clinic", "studio", "exhibition", "design", "workshop", "event", "mentor")):
        return [
            {"name": "Activity / Event Title", "type": "text", "options": []},
            {"name": "Role", "type": "dropdown", "options": ["Coordinator", "Mentor", "Resource Person", "Participant"]},
            {"name": "Date", "type": "date", "options": []},
            {"name": "Evidence / Certificate", "type": "file", "options": []},
        ]
    if any(k in t for k in ("project", "grant", "consult", "fund", "sponsor")):
        return [
            {"name": "Project / Grant Title", "type": "text", "options": []},
            {"name": "Funding Agency", "type": "text", "options": []},
            {"name": "Sanctioned Amount (INR)", "type": "number", "options": []},
            {"name": "Sanction Letter", "type": "file", "options": []},
        ]
    return [
        {"name": "Activity / Description", "type": "textarea", "options": []},
        {"name": "Role / Level", "type": "text", "options": []},
        {"name": "Date", "type": "date", "options": []},
        {"name": "Supporting Proof", "type": "file", "options": []},
    ]


def _heuristic_draft_from_text(prompt: str, doc_text: str, explicit_name: str, existing_form: Optional[dict]) -> dict:
    """
    Deterministic parser that builds a realistic, valid PBAS Dynamic Form draft
    directly from the user's prompt and/or extracted PDF/DOCX text when the LLM VM
    is in standby/mock mode.
    """
    combined = "\n".join(x for x in [prompt.strip(), doc_text.strip()] if x).strip()

    # 1. Infer form name
    form_name = (explicit_name or "").strip()
    if not form_name and existing_form and existing_form.get("label"):
        form_name = str(existing_form["label"]).strip()
    if not form_name:
        m_school = re.search(r"(?:for|of)\s+(School\s+of\s+[A-Za-z &]+|[A-Z][A-Za-z0-9]+(?:\s+School)?)", combined, re.IGNORECASE)
        if m_school:
            cand = re.sub(r"\s+(?:with|having|totaling|containing|sections?|parts?)\b.*$", "", m_school.group(1), flags=re.IGNORECASE).strip(" .,:;-")
            form_name = f"{cand} Appraisal Form" if "appraisal" not in cand.lower() else cand
        else:
            form_name = "Custom AI-Drafted Appraisal Form"
    form_name = form_name[:120]

    # 2. Extract explicit "(XX marks)" / "- XX marks" / "XX pts" items from prompt/doc
    extracted_items: list[tuple[str, int]] = []
    # Match lines or comma/and-separated clauses mentioning marks/points
    pattern = re.compile(
        r"([A-Za-z][A-Za-z0-9 /&'()\-]{2,70}?)\s*(?:[-:–|]|for|of|\(|with)?\s*(\d{1,3})\s*(?:marks?|pts?|points?)\b",
        re.IGNORECASE,
    )
    seen_titles: set[str] = set()
    for match in pattern.finditer(combined):
        raw_title = match.group(1).strip(" .,:;-•*0123456789()")
        # If the first clause contains a preamble like "Create a form for School of X with <Topic>", keep only <Topic>
        if re.search(r"\b(?:form|rubric|appraisal)\b.*\b(?:with|having|including)\b", raw_title, re.IGNORECASE):
            raw_title = re.split(r"\b(?:with|having|including)\b", raw_title, maxsplit=1, flags=re.IGNORECASE)[-1].strip(" .,:;-")
        # Strip leading filler phrases
        raw_title = re.sub(
            r"^(?:create|build|add|include|with|and|having|a|an|the|section|table|part\s+[a-z0-9]+[:\s-]*)\s+",
            "",
            raw_title,
            flags=re.IGNORECASE,
        ).strip(" .,:;-")
        marks = max(5, min(500, int(match.group(2))))
        if len(raw_title) < 3 or raw_title.lower().startswith("total"):
            continue
        if re.search(r"\b(form|sections?|parts?)\b", raw_title, re.IGNORECASE) and marks >= 100:
            continue
        key = raw_title.lower()
        if key not in seen_titles:
            seen_titles.add(key)
            extracted_items.append((raw_title[:100], marks))

    # 3. Also check if prompt mentions explicit "Part A: ...", "Part B: ..."
    parts_out: list[dict] = []
    if existing_form and isinstance(existing_form.get("sections"), list) and existing_form["sections"]:
        # Preserve existing parts/tables when modifying an existing form, and append new extracted items
        part_buckets: dict[str, list[dict]] = {}
        for sec in existing_form.get("sections", []):
            p_name = str(sec.get("part") or "Part A: Core").strip()
            part_buckets.setdefault(p_name, [])
            for fld in sec.get("fields") or []:
                if fld.get("type") != "table":
                    continue
                cols = []
                max_m = int(fld.get("maxMarks") or 20)
                for c in fld.get("columns") or []:
                    if c.get("locked"):
                        if c.get("maxMarks"):
                            max_m = max(1, int(c["maxMarks"]))
                        continue
                    c_type = c.get("type") if c.get("type") in ALLOWED_COLUMN_TYPES else "text"
                    cols.append({"name": str(c.get("name") or "Field")[:80], "type": c_type, "options": list(c.get("options") or [])})
                if not cols:
                    cols = _guess_columns_for_topic(fld.get("label") or sec.get("title") or "Activity")
                part_buckets[p_name].append({
                    "label": str(fld.get("label") or sec.get("title") or "Table")[:120],
                    "max_marks": max(1, min(500, max_m)),
                    "columns": cols[:8],
                })
        if extracted_items:
            target_part = "Part C: Newly Added Sections"
            part_buckets.setdefault(target_part, [])
            for title, marks in extracted_items[:8]:
                part_buckets[target_part].append({
                    "label": title,
                    "max_marks": marks,
                    "columns": _guess_columns_for_topic(title),
                })
        for p_name, tbls in part_buckets.items():
            if tbls:
                parts_out.append({"name": p_name[:100], "guideline": "", "tables": tbls[:12]})

    if not parts_out:
        if extracted_items:
            # Group into logical Part A (Academic/Teaching) and Part B (Research/Institutional)
            part_a_tables = []
            part_b_tables = []
            for title, marks in extracted_items[:10]:
                tbl = {"label": title, "max_marks": marks, "columns": _guess_columns_for_topic(title)}
                if any(k in title.lower() for k in ("teach", "course", "pedagog", "class", "lab", "student", "mentor", "academic")):
                    part_a_tables.append(tbl)
                else:
                    part_b_tables.append(tbl)
            if part_a_tables:
                parts_out.append({
                    "name": "Part A: Teaching & Academic Contributions",
                    "guideline": "Evaluate classroom delivery, curriculum design, and student mentorship.",
                    "tables": part_a_tables,
                })
            if part_b_tables:
                parts_out.append({
                    "name": "Part B: Research, Innovation & Institutional Work" if part_a_tables else "Part A: Appraisal Criteria",
                    "guideline": "Document measurable outputs with supporting proofs.",
                    "tables": part_b_tables,
                })
        else:
            # Sensible default academic template if prompt was very brief
            parts_out = [
                {
                    "name": "Part A: Teaching & Pedagogy",
                    "guideline": "Classroom instruction, innovative pedagogy, and student outcomes.",
                    "tables": [
                        {
                            "label": "Courses Taught & Pedagogical Innovation",
                            "max_marks": 50,
                            "columns": _guess_columns_for_topic("teaching course"),
                        }
                    ],
                },
                {
                    "name": "Part B: Research & Scholarly Output",
                    "guideline": "Publications, funded projects, and intellectual property.",
                    "tables": [
                        {
                            "label": "Research Publications & Patents",
                            "max_marks": 50,
                            "columns": _guess_columns_for_topic("research publication"),
                        }
                    ],
                },
                {
                    "name": "Part C: Institutional & Outreach Service",
                    "guideline": "Committees, workshops, and university administration.",
                    "tables": [
                        {
                            "label": "Institutional Contribution & Events",
                            "max_marks": 30,
                            "columns": _guess_columns_for_topic("workshop event"),
                        }
                    ],
                },
            ]

    total_marks = sum(t["max_marks"] for p in parts_out for t in p["tables"])
    return {
        "form_name": form_name,
        "description": f"Drafted appraisal rubric ({len(parts_out)} parts, {total_marks} total marks). Review and customize before publishing.",
        "color": "#22d3ee",
        "icon_name": "layers",
        "parts": parts_out,
    }


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.get("/status")
async def admin_llm_status(
    current_user: CurrentUser,
    probe: bool = Query(True, description="Actively verify Local LLM VM reachability (cached 30s)"),
    force: bool = Query(False, description="Bypass cache and probe immediately"),
):
    """Inspect local LLM VM availability & reachability status (Admin/Super Admin only; zero secrets)."""
    _require_admin(current_user)
    return await get_llm_status(probe=probe, force=force)


@router.post("/draft-form")
async def admin_ai_draft_form(
    request: Request,
    current_user: CurrentUser,
    db: AsyncSession = Depends(get_db),
    prompt: str = Form(default=""),
    form_name: str = Form(default=""),
    existing_form_json: str = Form(default=""),
    file: Optional[UploadFile] = File(default=None),
):
    """
    Generate a validated PBAS Dynamic Form draft from a prompt and/or uploaded
    rubric document (PDF, DOCX, TXT, MD). Returns a preview draft only — never
    writes directly to the live database.
    """
    _require_admin(current_user)

    llm_status = await get_llm_status(probe=True)
    if not llm_status.get("available"):
        raise HTTPException(
            status_code=503,
            detail=llm_status.get("reason") or UNAVAILABLE_USER_MESSAGE,
        )

    clean_prompt = (prompt or "").strip()
    doc_text = ""
    warnings: list[str] = []
    uploaded_filename = ""

    if file is not None and file.filename:
        uploaded_filename = file.filename
        raw_bytes = await file.read()
        doc_text, doc_warnings = extract_rubric_text(uploaded_filename, raw_bytes)
        warnings.extend(doc_warnings)

    if not clean_prompt and not doc_text:
        raise HTTPException(
            status_code=400,
            detail="Provide a prompt describing the appraisal form or upload a rubric document (PDF/DOCX/TXT).",
        )

    existing_form: Optional[dict] = None
    if existing_form_json and existing_form_json.strip():
        try:
            parsed_existing = json.loads(existing_form_json)
            if isinstance(parsed_existing, dict):
                existing_form = parsed_existing
        except Exception:
            warnings.append("Ignored malformed existing_form_json context.")

    # Build LLM user prompt (ZERO faculty PII — strictly rubric/schema only)
    prompt_parts = []
    if form_name.strip():
        prompt_parts.append(f"Preferred Form Name: {form_name.strip()}")
    if clean_prompt:
        prompt_parts.append(f"Admin Instructions:\n{clean_prompt}")
    if existing_form:
        compact_existing = {
            "label": existing_form.get("label"),
            "parts": existing_form.get("parts"),
            "sections_summary": [
                {"part": s.get("part"), "title": s.get("title"), "tables": [f.get("label") for f in (s.get("fields") or []) if f.get("type") == "table"]}
                for s in (existing_form.get("sections") or [])
            ],
        }
        prompt_parts.append(f"Current Form to Modify:\n{json.dumps(compact_existing)}")
    if doc_text:
        prompt_parts.append(f"Uploaded Rubric Document ({uploaded_filename}):\n{doc_text}")

    full_user_prompt = "\n\n".join(prompt_parts)

    try:
        draft_model, source_mode, llm_warnings = await generate_structured_json(
            system_prompt=FORM_DRAFTER_SYSTEM_PROMPT,
            user_prompt=full_user_prompt,
            schema_cls=AiFormDraftSchema,
            fallback_builder=lambda: _heuristic_draft_from_text(clean_prompt, doc_text, form_name, existing_form),
        )
    except LlmUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc) or UNAVAILABLE_USER_MESSAGE) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    warnings.extend(llm_warnings)
    draft_dict = draft_model.model_dump()
    total_tables = sum(len(p["tables"]) for p in draft_dict["parts"])
    total_marks = sum(t["max_marks"] for p in draft_dict["parts"] for t in p["tables"])

    await log_admin_action(
        type="ai_form_draft_generated",
        title="AI Dynamic Form draft generated",
        detail=(
            f"{current_user.email} drafted '{draft_dict['form_name']}' "
            f"({len(draft_dict['parts'])} parts, {total_tables} tables, {total_marks} marks) via {source_mode}"
        ),
        actor_email=current_user.email,
        request=request,
        meta={
            "source_mode": source_mode,
            "has_document": bool(uploaded_filename),
            "document_name": uploaded_filename or None,
            "parts_count": len(draft_dict["parts"]),
            "tables_count": total_tables,
            "total_marks": total_marks,
        },
    )

    return {
        "draft": draft_dict,
        "summary": {
            "parts_count": len(draft_dict["parts"]),
            "tables_count": total_tables,
            "total_marks": total_marks,
            "extracted_chars": len(doc_text),
            "document_name": uploaded_filename or None,
        },
        "source_mode": source_mode,
        "warnings": warnings,
    }
