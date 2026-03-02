-- Transcription System v2 - PostgreSQL Schema
-- Database: transcription
-- 
-- This schema implements a PostgreSQL-based job queue using FOR UPDATE SKIP LOCKED
-- for worker job claiming. No external message broker required.

-- ============================================================================
-- JOBS TABLE - This IS the queue
-- ============================================================================

CREATE TABLE IF NOT EXISTS jobs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    
    -- Source file information
    source_path TEXT NOT NULL,
    source_filename TEXT NOT NULL,
    source_size_bytes BIGINT,
    source_duration_seconds FLOAT,
    source_checksum TEXT,  -- SHA256 for deduplication
    
    -- Queue fields
    priority INTEGER NOT NULL DEFAULT 0,  -- Higher = more urgent
    status TEXT NOT NULL DEFAULT 'pending',
    -- Status values:
    --   pending:    waiting in queue
    --   processing: worker has claimed it
    --   completed:  done successfully  
    --   failed:     gave up after retries
    --   cancelled:  user cancelled
    
    -- Processing state
    stage TEXT,  -- loading, transcribing, aligning, diarizing
    progress_percent INTEGER DEFAULT 0,
    worker_id TEXT,
    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    processing_time_seconds FLOAT,
    
    -- Transcription options
    options JSONB NOT NULL DEFAULT '{}',
    -- Example: {"diarize": true, "language": "auto", "mode": "batch"}
    
    -- Result summary (populated on completion)
    language TEXT,
    speakers TEXT[],
    segment_count INTEGER,
    word_count INTEGER,
    realtime_factor FLOAT,
    
    -- Output
    output_dir TEXT,
    output_formats TEXT[],  -- ['json', 'srt', 'vtt', 'txt']
    
    -- Full result (JSON blob for the complete transcription)
    result JSONB,
    
    -- Errors & retries
    error_message TEXT,
    retry_count INTEGER NOT NULL DEFAULT 0,
    max_retries INTEGER NOT NULL DEFAULT 5,
    last_error_at TIMESTAMPTZ,
    next_retry_at TIMESTAMPTZ,  -- For exponential backoff
    
    -- Constraints
    CONSTRAINT valid_status CHECK (status IN ('pending', 'processing', 'completed', 'failed', 'cancelled')),
    CONSTRAINT valid_priority CHECK (priority >= -100 AND priority <= 100),
    CONSTRAINT valid_retry_count CHECK (retry_count >= 0)
);

-- Index for the queue query (pending jobs ordered by priority and creation time)
CREATE INDEX IF NOT EXISTS idx_jobs_queue 
    ON jobs(priority DESC, created_at ASC) 
    WHERE status = 'pending';

-- Index for status filtering
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);

-- Index for finding jobs by worker
CREATE INDEX IF NOT EXISTS idx_jobs_worker 
    ON jobs(worker_id) 
    WHERE status = 'processing';

-- Index for deduplication by checksum
CREATE INDEX IF NOT EXISTS idx_jobs_checksum ON jobs(source_checksum);

-- Index for finding stale jobs (processing but worker may be dead)
CREATE INDEX IF NOT EXISTS idx_jobs_stale 
    ON jobs(started_at) 
    WHERE status = 'processing';

-- ============================================================================
-- WORKERS TABLE - Track worker registration and heartbeats
-- ============================================================================

CREATE TABLE IF NOT EXISTS workers (
    id TEXT PRIMARY KEY,  -- Unique worker identifier (e.g., "worker-gaming-pc-1")
    hostname TEXT NOT NULL,
    registered_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_heartbeat TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    status TEXT NOT NULL DEFAULT 'idle',
    -- Status values: idle, busy, offline
    
    current_job_id UUID REFERENCES jobs(id) ON DELETE SET NULL,
    
    -- Capabilities
    gpu_name TEXT,
    gpu_vram_bytes BIGINT,
    model_loaded TEXT,  -- Currently loaded whisper model
    
    -- Statistics
    jobs_completed INTEGER NOT NULL DEFAULT 0,
    jobs_failed INTEGER NOT NULL DEFAULT 0,
    total_audio_seconds FLOAT NOT NULL DEFAULT 0,
    total_processing_seconds FLOAT NOT NULL DEFAULT 0,
    
    -- Constraints
    CONSTRAINT valid_worker_status CHECK (status IN ('idle', 'busy', 'offline'))
);

-- Index for finding active workers
CREATE INDEX IF NOT EXISTS idx_workers_status ON workers(status);

-- Index for heartbeat monitoring
CREATE INDEX IF NOT EXISTS idx_workers_heartbeat ON workers(last_heartbeat);

-- ============================================================================
-- SETTINGS TABLE - Key-value configuration store
-- ============================================================================

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value JSONB NOT NULL,
    description TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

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

-- Trigger for jobs table
DROP TRIGGER IF EXISTS jobs_updated_at ON jobs;
CREATE TRIGGER jobs_updated_at 
    BEFORE UPDATE ON jobs
    FOR EACH ROW 
    EXECUTE FUNCTION update_updated_at_column();

-- Trigger for settings table
DROP TRIGGER IF EXISTS settings_updated_at ON settings;
CREATE TRIGGER settings_updated_at 
    BEFORE UPDATE ON settings
    FOR EACH ROW 
    EXECUTE FUNCTION update_updated_at_column();

-- ============================================================================
-- QUEUE OPERATIONS (Example queries, not actual functions)
-- ============================================================================

-- Worker claims next pending job:
-- 
-- UPDATE jobs 
-- SET status = 'processing',
--     worker_id = $1,
--     started_at = NOW(),
--     stage = 'loading'
-- WHERE id = (
--     SELECT id FROM jobs 
--     WHERE status = 'pending'
--       AND (next_retry_at IS NULL OR next_retry_at <= NOW())
--     ORDER BY priority DESC, created_at ASC
--     LIMIT 1
--     FOR UPDATE SKIP LOCKED
-- )
-- RETURNING *;

-- ============================================================================
-- DEFAULT SETTINGS
-- ============================================================================

INSERT INTO settings (key, value, description) VALUES
    ('transcription', 
     '{"diarize": true, "language": "auto", "model": "small", "mode": "batch"}',
     'Default transcription options for new jobs'),
    ('output', 
     '{"formats": ["json", "srt", "txt"], "organize_by_date": true}',
     'Output format and organization settings'),
    ('processing', 
     '{"max_retries": 5, "backoff_base_seconds": 60, "stale_job_timeout_seconds": 7200}',
     'Job processing and retry settings'),
    ('watch_directories', 
     '[]',
     'List of directories to watch for new files')
ON CONFLICT (key) DO NOTHING;

-- ============================================================================
-- VIEWS
-- ============================================================================

-- View for queue statistics
CREATE OR REPLACE VIEW queue_stats AS
SELECT
    COUNT(*) FILTER (WHERE status = 'pending') AS pending_count,
    COUNT(*) FILTER (WHERE status = 'processing') AS processing_count,
    COUNT(*) FILTER (WHERE status = 'completed') AS completed_count,
    COUNT(*) FILTER (WHERE status = 'failed') AS failed_count,
    COUNT(*) FILTER (WHERE status = 'cancelled') AS cancelled_count,
    COALESCE(SUM(source_duration_seconds) FILTER (WHERE status = 'pending'), 0) AS pending_duration_seconds,
    COALESCE(SUM(source_size_bytes) FILTER (WHERE status = 'pending'), 0) AS pending_size_bytes
FROM jobs;

-- View for recent jobs (last 24 hours)
CREATE OR REPLACE VIEW recent_jobs AS
SELECT 
    id,
    source_filename,
    status,
    stage,
    worker_id,
    source_duration_seconds,
    processing_time_seconds,
    realtime_factor,
    language,
    array_length(speakers, 1) AS speaker_count,
    error_message,
    retry_count,
    created_at,
    started_at,
    completed_at
FROM jobs
WHERE created_at > NOW() - INTERVAL '24 hours'
ORDER BY created_at DESC;

-- View for worker statistics
CREATE OR REPLACE VIEW worker_stats AS
SELECT
    w.id,
    w.hostname,
    w.status,
    w.last_heartbeat,
    w.gpu_name,
    w.jobs_completed,
    w.jobs_failed,
    w.total_audio_seconds,
    w.total_processing_seconds,
    CASE 
        WHEN w.total_processing_seconds > 0 
        THEN w.total_audio_seconds / w.total_processing_seconds 
        ELSE 0 
    END AS avg_realtime_factor,
    j.source_filename AS current_job_file,
    j.stage AS current_job_stage
FROM workers w
LEFT JOIN jobs j ON w.current_job_id = j.id;
