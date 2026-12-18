# PBAS Testing, Docker Deployment & Operations Runbook

> **Keep secrets out of Git:** Replace placeholders like `<VM_INTERNAL_IP>`, `<VM_PUBLIC_IP>`, and `<NEW_PASSWORD>` with the real values shared privately during handover.
>
> **Want to run the full stack locally with dummy data (no PostgreSQL or Docker needed)?** See **[`LOCAL_DEMO_SETUP.md`](LOCAL_DEMO_SETUP.md)** (`python scripts/local_demo/run_backend.py`).
>
> **Automated Testing-Server-Only CI/CD (`staging` branch → `*_test` containers, intranet-safe with no public IP):** See **[`CICD_TESTING_PIPELINE_GUIDE.md`](CICD_TESTING_PIPELINE_GUIDE.md)**.

---

## 1. Automated & Manual Testing Guide

### 1.1 Backend Automated Tests (`Faculty_appraisal`)
Run the security + core regression suite locally before every push or deployment:

```bash
cd Faculty_appraisal
# PowerShell: $env:PYTHONPATH="."; pytest tests/test_security_hardening.py tests/test_v1_auth.py tests/test_admin.py tests/test_schools_assign.py -v
# Linux/macOS:
PYTHONPATH=. pytest tests/test_security_hardening.py tests/test_v1_auth.py tests/test_admin.py tests/test_schools_assign.py -v
```

To run the full backend test suite:
```bash
PYTHONPATH=. pytest -q
```

### 1.2 Frontend Build & Verification Checks
**Faculty Portal (`Appraisal-form-2.0`):**
```bash
cd Appraisal-form-2.0
npm ci
npm run build
# Optional integrity verification scripts under scripts/verify*.mjs
```

**Admin Panel (`pbas_admin`):**
```bash
cd pbas_admin
npm ci
npm run build
```

### 1.3 Live Staging / QA Checklist (Before Touching Production)
When testing on the live Testing server (or verifying Production after a release):
1. **Create temporary accounts clearly prefixed with `Test QA`** (e.g., `test.qa.faculty@dypiu.ac.in`, password `123456`) via `/panel` so they are never confused with real faculty.
2. **Test all 4 form families:**
   - Standard (`SoEMR` or `SoCSEA` — `FORM_A`)
   - Media (`SoMCS` or `SoHSS` — `FORM_B`)
   - Design (`SoD` or `SoAA` — `FORM_C`)
   - `CISR`
3. **Test real persistence & upload:** Fill a Part A/Part B row, click **Save Draft**, reload the page (`F5`) to confirm persistence, upload a small PDF/PNG proof, and test **Submit**.
4. **Test Non-Teaching workflow:** Save & submit as `non_teaching_staff`, confirm it appears in `reporting_officer` and `vc` queues.
5. **Clean up:** Delete all `test.qa.*` accounts from `/panel` → User List once testing is done.

---

## 2. Docker Build & Run Commands (VM Deployment)

Connect to the college VM via SSH:
```bash
ssh dypiu@<VM_INTERNAL_IP>   # inside college network (fastest & most reliable)
ssh dypiu@<VM_PUBLIC_IP>     # from outside campus
```

> **Networking Best Practice:** Prefix published ports with `127.0.0.1:` (e.g., `-p 127.0.0.1:8000:8080`) whenever traffic is routed through Host Nginx (`https://pbas.dypiu.ac.in`) so raw container ports are not exposed directly to the public internet.

### 2.1 Backend — Production (`faculty_appraisal_backend`, Port `8000`)
```bash
cd /home/dypiu/Faculty_appraisal
git pull origin main

# Rebuild clean image (always use --no-cache after dependency or security updates)
sudo docker build --no-cache -t faculty_appraisal_backend .

# Stop & remove ONLY the PBAS prod backend container
sudo docker rm -f faculty_appraisal_backend

# Start fresh container (bound to localhost for Nginx reverse proxy)
sudo docker run -d \
  --restart unless-stopped \
  --name faculty_appraisal_backend \
  --add-host=host.docker.internal:host-gateway \
  -v /home/dypiu/Faculty_appraisal/uploads:/app/uploads \
  --env-file /home/dypiu/Faculty_appraisal/.env \
  -p 127.0.0.1:8000:8080 \
  faculty_appraisal_backend
```

### 2.2 Backend — Testing (`faculty_appraisal_backend_test`, Port `8002`)
Option A — Direct `docker run`:
```bash
cd /home/dypiu/Faculty_appraisal
sudo docker build --no-cache -t faculty_appraisal_backend:test .
sudo docker rm -f faculty_appraisal_backend_test

sudo docker run -d \
  --restart unless-stopped \
  --name faculty_appraisal_backend_test \
  --add-host=host.docker.internal:host-gateway \
  -v /home/dypiu/Faculty_appraisal/uploads_test:/app/uploads_test \
  --env-file /home/dypiu/Faculty_appraisal/.env.test \
  -p 127.0.0.1:8002:8080 \
  faculty_appraisal_backend:test
```
Option B — Compose file (uses `docker-compose.local.yml`):
```bash
cd /home/dypiu/Faculty_appraisal
sudo docker compose -f docker-compose.local.yml up -d
```

### 2.3 Faculty Frontend — Production (`3000`) & Testing (`3002`)
```bash
cd /home/dypiu/Appraisal-form-2.0
git pull origin main

# Production (behind Nginx using relative /api/v2 or https://pbas.dypiu.ac.in/api/v2)
sudo docker build --no-cache \
  --build-arg VITE_API_BASE_URL="/api/v2" \
  -t faculty_appraisal_frontend .
sudo docker rm -f faculty_appraisal_frontend
sudo docker run -d \
  --restart unless-stopped \
  --name faculty_appraisal_frontend \
  -p 127.0.0.1:3000:8080 \
  faculty_appraisal_frontend

# Testing (point to testing API URL)
sudo docker build --no-cache \
  --build-arg VITE_API_BASE_URL="http://<VM_PUBLIC_IP>:8002/api/v1" \
  -t faculty_appraisal_frontend:test .
sudo docker rm -f faculty_appraisal_frontend_test
sudo docker run -d \
  --restart unless-stopped \
  --name faculty_appraisal_frontend_test \
  -p 127.0.0.1:3002:8080 \
  faculty_appraisal_frontend:test
```

### 2.4 Admin Panel (`pbas_admin` — Production `3007` & Testing `3006`)
`pbas_admin` injects `window.APP_CONFIG` at container startup via `docker-entrypoint.sh` from `--env-file`:
```bash
cd /home/dypiu/pbas_admin
git pull origin main

# Build Testing Admin Panel
sudo docker build -t pbas_admin:test .
sudo docker rm -f pbas_admin_test
sudo docker run -d \
  --restart unless-stopped \
  --name pbas_admin_test \
  --env-file /home/dypiu/pbas_admin/.env.test \
  -p 3006:8080 \
  pbas_admin:test
```
*(For Production `pbas_admin`, use `--name pbas_admin`, `--env-file /home/dypiu/pbas_admin/.env`, and `-p 127.0.0.1:3007:8080` behind Nginx `/panel/`.)*

### 2.5 Analytics Portal (`Faculty_appraisal_Analytics` — Production `8004` & Testing `8082`)
Ensure `/home/dypiu/Faculty_appraisal_Analytics/.env.test` (or `.env` for production) uses the **same `DATABASE_URL` and `JWT_SECRET_KEY`** as the matching `faculty_appraisal_backend` container so `#token=` single-click launch from `pbas_admin` and live `analytics_access_policies` enforcement work seamlessly.

**Testing Server (`:8082`):**
```bash
cd /home/dypiu/Faculty_appraisal_Analytics
git pull origin main
sudo docker build --build-arg VITE_API_BASE_URL="/Analytics" -t faculty_appraisal_analytics:test .
sudo docker rm -f faculty_appraisal_analytics_test
sudo docker run -d \
  --restart unless-stopped \
  --name faculty_appraisal_analytics_test \
  --add-host=host.docker.internal:host-gateway \
  --env-file /home/dypiu/Faculty_appraisal_Analytics/.env.test \
  -p 8082:8080 \
  faculty_appraisal_analytics:test
```

**Production Server (`:8004`, behind Nginx `/Analytics/`):**
```bash
cd /home/dypiu/Faculty_appraisal_Analytics
git pull origin main
sudo docker build --build-arg VITE_API_BASE_URL="/Analytics" -t faculty_appraisal_analytics .
sudo docker rm -f faculty_appraisal_analytics
sudo docker run -d \
  --restart unless-stopped \
  --name faculty_appraisal_analytics \
  --add-host=host.docker.internal:host-gateway \
  --env-file /home/dypiu/Faculty_appraisal_Analytics/.env \
  -p 127.0.0.1:8004:8080 \
  faculty_appraisal_analytics
```
*(Always keep `--build-arg VITE_API_BASE_URL="/Analytics"` when behind Nginx `/Analytics/` so API calls route to `/Analytics/api/...` rather than colliding with the main backend's `/api/` location.)*

### 2.6 Automated Staging E2E Test Suite (`scripts/test_server_e2e.py`)
After deploying to the **Testing Server** (`8002`, `3002`, `3006`, `8082`), run the self-cleaning 54-check E2E verification script (it refuses to run against `pbas.dypiu.ac.in` or port `8000` by design):
```bash
cd Faculty_appraisal
python scripts/test_server_e2e.py --host http://<VM_PUBLIC_IP>
```

### 2.7 Safe Production Restart Procedure (Using Scheduled Maintenance Broadcast)
Before restarting production containers during working hours:
1. Open `pbas_admin` → click **Maintenance Alert** in the sidebar → start a **10-minute** countdown (all online faculty immediately see the top scrolling banner + OS desktop/side popup advising them to save drafts).
2. Wait until the countdown reaches **`00:00`** and your Admin panel triggers the **"Safe to Stop Server"** notification.
3. Run your PostgreSQL backup, apply any new idempotent migrations (`042_maintenance_alerts.sql`, `043_optimistic_locking_versions.sql`, `044_analytics_access_policies.sql`, `045_custom_analytics_widgets.sql`, `046_nt_optimistic_locking_version.sql`), and restart the container.
4. Click **Cancel / Clear Maintenance** once verified healthy.

---

## 3. Post-Deploy Verification (Run After Every Backend Deploy!)

Run this 5-second health & security check right after restarting `faculty_appraisal_backend` (and `8002` for test):

```bash
# 1. Verify API is online and returns all 10 schools
curl -sS http://127.0.0.1:8000/ ; echo ""
curl -sS http://127.0.0.1:8000/api/v2/schools | python3 -c "import sys,json; s=json.load(sys.stdin); print('Schools loaded:', len(s))"

# 2. Verify security invariants are active:
#    - Privileged self-registration MUST return HTTP 403
curl -sS -o /dev/null -w "/auth/register super_admin (MUST BE 403): HTTP %{http_code}\n" \
  -X POST http://127.0.0.1:8000/api/v2/auth/register \
  -H "Content-Type: application/json" \
  -d '{"email":"check@dypiu.ac.in","password":"TestPassword123!","full_name":"Check","appraisal_role":"super_admin","school":"SoCSEA"}'

#    - Unauthenticated HOD list MUST return HTTP 401
curl -sS -o /dev/null -w "/schools/SoCSEA/hods unauth (MUST BE 401): HTTP %{http_code}\n" \
  http://127.0.0.1:8000/api/v2/schools/SoCSEA/hods

#    - Swagger /docs MUST return HTTP 404 when ENVIRONMENT=production (no spaces around '=' in .env!)
curl -sS -o /dev/null -w "/docs in prod (MUST BE 404): HTTP %{http_code}\n" \
  http://127.0.0.1:8000/docs
```

---

## 4. Database Operations & Emergency Troubleshooting

### 4.1 Take a Manual Production Backup (Before Any Major Change)
Store backups in `/home/dypiu/backups/` (**outside** the Git folder!):
```bash
mkdir -p /home/dypiu/backups
sudo -u postgres pg_dump -d faculty_appraisal -F p -f "/home/dypiu/backups/faculty_appraisal_$(date +%Y-%m-%d_%H%M).sql"
ls -lh /home/dypiu/backups/ | tail -n 5
```

### 4.2 Restore a Backup Safely via `psql` (CLI Method)
```bash
# 1. Stop ONLY the target backend container first
sudo docker stop faculty_appraisal_backend

# 2. Terminate any remaining connections to the target DB
sudo -u postgres psql -d postgres -c "
SELECT pg_terminate_backend(pid) FROM pg_stat_activity
WHERE datname = 'faculty_appraisal' AND pid <> pg_backend_pid();
"

# 3. Clean schema and restore SQL dump
sudo -u postgres psql -d faculty_appraisal -c "DROP SCHEMA public CASCADE; CREATE SCHEMA public; GRANT ALL ON SCHEMA public TO fac_user;"
sudo -u postgres psql -d faculty_appraisal -f /home/dypiu/backups/<BACKUP_FILE>.sql
sudo -u postgres psql -d faculty_appraisal -c "
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA public TO fac_user;
GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public TO fac_user;
"

# 4. Start backend (auto-migrations run automatically on boot)
sudo docker start faculty_appraisal_backend
```

### 4.3 Fix: Faculty Stuck on *"Waiting for your school assignment"*
This happens if `public.schools` has `0 rows` after restoring an older backup:
```bash
sudo -u postgres psql -d faculty_appraisal -f /home/dypiu/Faculty_appraisal/migrations/031_create_schools_table.sql
sudo -u postgres psql -d faculty_appraisal -f /home/dypiu/Faculty_appraisal/migrations/032_add_school_form_variants.sql
sudo -u postgres psql -d faculty_appraisal -f /home/dypiu/Faculty_appraisal/migrations/034_fix_cisr_school_configuration.sql
sudo -u postgres psql -d faculty_appraisal -c "GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA public TO fac_user; SELECT code, active FROM public.schools ORDER BY \"order\";"
```

### 4.4 Fix: Slow/Hung Requests or PostgreSQL Lock Deadlock
Check `pg_stat_activity` for `idle in transaction` sessions blocking `Lock | relation`:
```bash
sudo -u postgres psql -d faculty_appraisal -c "
SELECT pid, usename, state, wait_event_type, wait_event, now() - query_start AS duration, left(query, 80)
FROM pg_stat_activity
WHERE datname = 'faculty_appraisal' AND pid <> pg_backend_pid()
ORDER BY query_start;
"
```
Terminate stuck `idle in transaction` sessions if needed:
```bash
sudo -u postgres psql -d faculty_appraisal -c "
SELECT pg_terminate_backend(pid) FROM pg_stat_activity
WHERE datname = 'faculty_appraisal' AND state = 'idle in transaction' AND pid <> pg_backend_pid();
"
```

### 4.5 Reset a Super Admin Password Safely
```bash
sudo docker exec -it faculty_appraisal_backend python -c "
import bcrypt, asyncio
from sqlalchemy import text
from src.setup.database import AsyncSessionLocal

async def reset():
    h = bcrypt.hashpw(b'<NEW_STRONG_PASSWORD>', bcrypt.gensalt(12)).decode('utf-8')
    async with AsyncSessionLocal() as s:
        await s.execute(
            text('UPDATE public.faculty_profiles SET password_hash = :h, is_verified = true, is_active = true WHERE lower(email) = :e'),
            {'h': h, 'e': '<ADMIN_EMAIL>'.lower()}
        )
        await s.commit()
    print('Updated!')

asyncio.run(reset())
"
```

### 4.6 Backfilling Relational Research Tables from `appraisal_snapshots`
If historical `appraisal_snapshots` exist in a restored database whose relational research tables (`journal_publications`, `book_publications`, `patents`, `research_projects`, `external_research_projects`, `research_proposals`, `conferences`, `awards`, `research_guidance`) are empty, run the idempotent backfill script (dry-run first):
```bash
sudo docker cp ~/Faculty_appraisal/scripts/backfill_research_tables.py faculty_appraisal_backend:/app/backfill_research_tables.py
sudo docker exec -it faculty_appraisal_backend python /app/backfill_research_tables.py --dry-run
sudo docker exec -it faculty_appraisal_backend python /app/backfill_research_tables.py --apply
sudo docker exec faculty_appraisal_backend rm -f /app/backfill_research_tables.py
```
*(Note: If a database dump was restored as `postgres` instead of `fac_user`, apply new `ALTER TABLE` migrations as `postgres` and run `GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA public TO fac_user;` so the backend role can read/write new tables and columns.)*

### 4.7 Audit Existing Users & Uploaded Files Integrity (Read-Only)
- **Check container logs:** `sudo docker logs --tail 80 faculty_appraisal_backend`
- **Check Nginx errors:** `sudo tail -n 30 /var/log/nginx/error.log`
- **Check disk space:** `df -h /` (if disk hits 100%, Postgres & Docker stop writing!)
- **Check all PBAS containers:** `sudo docker ps -a --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}" | grep -E "faculty_appraisal|pbas_admin"`
