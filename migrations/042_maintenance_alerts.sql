-- Scheduled Server Maintenance Countdown Broadcast table (singleton id=1)
CREATE TABLE IF NOT EXISTS maintenance_alerts (
    id INTEGER PRIMARY KEY,
    alert_id VARCHAR(64),
    is_active BOOLEAN NOT NULL DEFAULT FALSE,
    duration_minutes INTEGER NOT NULL DEFAULT 10,
    message VARCHAR(500) NOT NULL DEFAULT 'Scheduled server maintenance in 10 minutes. Please save all your work immediately to avoid losing unsaved changes.',
    started_at TIMESTAMPTZ,
    scheduled_shutdown_at TIMESTAMPTZ,
    started_by VARCHAR(255),
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);
