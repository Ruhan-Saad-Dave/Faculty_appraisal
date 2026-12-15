-- Migration 044: Dynamic Analytics Portal Access & Data-Scope Policy Table
-- Managed by Super Admin in pbas_admin (/panel/settings/security) and enforced
-- directly in Faculty_appraisal_Analytics on every authenticated API request.

CREATE TABLE IF NOT EXISTS analytics_access_policies (
    role VARCHAR(50) PRIMARY KEY,
    enabled BOOLEAN NOT NULL DEFAULT FALSE,
    scope VARCHAR(30) NOT NULL DEFAULT 'school',
    updated_by VARCHAR(255),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

-- Seed default confidentiality policy:
--   Enabled by default : super_admin, admin, hr (full university scope)
--   Toggleable by Super Admin (OFF by default): vc, registrar, dean, director, hod
--   Permanently blocked (never seeded): faculty, non_teaching_staff, staff, reporting_officer
INSERT INTO analytics_access_policies (role, enabled, scope, updated_by)
VALUES
    ('super_admin', TRUE,  'all',        'system_seed'),
    ('admin',       TRUE,  'all',        'system_seed'),
    ('hr',          TRUE,  'all',        'system_seed'),
    ('vc',          FALSE, 'all',        'system_seed'),
    ('registrar',   FALSE, 'all',        'system_seed'),
    ('dean',        FALSE, 'division',   'system_seed'),
    ('director',    FALSE, 'school',     'system_seed'),
    ('hod',         FALSE, 'department', 'system_seed')
ON CONFLICT (role) DO NOTHING;
