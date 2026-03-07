-- Echo E2E Test Database Schema
-- Initializes PostgreSQL with Echo tables
-- NOTE: PGQueuer tables are created via `pgqueuer install` command

-- Enable required extensions
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- Files table - stores file metadata
CREATE TABLE IF NOT EXISTS files (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    original_name VARCHAR(500) NOT NULL,
    source VARCHAR(50) NOT NULL DEFAULT 'api',
    source_path VARCHAR(1000),
    source_client_id VARCHAR(255),
    audio_duration_seconds FLOAT,
    file_size_bytes BIGINT,
    checksum VARCHAR(64),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Index for checksum deduplication
CREATE INDEX IF NOT EXISTS idx_files_checksum ON files (checksum) WHERE checksum IS NOT NULL;

-- Job metadata table - stores job configuration (linked to PGQueuer job)
-- job_id is the PGQueuer integer ID (set after enqueue)
CREATE TABLE IF NOT EXISTS job_metadata (
    job_id INTEGER PRIMARY KEY,
    file_id UUID NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    language VARCHAR(10),
    diarize BOOLEAN DEFAULT true,
    priority INTEGER DEFAULT 0,
    output_formats TEXT[] DEFAULT ARRAY['json', 'txt', 'srt'],
    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    processing_time_seconds FLOAT,
    error_message TEXT,
    -- Result summary fields
    result_language VARCHAR(10),
    result_speakers TEXT[],
    result_segment_count INTEGER,
    result_word_count INTEGER,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Index for file_id lookups
CREATE INDEX IF NOT EXISTS idx_job_metadata_file_id ON job_metadata (file_id);

-- Job progress table - real-time progress updates
-- job_id is the PGQueuer integer ID
CREATE TABLE IF NOT EXISTS job_progress (
    job_id INTEGER PRIMARY KEY,
    stage VARCHAR(50) NOT NULL,
    percent INTEGER NOT NULL DEFAULT 0,
    message TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Job results table - stores transcription results
-- job_id is the PGQueuer integer ID
CREATE TABLE IF NOT EXISTS job_results (
    job_id INTEGER PRIMARY KEY,
    file_id UUID,
    result_json JSONB NOT NULL,
    language VARCHAR(10),
    speakers TEXT[],
    word_count INTEGER,
    segment_count INTEGER,
    duration_seconds FLOAT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Function to update updated_at timestamp
CREATE OR REPLACE FUNCTION update_updated_at_column()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ language 'plpgsql';

-- Triggers for updated_at
DROP TRIGGER IF EXISTS update_job_metadata_updated_at ON job_metadata;
CREATE TRIGGER update_job_metadata_updated_at
    BEFORE UPDATE ON job_metadata
    FOR EACH ROW
    EXECUTE FUNCTION update_updated_at_column();

DROP TRIGGER IF EXISTS update_job_progress_updated_at ON job_progress;
CREATE TRIGGER update_job_progress_updated_at
    BEFORE UPDATE ON job_progress
    FOR EACH ROW
    EXECUTE FUNCTION update_updated_at_column();

-- NOTE: job_progress notifications are sent directly by the worker via
-- PostgreSQL NOTIFY. The broker listens on the 'job_progress' channel
-- and updates this table. We don't need a trigger here - it would cause
-- a feedback loop (worker NOTIFY -> broker updates table -> trigger NOTIFY).
--
-- If you need to notify on table changes (e.g., for a different listener),
-- use a different channel name like 'job_progress_db' to avoid conflicts.

-- Grant permissions (for test user)
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA public TO echo;
GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public TO echo;
