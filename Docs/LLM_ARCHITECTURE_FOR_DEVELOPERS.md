# PBAS LLM Architecture & Maintainer Playbook (Developer Guide)

> **Audience:** Future PBAS student developers, maintainers, and university IT engineers extending PBAS AI features (e.g., Faculty Support Chatbot, Automated Research Verification, Dynamic Form Co-Pilot, Analytics Chart Co-Pilot).
> **Companion Guides:** See [`LOCAL_LLM_AND_AI_INTEGRATION_GUIDE.md`](LOCAL_LLM_AND_AI_INTEGRATION_GUIDE.md) for quick `.env` setup and [`SDLC_CONVERSATIONAL_AI_AND_GUARDRAILS_PLAN.md`](SDLC_CONVERSATIONAL_AI_AND_GUARDRAILS_PLAN.md) for design specifications.

---

## 1. The Core Mental Model (Read This First!)

PBAS treats **every LLM (local college VM or cloud BYOK) as an untrusted, fallible JSON helper** — **never** as a database authority or security boundary:

1. **Zero Direct DB Mutations:** The LLM only proposes validated JSON previews (`draft` or `spec`). Real database changes only happen when an authorized human clicks **Save** or **Pin**.
2. **Zero Faculty PII Sent to Models:** Only schema metadata, sanitized prompts, or admin-uploaded rubric guidelines enter the LLM context — never faculty emails, passwords, salaries, or reviewer remarks.
3. **Every Request Runs Through 8 Defensive Layers** before returning a response to the browser.

---

## 2. End-to-End Request Lifecycle

```mermaid
flowchart TD
    UI["Browser UI (Admin / Analytics / Future Faculty Chatbot)"]
    UI --> Auth["1. JWT / Keycloak SSO + RBAC & Scope Check (401/403)"]
    Auth --> RL["2. Per-User Sliding-Window Rate Limiter (15 req / 5 min -> 429)"]
    RL --> Guard["3. Pre-LLM Input Guardrails (Length, Injection, XSS, SQLi -> 400; Cold Turn-1 Domain -> out_of_domain)"]
    Guard --> Sandbox["4. XML Untrusted-Data Sandboxing (<untrusted_user_message>, <untrusted_rubric_document>)"]
    Sandbox --> CB["5. Circuit Breaker (CLOSED/OPEN/HALF-OPEN) + Concurrency Slot Limiter (max 4 -> 503 Busy)"]
    CB --> Call["6. LLM Upstream Call (1 Transient Network Retry + 1 Pydantic JSON Self-Repair Retry)"]
    Call --> Scope["7. Independent Server Validation (Pydantic Schema + Anti-IDOR Scope Check)"]
    Scope --> Persist["8. Persist Private Session (ai_copilot_sessions, owner_email isolated) + Security Audit Log (activity_logs)"]
    Persist --> Header["9. HTTP Response with Cache-Control: no-store, private + Vary: Authorization"]
```

---

## 3. File-by-File Ownership Map (Across All 3 Repos)

### A. Main Backend (`Faculty_appraisal`)
| File | Responsibility |
| :--- | :--- |
| `src/setup/llm_client.py` | Provider-agnostic async LLM client (`openai_compatible`, `ollama`, `custom_http`, zero-persistence allowlisted BYOK), **Circuit Breaker**, **Concurrency Slot Limiter**, **Transient Network Retry**, **Pydantic JSON Self-Repair**, **30s Reachability Probe**, and **Telemetry** (`get_llm_telemetry()`). |
| `src/setup/llm_guardrails.py` | Prompt sanitization, `<untrusted_*>` tag neutralization, prompt-injection / jailbreak / XSS / SQLi / secret-exfiltration detector, conversation-aware cold-turn domain filter, per-user sliding-window rate limiter, `redact_secret()`, and `DEFAULT_FRIENDLY_ERROR`. |
| `src/setup/document_extractor.py` | Safe `.pdf` / `.docx` / `.txt` / `.md` rubric extraction (5 MB cap, magic-byte validation, 24,000-char cap). |
| `src/api/v1/llm.py` | Admin AI Form Co-Pilot endpoints (`/status`, `/verify-byok`, `/draft-form`, `/sessions`, `/sessions/{id}`). |
| `src/models/core.py` & `migrations/047_ai_copilot_sessions.sql` | Per-user cross-device persistent chat sessions table (`ai_copilot_sessions`, strictly `owner_email` isolated, max 20/user/portal, never stores BYOK keys). |
| `src/setup/read_cache.py` & `src/main.py` | Global `/api/*` & `/uploads/*` `Cache-Control: no-store, private` middleware + strictly allowlisted non-confidential config cache. |
| `tests/test_pluggable_llm_form_drafter.py` | Unit, security, multi-turn, BYOK, circuit-breaker, concurrency, and multi-admin session isolation tests. |
| `tests/evals/pbas_llm_eval_cases.json` & `scripts/eval_llm_pipeline.py` | 40-case golden evaluation benchmark runner (`--mode heuristic|byok|local`). |

### B. Analytics Microservice (`Faculty_appraisal_Analytics`)
| File | Responsibility |
| :--- | :--- |
| `app/core/llm_client.py` | Sync counterpart of `llm_client.py` with identical Circuit Breaker, Concurrency Limiter, Transient Retry, JSON Self-Repair, BYOK Allowlist, and Telemetry. |
| `app/core/llm_guardrails.py` | Analytics-domain guardrails (prompt injection, out-of-domain filter, per-user rate limit, secret redaction). |
| `app/core/audit_logger.py` | Writes Analytics AI usage & blocked guardrail events into the shared `activity_logs` table (zero keys/PII). |
| `app/core/copilot_sessions.py` | Cross-device private Chart Co-Pilot sessions (`portal = 'analytics_chart'`, strictly `owner_email` isolated; never caches live faculty rows — re-executes chart spec live on resume). |
| `app/core/cache.py` & `app/main.py` | Scope-isolated Analytics cache (blocks PII prefixes, returns deep copies) + global `/api/*` `Cache-Control: no-store, private` headers. |
| `app/api/v1/endpoints/custom_analytics.py` | Conversational Chart Co-Pilot endpoints (`/llm-status`, `/verify-byok`, `/ai-draft-chart`, `/ai-sessions`). |
| `frontend/src/pages/CustomDashboardPage.jsx` & `frontend/src/services/customAnalyticsApi.js` | Split-pane Chart Co-Pilot UI, `☁ Saved Chats` switcher, and `sessionStorage`-only BYOK drawer. |

### C. Admin Panel (`pbas_admin`)
| File | Responsibility |
| :--- | :--- |
| `src/components/AiFormDraftModal.jsx` | Split-pane Dynamic Form Co-Pilot modal, clickable clarifying questions, Blueprint Overview, persistent rubric attachment, `☁ Saved Chats` auto-resume, and `sessionStorage`-only BYOK drawer. |
| `src/api/client.js` | `api.llm.*` methods + `sessionStorage` BYOK helpers (automatically wiped on `logout()`). |
| `src/pages/settings/SecurityPage.jsx` | Displays live **Local LLM VM** status + **LLM Reliability** telemetry (`Circuit`, `Slots`, `OK/Total`, `Avg Latency`). |
| `nginx.conf` | Gzip compression + `Cache-Control: no-store` on `/panel/config.js` & `/panel/index.html`. |

---

## 4. Reliability Mechanisms Explained (Circuit Breaker & Concurrency)

### 4.1 Concurrency Slot Limiter (Protects GPU VRAM)
A single college GPU VM running a 7B–14B model can typically process **2–4 concurrent requests** smoothly; 30 simultaneous requests can OOM the GPU.
- Controlled by `LLM_MAX_CONCURRENT_REQUESTS` (default **`4`**) and `LLM_QUEUE_WAIT_SECONDS` (default **`10`**).
- If all slots are busy, incoming requests wait politely up to `LLM_QUEUE_WAIT_SECONDS`. If still full, PBAS returns **`HTTP 503`** with a friendly *"AI assistant is currently handling peak load. Please try again in a few seconds."* — keeping the rest of PBAS 100% responsive.

### 4.2 Automatic Circuit Breaker (`CLOSED → OPEN → HALF-OPEN`)
Prevents cascading 60-second hangs when the Local LLM VM freezes or crashes:
- **`CLOSED` (Normal):** Requests flow normally.
- **`OPEN` (Fail-Fast):** After `LLM_CIRCUIT_FAILURE_THRESHOLD` (default **`3`**) consecutive upstream server errors/timeouts (each already given 1 automatic transient retry), the circuit opens for `LLM_CIRCUIT_COOLDOWN_SECONDS` (default **`60s`**). All server LLM requests immediately return `HTTP 503` in `< 1ms` instead of hanging, and `/llm/status` reports `mode_label: "Circuit Open (Auto-Recovering)"`.
- **`HALF-OPEN` (Self-Healing):** Once cooldown expires, the next request is allowed through as a test probe. If it succeeds → circuit flips back to **`CLOSED`**; if it fails → circuit re-opens for another cooldown period.
- **Note on BYOK Isolation:** A single user entering a broken personal BYOK key **never** trips the shared server Local LLM circuit breaker!

### 4.3 Complete Environment Variable Reference

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `LLM_ENABLED` | `false` | Master switch for college Local LLM VM. |
| `LLM_PROVIDER` | `mock` | `openai_compatible` (recommended), `ollama`, `custom_http`, or `mock`. |
| `LLM_BASE_URL` | `""` | Internal URL of the Local LLM VM (e.g., `http://10.100.0.50:11434/v1`). |
| `LLM_MODEL` | `""` | Model ID (e.g., `qwen2.5:14b-instruct`). |
| `LLM_API_KEY` | `""` | Optional bearer/header secret for internal LLM VM. |
| `LLM_TIMEOUT_SECONDS` | `60` | Per-call upstream HTTP timeout (clamped `5–300s`). |
| `LLM_MAX_CONCURRENT_REQUESTS` | `4` | Max simultaneous in-flight LLM calls per backend worker (`1–32`). |
| `LLM_QUEUE_WAIT_SECONDS` | `10` | Max seconds a request waits for a free LLM slot before returning `503 Busy`. |
| `LLM_CIRCUIT_FAILURE_THRESHOLD` | `3` | Consecutive upstream failures before opening the circuit breaker (`1–20`). |
| `LLM_CIRCUIT_COOLDOWN_SECONDS` | `60` | Seconds circuit stays `OPEN` before a `HALF-OPEN` recovery probe (`1–600s`). |
| `LLM_RATE_LIMIT_MAX_REQUESTS` | `15` | Per-user sliding-window request limit. |
| `LLM_RATE_LIMIT_WINDOW_SECONDS` | `300` | Sliding-window duration in seconds (5 minutes). |
| `LLM_ALLOW_BYOK` | `true` (non-prod) / `false` (prod) | Enables zero-persistence `sessionStorage` BYOK mode when Local LLM is offline. |
| `LLM_ALLOW_LOCAL_FALLBACK` | `false` | Local developer testing only — enables deterministic heuristic parser without an LLM. |

---

## 5. How to Add a New AI Feature Safely (7-Step Developer Checklist)

When building upcoming features like the **Faculty Support Chatbot** or **Research Publication Verification**, follow these 7 mandatory steps so security and reliability never regress:

1. **Enforce Auth & RBAC First:** Authenticate via `CurrentUser` / `require_analytics_role` and verify the caller is allowed to use the feature. Never expose an unauthenticated LLM endpoint.
2. **Apply Rate Limiting + Input Guardrails:** Call `check_llm_rate_limit(user_email)`, `sanitize_untrusted_text()`, `detect_prompt_injection()`, and (on cold Turn 1) a domain relevance check **before** calling the LLM.
3. **Sandbox Untrusted Text & Strip PII:** Wrap all user messages, chat history, and extracted document text in `wrap_untrusted(...)`. Never pass faculty passwords, emails, or confidential remarks of other users into the LLM prompt.
4. **Always Call `generate_structured_json()` (Never Raw `httpx`):** Calling our shared client automatically gives you the **Circuit Breaker**, **Concurrency Semaphore**, **Transient Retry**, **1-shot Pydantic JSON Self-Repair**, **BYOK Allowlist**, **Key Redaction**, and **Live Telemetry** for free!
5. **Handle Errors with `DEFAULT_FRIENDLY_ERROR`:** Never return raw Python tracebacks or upstream provider error bodies to the browser; return `DEFAULT_FRIENDLY_ERROR` (`HTTP 502`) or `UNAVAILABLE_USER_MESSAGE` (`HTTP 503`).
6. **Audit Log Every Usage & Isolate Persisted State:** Write an event to `activity_logs` (who, role, purpose, outcome, source_mode — zero keys/PII). If saving chat history in `ai_copilot_sessions`, assign a dedicated `portal` key (e.g., `'faculty_support'`) and enforce `LOWER(owner_email) = LOWER(current_user.email)` on every query.
7. **Add Security Tests + Golden Eval Cases:** Add automated `pytest` cases covering injection blocking (`400`), out-of-domain refusal, multi-user isolation (`404`/`403`), and `Cache-Control: no-store`, and add new scenarios to `tests/evals/pbas_llm_eval_cases.json`.

---

## 6. Troubleshooting Runbook

| Symptom / HTTP Status | Root Cause | How to Verify & Resolve |
| :--- | :--- | :--- |
| **`HTTP 503` — *"AI features are not available right now."*** | `LLM_ENABLED=false`, Local LLM VM unreachable, OR **Circuit Breaker is `OPEN`**. | Check Admin Panel → **Security → LLM Reliability** (or `GET /api/v1/admin/llm/status?force=true`). If `circuit_state == "open"`, wait `cooldown_remaining_seconds` for automatic half-open recovery and check LLM VM health. |
| **`HTTP 503` — *"currently handling peak load"*** | All `LLM_MAX_CONCURRENT_REQUESTS` slots were occupied longer than `LLM_QUEUE_WAIT_SECONDS`. | Normal backpressure during peak traffic. If your GPU VM has headroom, increase `LLM_MAX_CONCURRENT_REQUESTS` (e.g., from `4` to `6–8`) in `.env`. |
| **`HTTP 429` — *"Too many AI requests"*** | Single user exceeded `LLM_RATE_LIMIT_MAX_REQUESTS` (15) in 5 minutes. | Wait `Retry-After` seconds, or adjust `LLM_RATE_LIMIT_MAX_REQUESTS` if needed. |
| **`HTTP 400`** | Guardrail blocked prompt injection/XSS/SQLi, unsupported file type/magic bytes, or unallowlisted BYOK provider. | Check Admin Panel → **Activity Logs** (`ai_guardrail_blocked`) for the exact rule triggered. |
| **`HTTP 502` — `DEFAULT_FRIENDLY_ERROR`** | Model returned malformed JSON twice in a row (even after automatic self-repair retry) or BYOK provider errored. | Inspect backend container logs (`docker logs pbas_backend_test --tail 100`) and run `python scripts/eval_llm_pipeline.py` to check model JSON adherence; use `qwen2.5:14b-instruct` or `gemini-2.5-flash` with `LLM_TEMPERATURE=0.1–0.2`. |


---

## 9. Multi-Portal Customer Support & Marked Auto-Fill Chatbot

Implemented across all 4 repositories (`Faculty_appraisal`, `Appraisal-form-2.0`, `pbas_admin`, `Faculty_appraisal_Analytics`):

- **Live Dynamic Form Sync & Zero Cross-Form Leakage (`src/setup/support_chat_engine.py`, `src/api/v1/support_chat.py`):**
  - Resolves the caller's authorized form family authoritatively from PostgreSQL (`FacultyProfile` + `School.default_form` + `FormSectionDefinition`) at request time — any Dynamic Form edit or new school form is immediately reflected with zero retraining or redeployment.
  - Strictly isolates prompts: Standard faculty never receive Creative, Non-Teaching, or Admin schemas; Higher Authorities reviewing a subordinate pass Anti-IDOR school/department checks before loading that target's form schema.
- **Marked Auto-Fill (Faculty & Higher Authorities):**
  - Server-side `validate_autofill_payload()` drops hallucinated column keys, clamps numeric values to live `maxMarks`, and restricts Higher-Authority suggestions to draft `reviewer_remark` / `reviewer_score_suggestion` (NEVER auto-approving, auto-rejecting, or auto-submitting).
  - UI displays an unmistakable amber **`✨ AI-Filled — Please Verify`** banner with **Confirm (`✓`)** and **Undo (`↩`)** controls.
- **Voice Input, Ephemeral Document Upload & PII-Scrubbed Persistence:**
  - Browser-native Web Speech API (`SpeechRecognition`) dictation across Faculty, Reviewer, and Admin portals.
  - Optional ephemeral PDF/DOCX/TXT attachment (`SUPPORT_CHAT_ALLOW_DOC_UPLOAD=true`, <= 2 MB, <= 4,000 chars) extracted strictly in memory and NEVER saved to disk or PostgreSQL.
  - `src/setup/pii_scrubber.py` redacts emails, phone numbers, Aadhaar, PAN, IFSC, JWTs, API keys, and credentials before saving chat history into `ai_copilot_sessions`; **Clear Chat** permanently deletes persisted rows.
- **Offline Safety Gate & Automated 32-Case Evaluator:**
  - Enforces `HTTP 503` (`"AI features are not available right now."`) when the Local LLM VM is offline, while `/api/v1/support-chat/quick-help` serves live-schema FAQs offline.
  - Automated 32-case evaluation suite (`tests/evals/support_chatbot_eval_cases.json` + `tests/test_support_chatbot.py`) and `activity_logs` monitoring telemetry (`support_chat_turn`, `support_chat_autofill_event`, `support_chat_cleared`, `support_chat_guardrail_blocked`, `support_chat_rate_limited`).
