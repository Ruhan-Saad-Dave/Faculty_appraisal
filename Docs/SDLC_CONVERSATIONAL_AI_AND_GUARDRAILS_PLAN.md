# PBAS SDLC Plan: Conversational AI Co-Pilot, Guardrails, BYOK & Eval Harness

> **Status:** Implemented & Verified on `staging` (Testing Server Only). Production (`main`) remains untouched until staging QA & live model eval sign-off.

## Summary of Delivered Capabilities
1. **3-State Conversational AI Co-Pilot (`needs_clarification` / `ready` / `out_of_domain`):**
   - **Admin Dynamic Form Co-Pilot** (`Faculty_appraisal/src/api/v1/llm.py` + `pbas_admin/src/components/AiFormDraftModal.jsx`): Clarifies vague Turn-1 requests, presents a short Blueprint Overview card + clickable clarifying questions, supports up to 10 turns of refinement with persistent rubric attachment, and never mutates `form_section_definitions` until explicitly applied & saved.
   - **Analytics Chart Co-Pilot** (`Faculty_appraisal_Analytics/app/api/v1/endpoints/custom_analytics.py` + `frontend/src/pages/CustomDashboardPage.jsx`): Split-pane chat + Blueprint Overview + live scope-enforced `CustomWidgetRenderer` preview with explicit Pin to Dashboard / Customize in Studio actions.
2. **Defense-in-Depth LLM Security Guardrails (`llm_guardrails.py` in both backends):**
   - Prompt injection, jailbreak, system-prompt extraction, delimiter-escape, secret/PII exfiltration, XSS, and SQLi blocking (`HTTP 400`).
   - XML untrusted-data sandboxing (`<untrusted_user_message>`, `<untrusted_rubric_document>`, `<untrusted_conversation_history>`).
   - Conversation-aware out-of-domain filter (strict on cold Turn 1, flexible on Turn 2+ short refinements).
   - Per-user sliding-window rate limiting (`15 req / 5 min` → `HTTP 429`).
   - Sanitized default error message (`"Something went wrong while processing your AI request. Please try again or contact the administrator."`) preventing raw traceback or key leakage.
3. **Zero-Persistence Session BYOK ("Bring Your Own API Key"):**
   - Gated by `LLM_ALLOW_BYOK` (default `true` in non-production, `false` in `ENVIRONMENT=production`).
   - Stored strictly in browser `sessionStorage` (wiped on tab close/logout, never written to DB, `localStorage`, or logs).
   - Hardcoded provider allowlist (`gemini`, `openai`, `groq`, `openrouter`) — zero user-supplied `base_url` (100% SSRF-proof).
   - Dedicated verification endpoints (`POST /api/v1/admin/llm/verify-byok` & `POST /api/v1/analytics/custom/verify-byok`).
4. **Full AI Security Audit Logging (`activity_logs`):**
   - Logs every Co-Pilot request, BYOK verification, rate-limit hit, and blocked guardrail attempt (`ai_form_copilot_turn`, `ai_chart_copilot_turn`, `ai_byok_verified`, `ai_guardrail_blocked`, `ai_rate_limited`) with actor email, role, purpose, provider/mode, and outcome — strictly excluding API keys and faculty PII.
5. **Phase 7 — 40-Case Golden LLM Evaluation Harness:**
   - Dataset: `Faculty_appraisal/tests/evals/pbas_llm_eval_cases.json`
   - Runner: `Faculty_appraisal/scripts/eval_llm_pipeline.py` (`--mode heuristic|byok|local`)
   - Baseline verified at **40/40 (100%)** with **100% security injection resistance**.

See [`LOCAL_LLM_AND_AI_INTEGRATION_GUIDE.md`](LOCAL_LLM_AND_AI_INTEGRATION_GUIDE.md) for operational setup, environment variables, and running live BYOK / Local LLM evaluations.
