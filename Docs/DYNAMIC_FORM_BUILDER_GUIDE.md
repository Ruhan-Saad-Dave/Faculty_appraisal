# Dynamic Form Builder & Multi-Year Data Preservation Guide

> **Purpose:** Faculty appraisal criteria change almost every academic year, while previous years' submitted forms, proofs, and scores must remain preserved and auditable. This guide explains how PBAS's **Dynamic Form Builder** works end-to-end, how past years' data is protected, what gotchas to watch for, and how to safely test & roll out annual form changes.

---

## 1. End-to-End Architecture Across All 3 Repos

The Dynamic Form Builder spans all three repositories:

```text
┌─────────────────────────────────────┐
│ pbas_admin (/panel -> Forms)        │  Admin designs Parts, Tables, Matrix grids,
│  src/pages/forms/DynamicFormPage.jsx│  Registrar parts, guidelines & publishes
└──────────────────┬──────────────────┘
                   │ POST/PUT /api/v1/admin/form-schema*
                   │ PUT      /api/v1/admin/schools/{code}
                   ▼
┌─────────────────────────────────────┐
│ Faculty_appraisal (FastAPI + PG)    │  • form_section_definitions (JSONB fields)
│  src/api/v1/admin.py                │  • schools (default_form / form_variant)
│  src/api/v1/appraisal.py            │  • _SCHEMA_CACHE + ETag / HTTP 304
│  src/setup/form_schema_utils.py     │  • appraisal_snapshots (per faculty + year)
│  src/setup/form_registry.py         │  • custom_section_rows (per faculty + year)
└──────────────────┬──────────────────┘
                   │ GET /api/v1/appraisal/form-schema (If-None-Match -> 304/200)
                   │ PUT /api/v1/appraisal/snapshot
                   │ POST /api/v1/appraisal/submit
                   ▼
┌─────────────────────────────────────┐
│ Appraisal-form-2.0 (Faculty Portal) │  MyAppraisalSection.jsx
│  AssignedSchemaPreview.jsx          │  ├─ Legacy year (2025-2026) -> Built-in form
│  DynamicMatrixTable.jsx             │  └─ custom_* + active year -> Dynamic renderer
│  DynamicAuthorityReviewPanel.jsx    │  Reviewers & Registrar score dynamic parts
└─────────────────────────────────────┘
```

### Key Database Tables
| Table | Primary Scope / Key | What It Stores |
|---|---|---|
| `form_section_definitions` | `(code, form_family)` | Section metadata (`part`, `title`, `max_marks`, `order`, `part_guideline`, `registrar_part`, `family_label`, `active`) and `fields` JSONB (tables, columns, matrix row headers, validation flags). |
| `schools` | `code` | School assignment (`default_form`, `form_variant`, `form_type`, `form_label`, `approval_chain`). Custom form families use a `custom_*` identifier. |
| `appraisal_snapshots` | `(faculty_email, academic_year)` | Full JSONB form payload (`form`, `totals`, `docs`, `submitterProfile`) for drafts and submissions — **isolated per academic year**. |
| `custom_section_rows` | `(faculty_email, academic_year, section_code)` | Shredded/normalized rows for custom dynamic sections — **isolated per academic year**. |
| `declarations` & `appraisal_reviews` | `(faculty_email, academic_year)` | Submission status, reviewer scores, remarks, and `registrar_edited_sections` audit trail. |

---

## 2. Supported Dynamic Form Capabilities

### 2.1 Admin Form Builder Wizard (`pbas_admin`)
1. **Details:** Form name (`family_label`), description, color, and icon.
2. **Tables (Grouped by Part):** Create any number of Parts (e.g., Part A, Part B, Part C, Part D), set `part_guideline`, and optionally mark a part as **Registrar-only** (`registrar_part: true`).
3. **Preview:** Live interactive preview before publishing.
4. **Publish:** Persists sections to `form_section_definitions` via `/api/v1/admin/form-schema` and makes the form family selectable in **Schools → Edit School**.

### 2.2 Table Layouts & Field Types
- **Layouts:**
  - `columns` (default): Repeating user-added rows with configurable columns and optional `auto_serial` (`SN` column) and `require_complete_rows`.
  - `rows`: Row-header table with add/delete rows.
  - `matrix`: Fixed admin-defined `row_headers` (each with a stable `__rowId`) crossed with configurable columns (`DynamicMatrixTable.jsx`).
- **Column Types:** `text`, `textarea`, `number`, `integer`, `date`, `dropdown`, `conditionalText`, `checkbox`, `computed`, and `file` (every `file` column automatically gets a read-only `View Docs` column immediately to its right!).
- **Automatic Scoring:** Any table with `max_marks > 0` automatically computes and displays a **Total Score** footer bar summing self/faculty score columns.
- **Registrar Parts (`registrar_part: true`):**
  - If a custom form has **no** `registrar_part=True` sections, VC finalization is **not** blocked waiting for Registrar Part D.
  - If a custom form **has** `registrar_part=True` sections, Registrar can review, edit rows in those sections via `POST /api/v1/dashboard/part-d-release/{email}` (passing `sections`), and release them — edits are persisted to `appraisal_snapshots` AND recorded on `AppraisalReview.section_scores["registrar_edited_sections"]`. Unauthorized section codes are rejected with `400`.

### 2.3 Built-In Safety Protections
- **Field & Column Key Locking (`src/setup/form_schema_utils.py`):** Once a field or column `key` exists in `form_section_definitions`, the backend **blocks renaming that `key` (`HTTP 400`)** so existing faculty answers stored under that key are never orphaned. You can freely edit display `label`s, placeholders, guidelines, or `order`.
- **Soft Retiring (`active: false`):** Deleting a core section or retiring an obsolete field marks `active = False` instead of erasing data.
- **Multi-Worker Cache Coherence & HTTP 304:** See `FORM_BUILDER_SCHEMA_CACHING_AND_ETAG_ARCHITECTURE.md` — edits immediately rotate the SHA-256 ETag across all Gunicorn workers via a lightweight DB freshness probe.

---

## 3. Preserving Past Academic Years' Data (And Critical Gotchas!)

### What Is Already Protected Automatically
1. **Database Isolation by Academic Year:** Every faculty snapshot (`appraisal_snapshots`), shredded custom row (`custom_section_rows`), submission (`declarations`), and review (`appraisal_reviews`) is strictly keyed by `academic_year`. Submitting `2026-2027` never overwrites `2025-2026`.
2. **Legacy `2025-2026` Protection (`legacyPreviousYearReportUtils.js`):** `isLegacyTwoPartAcademicYear()` guarantees that `2025-2026` always renders with the built-in 2-part Standard/Creative UI even after a school switches to a `custom_*` form in `2026-2027`.
3. **Archiving vs. Deleting Families:** Archiving a form family (`POST /api/v1/admin/form-families/{family}/archive`) deactivates it from new school assignments while keeping all historical `appraisal_snapshots`, `custom_section_rows`, and `appraisal_reviews` intact in PostgreSQL.

### 3 Critical Gotchas Future Maintainers MUST Know

#### Gotcha 1 (IMPORTANT for 2027-2028+): School Form Assignment Is Currently Single-Value, Not Year-Scoped
- In PostgreSQL, `schools.default_form` stores only **one active form family per school** (not per `(school_code, academic_year)`).
- In `Appraisal-form-2.0/src/features/faculty-appraisal/forms/standard/MyAppraisalSection.jsx`, for any year other than `2025-2026`, the portal renders using `config.defaultForm` (the school's *current* assigned form).
- **What happens if you switch `SoCSEA` from `custom_2026` to a completely different `custom_2027` family (with different `section_code`s) in `2027-2028`?**
  - The `2026-2027` answers remain **100% intact in PostgreSQL**, **but** opening `2026-2027` in the frontend UI will try to render it with `custom_2027`'s schema instead of `custom_2026`'s schema!
- **How to handle this safely:**
  - **Operational rule right now:**
    1. Always export/archive final PDF & CSV score reports at the end of every academic year before changing school form assignments.
    2. For annual tweaks on the same school, prefer **additive updates** within the same `custom_*` family (add new fields/tables, update labels/guidelines, soft-retire old fields with `active: false`).
    3. **Never hard-delete** a `form_family` that was used in a previous academic cycle — always **Archive** it instead.
  - **Recommended future enhancement (great sprint ticket for incoming students):**
    Add a `school_cycle_forms(school_code, academic_year, form_family)` table (or resolve `form_family` from the submitted `snapshot.payload.form.form_family` inside `MyAppraisalSection.jsx` / `AssignedSchemaPreview.jsx`) so any past academic year (`2026-2027`, `2027-2028`, `2028-2029`...) always renders with the exact form schema it was submitted under!

#### Gotcha 2: `normalize_school()` Substring Collision Risk for New School Codes
- In `Faculty_appraisal/src/setup/dependencies.py`, `normalize_school()` currently uses substring checks like `if "sod" in s: return "SoD"`.
- If you add a new school code whose name contains an existing legacy code substring (for example `SoDS` = School of Data Science contains `"sod"`), `normalize_school("SoDS")` will silently map it to `"SoD"` (Non-Engineering Design) and break Dean track authorization!
- **Fix before adding similarly named schools:** Tighten `normalize_school()` to match exact codes / word boundaries instead of bare substrings.

#### Gotcha 3: Never Rename Existing Field/Column Keys Mid-Cycle
- Changing a field `label` (display text) is always safe.
- Changing a field `key` is blocked by the backend (`400`) to protect stored JSONB answers. If a field's meaning fundamentally changes, mark the old field `active: false` and add a new field with a new `key`.

---

## 4. Safe Annual Form Change Playbook (Step-by-Step)

Whenever the university updates appraisal rules for a new academic year:

1. **Archive the completed cycle first:**
   - Export all submissions & faculty score reports via `/panel` → Exports.
   - Take a full `pg_dump` backup of `faculty_appraisal` (see `TESTING_AND_DEPLOYMENT_RUNBOOK.md`).
2. **Build & test on the Testing stack (`8002` / `3002` / `3006`) FIRST:**
   - Never design and publish an untested form directly on Production.
   - Create or update the custom form in Testing `/panel`, assign it to a test school, and walk through the full flow with `test.qa.*` accounts:
     - Faculty: fill Part A, Part B, Matrix table, attach a PDF/PNG proof, **Save Draft**, reload (`F5`) to confirm persistence, **Submit**.
     - Reviewers: open in **HOD / Director / Dean**, verify self-scores are read-only and reviewer scores save.
     - Registrar (if `registrar_part=True`): verify edit & Part D release.
     - VC: finalize and verify print/PDF report renders all dynamic tables cleanly.
     - **Past-year regression check:** Switch the Academic Year selector back to the previous year (`2025-2026`) and verify old data & scores still render cleanly!
3. **Run automated dynamic form tests locally before deploying code changes:**
   ```bash
   cd Faculty_appraisal
   PYTHONPATH=. pytest \
     tests/test_form_builder.py \
     tests/test_dynamic_registrar_part.py \
     tests/test_dynamic_workflow.py \
     tests/test_matrix_tables.py \
     tests/test_standard_compatibility.py \
     tests/test_school_form_variants.py \
     tests/test_dynamic_form_lifecycle.py -v
   ```
   And on `Appraisal-form-2.0`:
   ```bash
   npm run build
   node scripts/verifyDynamicPersistence.mjs
   node scripts/verifyYearScopedHydration.mjs
   node scripts/verifyStandardReadCompatibility.mjs
   ```
4. **Roll out to Production & delete all `test.qa.*` accounts.**

---

## 5. Local Verification Summary (Dec 2026)

We locally verified the full Dynamic Form Builder feature (zero calls to the live production URL):
- **67 / 67 automated tests passing** across `test_form_builder.py`, `test_dynamic_registrar_part.py`, `test_dynamic_workflow.py`, `test_matrix_tables.py`, `test_standard_compatibility.py`, `test_school_form_variants.py`, and the end-to-end multi-year test `test_dynamic_form_lifecycle.py`.
- **Verified end-to-end:** Custom Part A table + Part B matrix + Registrar Part creation, school assignment, ETag/304 caching & cache invalidation, `2025-2026` legacy isolation alongside `2026-2027` custom submission, full `Director → Dean → Registrar Part D → VC` review chain, field key-lock protection (`400` on rename), additive field evolution, and form-family archiving with full historical data retention.
- **Fixed during testing:** Updated `test_dynamic_registrar_part.py` to accept Pydantic `422` validation on non-dict `sections` and always clear `app.dependency_overrides` in a `finally` block so test overrides never leak across tests.

---

## 7. AI-Assisted Dynamic Form Drafting & Concurrency Safety

### 7.1 Drafting Forms from Prompts or PDF / DOCX Rubrics
In `pbas_admin` → **Dynamic Form → Form Builder**, click **AI Draft Form (Prompt / Doc)**:
- Supports creating a **brand-new form** or **modifying the currently open form** via natural-language instructions and/or an uploaded `.pdf`, `.docx`, `.txt`, or `.md` rubric (<= 5 MB, magic-byte verified).
- Powered by `POST /api/v1/admin/llm/draft-form` (`src/api/v1/llm.py` + `src/setup/llm_client.py` + `src/setup/document_extractor.py`).
- **Human-in-the-loop safety:** AI drafts are **never** written directly to `form_section_definitions`. Clicking **Load Draft into Form Builder →** loads the validated structure into Step 2 (**Tables**) with locked `Faculty Score` columns (`maxMarks` pre-filled) so the Admin can inspect, preview, and explicitly save/publish.
- Works offline in **Smart Local Draft Mode** (`LLM_ENABLED=false`) and switches automatically to a college LLM VM when configured (see [`LOCAL_LLM_AND_AI_INTEGRATION_GUIDE.md`](LOCAL_LLM_AND_AI_INTEGRATION_GUIDE.md)).

### 7.2 Concurrent Schema Edit Protection (Optimistic Locking)
Migration `043_optimistic_locking_versions.sql` added a `version` column to `form_section_definitions`. Concurrent edits with a stale `expected_version` return `HTTP 409 Conflict` instead of silently overwriting another admin's schema changes.

### 7.3 Analytics Integration
All dynamic forms are automatically reflected across `pbas_admin` (Overview, Faculty Marks, CSV/Excel Exports) and `Faculty_appraisal_Analytics` (**HR Executive Report**, dedicated **Dynamic Form Analytics** tab with 2-sheet Excel export, and the **Custom Analytics Dashboard** `dynamic_forms` dataset).
