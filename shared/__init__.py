"""Shared modules for the transcription system.

Submodules:
- shared.audio: Audio format detection and conversion utilities
- shared.db: Database connection and session management (requires sqlalchemy)
- shared.jobs: Job queue operations (requires sqlalchemy)
- shared.models: SQLAlchemy models (requires sqlalchemy)

Note: Import submodules directly to avoid loading unnecessary dependencies.
Example: `from shared.audio import check_target_format`
"""

# Don't import heavy dependencies at module level.
# Users should import specific submodules directly:
#   from shared.audio import check_target_format
#   from shared.db import get_session
#   from shared.jobs import create_job
