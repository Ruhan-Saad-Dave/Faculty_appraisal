# Security Postmortem & Engineering Guardrails (Dec 2026)

> **Audience:** All current and future maintainers (and AI assistants) working on `Faculty_appraisal`.  
> **Purpose:** Document the code defects identified during the December 2026 security review so none of these classes of vulnerabilities are ever reintroduced.

---

## Executive Summary

During a December 2026 security review, a chain of defects allowed an unauthenticated caller to:
1. Self-register an account with an arbitrary `appraisal_role` (such as `super_admin`) via `POST /api/v1/auth/register`.
2. Immediately log in without email verification because `POST /api/v1/auth/login` silently flipped `is_verified = True`.
3. Abuse `POST /api/v1/admin/restore/db` (which passed raw `.sql` uploads to `psql -f`, allowing `\!` shell execution and wiping all tables in `public`).
4. Abuse `POST /api/v1/upload` to upload arbitrary file types (`.php`, `.html`, `.phtml`, etc.) and escape the intended directory using `folder="../..."`.

All defects were patched in commits `4f586b6` and `7ce0dac` and are covered by automated regression tests in `tests/test_security_hardening.py`.

---

## Defect Catalog & Mandatory Guardrails

### 1. Mass Assignment / Privilege Escalation in Public Registration
- **Where:** `src/api/v1/auth.py` — `POST /auth/register`
- **What went wrong:** The endpoint persisted `appraisal_role=data.appraisal_role` directly from the client request body without checking who was calling it. Any unauthenticated user could pass `"appraisal_role": "super_admin"`.
- **How it was fixed:**
  - Unauthenticated requests are strictly restricted to `PUBLIC_REGISTRATION_ROLES = {"faculty", "non_teaching_staff", "staff"}`. Any other role returns `403`.
  - Creating `"hod"` via `/auth/register` (used by `CreateHodForm.jsx`) requires a valid `Authorization: Bearer` token from an authenticated `director` (scoped to their own school), `dean`, `vc`, or `admin`.
  - Respects `ALLOW_REGISTRATIONS=false` and enforces per-IP rate limiting.
- **Guardrail (Never break this):**
  - **NEVER** accept `appraisal_role`, `is_verified`, `is_active`, or any privilege field from an unauthenticated request.
  - Whenever adding a new role, add it only to admin-guarded role creation paths — never to `PUBLIC_REGISTRATION_ROLES`.

---

### 2. Silent Email Verification Bypass on Login
- **Where:** `src/api/v1/auth.py` — `POST /auth/login`
- **What went wrong:** `/login` contained a shortcut `if not user.is_verified: user.is_verified = True; await db.commit()`, which completely defeated email verification and let anyone register a fake `@dypiu.ac.in` address and log in immediately.
- **How it was fixed:**
  - `/login` now rejects accounts where `is_active` is `False` or `is_verified` is `False` with `403`.
  - Admin-created accounts (`POST /admin/users`) and Director-created HOD accounts are explicitly created with `is_verified=True`.
  - `GET /auth/verify-email` verifies `payload.get("purpose") == "email_verification"`.
- **Guardrail (Never break this):**
  - **NEVER** auto-verify users inside `/login`. If verification email delivery is temporarily unavailable, verify specific accounts via the Admin Panel or DB rather than bypassing the check in code.

---

### 3. Remote Code Execution (`psql` Meta-Commands) & Self-Deadlock in DB Restore
- **Where:** `src/api/v1/admin.py` — `POST /admin/restore/db`
- **What went wrong (two separate defects):**
  1. **Security (RCE):** Passing an uploaded `.sql` file directly to `psql -f` allows `psql` backslash meta-commands such as `\! <shell command>`, `\i`, `\copy`, `\o`, `\gexec`, and `\setenv` to execute arbitrary OS commands inside the container. In addition, tables were wiped *before* validating the uploaded file.
  2. **Reliability (Deadlock):** `restore_database()` depends on `CurrentUser`, which opens a SQLAlchemy DB session (`ACCESS SHARE` lock on `faculty_profiles`). Because that session stayed open until the route returned, `psql -f` running `ALTER TABLE public.faculty_profiles OWNER TO fac_user;` permanently deadlocked against the request's own auth session.
- **How it was fixed:**
  - Added `_validate_sql_dump_safe()` which scans the uploaded `.sql` file **before** touching the database, rejecting any `psql` backslash meta-commands outside `COPY ... FROM stdin;` data blocks (allowing only PostgreSQL 17+ `\restrict`/`\unrestrict` tokens) as well as server-side execution SQL (`COPY ... PROGRAM`, `lo_import`/`lo_export`, `pg_read_file`/`pg_write_file`, untrusted `LANGUAGE C/plpythonu`).
  - Explicitly closes the request's `db` session (`await db.rollback(); await db.close()`), disposes the engine pool, and terminates lingering connections on the target database before invoking `psql`.
- **Guardrail (Never break this):**
  - **NEVER** pass an unvalidated file to `psql -f`, `subprocess`, or shell execution.
  - **NEVER** remove `db.close()` / `engine.dispose()` before spawning `psql` in `restore_database()`.

---

### 4. Path Traversal, Arbitrary File Upload & Stored XSS
- **Where:** `src/api/v1/upload.py` (`POST /upload`, `GET /upload/view/{path}`), `src/api/v1/auth.py` (`POST /auth/me/profile-picture`), and `src/main.py` (`/uploads` static mount)
- **What went wrong:**
  - `folder` and `file.filename` were concatenated directly into filesystem paths (`os.path.join(...)`), allowing `folder="../public"` or `filename="../../..."` to write outside the intended folder.
  - Any file extension (`.php`, `.phtml`, `.phar`, `.html`, `.svg`, `.js`, `.py`) was accepted with no size limit.
  - `GET /upload/view/{path}` checked `os.path.exists()` *before* checking traversal, and used `abs_target.startswith(abs_base)` (vulnerable to sibling-prefix bypasses like `/app/uploads_test`).
  - `src/main.py` mounted `/uploads` directly via `StaticFiles`, bypassing security headers if routed through Nginx.
- **How it was fixed:**
  - Enforced strict extension allowlist (`ALLOWED_UPLOAD_EXTENSIONS`: PDF, JPG/PNG/WebP/GIF, Office docs, CSV, TXT) and size limits (25 MB general uploads, 5 MB profile pictures).
  - Sanitized filenames (`os.path.basename` + character allowlist) and `folder` path segments (rejecting `..`, `.`, leading slashes, and backslashes).
  - Enforced `Path.resolve().is_relative_to(storage_root)` **before** any disk write or existence check.
  - Added `X-Content-Type-Options: nosniff` on `GET /upload/view/{path}` and forced `Content-Disposition: attachment` with `application/octet-stream` for non-PDF/image files.
  - Removed the raw `/uploads` `StaticFiles` mount from `src/main.py`.
- **Guardrail (Never break this):**
  - **NEVER** use `str.startswith()` for path containment — always use `Path(target).resolve().is_relative_to(Path(base).resolve())`.
  - **NEVER** allow `.html`, `.htm`, `.svg`, `.js`, `.php`, `.py`, or `.sh` in user uploads.
  - **NEVER** re-mount `./uploads` with `StaticFiles`; serve all files through `/api/v1/upload/view/{path}`.

---

### 5. Zip Slip in Uploads Backup Restore
- **Where:** `src/api/v1/admin.py` — `POST /admin/restore/uploads`
- **What went wrong:** `zipf.extractall(uploads_dir)` blindly extracted archive paths containing `../`, symlinks, or disallowed file types.
- **How it was fixed:** Two-pass validation inspects every zip entry before writing anything: rejects `..`, absolute paths, symlinks, paths resolving outside `uploads_root`, disallowed file extensions, and zip bombs (>500 MB or >10,000 files).
- **Guardrail (Never break this):**
  - **NEVER** call `zipfile.ZipFile.extractall()` or `tarfile.extractall()` on uploaded archives.

---

### 6. Plaintext Secret Exposure & `.env` Injection in Admin Config
- **Where:** `src/api/v1/admin.py` — `GET /admin/config`, `PUT /admin/config`
- **What went wrong:** `GET /admin/config` returned `MAIL_PASSWORD`, `RESEND_API_KEY`, and `SENDGRID_API_KEY` in plaintext, and `PUT /admin/config` wrote raw string values without blocking `\n`/`\r` (which can inject new keys into `.env`).
- **How it was fixed:** Secret keys are masked as `"********"` on `GET`, unchanged masked placeholders are skipped on `PUT`, and values containing `\n` or `\r` are rejected with `400`.
- **Guardrail (Never break this):**
  - Any new sensitive key added to `EDITABLE_ENV_KEYS` **must** also be added to `SECRET_ENV_KEYS`.

---

### 7. Public API Surface & Operational Hygiene
- **Swagger/OpenAPI in Production (`src/main.py`):** `/docs`, `/redoc`, and `/openapi.json` are disabled automatically when `ENVIRONMENT=production` or `ENV=production`. Always ensure `ENVIRONMENT=production` is set in the production `.env`.
- **Unauthenticated PII Endpoints (`src/api/v1/departments.py`):** `GET /schools/{school_code}/hods` now requires `CurrentUser`. Keep unauthenticated endpoints strictly limited to public catalog metadata needed before login (schools, departments, login/reset flows).
- **Secrets & Backups in Git (`.gitignore`):** Never commit `.env*` files or `.sql`/`.dump` database backups to Git. Keep the GitHub repository **Private**, use unique high-entropy passwords for DB and admin accounts (never reuse shared campus/WiFi passwords), and use separate `JWT_SECRET_KEY` values for production and testing.
- **PostgreSQL Binding:** Keep PostgreSQL bound to `127.0.0.1:5432` (never `0.0.0.0:5432`).

---

## Mandatory Pre-Deploy Verification

Run the security regression suite before merging or deploying backend changes:

```bash
cd Faculty_appraisal
PYTHONPATH=. pytest tests/test_security_hardening.py tests/test_v1_auth.py tests/test_admin.py tests/test_schools_assign.py -v
```

When deploying to production, verify live hardening with a quick check (must return **`HTTP 403`**):

```bash
curl -sS -w " [HTTP %{http_code}]\n" -X POST http://127.0.0.1:8000/api/v1/auth/register \
  -H "Content-Type: application/json" \
  -d '{"email":"check@dypiu.ac.in","password":"TestPassword123!","full_name":"Check","appraisal_role":"super_admin","school":"SoCSEA"}'
```
