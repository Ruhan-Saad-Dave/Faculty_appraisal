-- Migration 047: Per-User Persistent AI Co-Pilot Sessions (Cross-Device Sync)
-- Stores private multi-turn AI Co-Pilot conversations & draft blueprints scoped
-- strictly to (owner_email, portal) so an Admin or HR user can start on one laptop
-- and seamlessly resume on another. NEVER stores BYOK API keys or faculty PII.

CREATE TABLE IF NOT EXISTS ai_copilot_sessions (
    id VARCHAR(64) PRIMARY KEY,
    owner_email VARCHAR(255) NOT NULL,
    portal VARCHAR(32) NOT NULL, -- 'admin_form' | 'analytics_chart'
    title VARCHAR(160) NOT NULL,
    form_name VARCHAR(160),
    mode VARCHAR(20) NOT NULL DEFAULT 'new', -- 'new' | 'modify'
    messages_json TEXT NOT NULL DEFAULT '[]',
    latest_result_json TEXT,
    rubric_file_name VARCHAR(255),
    rubric_context_text TEXT,
    turn_count INTEGER NOT NULL DEFAULT 0,
    status VARCHAR(32) NOT NULL DEFAULT 'needs_clarification',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_ai_copilot_sessions_owner_portal_updated
    ON ai_copilot_sessions (LOWER(owner_email), portal, updated_at DESC);
