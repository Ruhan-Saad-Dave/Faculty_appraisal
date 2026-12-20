-- Migration 048: Automated Research & Proof Document Verification + Reviewer Flags
-- Stores deterministic confidence scores (0-100), Crossref/OpenAlex registry matches,
-- uploaded attachment cross-check results, and higher-authority document flags.

CREATE TABLE IF NOT EXISTS research_verifications (
    id VARCHAR(64) PRIMARY KEY,
    faculty_email VARCHAR(255) NOT NULL,
    academic_year VARCHAR(32) NOT NULL,
    entry_type VARCHAR(40) NOT NULL,
    entry_key VARCHAR(160) NOT NULL,
    title VARCHAR(400),
    venue_or_publisher VARCHAR(300),
    identifier VARCHAR(200),
    attachment_name VARCHAR(255),
    attachment_doc_key VARCHAR(120),
    status VARCHAR(32) NOT NULL DEFAULT 'pending', -- verified | partial_match | unverified | pending
    confidence_score INTEGER NOT NULL DEFAULT 0,   -- 0..100
    checks_json TEXT NOT NULL DEFAULT '[]',
    registry_source VARCHAR(64),
    registry_match_json TEXT,
    verified_at TIMESTAMPTZ,
    verified_by VARCHAR(255),
    is_flagged BOOLEAN NOT NULL DEFAULT FALSE,
    flag_reason VARCHAR(120),
    flag_note TEXT,
    flagged_by VARCHAR(255),
    flagged_by_role VARCHAR(64),
    flagged_at TIMESTAMPTZ,
    flag_resolved_by VARCHAR(255),
    flag_resolved_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_research_verifications_entry
    ON research_verifications (LOWER(faculty_email), academic_year, entry_type, entry_key);

CREATE INDEX IF NOT EXISTS idx_research_verifications_faculty_year
    ON research_verifications (LOWER(faculty_email), academic_year);

CREATE INDEX IF NOT EXISTS idx_research_verifications_flagged
    ON research_verifications (is_flagged, academic_year);
