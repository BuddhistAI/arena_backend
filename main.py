from fastapi import FastAPI
from fastapi.security import HTTPBearer
from fastapi.openapi.utils import get_openapi
from fastapi.responses import RedirectResponse, JSONResponse, PlainTextResponse
from fastapi import Request

from database import create_table
from submission_cache import start_cache_cleanup
from submission_worker import start_submission_workers
from sync_worker import start_sync_worker
from battle_worker import start_battle_workers
import uvicorn

from dotenv import load_dotenv
import os
from urllib.parse import urlsplit
from fastapi.middleware.cors import CORSMiddleware

# Load environment variables BEFORE importing routers
load_dotenv()

# Import routers AFTER loading environment variables
from routers import (
    user, 
    challenge, 
    submission, 
    result, 
    category, 
    model, 
    file_upload, 
    tools, 
    scorer,
    leaderboard,
    arena_challenges,
)
from routers import arena_models
from routers import arena_model_pool
from routers import arena_evaluators
from routers import arena_questions
from routers import battles
from routers import battle_oversight
from routers import arena_leaderboard
from routers import platform
from ports.model_gateway import NOT_CONFIGURED, ModelGatewayNotConfigured
from service.arena_challenges import ArenaChallengeNotFound

# Auth0 configuration
AUTH0_DOMAIN = os.getenv("AUTH0_DOMAIN")
AUTH0_CLIENT_ID = os.getenv("AUTH0_CLIENT_ID")
AUTH0_AUDIENCE = os.getenv("AUTH0_AUDIENCE")




# HTTP Bearer scheme for API endpoints
security = HTTPBearer()

app = FastAPI(
    title="BuddhistAI API",
    description="API for BuddhistAI evaluation challenges with Auth0 JWT authentication",
    version="1.0.0",
    docs_url="/docs",  # Enable default docs
    redoc_url="/redoc",  # Enable default redoc
    openapi_url="/openapi.json"
)




@app.on_event("startup")
async def startup_event():
    """Initialize submission processing system when FastAPI starts"""
    if os.getenv("AUTO_CREATE_SCHEMA", "true").lower() == "true":
        create_table()
    from service.platform_bootstrap import run_configured_study_import
    run_configured_study_import()
    if os.getenv("ENABLE_BACKGROUND_WORKERS", "true").lower() != "true":
        return
    start_cache_cleanup()  # Start cache cleanup task
    start_submission_workers()  # Start worker threads
    start_sync_worker()  # Publish pending Challenges to their repos
    start_battle_workers()  # Sweep stuck Battles; generate started ones (needs an inference provider's key)
    from service.platform_ai import start_ai_voting_worker
    start_ai_voting_worker()
    from service.predictions import start as start_predictions
    start_predictions()
    

def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    
    openapi_schema = get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=app.routes,
        openapi_version="3.0.3"
    )
    
    # Ensure openapi version is set
    openapi_schema["openapi"] = "3.0.3"
    
    # Initialize components if not present
    if "components" not in openapi_schema:
        openapi_schema["components"] = {}
    if "securitySchemes" not in openapi_schema["components"]:
        openapi_schema["components"]["securitySchemes"] = {}
    
    # Replace HTTPBearer scheme with Auth0Bearer for better naming
    if "HTTPBearer" in openapi_schema["components"]["securitySchemes"]:
        openapi_schema["components"]["securitySchemes"]["Auth0Bearer"] = openapi_schema["components"]["securitySchemes"]["HTTPBearer"]
        del openapi_schema["components"]["securitySchemes"]["HTTPBearer"]
        
        # Update the description
        openapi_schema["components"]["securitySchemes"]["Auth0Bearer"]["description"] = "Auth0 JWT Token - Use your Auth0 access token"
        openapi_schema["components"]["securitySchemes"]["Auth0Bearer"]["bearerFormat"] = "JWT"
        
        # Update security references in paths to use Auth0Bearer instead of HTTPBearer
        if "paths" in openapi_schema:
            for path, path_item in openapi_schema["paths"].items():
                for method, operation in path_item.items():
                    if isinstance(operation, dict) and "security" in operation:
                        for security_req in operation["security"]:
                            if "HTTPBearer" in security_req:
                                security_req["Auth0Bearer"] = security_req.pop("HTTPBearer")
    
    app.openapi_schema = openapi_schema
    return app.openapi_schema

app.openapi = custom_openapi


def cors_configuration(environ=None):
    """Extend an existing deployment allow-list without replacing its values."""
    environ = os.environ if environ is None else environ
    original = environ.get("ALLOWED_ORIGINS",
        "http://localhost:3000,http://localhost:5173,http://127.0.0.1:3000,http://127.0.0.1:5173")
    extra = [value.strip() for value in environ.get("ADDITIONAL_ALLOWED_ORIGINS", "").split(",") if value.strip()]
    for origin in extra:
        try:
            parsed = urlsplit(origin)
            if ("*" in origin or parsed.scheme not in ("http", "https") or not parsed.hostname
                    or parsed.path or parsed.query or parsed.fragment or parsed.username or parsed.password):
                raise ValueError()
            parsed.port  # Validate an optional port without changing the origin.
        except ValueError:
            raise ValueError("ADDITIONAL_ALLOWED_ORIGINS must contain exact HTTP(S) origins without paths, credentials or wildcards.") from None
    origins = list(dict.fromkeys([value.strip() for value in original.split(",") if value.strip()] + extra))
    return dict(allow_origins=origins, allow_credentials=True, allow_methods=["*"], allow_headers=["*"])


@app.middleware("http")
async def evidence_response_headers(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path.rstrip("/")
    if path.startswith("/platform/") and (path.endswith(("/evidence", "/dataset", "/runs")) or path.startswith("/platform/runs/")):
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive, nosnippet"
    return response


@app.get("/robots.txt", include_in_schema=False, response_class=PlainTextResponse)
def robots():
    return "User-agent: *\nDisallow: /\n"


app.add_middleware(CORSMiddleware, **cors_configuration())








@app.get("/", include_in_schema=False)
async def root():
    """Redirect to API docs"""
    return RedirectResponse(url="/docs")


app.include_router(user.router)
app.include_router(category.router)
app.include_router(model.router)
app.include_router(challenge.router)
app.include_router(leaderboard.router)
app.include_router(submission.router)
app.include_router(result.router)
app.include_router(tools.router)
app.include_router(file_upload.router) # for testing. you can comment out.


app.include_router(scorer.router)
app.include_router(arena_challenges.router)
app.include_router(arena_models.router)
app.include_router(arena_model_pool.router)
app.include_router(arena_evaluators.router)
app.include_router(arena_questions.router)
app.include_router(battles.router)
app.include_router(battle_oversight.router)
app.include_router(arena_leaderboard.router)
app.include_router(platform.router)


@app.exception_handler(ArenaChallengeNotFound)
async def arena_challenge_not_found(request: Request, exc: ArenaChallengeNotFound):
    """One 404 for every Arena route given an unknown Arena Challenge id."""
    return JSONResponse(status_code=404, content={"detail": "Arena Challenge not found"})


@app.exception_handler(ModelGatewayNotConfigured)
async def model_gateway_not_configured(request: Request, exc: ModelGatewayNotConfigured):
    """Without any inference provider's key the Arena cannot reach models; everything else still works."""
    return JSONResponse(status_code=503, content={"detail": f"The Arena cannot reach models: {NOT_CONFIGURED}."})


def run_server():
    """Native-host entry point; development reload is an explicit CLI choice."""
    port = int(os.getenv("PORT", "8000"))
    if not 1 <= port <= 65535:
        raise ValueError("PORT must be between 1 and 65535.")
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=port,
        reload=False,
        workers=1,
        log_level="info"
    )


if __name__ == "__main__":
    run_server()
