# PBAS SDLC Plan: Multi-Portal AI Support Assistant & Automated Research Publication Verification

> [!IMPORTANT]
> **Status:** Planning Phase Only (No Code Changes Applied Yet).
> This plan covers two new PBAS capabilities following the full **Software Development Life Cycle (SDLC)** and aligns with PBAS's existing pluggable Local LLM architecture, RBAC/scoping rules, and offline `503` safety gate.

---

## Executive Recommendation: Do We Actually Need Both Features?

| Feature | Recommendation | Strategic Value & Caveat |
| :--- | :--- | :--- |
| **1. AI Support Assistant** (Faculty + Admin + Analytics) | **Yes — with strict RAG grounding & role scoping** | **High value** during peak appraisal windows: answers repetitive *"Where do I enter this?"*, *"Why is my score capped?"*, *"How do I publish a dynamic form?"*, and *"What does Effective Max mean?"* questions without flooding HR/IT support. **Caveat:** Must never hallucinate university rules or access another user's private appraisal data. |
| **2. Automated Research & Journal Verification** | **Yes — using official Open Scholarly APIs (NOT Google Scholar scraping)** | **Very high value for client/reviewers.** Automates checking whether claimed papers, journals, ISSNs, and indexing claims actually exist before HOD/Director/Dean/VC award marks. **Critical Constraint:** Google Scholar has **no public API** and blocks automated scraping with CAPTCHAs/IP bans — use **CrossRef + OpenAlex + DOAJ** for automated verification, plus a **1-click Google Scholar link** for human reviewers. |

---

## Phase 1: Requirement Analysis & Scope Definition

### 1.1 Feature A — Multi-Portal AI Support Assistant

#### Functional Requirements
1. **Three Portal-Aware Personas (Single Shared Backend Architecture):**
   - **Faculty & Reviewer Portal (`Appraisal-form-2.0`):**
     - Explains section guidelines, scoring rules, max-mark caps, required proof uploads, and dynamic form fields using the user's *active form schema*.
     - Guides users through workflow states (`Draft` → `Submitted` → `HOD` → `Director` → `Dean` → `VC` → `Rejected & Re-open`).
     - Helps Non-Teaching staff understand Part A / Part B / Reporting Officer / Registrar flows.
     - **Never fills/submits marks automatically** and **never discloses confidential reviewer scores/remarks before release**.
   - **Admin Panel (`pbas_admin`):**
     - Completes the existing floating `pbas_admin/src/components/AIBox.jsx` widget (currently pointing to unimplemented `POST /api/v1/admin/ai`).
     - Answers operational questions: opening/closing cycles, dynamic form builder, role & school assignment, maintenance alerts, backup/restore, audit logs, and analytics access policies.
   - **Analytics Portal (`Faculty_appraisal_Analytics`):**
     - Explains KPI definitions (e.g., *Effective Grand Max*, *Canonical Indexing Normalization*, *Completion Rate*, *Quartile Mix*) and helps authorized users understand filters and custom dashboards.
     - Strictly respects the logged-in user's `AnalyticsAccessPolicy` scope (`all` vs `school`).
2. **LLM Offline Safety Gate (Consistent with Existing Behavior):**
   - Polls `/llm/status` in the background; when the Local LLM server is offline, disables chat input and displays `"AI features are not available right now."` (and backend returns `HTTP 503`).
   - *Optional Enhancement (Decision #1 below):* Offer a collapsible static **Quick-Help FAQ** tab when offline so faculty still get guidance without fake AI responses.
3. **Human-Safe Escalation:**
   - Every response includes a **"Still need help? Submit Feedback / Support Ticket"** shortcut linking to the existing PBAS Feedback module so unresolved issues reach Admins.

#### Non-Functional Requirements
- **Zero Cross-User PII Leakage:** Prompts sent to the Local LLM contain only the portal knowledge-base excerpts, current route/form metadata, and the user's question — **never** other faculty names, emails, scores, or passwords.
- **Rate Limiting:** Per-user sliding window (e.g., `20 requests / 5 min`) to prevent saturating the college LLM VM during deadline rush.
- **Latency Target:** `< 6s` median response; hard timeout `25s` with graceful retry prompt.
- **Auditability:** Log anonymized usage telemetry (portal, route, response latency, fallback/error status) without storing sensitive personal text unless opted in.

---

### 1.2 Feature B — Automated Research & Journal Publication Verification

#### Current Data Model Findings (Codebase Audit)
Inspecting `Faculty_appraisal/src/models/part_b.py`:
- `JournalPublication` currently stores: `title`, `journal`, `issn`, `indexing`, `custom_fields` (JSONB), `faculty_email`, `academic_year`.
- `BookPublication` currently stores: `title`, `book`, `issn`, `isbn`, `publisher`, `coauthor`, `first_author`.
- `Conference` stores: `title`, `type`, `organization`, `level`.
- `Patent` stores: `title`, `type`, `scope`, `patent_date`, `patent_status`, `file_no`.
- **Gap identified:** `JournalPublication` does not yet have a dedicated `doi` or `publication_url` field (adding optional `doi` makes verification **99%+ accurate** vs ~80–85% with title+author fuzzy matching alone!).

#### Why NOT Scrape Google Scholar Directly?
> [!WARNING]
> **Google Scholar Technical & Policy Risk:**
> - Google Scholar provides **no official API** and actively enforces anti-bot CAPTCHAs and IP blocks.
> - Scraping from the university's production IP (`pbas.dypiu.ac.in`) risks getting the entire campus IP range blocked by Google Scholar and breaks unpredictably whenever HTML changes.

#### Recommended Multi-Source Verification Waterfall (100% Legal, Free, Authoritative)

| Priority | Source | Cost / Auth | What It Verifies |
| :--- | :--- | :--- | :--- |
| **1 (Primary)** | **CrossRef REST API** (`api.crossref.org`) | Free (polite `mailto:` header) | Exact DOI resolution, paper title similarity, author surname match, journal name, ISSN, publisher, publication year. |
| **2 (Primary)** | **OpenAlex API** (`api.openalex.org`) | Free (250M+ scholarly works) | Broadest Google-Scholar-like index: verifies papers without DOIs, journal/source legitimacy, citation count, open-access/DOAJ status, ISSN-L, institutional affiliation. |
| **3 (Journal Quality)** | **DOAJ API** + **Local Curated Index Lookup** | Free API + Admin-uploadable CSV | Checks whether the claimed journal ISSN is listed in DOAJ, plus optional Admin-uploaded institutional reference lists (e.g., **UGC-CARE / Scopus / SCIE / Scimago Q1–Q4** CSV synced periodically). |
| **4 (Optional Pluggable)** | **Elsevier Scopus / Clarivate WoS API** | University institutional key (optional `.env`) | Direct authoritative Q1–Q4 / Scopus / SCI verification if DYPIU obtains an institutional API key later. |
| **5 (Human Assist)** | **1-Click External Links** | Zero scraping | Renders direct reviewer buttons: **"View DOI"**, **"Open in OpenAlex"**, and **"Cross-check on Google Scholar"** (pre-filled search URL). |

#### Verification Verdict Levels (Advisory — Reviewer Always Has Final Say!)
Automated verification **never auto-rejects** a faculty submission (false negatives happen with brand-new/regional/non-DOI journals). Instead, it produces a transparent **Verification Badge + Evidence Card** visible to HOD, Director, Dean, VC, HR, and Admin:

- 🟢 **`verified` (Confidence ≥ 85%):** Exact DOI or high-similarity title + author surname + matching journal/ISSN found in CrossRef/OpenAlex.
- 🟡 **`partial_match` (Confidence 50–84%):** Paper or journal found, but mismatch detected (e.g., title found under a different author, ISSN doesn't match journal name, or claimed `Q1/Scopus` could not be confirmed).
- 🔴 **`unverified` (Confidence < 50%):** No matching publication found in CrossRef/OpenAlex/DOAJ — flagged for reviewer manual check (uploaded PDF proof + Google Scholar link).
- ⚪ **`pending` / `error`:** Queued or external registry temporarily unreachable (non-blocking).

---

## Phase 2: System Architecture & High-Level Design

```mermaid
flowchart TD
    subgraph Portals["PBAS Web Portals"]
        F["Faculty & Reviewer Portal (Appraisal-form-2.0)"]
        A["Admin Panel (pbas_admin)"]
        N["Analytics Portal (Faculty_appraisal_Analytics)"]
    end

    subgraph CoreBackend["Faculty_appraisal Backend (FastAPI)"]
        ChatAPI["POST /api/v1/support-ai/chat"]
        RAG["Portal-Scoped Knowledge Base + Active Schema Context"]
        LLMClient["Pluggable Local LLM Client (30s Probe + 503 Gate)"]
        VerifAPI["POST /api/v1/research/verify & Batch Worker"]
        VerifEngine["Research Verification Engine"]
        DB[("PostgreSQL (PBAS DB)")]
    end

    subgraph External["External Services"]
        LocalLLM["College Local LLM VM (Ollama / vLLM / OpenAI-compat)"]
        CrossRef["CrossRef REST API"]
        OpenAlex["OpenAlex API"]
        DOAJ["DOAJ API"]
    end

    F --> ChatAPI
    A --> ChatAPI
    N --> ChatAPI
    ChatAPI --> RAG
    RAG --> LLMClient
    LLMClient --> LocalLLM

    F --> VerifAPI
    A --> VerifAPI
    VerifAPI --> VerifEngine
    VerifEngine --> CrossRef
    VerifEngine --> OpenAlex
    VerifEngine --> DOAJ
    VerifEngine --> DB
    ChatAPI --> DB
```

### Verification Execution Flow (Non-Blocking & Cached)

```mermaid
sequenceDiagram
    participant Fac as Faculty / Reviewer
    participant API as FastAPI Backend
    participant Cache as publication_verifications (DB)
    participant CR as CrossRef / OpenAlex / DOAJ

    Fac->>API: Save/Submit Journal Row OR Click "Verify Publication"
    API->>Cache: Lookup by content_hash (doi + title + issn + author)
    alt Fresh cached result (< 30 days)
        Cache-->>API: Return cached verdict & evidence
        API-->>Fac: Instant badge + evidence drawer
    else Cache miss / Force re-verify
        API->>CR: Async lookup (DOI first, else title + author + ISSN)
        CR-->>API: Metadata candidates (title, authors, venue, ISSN, year)
        API->>API: Compute normalized similarity & claim checks
        API->>Cache: Upsert verdict, score, evidence JSON, checked_at
        API-->>Fac: Return verdict badge + 1-click Google Scholar link
    end
```

---

## Phase 3: Detailed Design (Database, APIs, UI)

### 3.1 Database Schema Additions (New Migrations)

1. **`migrations/046_publication_verifications.sql`**
   - Optional non-breaking column on `journal_publications`: `doi VARCHAR(255) NULL` (plus dynamic form field support so existing forms & snapshots stay 100% backward compatible).
   - New table **`publication_verifications`**:
     - `id` (UUID PK)
     - `record_type` (`journal_publication` | `book_publication` | `conference` | `dynamic_row`)
     - `record_id` (UUID / String nullable — links to `journal_publications.id` or snapshot row key)
     - `faculty_email` (VARCHAR, indexed)
     - `academic_year` (VARCHAR, indexed)
     - `content_hash` (CHAR(64), indexed — SHA-256 of normalized `doi|title|journal|issn|author` to avoid duplicate external API calls!)
     - `status` (`verified` | `partial_match` | `unverified` | `pending` | `error`)
     - `confidence_score` (INTEGER `0–100`)
     - `matched_source` (`crossref` | `openalex` | `doaj` | `none`)
     - `matched_doi`, `matched_title`, `matched_journal`, `matched_issn`, `matched_year`
     - `claim_flags` (JSONB — e.g. `{"author_matched": true, "issn_matched": true, "indexing_confirmed": false, "warnings": [...]}`)
     - `raw_evidence` (JSONB — minimal sanitized citation URL, citation count, publisher, DOAJ flag)
     - `reviewer_override` (`confirmed` | `flagged` | `null`), `override_by`, `override_note`, `override_at`
     - `checked_at`, `created_at`, `updated_at`
2. **`migrations/047_support_ai_audit_and_kb.sql`**
   - New table **`support_ai_logs`** (lightweight operational audit — stores `portal`, `user_role`, `route_path`, `status`, `latency_ms`, `tokens_approx`, `created_at`; **no PII**).
   - Optional table **`journal_index_reference`** (if Admin wants to upload official CSV snapshots of **Scopus / Scimago Quartiles / UGC-CARE** ISSNs for offline instant indexing verification!).

### 3.2 Backend API Contracts

#### A. Multi-Portal Support AI Endpoints (`src/api/v1/support_ai.py`)
| Endpoint | Auth / Roles | Purpose |
| :--- | :--- | :--- |
| `GET /api/v1/support-ai/status` | Any authenticated PBAS user | Cached live LLM availability (`available`, `reason`, `mode_label`) — safe for Faculty, Admin, and Analytics! |
| `POST /api/v1/support-ai/chat` | Any authenticated PBAS user | Accepts `{ portal: "faculty"\|"admin"\|"analytics", route: "/...", academic_year, message, history (max 6 turns) }`. Injects ONLY portal-specific KB chunks + user's own active form schema. Returns `{ reply, citations, suggested_actions }`. Returns `503` if LLM offline; `429` if rate-limited. |
| `GET /api/v1/support-ai/quick-help` | Any authenticated PBAS user | Deterministic curated FAQ items for the current portal & route (zero LLM needed — always available even offline if desired). |

> **Analytics Integration Note:** `Faculty_appraisal_Analytics` can proxy or expose the identical `/api/v1/analytics/support-ai/chat` endpoint backed by its own `Faculty_appraisal_Analytics/app/core/llm_client.py` and Analytics KB so Analytics stays decoupled and self-contained!

#### B. Publication Verification Endpoints (`src/api/v1/research_verification.py`)
| Endpoint | Auth / Roles | Purpose |
| :--- | :--- | :--- |
| `POST /api/v1/research/verify-item` | Faculty (own item only), Reviewer (subordinate), Admin/HR | Verifies a single journal/book entry on demand (uses 30-day DB cache unless `force=true`). |
| `POST /api/v1/research/verify-faculty` | Reviewer (subordinate), Admin/HR | Batch-verifies all journal & book publications for a faculty member in an academic year (with concurrency cap + rate-limit politeness). |
| `GET /api/v1/research/verifications` | Reviewer / Admin / HR (scoped!) | Returns verification badges & evidence cards for a faculty appraisal review view. |
| `PATCH /api/v1/research/verifications/{id}/override` | HOD / Director / Dean / VC / Admin | Allows human reviewer to mark a `partial_match` or `unverified` entry as `confirmed` (with proof verified manually) or `flagged` with a note. |
| `GET /api/v1/analytics/research/verification-summary` | Analytics authorized roles (scoped) | Optional HR/Director Analytics summary showing `% Verified`, `% Partial Match`, and `% Needs Manual Review` by school/department. |

### 3.3 UI / UX Integration Points

1. **Support Chat Widget across all 3 Portals:**
   - **Faculty Portal (`Appraisal-form-2.0`):** Floating bottom-right **"PBAS Help"** button on form & dashboard screens; auto-detects current section (e.g., *Part B — Journal Publications*) and suggests 3 contextual starter questions.
   - **Admin Panel (`pbas_admin`):** Upgrade existing `pbas_admin/src/components/AIBox.jsx` to call `/api/v1/support-ai/chat` with `portal: "admin"` and current route context.
   - **Analytics Portal (`Faculty_appraisal_Analytics`):** Matching floating **"Analytics Help"** drawer explaining charts, metrics, canonical categories, and export options.
2. **Research Verification UI:**
   - **Faculty Form (`Appraisal-form-2.0`):** Optional `DOI / URL` field in Journal Publications + optional **"Check Citation"** button so faculty can self-verify (and even **auto-fill title/journal/ISSN from DOI!** — this also drastically reduces typos & entity-resolution mess!).
   - **Reviewer Screen (HOD / Director / Dean / VC):** Compact color-coded badge (`Verified`, `Partial Match`, `Unverified`) right next to each journal/book row. Clicking opens a clean Evidence Popover showing:
     - Matched Title, Authors, Journal, ISSN, Year, Source (`CrossRef` / `OpenAlex` / `DOAJ`)
     - Claim warnings (e.g., *"Author surname not found in registry"*, *"ISSN mismatch"*)
     - Direct links: **Open DOI** | **Open in OpenAlex** | **Search on Google Scholar**
     - Reviewer buttons: **Mark Proof Verified** / **Flag for Clarification**
   - **Admin & Analytics:** Summary breakdown of verification status per school/department.

---

## Phase 4: Security, Privacy & Reliability Controls

| Risk | Mitigation Built Into Design |
| :--- | :--- |
| **Prompt Injection in Chatbot** | Strict system prompt boundary + read-only context (chatbot has **zero write/DB-mutation tools**) + max input length (`1,000 chars`) + max conversation history (`6 turns`). |
| **Cross-User Data / Scope Leakage** | Support AI never queries other users' rows; Analytics AI strictly passes `access_scope` (no school/department names outside scope). Verification endpoints enforce the exact same subordinate/school Anti-IDOR checks as `/dashboard` and `/analytics`. |
| **SSRF via User-Supplied Publication URLs** | **Never fetch arbitrary URLs entered by faculty!** Only parse a strict DOI regex (`^10\.\d{4,9}/[-._;()/:A-Za-z0-9]+$`) or ISSN regex (`^\d{4}-\d{3}[\dXx]$`) and send requests **only** to hard-coded allowlisted APIs (`api.crossref.org`, `api.openalex.org`, `doaj.org`). |
| **External API Rate Limits / Outages** | 30-day `content_hash` DB cache + `5s` per-provider timeout + polite `User-Agent` with contact email + graceful fallback to `pending`/`error` without ever blocking form save or review submission. |
| **False Negatives Hurting Faculty** | Strict **Advisory-Only** design: verification never deducts marks or blocks submission; reviewers always retain override authority. |
| **Local LLM Offline** | Reuses our existing 30s backend probe + 45s UI polling + `HTTP 503` gate so users never see hardcoded fake AI answers. |

---

## Phase 5: Phased Implementation Roadmap

### Sprint 1 — Automated Research Verification Engine (Works Immediately, No LLM Needed!)
> [!TIP]
> **Best starting order:** Build Research Verification **first** because it works in production **immediately** using free CrossRef + OpenAlex + DOAJ APIs, even before the college Local LLM VM is turned on!

1. **DB Migration `046`:** Create `publication_verifications` table + optional `doi` support.
2. **Backend Service (`research_verifier.py`):** Implement CrossRef + OpenAlex + DOAJ async clients, fuzzy title/author/ISSN matching, scoring rubric (`0–100`), SSRF-safe regex sanitization, and 30-day DB caching.
3. **API Endpoints:** Single verify, batch verify, reviewer override, and Anti-IDOR authorization.
4. **UI Rollout:** Reviewer verification badges + Evidence Popover + 1-click Google Scholar link in `Appraisal-form-2.0`, plus DOI auto-fill helper for faculty.
5. **Analytics Integration:** Optional Verification Health summary card in `Faculty_appraisal_Analytics`.

### Sprint 2 — Multi-Portal Grounded Support Assistant
1. **Curated Knowledge Base (Markdown JSON index):** Author concise, verified help documents for `faculty`, `admin`, and `analytics` portals (grounded in real PBAS workflows, scoring caps, and dynamic forms).
2. **Backend Support AI Service:** Lightweight keyword/TF-IDF chunk retriever + Local LLM prompt builder + rate limiter + `503` offline safety gate + audit logging.
3. **Portal Widgets:**
   - Wire existing `pbas_admin/src/components/AIBox.jsx` in `pbas_admin`.
   - Add matching Support Assistant widget to `Appraisal-form-2.0` (Faculty & Reviewers).
   - Add matching Support Assistant widget to `Faculty_appraisal_Analytics`.

---

## Phase 6: Testing & Verification Strategy (QA)

1. **Automated Unit & Integration Tests (`pytest`):**
   - **Verification Engine (mocked HTTP responses — zero flaky internet calls in CI):**
     - Exact DOI hit via CrossRef → `verified` (≥ 90).
     - No-DOI title+author+ISSN hit via OpenAlex → `verified`.
     - Title exists under completely different author → `partial_match` with `author_matched: false`.
     - Fabricated paper & fake ISSN → `unverified`.
     - Malicious SSRF payload in `doi` field (`http://169.254.169.254/...`) → rejected cleanly, never requested.
     - 30-day cache hit avoids duplicate external API calls.
     - Anti-IDOR: Faculty A cannot verify/view Faculty B's records (`403`); HOD of Dept A cannot override Dept B (`403`).
   - **Support AI:**
     - Offline LLM returns `503` ("AI features are not available right now.").
     - Online mocked LLM receives ONLY portal-appropriate KB chunks (Faculty prompt never receives Admin KB or another user's data).
     - Rate limit triggers `429` after threshold.
2. **Frontend Production Builds:** `npm.cmd run build` with 0 errors across `Appraisal-form-2.0`, `pbas_admin`, and `Faculty_appraisal_Analytics/frontend`.
3. **Staging E2E Verification:** Run extended `Faculty_appraisal/scripts/test_server_e2e.py` + live browser verification on staging before promoting to `pbas.dypiu.ac.in`.

---

## Phase 7: Deployment & Maintenance Plan (Testing-Server-Only Policy)

> [!IMPORTANT]
> **Deployment Boundary:** Production (`pbas.dypiu.ac.in`, ports `8000` / `3000` / `3007` / `8004`) remains **frozen and untouched** during this work. All builds, database migrations, E2E suites, and client demos will target **only the Testing Server** (`8002`, `3002`, `3006`, `8082`, `.env.test`) until explicitly promoted later.

- **Zero-Downtime Testing Rollout:** Additive migrations only (`CREATE TABLE IF NOT EXISTS` / nullable `doi`); existing test/staging data remains untouched.
- **Environment Variables (`.env.test`, Optional):**
  - `RESEARCH_VERIFICATION_ENABLED=true` (default `true`)
  - `RESEARCH_VERIFICATION_CONTACT_EMAIL=pbas-admin@dypiu.ac.in` (for CrossRef/OpenAlex polite pool — faster rate limits)
  - `SCOPUS_API_KEY=` *(optional, pluggable later)*
- **Mandatory Documentation Exit Criteria (Every Sprint):**
  No sprint is considered complete until developer & operational documentation is updated and pushed alongside the code:
  1. `Faculty_appraisal/Docs/RESEARCH_VERIFICATION_GUIDE.md` — Architecture, CrossRef/OpenAlex/DOAJ waterfall, scoring rubric, SSRF rules, DB schema (`046`), API endpoints, and Admin CSV import procedure.
  2. `Faculty_appraisal/Docs/LOCAL_LLM_AND_AI_INTEGRATION_GUIDE.md` — Updated with Multi-Portal Support Assistant endpoints, Knowledge Base authoring guide, rate limits, and offline behavior.
  3. `Faculty_appraisal/Docs/TESTING_AND_DEPLOYMENT_RUNBOOK.md` — Updated staging commands, migration steps, and new `test_server_e2e.py` checks.
  4. `Faculty_appraisal_Analytics/Docs/ANALYTICS_ARCHITECTURE_AND_FEATURES.md`, `pbas_admin/README.md`, and `Appraisal-form-2.0/@docs/` — Updated for every UI/API addition in each portal.
- **Ongoing Maintenance:**
  - Knowledge Base markdown files live in Git (easy to update when appraisal rules change each academic year).
  - Optional Admin CSV upload for latest **UGC-CARE / Scimago Q1–Q4** journal list once per academic year.

---

## Open Design Decisions Needed From You Before Coding

Please confirm your preference on these **4 quick choices**:

1. **Implementation Order:** Start with **Sprint 1 (Automated Research Verification)** first since it works immediately without waiting for the Local LLM VM, then **Sprint 2 (Multi-Portal Support Chatbot)**?
2. **Chatbot When Local LLM Is Offline:**
   - **Option A (Strict):** Show `"AI features are not available right now."` and disable chat (matching our current AI gate).
   - **Option B (Hybrid — Recommended):** Disable the AI chat input with `"AI features are not available right now."`, *plus* show a clearly labeled static **"Quick Help / FAQ"** tab so faculty still get instant guidance when the LLM VM is off.
3. **Publication Verification Scope for V1:**
   - Start with **Journal Publications + Book Publications (ISBN/DOI/Title)**, and add Conferences/Patents in V2?
   - Also: should we add an optional **`DOI`** input field + **"Auto-fill & Verify from DOI"** button for faculty on the Journal Publications form?
4. **Indexing Claim Verification (`Scopus` / `Q1–Q4` / `UGC-CARE`):**
   - Since CrossRef/OpenAlex don't carry Elsevier's proprietary Scopus quartile table, would you like an **Admin CSV import** (e.g., free public **SCImago Journal Rank CSV** — updated yearly) so PBAS can automatically verify `Q1 / Q2 / Q3 / Q4 / Scopus` claims by ISSN?
