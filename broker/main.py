"""Echo Broker - FastAPI application entry point."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from broker import __version__
from broker.config import get_settings
from broker.database import close_pool, init_pool
from broker.log import configure_logging, get_logger
from broker.routes import (
    files_router,
    health_router,
    jobs_router,
    progress_router,
    upload_router,
)
from broker.services.progress_listener import start_progress_listener, stop_progress_listener

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:  # noqa: ARG001
    """Application lifespan manager.

    Handles startup and shutdown events.
    """
    # Startup
    configure_logging()
    settings = get_settings()

    logger.info(
        "Starting Echo Broker",
        version=__version__,
        host=settings.host,
        port=settings.port,
    )

    # Initialize database pool
    await init_pool()

    # Start progress listener (LISTEN for worker notifications)
    await start_progress_listener()

    yield

    # Shutdown
    logger.info("Shutting down Echo Broker")
    await stop_progress_listener()
    await close_pool()


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    get_settings()

    app = FastAPI(
        title="Echo Broker",
        description="Transcription system API - upload files, manage jobs, get results",
        version=__version__,
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url="/redoc",
    )

    # CORS middleware
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],  # Adjust for production
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Register routers
    app.include_router(upload_router)
    app.include_router(jobs_router)
    app.include_router(files_router)
    app.include_router(progress_router)
    app.include_router(health_router)

    # Global exception handler
    @app.exception_handler(Exception)
    async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled exception", path=request.url.path, error=str(exc))
        return JSONResponse(
            status_code=500,
            content={"error": "Internal server error", "detail": str(exc)},
        )

    return app


# Application instance
app = create_app()


def main() -> None:
    """Run the server with uvicorn."""
    import uvicorn

    settings = get_settings()

    uvicorn.run(
        "broker.main:app",
        host=settings.host,
        port=settings.port,
        reload=settings.debug,
        log_level=settings.log_level.lower(),
    )


if __name__ == "__main__":
    main()
