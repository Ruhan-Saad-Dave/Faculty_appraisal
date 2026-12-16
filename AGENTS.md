# AGENTS.md — Faculty Appraisal Backend (`Faculty_appraisal`)

Read these guides **before** modifying code, migrations, Docker config, or deployment scripts:

1. **[`Docs/HANDOVER_GUIDE.md`](Docs/HANDOVER_GUIDE.md)** — Full system architecture (all 4 PBAS repos: `Faculty_appraisal`, `pbas_admin`, `Appraisal-form-2.0`, `Faculty_appraisal_Analytics`), Agile workflow, shared-VM safety warnings, and **10 past production mistakes to never repeat**.
2. **[`Docs/TESTING_AND_DEPLOYMENT_RUNBOOK.md`](Docs/TESTING_AND_DEPLOYMENT_RUNBOOK.md)** — Local `pytest` commands, Docker build/run commands (Prod & Test), Scheduled Maintenance Broadcast deploy workflow, migrations `042`–`045`, post-deploy security checks, and DB/lock troubleshooting.
3. **[`Docs/DYNAMIC_FORM_BUILDER_GUIDE.md`](Docs/DYNAMIC_FORM_BUILDER_GUIDE.md)** — Dynamic Form Builder architecture, AI Form Drafter workflow, annual form update playbook, and multi-year data preservation gotchas.
4. **[`Docs/LOCAL_LLM_AND_AI_INTEGRATION_GUIDE.md`](Docs/LOCAL_LLM_AND_AI_INTEGRATION_GUIDE.md)** — Pluggable Local LLM VM adapter (`.env` config for `openai_compatible` / `ollama` / `custom_http` / `mock`), PDF/DOCX extraction safety, and zero-PII rules.
5. **[`Docs/SECURITY_POSTMORTEM_AND_GUARDRAILS.md`](Docs/SECURITY_POSTMORTEM_AND_GUARDRAILS.md)** — Mandatory security invariants (public registration, email verification, `psql` restore RCE/deadlock, file upload path traversal, Zip Slip, secret masking).
6. **[`Docs/LOCAL_DEMO_SETUP.md`](Docs/LOCAL_DEMO_SETUP.md)** — Zero-Postgres localhost demo quickstart (`python scripts/local_demo/run_backend.py`) with auto-seeded 2-year synthetic dummy DB (`2025-2026` & `2026-2027`) and 25 demo accounts.
7. **[`CLAUDE.md`](CLAUDE.md)** — Source layout, boundaries (do **not** touch `admin_ui/`), key SQLAlchemy/FastAPI patterns, and commit style.

## Non-Negotiable Rules for Any Human or AI Contributor
- **Never commit secrets, `.env*` files, `.sql` backups, `.xlsx` sheets, `uploads/feedback/`, or raw VM IPs.**
- **Never weaken security checks** (`POST /auth/register`, `POST /auth/login`, `POST /upload`, `POST /admin/restore/db`, `POST /admin/restore/uploads`, `GET /schools/{code}/hods`, `PUT /admin/analytics-access`, `POST /admin/llm/draft-form`).
- **Preserve concurrency locking (`src/setup/locking.py`):** Keep `expected_version` (`409 Conflict`) and PostgreSQL `SELECT ... FOR UPDATE` on draft saves, submissions, reviewer scoring, and form schema edits.
- **Preserve deleted-user audit retention:** `activity_logs` must never cascade-delete when a user is removed, and admin mutations must record events via `log_admin_action(...)`.
- **Keep AI drafting human-in-the-loop:** `/api/v1/admin/llm/draft-form` must NEVER write directly to `form_section_definitions`.
- **Always run tests before committing:**
  ```bash
  python -m pytest tests/test_security_hardening.py tests/test_v1_auth.py tests/test_analytics_access_policy.py tests/test_maintenance_alerts.py tests/test_pluggable_llm_form_drafter.py -v
  ```
- **Always test on the Testing container (`faculty_appraisal_backend_test`, port `8002`) before deploying to Production (`faculty_appraisal_backend`, port `8000`).**
- **Shared VM safety:** Only target PBAS containers (`faculty_appraisal_backend*`) and PBAS DBs (`faculty_appraisal`, `faculty_appraisal_test`). Never use wildcard `docker stop` or drop other teams' databases.
