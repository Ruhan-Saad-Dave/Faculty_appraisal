# AGENTS.md — Faculty Appraisal Backend (`Faculty_appraisal`)

Read these guides **before** modifying code, migrations, Docker config, or deployment scripts:

1. **[`Docs/HANDOVER_GUIDE.md`](Docs/HANDOVER_GUIDE.md)** — Full system architecture (all 3 PBAS repos), Agile workflow, shared-VM safety warnings, and **10 past production mistakes to never repeat**.
2. **[`Docs/TESTING_AND_DEPLOYMENT_RUNBOOK.md`](Docs/TESTING_AND_DEPLOYMENT_RUNBOOK.md)** — Local `pytest` commands, Docker build/run commands (Prod & Test), post-deploy security checks, and DB/lock troubleshooting.
3. **[`Docs/DYNAMIC_FORM_BUILDER_GUIDE.md`](Docs/DYNAMIC_FORM_BUILDER_GUIDE.md)** — Dynamic Form Builder architecture, annual form update playbook, and multi-year data preservation gotchas.
4. **[`Docs/SECURITY_POSTMORTEM_AND_GUARDRAILS.md`](Docs/SECURITY_POSTMORTEM_AND_GUARDRAILS.md)** — Mandatory security invariants (public registration, email verification, `psql` restore RCE/deadlock, file upload path traversal, Zip Slip, secret masking).
5. **[`Docs/LOCAL_DEMO_SETUP.md`](Docs/LOCAL_DEMO_SETUP.md)** — Zero-Postgres localhost demo quickstart (`python scripts/local_demo/run_backend.py`) with auto-seeded 2-year synthetic dummy DB (`2025-2026` & `2026-2027`) and 25 demo accounts.
6. **[`CLAUDE.md`](CLAUDE.md)** — Source layout, boundaries (do **not** touch `admin_ui/`), key SQLAlchemy/FastAPI patterns, and commit style.

## Non-Negotiable Rules for Any Human or AI Contributor
- **Never commit secrets, `.env*` files, `.sql` backups, `.xlsx` sheets, or raw VM IPs.**
- **Never weaken security checks** (`POST /auth/register`, `POST /auth/login`, `POST /upload`, `POST /admin/restore/db`, `POST /admin/restore/uploads`, `GET /schools/{code}/hods`).
- **Always run tests before committing:**
  ```bash
  PYTHONPATH=. pytest tests/test_security_hardening.py tests/test_v1_auth.py tests/test_admin.py tests/test_schools_assign.py -v
  ```
- **Always test on the Testing container (`faculty_appraisal_backend_test`, port `8002`) before deploying to Production (`faculty_appraisal_backend`, port `8000`).**
- **Shared VM safety:** Only target PBAS containers (`faculty_appraisal_backend*`) and PBAS DBs (`faculty_appraisal`, `faculty_appraisal_test`). Never use wildcard `docker stop` or drop other teams' databases.
