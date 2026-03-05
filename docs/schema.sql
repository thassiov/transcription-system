-- Echo Transcription System - Database Schema
-- Database: echo
-- 
-- This schema combines:
-- 1. PGQueuer tables (managed by pgq install)
-- 2. Echo-specific tables for file storage, progress, and results
--
-- Note: PGQueuer creates its own tables (pgqueuer, pgqueuer_statistics, etc.)
-- Run `pgq install` first, then apply this schema.

-- ============================================================================
-- FILE STORAGE - Track uploaded files and their metadata
-- ============================================================================

CREATE TABLE IF NOT EXISTS files (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    
    -- Original file information
    original_name TEXT NOT NULL,
    original_size_bytes BIGINT,
    original_format TEXT,              -- mp4, mkv, wav, etc.
    checksum_sha256 TEXT,              -- For deduplication
    
    -- Source tracking
    source TEXT NOT NULL,              -- rest_api, web_ui, directory_watch, remote_client
    source_path TEXT,                  -- Original path (for dir watch)
    source_client_id TEXT,             -- Remote client identifier
    
    -- Audio extraction
    audio_path TEXT,                   -- Path to extracted audio: /storage/files/{id}/source.wav
    audio_duration_seconds FLOAT,
    audio_sample_rate INTEGER,
    audio_channels INTEGER,
    
    -- Storage paths
    storage_dir TEXT,                  -- /storage/files/{id}/
    
    -- Metadata
    metadata JSONB DEFAULT '{}'
);

-- Index for deduplication
CREATE INDEX IF NOT EXISTS idx_files_checksum ON files(checksum_sha256);

-- Index for source tracking
CREATE INDEX IF NOT EXISTS idx_files_source ON files(source);

-- ============================================================================
-- JOB METADATA - Extended job information (linked to PGQueuer job)
-- ============================================================================
-- PGQueuer's pgqueuer table stores: id, entrypoint, status, payload, etc.
-- This table stores Echo-specific metadata that doesn't fit in payload.

CREATE TABLE IF NOT EXISTS job_metadata (
    job_id UUID PRIMARY KEY,           -- References pgqueuer.id (no FK since PGQueuer manages that table)
    file_id UUID REFERENCES files(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    
    -- Processing options
    language TEXT DEFAULT 'auto',
    diarize BOOLEAN DEFAULT true,
    priority INTEGER DEFAULT 0,
    output_formats TEXT[] DEFAULT ARRAY['json', 'srt', 'txt'],
    
    -- Timing
    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    processing_time_seconds FLOAT,
    
    -- Result summary (populated on completion)
    result_language TEXT,
    result_speakers TEXT[],
    result_segment_count INTEGER,
    result_word_count INTEGER,
    result_realtime_factor FLOAT,
    
    -- Error info
    error_message TEXT,
    retry_count INTEGER DEFAULT 0
);

-- Index for file lookup
CREATE INDEX IF NOT EXISTS idx_job_metadata_file_id ON job_metadata(file_id);

-- ============================================================================
-- JOB PROGRESS - Real-time progress updates via NOTIFY
-- ============================================================================

CREATE TABLE IF NOT EXISTS job_progress (
    job_id UUID PRIMARY KEY,
    stage TEXT NOT NULL,               -- downloading, transcribing, diarizing, uploading, complete, failed
    percent INTEGER NOT NULL CHECK (percent >= 0 AND percent <= 100),
    message TEXT,
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

-- Index for cleanup
CREATE INDEX IF NOT EXISTS idx_job_progress_updated_at ON job_progress(updated_at);

-- ============================================================================
-- JOB RESULTS - Store transcription outputs
-- ============================================================================

CREATE TABLE IF NOT EXISTS job_results (
    job_id UUID PRIMARY KEY,
    file_id UUID REFERENCES files(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    
    -- Result data
    result_json JSONB,                 -- Full transcript with segments, words, speakers
    result_text TEXT,                  -- Plain text
    result_srt TEXT,                   -- SRT format
    result_vtt TEXT,                   -- VTT format
    
    -- Output paths (if stored on disk)
    output_dir TEXT,                   -- /storage/files/{file_id}/outputs/
    
    -- Summary
    language TEXT,
    speakers TEXT[],
    duration_seconds FLOAT,
    word_count INTEGER,
    segment_count INTEGER
);

-- Index for file lookup
CREATE INDEX IF NOT EXISTS idx_job_results_file_id ON job_results(file_id);

-- ============================================================================
-- FUNCTIONS
-- ============================================================================

-- Function to update updated_at timestamp automatically
CREATE OR REPLACE FUNCTION update_updated_at_column()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- Trigger for job_progress
DROP TRIGGER IF EXISTS job_progress_updated_at ON job_progress;
CREATE TRIGGER job_progress_updated_at 
    BEFORE UPDATE ON job_progress
    FOR EACH ROW 
    EXECUTE FUNCTION update_updated_at_column();

-- ============================================================================
-- VIEWS
-- ============================================================================

-- View for job overview (combines PGQueuer status with Echo metadata)
-- Note: This assumes pgqueuer table exists (created by `pgq install`)
CREATE OR REPLACE VIEW job_overview AS
SELECT 
    pq.id AS job_id,
    pq.status,
    pq.created AS queued_at,
    f.original_name,
    f.audio_duration_seconds,
    f.source,
    jm.language,
    jm.diarize,
    jm.priority,
    jm.started_at,
    jm.completed_at,
    jm.processing_time_seconds,
    jm.result_language,
    jm.result_speakers,
    jm.result_word_count,
    jm.error_message,
    jp.stage AS current_stage,
    jp.percent AS current_percent,
    jp.message AS current_message
FROM pgqueuer pq
LEFT JOIN job_metadata jm ON pq.id = jm.job_id
LEFT JOIN files f ON jm.file_id = f.id
LEFT JOIN job_progress jp ON pq.id = jp.job_id
ORDER BY pq.created DESC;

-- View for queue statistics
CREATE OR REPLACE VIEW queue_stats AS
SELECT
    COUNT(*) FILTER (WHERE status = 'queued') AS queued_count,
    COUNT(*) FILTER (WHERE status = 'picked') AS processing_count,
    COUNT(*) FILTER (WHERE status = 'successful') AS completed_count,
    COUNT(*) FILTER (WHERE status = 'exception') AS failed_count,
    COUNT(*) FILTER (WHERE status = 'canceled') AS cancelled_count
FROM pgqueuer
WHERE entrypoint = 'transcribe';

-- ============================================================================
-- CLEANUP FUNCTIONS
-- ============================================================================

-- Function to cleanup old progress records
CREATE OR REPLACE FUNCTION cleanup_old_progress(older_than INTERVAL DEFAULT '24 hours')
RETURNS INTEGER AS $$
DECLARE
    deleted_count INTEGER;
BEGIN
    DELETE FROM job_progress
    WHERE updated_at < NOW() - older_than;
    GET DIAGNOSTICS deleted_count = ROW_COUNT;
    RETURN deleted_count;
END;
$$ LANGUAGE plpgsql;

-- Function to cleanup completed jobs older than N days
CREATE OR REPLACE FUNCTION cleanup_old_jobs(older_than INTERVAL DEFAULT '30 days')
RETURNS INTEGER AS $$
DECLARE
    deleted_count INTEGER;
BEGIN
    -- Delete old results (cascades to files)
    DELETE FROM job_results
    WHERE created_at < NOW() - older_than;
    GET DIAGNOSTICS deleted_count = ROW_COUNT;
    RETURN deleted_count;
END;
$$ LANGUAGE plpgsql;
