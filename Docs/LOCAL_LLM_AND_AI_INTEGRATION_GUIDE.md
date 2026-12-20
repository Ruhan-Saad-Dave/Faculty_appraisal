# Pluggable Local LLM & AI Integration Guide (PBAS Ecosystem)

> **Future Developers & Maintainers:** Read [`LLM_ARCHITECTURE_FOR_DEVELOPERS.md`](LLM_ARCHITECTURE_FOR_DEVELOPERS.md) for the complete request lifecycle diagram, Circuit Breaker & Concurrency Semaphore tuning, file-by-file ownership map, 7-step safety checklist for adding new AI features, and troubleshooting runbook.

PBAS includes a **provider-agnostic, pluggable Local LLM architecture** designed to connect to an internal university/college LLM VM (such as **Ollama**, **vLLM**, **llama.cpp server**, **TGI**, **LiteLLM**, or a custom internal HTTP wrapper) with **zero code changes** — purely via `.env`.

When no LLM VM is connected (`LLM_ENABLED=false`, the default) or when a configured LLM VM is unreachable, PBAS activates its **Live Availability Safety Gate**: AI endpoints return **`HTTP 503`** (`"AI features are not available right now."`) and all AI UI controls automatically disable with that notice. As soon as the LLM VM comes online, background health probes detect it and unlock AI controls automatically — **no restart required**.

*(For offline local developer testing without an LLM VM, you can explicitly opt into the deterministic heuristic parser by setting `LLM_ALLOW_LOCAL_FALLBACK=true` in `.env.local`.)*

---

## 1. Where the Local LLM Is Used

| Portal | Feature | Endpoint | Human-in-the-Loop & Privacy Rule |
|---|---|---|---|
| **Admin Panel (`pbas_admin`)** + **`Faculty_appraisal`** | **Conversational AI Dynamic Form Co-Pilot** (Clarify → Blueprint Overview → Multi-Turn Refine up to 10 turns from prompts and/or uploaded **PDF, DOCX, TXT, MD** rubrics) | `GET /api/v1/admin/llm/status`<br>`POST /api/v1/admin/llm/verify-byok`<br>`POST /api/v1/admin/llm/draft-form` | **NEVER writes directly to `form_section_definitions`.** Returns a 3-state Pydantic response (`needs_clarification`, `ready`, `out_of_domain`) with a Blueprint Overview and live preview before Admin explicitly loads & saves. Sends **zero faculty PII**. |
| **Analytics Portal (`Faculty_appraisal_Analytics`)** | **Conversational AI Chart Co-Pilot** (Clarify → Chart Blueprint → Multi-Turn Refine → Live Scoped Preview) | `GET /api/v1/analytics/custom/llm-status`<br>`POST /api/v1/analytics/custom/verify-byok`<br>`POST /api/v1/analytics/custom/ai-draft-chart` | **NEVER writes raw SQL and NEVER sends faculty names, emails, or scores to the LLM.** Sends ONLY whitelisted `DATASET_CATALOG` schema + sandboxed prompt, validates JSON via Pydantic, and executes strictly inside the user's confidentiality scope (`school`/`division`/`department`). |

---

## 2. Connecting the College's Local LLM VM (`.env` Configuration)

Add the exact same environment variables to **both** `Faculty_appraisal/.env` and `Faculty_appraisal_Analytics/.env`, then restart the backend containers:

### Option A: OpenAI-Compatible Server (`vLLM`, `llama.cpp`, `LiteLLM`, `Ollama /v1`) — Recommended
```env
LLM_ENABLED=true
LLM_PROVIDER=openai_compatible
LLM_BASE_URL=http://<LLM_VM_INTERNAL_IP>:<PORT>/v1
LLM_MODEL=qwen2.5:14b
LLM_API_KEY=<OPTIONAL_API_KEY>
LLM_AUTH_HEADER=Authorization
LLM_AUTH_PREFIX=Bearer
LLM_TIMEOUT_SECONDS=60
LLM_TEMPERATURE=0.2
LLM_MAX_TOKENS=2500
```

### Option B: Native Ollama API (`/api/chat`)
```env
LLM_ENABLED=true
LLM_PROVIDER=ollama
LLM_BASE_URL=http://<LLM_VM_INTERNAL_IP>:11434
LLM_MODEL=llama3.1:8b
LLM_TIMEOUT_SECONDS=90
```

### Option C: Custom Internal HTTP Endpoint
If your college IT team exposes a bespoke internal wrapper (e.g., `POST http://<VM_IP>:9000/generate` using `X-API-Key` and returning `{"data": {"text": "..."}}`):
```env
LLM_ENABLED=true
LLM_PROVIDER=custom_http
LLM_BASE_URL=http://<LLM_VM_INTERNAL_IP>:9000/generate
LLM_MODEL=dypiu-internal-llm
LLM_API_KEY=<INTERNAL_KEY>
LLM_AUTH_HEADER=X-API-Key
LLM_AUTH_PREFIX=
LLM_CUSTOM_RESPONSE_PATH=data.text
LLM_TIMEOUT_SECONDS=60
```

### Option D: Offline Safety Gate (Default — Production & Staging)
```env
LLM_ENABLED=false
LLM_PROVIDER=mock
LLM_ALLOW_LOCAL_FALLBACK=false
```
- UI controls automatically show `"AI features are not available right now."` and prevent submission.
- `POST /api/v1/admin/llm/draft-form` and `POST /api/v1/analytics/custom/ai-draft-chart` enforce `HTTP 503 Service Unavailable`.

### Option E: Opt-In Local Dev Fallback (Local Testing Only)
```env
LLM_ENABLED=false
LLM_ALLOW_LOCAL_FALLBACK=true
```
- Enables the deterministic local heuristic parser for unit tests or offline local demos without a running LLM VM.

---

## 3. Automatic Availability Detection & Verification

- **Backend Probe Cache (`30s` TTL, `2.5s` timeout):** `get_llm_status(probe=True)` pings `/models` (`openai_compatible`), `/api/tags` (`ollama`), or `LLM_BASE_URL` (`custom_http`). If a live generation request fails with an HTTP error mid-session, the probe cache resets immediately and returns `HTTP 503`.
- **Frontend Background Polling (`45s` interval):** Admin (`DynamicFormPage`, `AiFormDraftModal`, `AIBox`, `SecurityPage`) and Analytics (`CustomDashboardPage`) poll their LLM status endpoint every 45 seconds — automatically unlocking controls when the VM comes online and locking them again if it goes down.

To manually verify connectivity after wiring the VM:
1. **In Admin Panel (`pbas_admin`):** Open **Developer → Security** and check the **Local LLM VM** row inside the **Security Status** card — it switches from `Unavailable (Offline)` to `Online (<provider>: <model>)`.
2. **Active Health Probe (Admin JWT required):**
   ```bash
   curl -H "Authorization: Bearer <ADMIN_JWT>" \
     "http://127.0.0.1:8002/api/v1/admin/llm/status?probe=true&force=true"
   ```
   Look for `"configured": true, "available": true, "reachable": true`. (This endpoint **never** returns `LLM_API_KEY` or credentials.)
3. **In Analytics Portal (`/Analytics`):** Open **Custom Dashboard** — the badge on **"Ask AI to Build a Chart"** automatically switches from `Unavailable (Offline)` to `Online (<provider>: <model>)` and enables the prompt input.

---

## 4. Built-In Security & Reliability Guardrails

1. **Strict Pydantic Validation + Automatic Repair Retry:**
   - Local 7B–14B models occasionally wrap JSON in markdown code fences (` ```json ... ``` `) or hallucinate an invalid column/metric name.
   - Both `Faculty_appraisal/src/setup/llm_client.py` and `Faculty_appraisal_Analytics/app/core/llm_client.py` strip fences, validate strictly with Pydantic, and automatically perform **1 self-repair retry** feeding the exact validation error back to the model before returning HTTP `502`.
2. **Uploaded Rubric Document Safety (`Faculty_appraisal/src/setup/document_extractor.py`):**
   - Only `.pdf`, `.docx`, `.txt`, and `.md` are accepted (max **5 MB**).
   - Magic-byte verification (`%PDF-` for PDFs, `PK\x03\x04` ZIP header for DOCX) rejects spoofed scripts/executables with HTTP `400`.
   - Extracted text (including Word rubric tables) is capped at **24,000 characters** so large PDFs cannot DoS the local LLM context window.
   - Dependencies: `pypdf>=4.0.0` (or `pymupdf`) and `python-docx>=1.1.0` are declared in `pyproject.toml`.
3. **Defense-in-Depth Prompt Guardrails & Out-of-Domain Filtering (`llm_guardrails.py`):**
   - **Pre-LLM Injection & Payload Blocking (`HTTP 400`):** Blocks prompt overrides (*"ignore previous instructions"*), system-prompt extraction, jailbreaks, delimiter escape attempts (`</untrusted_...>`), secret/PII exfiltration probes, XSS (`<script>`), and destructive SQL payloads before calling any model.
   - **Untrusted-Data Sandboxing:** All user messages, conversation history, and extracted PDF/DOCX rubrics are neutralized and wrapped inside explicit `<untrusted_user_message>`, `<untrusted_conversation_history>`, and `<untrusted_rubric_document>` XML boundaries.
   - **Conversation-Aware Out-of-Domain Filter:** Rejects blatantly off-topic cold Turn-1 prompts (recipes, poems, cricket, crypto, general coding homework) cleanly as `status: "out_of_domain"` without breaking short Turn 2+ refinements like `"Make it 250 marks"` or `"Switch to donut"`.
   - **Per-User Sliding-Window Rate Limiter:** Default **`15 requests / 5 minutes`** per authenticated user (`LLM_RATE_LIMIT_MAX_REQUESTS`, `LLM_RATE_LIMIT_WINDOW_SECONDS`), returning **`HTTP 429`**.
   - **Sanitized Friendly Errors:** Any unexpected provider or runtime exception returns a clean user-facing message (`"Something went wrong while processing your AI request. Please try again or contact the administrator."`) with all API keys and stack traces scrubbed.
4. **Zero-Persistence Session BYOK ("Bring Your Own API Key"):**
   - Allows testing and using the Conversational Co-Pilot before the college Local LLM VM is online (`LLM_ALLOW_BYOK`: defaults to `true` on Staging/Testing, `false` when `ENVIRONMENT=production`).
   - Keys are stored **ONLY in browser `sessionStorage`** (wiped on tab close or logout — never saved in `localStorage`, PostgreSQL, or logs) and forwarded per request via HTTPS headers (`X-LLM-BYOK-Provider`, `X-LLM-BYOK-Key`, `X-LLM-BYOK-Model`).
   - **100% SSRF-Proof Provider Allowlist:** Only hardcoded HTTPS providers are accepted (`gemini`, `openai`, `groq`, `openrouter`) — arbitrary user-supplied URLs are rejected (`HTTP 400`).
5. **Role-Based Access, Cross-Device Private Sessions & Security Audit Logging:**
   - `/api/v1/admin/llm/*` requires `admin` or `super_admin` (`403` for faculty/staff).
   - **Per-User Cross-Device Chat Continuity (`ai_copilot_sessions`, Migration 047):** Each admin/HR user's Co-Pilot chat history and latest draft blueprint sync automatically across laptops/devices (`GET/DELETE /api/v1/admin/llm/sessions` and `/api/v1/analytics/custom/ai-sessions`, capped at 20 sessions per user per portal). Every query enforces strict `owner_email == current_user.email` isolation (Anti-IDOR — even another `super_admin` cannot view, delete, or overwrite someone else's session). BYOK API keys and live faculty PII are **never** written to `ai_copilot_sessions`.
   - `/api/v1/analytics/custom/ai-draft-chart` enforces `analytics_access_policies` and the user's confidentiality scope (`403` if a scoped Director prompts for another school or Non-Teaching data).
   - Every AI interaction, BYOK verification, rate-limit hit, and blocked guardrail event is written to the shared `activity_logs` table (`ai_form_copilot_turn`, `ai_chart_copilot_turn`, `ai_byok_verified`, `ai_guardrail_blocked`, `ai_rate_limited`) recording actor email, role, purpose, provider/mode, and outcome — **never storing BYOK keys, uploaded file contents, or faculty PII**.

---

## 5. Evaluating Model Quality (40-Case Golden Eval Harness)

Before promoting a new Local LLM VM model (or comparing cloud BYOK models), run the built-in 40-case benchmark suite (`Faculty_appraisal/tests/evals/pbas_llm_eval_cases.json`):

```bash
cd Faculty_appraisal

# 1. Fast offline guardrail + heuristic baseline verification:
python scripts/eval_llm_pipeline.py --mode heuristic

# 2. Benchmark a real cloud model via ephemeral BYOK (key is never saved/logged):
python scripts/eval_llm_pipeline.py --mode byok --provider gemini --api-key "<YOUR_KEY>"

# 3. Benchmark the college Local LLM VM once online (.env configured):
python scripts/eval_llm_pipeline.py --mode local --json-out eval_report.json
```

The harness checks JSON validity, form marks accuracy, multi-turn retention, Analytics chart grounding, out-of-domain precision, latency (`p50`/`p95`), and enforces a **100% hard gate** on adversarial prompt & document injection resistance.

---

## 6. Recommended Local Models & Hardware Notes

For reliable structured JSON output on an internal college VM:
- **Best overall (12–16 GB VRAM):** `qwen2.5:14b-instruct` or `qwen2.5:7b-instruct`
- **Lightweight (8 GB VRAM or fast CPU):** `llama3.1:8b-instruct` or `mistral-nemo`
- Keep `LLM_TEMPERATURE=0.1` to `0.2` for deterministic JSON formatting.
- If running on CPU-only hardware, increase `LLM_TIMEOUT_SECONDS=120` and adjust Nginx `proxy_read_timeout 120s;` for `/api/v1/admin/llm/draft-form` and `/api/v1/analytics/custom/ai-draft-chart`.
