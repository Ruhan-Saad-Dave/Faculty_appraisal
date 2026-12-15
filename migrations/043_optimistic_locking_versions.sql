-- Optimistic Locking integer version counters for high-contention PBAS write tables
ALTER TABLE appraisal_snapshots ADD COLUMN IF NOT EXISTS version INTEGER NOT NULL DEFAULT 1;
ALTER TABLE declarations ADD COLUMN IF NOT EXISTS version INTEGER NOT NULL DEFAULT 1;
ALTER TABLE form_section_definitions ADD COLUMN IF NOT EXISTS version INTEGER NOT NULL DEFAULT 1;
