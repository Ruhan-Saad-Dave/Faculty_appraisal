-- 041_activity_logs_indexes.sql
-- Add non-breaking performance indexes on activity_logs for unified audit log querying

CREATE INDEX IF NOT EXISTS idx_activity_logs_created_at
    ON activity_logs (created_at DESC);

CREATE INDEX IF NOT EXISTS idx_activity_logs_type
    ON activity_logs (type);

CREATE INDEX IF NOT EXISTS idx_activity_logs_academic_year
    ON activity_logs (academic_year);
