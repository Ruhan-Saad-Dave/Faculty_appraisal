-- Migration 045: Custom Analytics Dashboard Widgets (PowerBI-lite)
-- Stores declarative, whitelisted chart specifications created by Admin / HR
-- (or private widgets by authorized leadership) and executed strictly inside
-- the viewer's Analytics confidentiality scope.

CREATE TABLE IF NOT EXISTS custom_analytics_widgets (
    id VARCHAR(64) PRIMARY KEY,
    title VARCHAR(160) NOT NULL,
    description VARCHAR(400),
    spec JSONB NOT NULL DEFAULT '{}'::jsonb,
    visibility VARCHAR(30) NOT NULL DEFAULT 'shared',
    layout_width VARCHAR(20) NOT NULL DEFAULT 'half',
    sort_order INTEGER NOT NULL DEFAULT 0,
    is_pinned BOOLEAN NOT NULL DEFAULT TRUE,
    created_by VARCHAR(255) NOT NULL,
    created_by_role VARCHAR(50),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_custom_analytics_widgets_vis_order
    ON custom_analytics_widgets (visibility, sort_order, created_at);

CREATE INDEX IF NOT EXISTS idx_custom_analytics_widgets_creator
    ON custom_analytics_widgets (LOWER(created_by));
