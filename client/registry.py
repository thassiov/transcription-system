"""Local SQLite registry for tracking file state."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from client.config import get_settings


class FileStatus(StrEnum):
    """File processing status."""

    PENDING = "pending"
    EXTRACTING = "extracting"
    UPLOADING = "uploading"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass
class FileRecord:
    """Record of a file in the registry."""

    id: int
    local_path: str
    filename: str
    file_size: int | None
    file_hash: str | None
    status: FileStatus
    job_id: int | None  # PGQueuer integer ID for job status
    file_id: str | None  # UUID string for file downloads
    broker_url: str | None
    audio_path: str | None
    audio_duration: float | None
    discovered_at: datetime
    submitted_at: datetime | None
    completed_at: datetime | None
    result_downloaded: bool
    output_dir: str | None
    error: str | None


SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY,

    -- Local file info
    local_path TEXT UNIQUE NOT NULL,
    filename TEXT NOT NULL,
    file_size INTEGER,
    file_hash TEXT,

    -- Processing state
    status TEXT DEFAULT 'pending',
    error TEXT,

    -- Broker job tracking
    job_id INTEGER,        -- PGQueuer integer ID for job status
    file_id TEXT,          -- UUID string for file downloads
    broker_url TEXT,

    -- Audio extraction
    audio_path TEXT,
    audio_duration REAL,

    -- Timestamps
    discovered_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    submitted_at TIMESTAMP,
    completed_at TIMESTAMP,

    -- Result info
    result_downloaded INTEGER DEFAULT 0,
    output_dir TEXT
);

CREATE INDEX IF NOT EXISTS idx_files_status ON files(status);
CREATE INDEX IF NOT EXISTS idx_files_job_id ON files(job_id);
CREATE INDEX IF NOT EXISTS idx_files_file_id ON files(file_id);
CREATE INDEX IF NOT EXISTS idx_files_hash ON files(file_hash);
"""


class Registry:
    """SQLite-based registry for tracking file state.

    Enables resume after disconnection by persisting file state
    and job IDs locally.
    """

    def __init__(self, db_path: Path | None = None) -> None:
        """Initialize the registry.

        Args:
            db_path: Path to SQLite database. If None, uses settings.
        """
        if db_path is None:
            settings = get_settings()
            db_path = settings.registry_db_path

        self.db_path = db_path
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        """Create database schema if it doesn't exist."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(SCHEMA)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """Get a database connection with row factory."""
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _row_to_record(self, row: sqlite3.Row) -> FileRecord:
        """Convert a database row to a FileRecord."""
        return FileRecord(
            id=row["id"],
            local_path=row["local_path"],
            filename=row["filename"],
            file_size=row["file_size"],
            file_hash=row["file_hash"],
            status=FileStatus(row["status"]),
            job_id=row["job_id"],
            file_id=row["file_id"],
            broker_url=row["broker_url"],
            audio_path=row["audio_path"],
            audio_duration=row["audio_duration"],
            discovered_at=datetime.fromisoformat(row["discovered_at"])
            if row["discovered_at"]
            else datetime.now(UTC),
            submitted_at=datetime.fromisoformat(row["submitted_at"])
            if row["submitted_at"]
            else None,
            completed_at=datetime.fromisoformat(row["completed_at"])
            if row["completed_at"]
            else None,
            result_downloaded=bool(row["result_downloaded"]),
            output_dir=row["output_dir"],
            error=row["error"],
        )

    def add(
        self,
        local_path: Path,
        file_size: int | None = None,
        file_hash: str | None = None,
    ) -> int:
        """Add a new file to the registry.

        Args:
            local_path: Path to the file
            file_size: File size in bytes
            file_hash: SHA256 hash for deduplication

        Returns:
            Record ID
        """
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO files (local_path, filename, file_size, file_hash, status)
                VALUES (?, ?, ?, ?, ?)
                """,
                (str(local_path), local_path.name, file_size, file_hash, FileStatus.PENDING.value),
            )
            return cursor.lastrowid or 0

    def get_by_path(self, local_path: Path) -> FileRecord | None:
        """Get a file record by its local path.

        Args:
            local_path: Path to the file

        Returns:
            FileRecord or None if not found
        """
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM files WHERE local_path = ?",
                (str(local_path),),
            ).fetchone()

            return self._row_to_record(row) if row else None

    def get_by_job_id(self, job_id: int) -> FileRecord | None:
        """Get a file record by its job ID.

        Args:
            job_id: PGQueuer integer job ID

        Returns:
            FileRecord or None if not found
        """
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM files WHERE job_id = ?",
                (job_id,),
            ).fetchone()

            return self._row_to_record(row) if row else None

    def get_by_status(self, status: FileStatus) -> list[FileRecord]:
        """Get all files with a given status.

        Args:
            status: Status to filter by

        Returns:
            List of matching FileRecords
        """
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM files WHERE status = ? ORDER BY discovered_at",
                (status.value,),
            ).fetchall()

            return [self._row_to_record(row) for row in rows]

    def get_all_job_ids(self, status: FileStatus | None = None) -> list[int]:
        """Get all job IDs, optionally filtered by status.

        Args:
            status: Optional status filter

        Returns:
            List of PGQueuer integer job IDs
        """
        with self._connect() as conn:
            if status:
                rows = conn.execute(
                    "SELECT job_id FROM files WHERE job_id IS NOT NULL AND status = ?",
                    (status.value,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT job_id FROM files WHERE job_id IS NOT NULL").fetchall()

            return [row["job_id"] for row in rows]

    def update_status(
        self,
        local_path: Path,
        status: FileStatus,
        error: str | None = None,
    ) -> None:
        """Update the status of a file.

        Args:
            local_path: Path to the file
            status: New status
            error: Error message if status is FAILED
        """
        with self._connect() as conn:
            conn.execute(
                "UPDATE files SET status = ?, error = ? WHERE local_path = ?",
                (status.value, error, str(local_path)),
            )

    def update_job(
        self,
        local_path: Path,
        job_id: int,
        file_id: str,
        broker_url: str,
    ) -> None:
        """Update the job information for a file.

        Args:
            local_path: Path to the file
            job_id: PGQueuer integer job ID
            file_id: UUID string for file downloads
            broker_url: Broker URL used
        """
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE files
                SET job_id = ?, file_id = ?, broker_url = ?, status = ?, submitted_at = ?
                WHERE local_path = ?
                """,
                (
                    job_id,
                    file_id,
                    broker_url,
                    FileStatus.PROCESSING.value,
                    datetime.now(UTC).isoformat(),
                    str(local_path),
                ),
            )

    def update_audio(
        self,
        local_path: Path,
        audio_path: Path,
        duration: float,
    ) -> None:
        """Update audio extraction info.

        Args:
            local_path: Path to the original file
            audio_path: Path to extracted audio
            duration: Audio duration in seconds
        """
        with self._connect() as conn:
            conn.execute(
                "UPDATE files SET audio_path = ?, audio_duration = ? WHERE local_path = ?",
                (str(audio_path), duration, str(local_path)),
            )

    def mark_completed(
        self,
        local_path: Path,
        output_dir: Path,
    ) -> None:
        """Mark a file as completed.

        Args:
            local_path: Path to the file
            output_dir: Directory where results were saved
        """
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE files
                SET status = ?, completed_at = ?, result_downloaded = 1, output_dir = ?
                WHERE local_path = ?
                """,
                (
                    FileStatus.COMPLETED.value,
                    datetime.now(UTC).isoformat(),
                    str(output_dir),
                    str(local_path),
                ),
            )

    def mark_failed(self, local_path: Path, error: str) -> None:
        """Mark a file as failed.

        Args:
            local_path: Path to the file
            error: Error message
        """
        self.update_status(local_path, FileStatus.FAILED, error)

    def get_stats(self) -> dict[str, int]:
        """Get statistics about file statuses.

        Returns:
            Dict mapping status to count
        """
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) as count FROM files GROUP BY status"
            ).fetchall()

            return {row["status"]: row["count"] for row in rows}

    def count_by_status(self, status: FileStatus) -> int:
        """Count files with a given status.

        Args:
            status: Status to count

        Returns:
            Number of files with that status
        """
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) as count FROM files WHERE status = ?",
                (status.value,),
            ).fetchone()

            return row["count"] if row else 0
