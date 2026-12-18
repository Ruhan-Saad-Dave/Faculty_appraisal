-- Optimistic Locking integer version counter for non-teaching appraisals
ALTER TABLE non_teaching_appraisals ADD COLUMN IF NOT EXISTS version INTEGER NOT NULL DEFAULT 1;
