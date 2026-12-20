# PBAS Automated Research & Proof Document Verification Guide

> **Maintainers & Reviewers:** Explains how PBAS automatically verifies faculty research claims & uploaded proof documents, calculates transparent **0–100% confidence scores**, and enables higher authorities to **flag** suspicious or mismatched documents.

---

## 1. How Automated Verification Works

Implemented in [`src/setup/research_verifier.py`](../src/setup/research_verifier.py) and [`src/api/v1/verification.py`](../src/api/v1/verification.py), backed by Migration [`048_research_verifications.sql`](../migrations/048_research_verifications.sql).

### Two Independent Verification Signals
1. **Official Scholarly Registry Verification (Crossref + OpenAlex — Zero Google Scholar Scraping):**
   - Queries **hardcoded, SSRF-safe official APIs** (`https://api.crossref.org/works` and `https://api.openalex.org/works`) by exact DOI (extracted from form fields or uploaded PDF/DOCX text) or bibliographic title + author surname.
   - Never scrapes Google Scholar (zero CAPTCHA/anti-bot violations) and never fetches arbitrary URLs entered by faculty.
2. **Uploaded Attachment Cross-Check (PDF / DOCX / TXT / Images):**
   - Reads the faculty member's uploaded proof safely inside `LOCAL_STORAGE_DIR` (strict path containment prevents `../` traversal).
   - Verifies file integrity (magic bytes), extracts text from PDF/DOCX/TXT proofs, and cross-checks:
     - Does the entered **title** match the uploaded attachment text?
     - Does the **faculty member's name** appear in the uploaded document?
     - Do the **DOI / ISSN / ISBN / Patent File No / Journal / Agency** match?
   - Image attachments (`.png`, `.jpg`, `.webp`) and scanned image-only PDFs are clearly marked for **Manual Visual Check** so reviewers know immediately to open the attachment.

---

## 2. Transparent 0–100% Confidence Scoring Rubric

### A. Scholarly Publications (`journal`, `book`, `conference`)
| Check | Max Points | What Is Verified |
| :--- | :---: | :--- |
| **Scholarly Registry Match** | `30` | Exact DOI or normalized title similarity (`>= 80%`) in Crossref / OpenAlex |
| **Registry Author Verification** | `15` | Faculty surname / name tokens found in official author list |
| **Venue / Identifier / Year Consistency** | `10` | Matched journal/publisher, ISSN/ISBN, or publication year aligns |
| **Proof Attachment Integrity** | `10` | Non-empty, valid PDF/DOCX/image uploaded |
| **Attachment Title Cross-Check** | `15` | Keyword overlap between entered title and proof document text |
| **Attachment Author Cross-Check** | `10` | Faculty name confirmed inside the proof document |
| **Attachment Venue / DOI / ISSN Match** | `10` | DOI, ISSN/ISBN, or journal name confirmed inside the proof document |
| **Total** | **`100`** | **`>= 75%` Verified · `45–74%` Partial Match · `< 45%` Unverified** |

### B. Non-Scholarly Proof Entries (`patent`, `project`, `award`, `dynamic_row`, `document`)
Scored out of **100 points** directly against the uploaded proof document:
- Proof Integrity (`25`) + Title/Description Match (`30`) + Faculty Name (`20`) + Agency/File No/ID Match (`25`).

---

## 3. Higher-Authority Document Flagging & Access Control

- **Who Can Verify or Flag:** Only reviewing authorities (`hod`, `center_head`, `director`, `dean`, `vc`, `registrar`, `admin`, `super_admin`). Regular `faculty` and `non_teaching_staff` receive `HTTP 403`.
- **Anti-IDOR Scope Enforcement:** HODs and Directors can only inspect, verify, or flag faculty inside their own assigned school (and department for HODs).
- **Per-Document Flagging:** Reviewers can flag any entry or standalone uploaded proof with a structured reason (`Attachment Mismatch`, `Unverified Publication`, `Author Not Listed`, `Suspected Predatory / Unlisted Venue`, `Missing or Corrupt Proof`, `Duplicate Entry`, `Other`) and a detailed note, or clear/resolve the flag later.
- **Permanent Audit Trail:** Every verification run (`research_verification_run`), flag (`document_flagged`), and resolution (`document_flag_resolved`) is permanently logged in `activity_logs`.

---

## 4. API Endpoints & Frontend Integration

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `GET` | `/api/v1/verification/faculty?faculty_email=...&academic_year=...` | List all research entries & uploaded proofs with latest confidence scores & flags |
| `POST` | `/api/v1/verification/run` | Run automated verification on 1 entry (`entry_type`, `entry_key`) or all entries (`verify_all: true`) |
| `POST` | `/api/v1/verification/flag` | Flag a document/entry with `flag_reason` and `flag_note` |
| `POST` | `/api/v1/verification/unflag` | Resolve/clear a document flag |

**Reviewer UI (`Appraisal-form-2.0`):** Rendered via `src/components/appraisal/common/ResearchVerificationPanel.jsx` inside Standard/Dean/VC Part B (`PartB.jsx`), Director Part B (`DirectorPartB.jsx`), and Dynamic Authority Reviews (`DynamicAuthorityReviewPanel.jsx`).
