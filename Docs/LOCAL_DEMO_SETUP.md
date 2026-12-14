# Localhost Demo & Development Setup Guide (Zero-Postgres Quickstart)

This guide lets any new developer, intern, or AI agent spin up the **entire PBAS stack locally** (FastAPI Backend + Faculty Portal + Admin Panel) in under **3 minutes** using a **100% synthetic SQLite demo database** — no PostgreSQL installation, no Docker, no college VPN, and **zero real/production faculty data**.

> **Why we commit `seed_demo_db.py` instead of a binary `demo.db` file:**
> Every local login or draft save modifies SQLite in place, which would create noisy binary diffs and merge conflicts in Git. Also, whenever future contributors add new columns or tables, a static `.db` binary goes stale. Instead, `scripts/local_demo/run_backend.py` **automatically generates a fresh, schema-matched `demo.db` + dummy proof PDFs on first run** (and `scripts/local_demo/demo.db` is gitignored).

---

## Prerequisites
- **Python 3.11+** (with backend dependencies installed: `pip install -r requirements.txt` or `uv sync`, plus `aiosqlite` and `reportlab`)
- **Node.js 20+** and `npm`
- All 4 repositories cloned side by side:
  - `Faculty_appraisal` (FastAPI backend)
  - `Appraisal-form-2.0` (React 19 Faculty & Reviewer Portal)
  - `pbas_admin` (React Admin Panel)
  - `Faculty_appraisal_Analytics` *(optional — HR Executive & Research Analytics Portal)*

---

## Step 1 — Start the Backend with Auto-Generated Dummy Database (Port `8000`)

From the `Faculty_appraisal` repository root:

```bash
cd Faculty_appraisal
python scripts/local_demo/run_backend.py
```

On the first run, this automatically runs `scripts/local_demo/seed_demo_db.py` to generate:
- `scripts/local_demo/demo.db` (SQLite database with all 56 ORM tables)
- `scripts/local_demo/uploads/demo_proofs/*.pdf` (valid placeholder PDF certificates so **View Proof** works in the UI)
- **2FA disabled (`TWO_FACTOR_AUTH=false`)** and **local email/password login enabled** (`USE_LOCAL_AUTH=true`)

The backend will be live at:
- **API Base:** `http://localhost:8000/api/v1`
- **Swagger Docs:** `http://localhost:8000/docs`

> **Resetting the demo database anytime** (e.g., after testing live edits/submissions):
> Stop the backend (`Ctrl+C`), run `python scripts/local_demo/seed_demo_db.py`, then start `python scripts/local_demo/run_backend.py` again.

---

## Step 2 — Start the Faculty & Reviewer Portal (Port `5173`)

1. Create a gitignored `.env.local` file inside `Appraisal-form-2.0/`:
   ```dotenv
   VITE_API_BASE_URL=http://localhost:8000/api/v1
   VITE_KEYCLOAK_URL=
   ```
   *(Leaving `VITE_KEYCLOAK_URL` empty ensures the local email/password login form appears without redirecting to institutional SSO.)*

2. Install dependencies and start Vite:
   ```bash
   cd Appraisal-form-2.0
   npm install
   npm run dev -- --port 5173
   ```
   *(Windows PowerShell note: if script execution policy blocks `npm`, use `npm.cmd install` and `npm.cmd run dev -- --port 5173`.)*

3. Open **http://localhost:5173** in your browser.

---

## Step 3 — Start the Admin Panel (Port `5174`)

1. Create a gitignored `.env.local` file inside `pbas_admin/`:
   ```dotenv
   VITE_BACKEND_URL=http://localhost:8000
   VITE_APP_BASE_PATH=/panel/
   VITE_ROUTER_BASENAME=/panel
   VITE_API_BASE_URL=/api/v1
   VITE_KEYCLOAK_URL=
   ```
   *(Important: `VITE_BACKEND_URL` must be `http://localhost:8000` without `/api/v1`, because Vite's dev proxy forwards `/api/*` to `VITE_BACKEND_URL`.)*

2. Install dependencies and start Vite:
   ```bash
   cd pbas_admin
   npm install
   npm run dev -- --port 5174
   ```
   *(Windows PowerShell: use `npm.cmd` if `npm.ps1` is blocked.)*

3. Open **http://localhost:5174/panel/** in your browser.

---

## Step 4 — Start the HR & Research Analytics Portal (Optional, Port `8080`)

The Analytics portal reads directly from the same `demo.db` (or PostgreSQL in production) and supports both **HR Executive Appraisal Reports** (including Dynamic Form & Non-Teaching breakdowns + 4-sheet Excel export) and **Research Output Analytics**.

1. Build the frontend once (or run Vite dev server):
   ```powershell
   cd Faculty_appraisal_Analytics\frontend
   npm.cmd install
   npm.cmd run build
   ```
2. Start the Analytics FastAPI server pointing at `demo.db` (set `JWT_SECRET_KEY` to match `Faculty_appraisal` so one-click Admin → HR Analytics token handoff works seamlessly):
   ```powershell
   cd Faculty_appraisal_Analytics
   $env:DATABASE_URL = "sqlite:///C:/Users/HEllo/PBAS/Faculty_appraisal/scripts/local_demo/demo.db"
   $env:JWT_SECRET_KEY = "local-demo-secret-key-not-for-prod"
   $env:ENVIRONMENT = "development"
   uvicorn app.main:app --host 127.0.0.1 --port 8080
   ```
   *(Replace the SQLite path with your local path to `Faculty_appraisal/scripts/local_demo/demo.db`.)*
3. Open **http://localhost:8080/Analytics** and sign in with `hr@demo.dypiu.ac.in` / `Demo@1234` (or launch directly via **HR Analytics → Open HR Portal** in the Admin Panel sidebar).

---

## What Is Seeded in the Dummy Database

- **All 10 Official Schools:** `SoCSEA`, `SoBB` *(assigned to custom Dynamic Form `custom_sobb_2026`)*, `SoCE`, `SoEMR` (with HOD-track departments), `SoCM`, `SoMCS` (`FORM_B`), `SoHSS` (`FORM_B`), `SoD` (`FORM_C`), `SoAA` (`FORM_C`), and `CISR`.
- **Dynamic Form Builder Showcase (`custom_sobb_2026`):** Pre-built 4-section custom appraisal form (*Bio-Engineering & Innovation Appraisal (2026-27)*) featuring repeatable tables with dropdowns & file proof uploads, a **Matrix KPI table**, and a **Registrar-only Part C** — assigned to `SoBB` with both an **editable Draft** faculty account and a **Submitted** faculty account (plus finalized `2025-2026` legacy Standard data to prove multi-year preservation).
- **Two Complete Academic Years:**
  - **`2025-2026` (Past Year — Closed):** All 13 faculty members, 2 non-teaching staff, HOD, and Director have **finalized (`Reviewed`)** appraisals with historical scores, remarks, and proof PDFs — ideal for testing **Previous Year Report**, year-over-year comparisons, and Admin analytics.
  - **`2026-2027` (Current Year — Open):** Appraisals span **every stage of the approval workflow** (Draft / Editing Phase on both Standard and Dynamic forms, Pending HOD, Pending Director, Pending Center Head, Pending Dean, Pending VC with Registrar Part D released, Finalized, HOD Rejected/Send-Back, plus Non-Teaching staff pending RO & Registrar).
- **Non-Teaching Workflows, Announcements, Feedback Tickets & Activity Logs** pre-populated.

---

## Synthetic Demo Accounts

**Universal Password (all 30 accounts):** `Demo@1234` *(2FA disabled on localhost)*

### Admin Panel (`http://localhost:5174/panel/`) & HR Analytics (`http://localhost:8080/Analytics`)
| Role | Email | Name | Best Used For |
|---|---|---|---|
| **Admin** | `admin@demo.dypiu.ac.in` | Ms. Meera Kulkarni | Stats (`2025-26` & `2026-27`), Users, Schools, Announcements, Dynamic Form Builder, Activity Monitor |
| **Super Admin** | `superadmin@demo.dypiu.ac.in` | Dr. Vikram Deshmukh | System config, Security, & role management |
| **HR Officer** | `hr@demo.dypiu.ac.in` | Ms. Nandini Rao | HR Executive Report, Dynamic Form & Non-Teaching analytics, Bottleneck tracker, 4-sheet Excel & PDF export |

### University Leadership (`http://localhost:5173`)
| Role | Email | Name | Current Year (`2026-2027`) Queue |
|---|---|---|---|
| **Vice Chancellor (VC)** | `vc@demo.dypiu.ac.in` | Prof. Dr. Rajeshwar Rao | Pending VC sign-off (`Dr. Neha Kapoor`) + university-wide analytics across both years |
| **Registrar** | `registrar@demo.dypiu.ac.in` | Dr. Sanjay Gokhale | Faculty Part D release queue + Non-Teaching (`Ms. Pooja Sawant`) |
| **Dean (Engineering)** | `dean.eng@demo.dypiu.ac.in` | Dr. Anand Joshi | Pending Dean Review (`Dr. Rohan Verma`, SoCSEA) |
| **Dean (Non-Engineering)** | `dean.noneng@demo.dypiu.ac.in` | Dr. Kavita Nair | Pending Dean Review (`Dr. Kabir Malhotra`, SoMCS) |

### School Directors, HOD & Center Head (`http://localhost:5173`)
| Role | Email | Name | School / Dept | Current Queue (`2026-2027`) |
|---|---|---|---|---|
| **Director (SoCSEA)** | `director.socsea@demo.dypiu.ac.in` | Dr. Pradeep Sharma | SoCSEA | `Dr. Aarav Mehta` (Pending Director) |
| **Director (SoBB — Dynamic Form)** | `director.sobb@demo.dypiu.ac.in` | Dr. Sunita Deshmukh | SoBB | `Dr. Pranav Kulkarni` (Pending Director — `custom_sobb_2026`) |
| **Director (SoD — Form C)** | `director.sod@demo.dypiu.ac.in` | Prof. Snehal Patwardhan | SoD | `Prof. Rhea Deshpande` (Pending Director) |
| **Director (SoMCS — Form B)** | `director.somcs@demo.dypiu.ac.in` | Dr. Rohini Chitale | SoMCS | `Dr. Kabir Malhotra` |
| **Director (SoEMR)** | `director.soemr@demo.dypiu.ac.in` | Dr. Mahesh Bhosale | SoEMR | Oversight of SoEMR faculty |
| **HOD (Mechanical)** | `hod.mech@demo.dypiu.ac.in` | Dr. Vivek Pawar | SoEMR / Mech | `Dr. Nikhil Kulkarni` (Pending HOD) |
| **Center Head (CISR)** | `centerhead.cisr@demo.dypiu.ac.in` | Dr. Siddharth Menon | CISR | `Dr. Tanvi Banerjee` (Pending Center Head) |

### Faculty Accounts (`http://localhost:5173`)
| Email | Name | School (Form) | `2025-2026` | `2026-2027` |
|---|---|---|---|---|
| `faculty.demo.edit@demo.dypiu.ac.in` | Dr. Devika Joshi | SoCSEA (Form A) | Reviewed | **Draft / Editing Phase** *(dedicated live-edit demo, pre-filled & unsubmitted)* |
| `faculty.dynamic.edit@demo.dypiu.ac.in` | Dr. Ananya Deshpande | SoBB (**Dynamic Form** `custom_sobb_2026`) | Reviewed (Legacy Standard) | **Draft / Editing Phase** *(pre-filled dynamic tables + matrix + proofs, editable live!)* |
| `faculty.dynamic.sub@demo.dypiu.ac.in` | Dr. Pranav Kulkarni | SoBB (**Dynamic Form** `custom_sobb_2026`) | Reviewed (Legacy Standard) | **Pending Director Review** *(submitted dynamic form)* |
| `faculty.socsea2@demo.dypiu.ac.in` | Prof. Priya Iyer | SoCSEA (Form A) | Reviewed | **Draft** (edit, upload PDF & submit) |
| `faculty.socsea1@demo.dypiu.ac.in` | Dr. Aarav Mehta | SoCSEA (Form A) | Reviewed | **Pending Director Review** |
| `faculty.socsea3@demo.dypiu.ac.in` | Dr. Rohan Verma | SoCSEA (Form A) | Reviewed | **Pending Dean Review** |
| `faculty.socsea4@demo.dypiu.ac.in` | Dr. Neha Kapoor | SoCSEA (Form A) | Reviewed | **Pending VC Review** (Part D Released) |
| `faculty.socsea5@demo.dypiu.ac.in` | Prof. Kiran Desai | SoCSEA (Form A) | Reviewed | **Reviewed** (Finalized both years) |
| `faculty.soemr1@demo.dypiu.ac.in` | Dr. Nikhil Kulkarni | SoEMR / Mech (HOD) | Reviewed | **Pending HOD Review** |
| `faculty.soemr2@demo.dypiu.ac.in` | Prof. Swati Joshi | SoEMR / Mech (HOD) | Reviewed | **HOD Rejected** (test revision/resubmit) |
| `faculty.sod1@demo.dypiu.ac.in` | Prof. Rhea Deshpande | SoD (Form C) | Reviewed | **Pending Director Review** |
| `faculty.somcs1@demo.dypiu.ac.in` | Dr. Kabir Malhotra | SoMCS (Form B) | Reviewed | **Pending Dean Review** |
| `faculty.cisr1@demo.dypiu.ac.in` | Dr. Tanvi Banerjee | CISR (Center Head → VC) | Reviewed | **Pending Center Head Review** |

### Non-Teaching Staff & Reporting Officer (`http://localhost:5173`)
| Role | Email | Name | `2025-2026` | `2026-2027` |
|---|---|---|---|---|
| **Reporting Officer** | `ro.admin@demo.dypiu.ac.in` | Mr. Suresh Patil | — | Reviews `Mr. Aditya Shinde` |
| **Non-Teaching (IT)** | `staff.it@demo.dypiu.ac.in` | Mr. Aditya Shinde | Reviewed | **Pending RO Review** |
| **Non-Teaching (Library)** | `staff.lib@demo.dypiu.ac.in` | Ms. Pooja Sawant | Reviewed | **Pending Registrar Review** |

---

## Limitations of SQLite Local Demo Mode
- **PostgreSQL Backup / Restore buttons** in the Admin Panel (`pg_dump` / `psql`) only apply to PostgreSQL deployments on the college VM; on localhost SQLite, reset the DB by re-running `python scripts/local_demo/seed_demo_db.py`.
- **Never use `run_backend.py` in production** — it hardcodes `TWO_FACTOR_AUTH=false` and a local SQLite file strictly for local demos and development.
