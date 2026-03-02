"""
SQLAlchemy models for the transcription system.

These models map to the PostgreSQL schema defined in schema.sql.
"""

from __future__ import annotations

import enum
from datetime import datetime
from typing import Any, Optional
from uuid import uuid4

from sqlalchemy import (
    ARRAY,
    BigInteger,
    CheckConstraint,
    Column,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


# ---------------------------------------------------------------------------
# Base
# ---------------------------------------------------------------------------


class Base(DeclarativeBase):
    """Base class for all models."""

    pass


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class JobStatus(str, enum.Enum):
    """Job status values."""

    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class WorkerStatus(str, enum.Enum):
    """Worker status values."""

    IDLE = "idle"
    BUSY = "busy"
    OFFLINE = "offline"


# ---------------------------------------------------------------------------
# Jobs Model
# ---------------------------------------------------------------------------


class Job(Base):
    """
    Transcription job.
    
    The jobs table IS the queue. Workers claim jobs using:
    
        UPDATE jobs 
        SET status = 'processing', worker_id = ?, started_at = NOW()
        WHERE id = (
            SELECT id FROM jobs 
            WHERE status = 'pending' AND (next_retry_at IS NULL OR next_retry_at <= NOW())
            ORDER BY priority DESC, created_at ASC
            LIMIT 1
            FOR UPDATE SKIP LOCKED
        )
        RETURNING *
    """

    __tablename__ = "jobs"

    # Primary key
    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        primary_key=True,
        default=lambda: str(uuid4()),
    )

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    # Source file information
    source_path: Mapped[str] = mapped_column(Text, nullable=False)
    source_filename: Mapped[str] = mapped_column(Text, nullable=False)
    source_size_bytes: Mapped[Optional[int]] = mapped_column(BigInteger)
    source_duration_seconds: Mapped[Optional[float]] = mapped_column(Float)
    source_checksum: Mapped[Optional[str]] = mapped_column(Text)

    # Queue fields
    priority: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[str] = mapped_column(
        String(20),
        default=JobStatus.PENDING.value,
        nullable=False,
    )

    # Processing state
    stage: Mapped[Optional[str]] = mapped_column(String(50))
    progress_percent: Mapped[int] = mapped_column(Integer, default=0)
    worker_id: Mapped[Optional[str]] = mapped_column(Text)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    processing_time_seconds: Mapped[Optional[float]] = mapped_column(Float)

    # Transcription options
    options: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)

    # Result summary
    language: Mapped[Optional[str]] = mapped_column(String(10))
    speakers: Mapped[Optional[list]] = mapped_column(ARRAY(Text))
    segment_count: Mapped[Optional[int]] = mapped_column(Integer)
    word_count: Mapped[Optional[int]] = mapped_column(Integer)
    realtime_factor: Mapped[Optional[float]] = mapped_column(Float)

    # Output
    output_dir: Mapped[Optional[str]] = mapped_column(Text)
    output_formats: Mapped[Optional[list]] = mapped_column(ARRAY(Text))

    # Full result
    result: Mapped[Optional[dict]] = mapped_column(JSONB)

    # Errors & retries
    error_message: Mapped[Optional[str]] = mapped_column(Text)
    retry_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_retries: Mapped[int] = mapped_column(Integer, default=5, nullable=False)
    last_error_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    next_retry_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))

    # Constraints
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'processing', 'completed', 'failed', 'cancelled')",
            name="valid_status",
        ),
        CheckConstraint("priority >= -100 AND priority <= 100", name="valid_priority"),
        CheckConstraint("retry_count >= 0", name="valid_retry_count"),
        Index("idx_jobs_queue", "priority", "created_at", postgresql_where=text("status = 'pending'")),
        Index("idx_jobs_status", "status"),
        Index("idx_jobs_worker", "worker_id", postgresql_where=text("status = 'processing'")),
        Index("idx_jobs_checksum", "source_checksum"),
        Index("idx_jobs_stale", "started_at", postgresql_where=text("status = 'processing'")),
    )

    def __repr__(self) -> str:
        return f"<Job {self.id[:8]} {self.source_filename} [{self.status}]>"

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            "id": self.id,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
            "source_path": self.source_path,
            "source_filename": self.source_filename,
            "source_size_bytes": self.source_size_bytes,
            "source_duration_seconds": self.source_duration_seconds,
            "source_checksum": self.source_checksum,
            "priority": self.priority,
            "status": self.status,
            "stage": self.stage,
            "progress_percent": self.progress_percent,
            "worker_id": self.worker_id,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
            "processing_time_seconds": self.processing_time_seconds,
            "options": self.options,
            "language": self.language,
            "speakers": self.speakers,
            "segment_count": self.segment_count,
            "word_count": self.word_count,
            "realtime_factor": self.realtime_factor,
            "output_dir": self.output_dir,
            "output_formats": self.output_formats,
            "error_message": self.error_message,
            "retry_count": self.retry_count,
            "max_retries": self.max_retries,
        }


# ---------------------------------------------------------------------------
# Workers Model
# ---------------------------------------------------------------------------


class Worker(Base):
    """Worker registration and heartbeat tracking."""

    __tablename__ = "workers"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    hostname: Mapped[str] = mapped_column(Text, nullable=False)
    registered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    last_heartbeat: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(20),
        default=WorkerStatus.IDLE.value,
        nullable=False,
    )

    current_job_id: Mapped[Optional[str]] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("jobs.id", ondelete="SET NULL"),
    )

    # Capabilities
    gpu_name: Mapped[Optional[str]] = mapped_column(Text)
    gpu_vram_bytes: Mapped[Optional[int]] = mapped_column(BigInteger)
    model_loaded: Mapped[Optional[str]] = mapped_column(Text)

    # Statistics
    jobs_completed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    jobs_failed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_audio_seconds: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    total_processing_seconds: Mapped[float] = mapped_column(
        Float, default=0.0, nullable=False
    )

    # Relationships
    current_job: Mapped[Optional["Job"]] = relationship("Job", foreign_keys=[current_job_id])

    # Constraints
    __table_args__ = (
        CheckConstraint(
            "status IN ('idle', 'busy', 'offline')",
            name="valid_worker_status",
        ),
        Index("idx_workers_status", "status"),
        Index("idx_workers_heartbeat", "last_heartbeat"),
    )

    def __repr__(self) -> str:
        return f"<Worker {self.id} [{self.status}]>"

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            "id": self.id,
            "hostname": self.hostname,
            "registered_at": self.registered_at.isoformat() if self.registered_at else None,
            "last_heartbeat": self.last_heartbeat.isoformat() if self.last_heartbeat else None,
            "status": self.status,
            "current_job_id": self.current_job_id,
            "gpu_name": self.gpu_name,
            "gpu_vram_bytes": self.gpu_vram_bytes,
            "model_loaded": self.model_loaded,
            "jobs_completed": self.jobs_completed,
            "jobs_failed": self.jobs_failed,
            "total_audio_seconds": self.total_audio_seconds,
            "total_processing_seconds": self.total_processing_seconds,
        }


# ---------------------------------------------------------------------------
# Settings Model
# ---------------------------------------------------------------------------


class Setting(Base):
    """Key-value configuration store."""

    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[dict] = mapped_column(JSONB, nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    def __repr__(self) -> str:
        return f"<Setting {self.key}>"

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            "key": self.key,
            "value": self.value,
            "description": self.description,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
