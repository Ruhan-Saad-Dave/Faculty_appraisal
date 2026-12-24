-- Migration 049: Additive ERP Auto-Fill Staging Table (`erp_prefill_records`)
-- Decouples future college ERP integrations (HRMS, Timetable, Leave, Research/Grants)
-- from core appraisal tables so ERP syncs are idempotent, section-agnostic (works for
-- built-in AND Dynamic Forms), and never destructively overwrite faculty manual drafts.

CREATE TABLE IF NOT EXISTS erp_prefill_records (
    id VARCHAR(64) PRIMARY KEY,
    faculty_email VARCHAR(255) NOT NULL,
    academic_year VARCHAR(32) NOT NULL,
    erp_source VARCHAR(64) NOT NULL,            -- e.g. 'erp_hrms', 'erp_timetable', 'erp_leave', 'erp_grants'
    section_code VARCHAR(120) NOT NULL,         -- Built-in code (e.g. 'part_a_courses') OR Dynamic Form section_code
    external_record_id VARCHAR(160) NOT NULL,   -- Unique ERP primary key for idempotent upserts
    payload_json TEXT NOT NULL DEFAULT '{}',    -- Normalized JSON object matching target section columns
    is_read_only BOOLEAN NOT NULL DEFAULT FALSE,-- TRUE if ERP is authoritative and faculty cannot edit
    synced_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_erp_prefill_idempotent UNIQUE (faculty_email, academic_year, section_code, external_record_id)
);

CREATE INDEX IF NOT EXISTS idx_erp_prefill_faculty_year
    ON erp_prefill_records (faculty_email, academic_year);
