"""FastAPI Main Application Entry Point.

CORS Community Mapping Tool - National AI Hackathon on CORS.
Provides RESTful APIs for infrastructure mapping, positioning provenance,
and verification workflows.
"""

from fastapi import FastAPI, status
from fastapi.middleware.cors import CORSMiddleware
from app.config import get_settings
from app.routes import api_router, health_router
from app.schemas import RootResponse

settings = get_settings()

app = FastAPI(
    title=settings.PROJECT_NAME,
    description=settings.PROJECT_DESCRIPTION,
    version=settings.VERSION,
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
)

# Enable CORS for frontend clients (e.g. React/Vite on localhost:5173 or 3000)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Register route modules: Phase 1 service health and Phase 2 API router
app.include_router(health_router)
app.include_router(api_router)


@app.get(
    "/",
    response_model=RootResponse,
    status_code=status.HTTP_200_OK,
    tags=["Root"],
    summary="API Discovery and Root Information",
    description="Welcome endpoint providing API status and direct links to documentation.",
)
def root_endpoint() -> RootResponse:
    """Root endpoint returning service identity and documentation links."""
    return RootResponse(
        message="Welcome to the CORS Community Mapping API",
        service=settings.PROJECT_NAME,
        version=settings.VERSION,
        docs_url="/docs",
        openapi_url="/openapi.json",
        health_url="/health",
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="127.0.0.1", port=8000, reload=True)
