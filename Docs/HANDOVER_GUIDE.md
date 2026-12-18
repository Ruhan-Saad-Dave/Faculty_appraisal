# PBAS Project Handover, Engineering & Lessons Learned Guide

> **Welcome to the PBAS (Performance Based Appraisal System) team!**  
> This guide is written for **incoming student developers** and **AI coding assistants** taking over maintenance and feature development for DY Patil International University (DYPIU). Read this **before** touching production, databases, or authentication code.

---

## 1. System Overview & Repository Map

PBAS is split across **4 Git repositories** running on a single college Linux VM behind host **Nginx** (HTTPS at `https://pbas.dypiu.ac.in`):

| Repository | Purpose | Tech Stack | Production Container / Port | Testing Container / Port |
|---|---|---|---|---|
| **`Faculty_appraisal`** | Core REST API (`/api/v1`, `/api/v2`), DB migrations, auth, file storage | FastAPI, Python 3.12, SQLAlchemy Async, PostgreSQL, Gunicorn | `faculty_appraisal_backend` (`8000 -> 8080`) | `faculty_appraisal_backend_test` (`8002 -> 8080`) |
| **`Appraisal-form-2.0`** | Faculty, HOD, Director, Dean, Center Head, RO, Registrar, VC & Non-Teaching Portal | React 19, Vite 8, React Router 7, Axios | `faculty_appraisal_frontend` (`3000 -> 8080`) | `faculty_appraisal_frontend_test` (`3002 -> 8080`) |
| **`pbas_admin`** | Standalone Admin & Super-Admin Portal (`/panel`) | React, Vite, runtime `config.js` via `docker-entrypoint.sh` | `pbas_admin` (`3007 -> 8080`) | `pbas_admin_test` (`3006 -> 8080`) |
| **`Faculty_appraisal_Analytics`** | HR Executive Report, Custom Dashboard, Research Analytics (`/Analytics`) | FastAPI, React, Vite, SQLAlchemy, Gunicorn | `faculty_appraisal_analytics` (`8004 -> 8080`) | `faculty_appraisal_analytics_test` (`8082 -> 8080`) |

### Databases & Storage on the VM
- **Production PostgreSQL DB:** `faculty_appraisal` (DB user: `fac_user`)
- **Testing PostgreSQL DB:** `faculty_appraisal_test` (DB user: `fac_user`)
- **Uploaded Proof Documents (Host Bind Mounts):**
  - Production: `/home/dypiu/Faculty_appraisal/uploads` → `/app/uploads` (~6 GB+, thousands of faculty PDFs/images)
  - Testing: `/home/dypiu/Faculty_appraisal/uploads_test` → `/app/uploads_test`

> **CRITICAL SHARED-VM WARNING:**  
> Other unrelated college projects (such as *School Appraisal* and *NBA Attainment*) run on **this same VM** and share the same PostgreSQL server and Docker daemon.
> - **NEVER** run wildcard Docker commands like `docker stop $(docker ps -q)` or `docker system prune -a --volumes`. Always target **only** the exact PBAS container names listed above.
> - **NEVER** touch databases other than `faculty_appraisal` and `faculty_appraisal_test`.
> - **NEVER** run `sudo ufw enable` blindly without first verifying SSH (`22`), HTTP (`80`), HTTPS (`443`), and every other team's required ports.

---

## 2. Role Hierarchy & Form Architecture (Must Understand Before Coding)

### Teaching Roles & Approval Chains
```text
Standard Schools (SoCSEA, SoBB, SoCE, SoCM):
  Faculty → Director → Dean (Engineering / Non-Engineering) → VC

SoEMR (only school with HOD layer + 4 departments):
  Faculty → HOD → Director → Dean (Engineering) → VC

Creative Schools (Media: SoMCS, SoHSS [FORM_B] | Design: SoD, SoAA [FORM_C]):
  Faculty → Director → Dean (Non-Engineering) → VC

CISR (Center — no Director/Dean):
  Faculty → Center Head → VC
```
- **Part D (Registrar Review):** Teaching appraisals also route Part D to `registrar`.
- **Dynamic School Catalog:** `Appraisal-form-2.0` loads schools exclusively from `GET /api/v2/schools` (backed by `public.schools`). **There is intentionally no frontend hardcoded fallback.** If `public.schools` is empty, faculty will see *"Waiting for your school assignment."*

### Non-Teaching Roles
- `non_teaching_staff` → `reporting_officer` → `registrar` (when configured in NT workflow template) → `vc`
- Workflow templates & designations live in `/panel` → Non-Teaching Workflows (`nt_workflow_templates`, `nt_workflow_assignments`).

---

## 3. Agile Software Engineering Workflow for Student Teams

Follow this lightweight Agile workflow so bugs don't break live appraisals during an active academic cycle:

### 3.1 Sprint & Task Hygiene
1. **Small, focused tickets:** Break every feature or bug into a small, testable task (1–3 days of work max). Never bundle unrelated backend schema changes, frontend refactors, and deployment tweaks into a single giant commit.
2. **Branching:** Never work directly on the VM or push untested experiments straight to `main`.
   - Create a branch (`feat/<name>`, `fix/<name>`, `docs/<name>`).
   - Follow Conventional Commits (`feat(scope): ...`, `fix(scope): ...`, `security: ...`, `docs: ...`).
3. **Environment Promotion Rule (Non-Negotiable):**
   ```text
   Local Dev + Automated Tests  ──►  staging branch (Auto-CI + Auto-Deploy Testing: 8002/3002/3006/8082)  ──►  main (Manual Prod: 8000/3000/3007/8004)
   ```
   - **ALWAYS** deploy and end-to-end test on the **Testing** stack first (`faculty_appraisal_backend_test`, `faculty_appraisal_test`).
   - **ALWAYS** take a quick `pg_dump` backup of `faculty_appraisal` before deploying schema or auth changes to Production.

### 3.2 Definition of Done (DoD)
Before merging and deploying to Production, verify every item:
- [ ] Backend unit & security tests pass (`pytest tests/test_security_hardening.py ...`)
- [ ] Frontend builds with zero errors (`npm run build`)
- [ ] Tested on the **Testing** server with clearly marked `test.qa.*` accounts (and test accounts deleted afterward)
- [ ] No `.env*`, `.sql` backups, `.xlsx` files, passwords, or raw VM IPs in `git diff` / `git status`
- [ ] Documentation updated if an endpoint, env var, or workflow changed

### 3.3 Working Safely with AI Coding Agents
Using AI agents (Antigravity, Claude Code, Cursor, Codex, etc.) is completely fine and encouraged — **if you follow these rules**:
1. **Point the agent to the instruction files first:** Every repo has `AGENTS.md` (and `Faculty_appraisal` has `CLAUDE.md` + `Docs/SECURITY_POSTMORTEM_AND_GUARDRAILS.md`). Tell the agent to read them before editing.
2. **Never accept "shortcut" security bypasses:** If login, CORS, or file upload fails during debugging, **never** let an AI disable auth checks, allow `appraisal_role` from public signup, auto-set `is_verified = True` on login, or widen `allow_origins=["*"]` with credentials.
3. **Never paste real production secrets into prompts that get saved into code/docs:** Keep `.env` values, DB passwords, and SSH passwords out of committed files.
4. **Always run automated tests & inspect `git diff`:** Treat every AI edit like a junior teammate's PR — verify it locally and on Testing before touching Production.

---

## 4. Past Mistakes & Real Production Incidents (Do Not Repeat These!)

Every item below actually happened on this project and caused downtime, data loss, or security exposure:

### Mistake 1: Trusting `appraisal_role` on Public Registration + Auto-Verifying on Login (Dec 2026)
- **What happened:** `POST /auth/register` saved `appraisal_role=data.appraisal_role` directly from unauthenticated requests, and `POST /auth/login` automatically flipped `is_verified = True`. Anyone on the internet could register as `super_admin` and log straight in.
- **Guardrail:** Public `/auth/register` ONLY allows `faculty` / `non_teaching_staff` (`403` for everything else; Director-authenticated `hod` creation requires a valid Director JWT). `/auth/login` NEVER auto-verifies users. See `Docs/SECURITY_POSTMORTEM_AND_GUARDRAILS.md`.

### Mistake 2: `psql -f` RCE, Zip Slip & Unrestricted File Uploads (Dec 2026)
- **What happened:**
  - `POST /admin/restore/db` ran `psql -f` directly on uploaded `.sql` files — allowing `psql` `\!` shell commands (Remote Code Execution) and wiping tables before validation.
  - `POST /admin/restore/uploads` called `zipf.extractall()` without path validation (Zip Slip).
  - `POST /upload` did not restrict extensions or sanitize `folder`/`filename` — allowing `folder="../public"` traversal and `.php`/`.html` uploads.
- **Guardrail:** Keep `_validate_sql_dump_safe()` before any DB wipe/restore, keep two-pass Zip Slip validation, keep `ALLOWED_UPLOAD_EXTENSIONS` + `Path.resolve().is_relative_to()`, and **never** mount `./uploads` directly with FastAPI `StaticFiles`.

### Mistake 3: Admin Panel DB Restore Self-Deadlock
- **What happened:** Clicking **Restore Database** in the Admin Panel hung forever and blocked all logins. `CurrentUser` opened a SQLAlchemy session (holding an `ACCESS SHARE` lock on `faculty_profiles`), and then `psql -f` tried to run `ALTER TABLE public.faculty_profiles OWNER TO fac_user;` — deadlocking against its own HTTP request!
- **Guardrail:** `restore_database()` in `src/api/v1/admin.py` MUST keep `await db.rollback(); await db.close()`, `await engine.dispose()`, and `pg_terminate_backend(...)` before running `psql`.

### Mistake 4: Empty `public.schools` After Restoring an Older Backup
- **What happened:** After restoring a pre-Nov-6 SQL backup, `public.schools` had `0 rows`. Every faculty user saw *"Waiting for your school assignment. If this persists, reload the page or check access to the schools service."*
- **Guardrail:** After any DB restore, always verify `SELECT count(*) FROM public.schools;` returns `10` (or re-run migrations `031`, `032`, `034` and `GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA public TO fac_user;`).

### Mistake 5: Spaces After `=` in `.env` Files (`ENVIRONMENT= production`)
- **What happened:** Docker's `--env-file` does **not** strip spaces after `=`. Writing `ENVIRONMENT= production` made Python read `" production"`, which failed `== "production"` — leaving `/docs` and `/openapi.json` exposed publicly! Similarly, `TWO_FACTOR_AUTH= "true"` behaved unpredictably.
- **Guardrail:** Always write `.env` lines cleanly as `KEY=value` with **zero spaces around `=`** (e.g., `ENVIRONMENT=production`, `TWO_FACTOR_AUTH=false`).

### Mistake 6: Missing `greenlet` Dependency in `pyproject.toml`
- **What happened:** Gunicorn workers crashed immediately on boot inside Docker with `ImportError: The SQLAlchemy asyncio module requires that the Python 'greenlet' library is installed` because `uv pip install -r pyproject.toml` didn't pull `greenlet` without `sqlalchemy[asyncio]`.
- **Guardrail:** Keep both `sqlalchemy[asyncio]` and `greenlet` explicitly listed in `pyproject.toml`.

### Mistake 7: `.scalar_one_or_none()` Crashes on Duplicate Workflow Assignments
- **What happened:** Non-teaching login/dashboard threw HTTP `500` (`sqlalchemy.exc.MultipleResultsFound`) when two `nt_workflow_assignments` matched the same role.
- **Guardrail:** Use deterministic `.order_by(...).scalars().first()` on lookup queries where legacy data could have duplicates, and keep deduplication in `src/setup/db_cleanup.py`.

### Mistake 8: Hardcoding Stale VM IPs in `pbas_admin/public/config.js`
- **What happened:** Hardcoding `http://<OLD_IP>:8002/api/v1` in `pbas_admin/public/config.js` broke Admin Panel logins whenever the VM IP or Nginx proxy changed.
- **Guardrail:** Keep `pbas_admin/public/config.js` using relative paths (`VITE_API_BASE_URL: "/api/v1"`, `VITE_ROUTER_BASENAME: "/panel"`) behind Nginx, and inject environment overrides only via `--env-file` at container startup.

### Mistake 9: Committing SQL Dumps, Spreadsheets & Weak/Shared Passwords
- **What happened:** Real `.sql` database dumps, a faculty `.xlsx` directory, VM IPs, and a hardcoded password comment were committed to Git, and a shared campus WiFi password (`#` and `$` characters!) was reused for PostgreSQL (which also breaks `DATABASE_URL` parsing).
- **Guardrail:**
  - Never commit `.env*`, `*.sql` backups, `*.dump`, or `*.xlsx` (enforced in `.gitignore`).
  - Even in a **Private** GitHub repo, treat committed secrets as leaked (old collaborators, forks, or git history expose them).
  - Use unique, strong, URL-safe passphrases (e.g. `Word1-Word2-Word3-1234` — no `#`, `$`, `@`, `%`) for DB passwords, and separate `JWT_SECRET_KEY` values for Prod vs Test.

### Mistake 10: Docker Volume Mount Typo & Slow Build Context
- **What happened:** A typo (`/app/upoads` instead of `/app/uploads`) caused uploaded files not to persist on the host, and omitting `uploads/` from `.dockerignore` made `docker build` try to copy 6 GB of uploads into the build context.
- **Guardrail:** Double-check `-v /home/dypiu/Faculty_appraisal/uploads:/app/uploads` and keep `uploads/`, `uploads_test/`, `*.sql`, `*.zip` in `.dockerignore`.

---

## 5. Secrets & Credentials Handover Checklist (Share Privately — NEVER Commit!)

The following items are **intentionally excluded from Git**. Outgoing maintainers must transfer these privately (e.g., encrypted message / password manager) and **rotate passwords after handover**:

- [ ] VM SSH login (`ssh dypiu@<VM_INTERNAL_IP>` for campus network, `ssh dypiu@<VM_PUBLIC_IP>` for external access) + SSH password *(recommend rotating & switching to SSH keys)*
- [ ] PostgreSQL `fac_user` password & `DATABASE_URL` for `.env` (prod) and `.env.test` (test)
- [ ] Separate `JWT_SECRET_KEY` values for Production and Testing (`openssl rand -hex 32`)
- [ ] Super Admin portal login credentials (`https://pbas.dypiu.ac.in/panel`)
- [ ] SMTP / Email relay credentials (managed with DYPIU IT)
- [ ] Latest offline database backup `.sql` file (stored safely outside Git)
- [ ] GitHub organization/repo admin ownership (remove outgoing/inactive collaborators & enable GitHub 2FA + Secret Scanning)

---

## 6. Recent Platform Modules Added (Migrations `042`–`046`)

Future maintainers should be aware of these production-grade modules built across the 4 repositories:

1. **Server-Side Audit Logging & Deleted-User Retention (`src/setup/activity_logger.py`):**
   - All admin mutations, auth/security failures, and form submissions write structured rows to `activity_logs` (exportable as CSV from `pbas_admin`). Deleting a user preserves their historical logs and appraisal trail (`user_deleted` event).
2. **Scheduled Server Maintenance Countdown Broadcast (`migrations/042_maintenance_alerts.sql`, `src/api/v1/maintenance.py`):**
   - Admins trigger a countdown (default 10 minutes) from `pbas_admin` sidebar before stopping/updating servers. Online users in `Appraisal-form-2.0` see a top sliding marquee banner + OS desktop/side notification warning them to save work. At `00:00`, ONLY admins receive the *"Safe to Stop Server"* desktop popup/chime.
3. **4-Layer Multi-Tab & Reviewer Concurrency Control (`migrations/043_optimistic_locking_versions.sql`, `migrations/046_nt_optimistic_locking_version.sql`, `src/setup/locking.py`):**
   - Prevents stale-tab overwrites, Reject-vs-Approve 2-tab races, and backward workflow regressions across `appraisal_snapshots`, `declarations`, `form_section_definitions`, and `non_teaching_appraisals`:
     1. PostgreSQL `SELECT ... FOR UPDATE` row locking.
     2. Forward-only Finite State Machine (FSM) guards on Teaching (`remarks.py`) and Non-Teaching (`non_teaching.py`) reviews.
     3. Optimistic `version` / `expected_version` enforcement (`HTTP 409 Conflict`).
     4. Real-time browser cross-tab sync (`BroadcastChannel` + `CrossTabReviewBanner.jsx` in `Appraisal-form-2.0`).
4. **Dynamic Analytics Portal Access Control, Canonical Entity Resolution & Keycloak SSO (`migrations/044_analytics_access_policies.sql`, `src/api/v1/analytics_access.py`):**
   - Super Admin toggles which leadership/management roles can access `Faculty_appraisal_Analytics` and assigns data scopes (`all`, `division`, `school`, `department`) from `pbas_admin` → **Developer → Security**. `super_admin` is locked ON; `faculty` and `non_teaching_staff` are permanently blocked.
   - `Faculty_appraisal_Analytics/app/utils/entity_resolution.py` normalizes messy free-text journal indexing/quartiles, publishers, patent statuses, designations, and school-level departments across all research dashboards.
5. **PowerBI-Lite Custom Analytics Dashboard (`migrations/045_custom_analytics_widgets.sql`):**
   - Persists declarative, whitelisted chart widgets (`custom_analytics_widgets`) built in `Faculty_appraisal_Analytics` across 4 datasets and 6 chart types, strictly scoped to each viewer.
6. **Pluggable Local LLM Service & Live Availability Safety Gate (`src/setup/llm_client.py`, `src/setup/document_extractor.py`, `src/api/v1/llm.py`):**
   - Powers **AI Dynamic Form Drafting (Prompt / PDF / DOCX)** in `pbas_admin` and **Zero-PII "Ask AI to Build a Chart"** in `Faculty_appraisal_Analytics`. Plugs into a future college LLM VM purely via `.env`.
   - Runs a cached 30s backend reachability probe + 45s frontend polling: when the LLM VM is offline or unconfigured, AI controls automatically disable with `"AI features are not available right now."` and AI endpoints enforce `HTTP 503` (auto-unlocking with zero restart once online).
7. **Intranet-Safe Testing-Only CI/CD & Automated Testing Backups (`scripts/ci/`):**
   - `.github/workflows/ci-cd-testing.yml` across all 4 repos runs Cloud CI (`pytest` / `vite build`) on `staging` & `main` and deploys ONLY `staging` → `*_test` containers via `scripts/ci/deploy_test.sh` (with health checks & automatic `:prev-test` rollback).
   - `scripts/ci/auto_backup_test.sh` runs daily verified testing DB (`pg_dump | gzip`) + `uploads_test/` backups with an 85% disk-space guard and 7-day retention.

---

## 7. Further Reading
- **[Testing-Server-Only CI/CD Pipeline Guide](CICD_TESTING_PIPELINE_GUIDE.md)** — `staging` vs `main` workflow, intranet VM setup (works with public IP disabled), Self-Hosted Runner vs Auto-Poller modes, and rollback.
- **[Backup & Restore Guide](BACKUP_AND_RESTORE_GUIDE.md)** — Super Admin API, CLI `pg_dump`/restore, and Method 3 automated daily testing backup timer.
- **[Local LLM & AI Integration Guide](LOCAL_LLM_AND_AI_INTEGRATION_GUIDE.md)** — How to connect the college's internal LLM VM via `.env`, live availability `503` safety gate, and PDF/DOCX extraction limits.
- **[SDLC Plan: AI Support Assistant & Research Publication Verification](SDLC_AI_SUPPORT_AND_RESEARCH_VERIFICATION_PLAN.md)** — Planned roadmap for Multi-Portal AI Support Chatbot and CrossRef/OpenAlex/DOAJ research verification.
- **[Dynamic Form Builder & Multi-Year Data Preservation Guide](DYNAMIC_FORM_BUILDER_GUIDE.md)** — How custom forms work across all repos, AI form drafting, annual form rollout playbook, and multi-year preservation gotchas.
- **[Testing, Docker Deployment & Emergency Runbook](TESTING_AND_DEPLOYMENT_RUNBOOK.md)** — Exact commands for testing, building, deploying (all 4 services), maintenance alerts, backing up, and fixing outages.
- **[Security Postmortem & Engineering Guardrails](SECURITY_POSTMORTEM_AND_GUARDRAILS.md)** — Deep dive on every security invariant and how to test them.
- **[Analytics Architecture & Features Guide](../../Faculty_appraisal_Analytics/Docs/ANALYTICS_ARCHITECTURE_AND_FEATURES.md)** — HR Executive Report, Custom Dashboard, Canonical Entity Resolution, RBAC scoping, and Keycloak SSO in `Faculty_appraisal_Analytics`.
- **[Developer Architecture Guide](DEVELOPER_GUIDE.md)** & **[API Reference](frontend_api_reference.md)** — Detailed code and API documentation.
