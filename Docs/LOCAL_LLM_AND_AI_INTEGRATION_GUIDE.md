# Pluggable Local LLM & AI Integration Guide (PBAS Ecosystem)

PBAS includes a **provider-agnostic, pluggable Local LLM architecture** designed to connect to an internal university/college LLM VM (such as **Ollama**, **vLLM**, **llama.cpp server**, **TGI**, **LiteLLM**, or a custom internal HTTP wrapper) with **zero code changes** — purely via `.env`.

When no LLM VM is connected (`LLM_ENABLED=false`, the default) or when a configured LLM VM is unreachable, PBAS activates its **Live Availability Safety Gate**: AI endpoints return **`HTTP 503`** (`"AI features are not available right now."`) and all AI UI controls automatically disable with that notice. As soon as the LLM VM comes online, background health probes detect it and unlock AI controls automatically — **no restart required**.

*(For offline local developer testing without an LLM VM, you can explicitly opt into the deterministic heuristic parser by setting `LLM_ALLOW_LOCAL_FALLBACK=true` in `.env.local`.)*

---

## 1. Where the Local LLM Is Used

| Portal | Feature | Endpoint | Human-in-the-Loop & Privacy Rule |
|---|---|---|---|
| **Admin Panel (`pbas_admin`)** + **`Faculty_appraisal`** | **AI Dynamic Form Drafter** (Draft new or modified forms from a natural-language prompt and/or uploaded **PDF, DOCX, TXT, MD** rubric) | `GET /api/v1/admin/llm/status`<br>`POST /api/v1/admin/llm/draft-form` | **NEVER writes directly to `form_section_definitions`.** Returns a Pydantic-validated preview draft that loads into Step 2 (**Tables**) of the Form Builder for Admin review & explicit save. Sends **zero faculty PII** — only Admin prompt/rubric text. |
| **Analytics Portal (`Faculty_appraisal_Analytics`)** | **Ask AI to Build a Chart** (Natural-language prompt → Custom Analytics Dashboard graph) | `GET /api/v1/analytics/custom/llm-status`<br>`POST /api/v1/analytics/custom/ai-draft-chart` | **NEVER writes raw SQL and NEVER sends faculty names, emails, or scores to the LLM.** Sends ONLY the whitelisted `DATASET_CATALOG` schema + user prompt, validates the JSON `CustomChartSpec` via Pydantic, and executes strictly inside the user's confidentiality scope (`school`/`division`/`department`). |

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
3. **Role-Based Access & Audit Logging:**
   - `/api/v1/admin/llm/*` requires `admin` or `super_admin` (`403` for faculty/staff). Every AI form draft logs `ai_form_draft_generated` in `activity_logs` without storing uploaded file contents.
   - `/api/v1/analytics/custom/ai-draft-chart` enforces `analytics_access_policies` and the user's confidentiality scope (`403` if a scoped Director prompts for another school or Non-Teaching data).

---

## 5. Recommended Local Models & Hardware Notes

For reliable structured JSON output on an internal college VM:
- **Best overall (12–16 GB VRAM):** `qwen2.5:14b-instruct` or `qwen2.5:7b-instruct`
- **Lightweight (8 GB VRAM or fast CPU):** `llama3.1:8b-instruct` or `mistral-nemo`
- Keep `LLM_TEMPERATURE=0.1` to `0.2` for deterministic JSON formatting.
- If running on CPU-only hardware, increase `LLM_TIMEOUT_SECONDS=120` and adjust Nginx `proxy_read_timeout 120s;` for `/api/v1/admin/llm/draft-form` and `/api/v1/analytics/custom/ai-draft-chart`.
