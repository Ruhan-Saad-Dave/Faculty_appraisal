# PBAS Future-Ready College ERP Integration Guide

This guide explains how future developers can connect an institutional **ERP System** (HRMS, Timetable/Workload, Leave Management, Research/Grants, Finance) to automatically pre-fill PBAS appraisal forms **without modifying core appraisal scoring, locking, or Dynamic Form code**.

---

## 1. Architecture Overview (Section-Agnostic Staging Pattern)

Because it is not yet finalized which appraisal sections will be synced from the ERP, PBAS uses a **decoupled, section-agnostic staging table** (`erp_prefill_records`, Migration `049`):

```
College ERP (HRMS / Timetable / Leave / Grants)
   │  Push Webhook (POST /api/v1/erp/prefill/push + X-ERP-API-Key)
   │  OR Pull Sync (HttpErpAdapter via POST /api/v1/erp/sync/{email})
   ▼
erp_prefill_records (Idempotent Staging Table)
   │  Unique key: (faculty_email, academic_year, section_code, external_record_id)
   │  Stores: erp_source, payload_json, is_read_only, synced_at
   ▼
Faculty Portal (GET /api/v1/erp/prefill/my?academic_year=...)
   └─ Strictly Anti-IDOR scoped to logged-in user; works for BOTH built-in & Dynamic Forms!
```

### Why This Design Prevents Future Headaches
1. **Zero Schema Coupling:** Works for any built-in section (`part_a_courses`, `leave_management`, `part_b_projects`, etc.) AND any future **Dynamic Form** `section_code` simply by matching column keys in `fields`.
2. **Idempotent Upserts:** Re-syncing the same `external_record_id` updates the existing record in place — never creating duplicate rows.
3. **Never Overwrites Manual Faculty Drafts:** ERP records live in `erp_prefill_records` with `is_read_only` metadata so the UI can clearly badge `"Synced from ERP"` and decide whether a field is locked or editable.
4. **Safe by Default:** Disabled (`ERP_SYNC_ENABLED=false`) until the ERP is ready, returning `HTTP 503` on write/sync endpoints.

---

## 2. Environment Variables to Activate Later

Add to `.env` (or `.env.test` for staging first):

```env
ERP_SYNC_ENABLED=true
ERP_WEBHOOK_SECRET=<strong-random-shared-secret>   # Required for POST /api/v1/erp/prefill/push
ERP_BASE_URL=https://erp.dypiu.ac.in/api           # Optional: required only for pull sync
ERP_API_KEY=<erp-service-bearer-token>             # Optional: bearer token for pull sync
```

---

## 3. Standard JSON Push Contract (`POST /api/v1/erp/prefill/push`)

Send header `X-ERP-API-Key: <ERP_WEBHOOK_SECRET>`:

```json
{
  "items": [
    {
      "faculty_email": "priya.sharma@dypiu.ac.in",
      "academic_year": "2026-2027",
      "erp_source": "erp_timetable",
      "section_code": "part_a_courses",
      "external_record_id": "TT-2026-CS301",
      "fields": {
        "course_name": "CS301 Operating Systems",
        "semester": "Odd",
        "hours_allotted": 45,
        "hours_taken": 44
      },
      "is_read_only": true
    }
  ]
}
```

---

## 4. Files to Extend When the ERP Goes Live

1. **`src/setup/erp_connector.py`:** Customize `HttpErpAdapter.fetch_faculty_records()` if using pull sync instead of push webhooks.
2. **`src/api/v1/erp_integration.py`:** Already exposes `/status`, `POST /prefill/push`, `GET /prefill/my`, and `POST /sync/{faculty_email}` with `activity_logs` auditing (`erp_prefill_pushed`, `erp_sync_triggered`).
3. **Frontend (`Appraisal-form-2.0`):** Call `GET /api/v1/erp/prefill/my?academic_year=...` on form load and render returned `sections[section_code]` rows with a `"Synced from ERP"` badge (respecting `is_read_only`).
