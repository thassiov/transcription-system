"""API route handlers."""

from broker.routes.files import router as files_router
from broker.routes.health import router as health_router
from broker.routes.jobs import router as jobs_router
from broker.routes.progress import router as progress_router
from broker.routes.upload import router as upload_router

__all__ = [
    "files_router",
    "health_router",
    "jobs_router",
    "progress_router",
    "upload_router",
]
