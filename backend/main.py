import asyncio
import os
import logging
from contextlib import asynccontextmanager
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse

# Load environment variables from .env, then .env.local (matching the Vite
# frontend's own cascade, where a .local file wins) for SSO-related secrets.
load_dotenv()
load_dotenv(".env.local", override=True)

from backend.database.connection import init_db_pool, close_db_pool, get_pool
from backend.services.database import initialize_tables
from backend.api.routes.leads import router as leads_router
from backend.api.routes.auth import router as auth_router
from backend.matchmaker.db import initialize_matchmaker_tables
from backend.matchmaker.jobs import resume_unfinished
from backend.matchmaker.potential import fail_interrupted as fail_interrupted_potential_searches
from backend.matchmaker.potential_routes import router as potential_leads_router
from backend.matchmaker.routes import router as matchmaker_router

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: Initialize DB Pool and tables
    dsn = os.getenv("DATABASE_URL", "postgres://postgres:root@localhost:5432/Lead_DB")
    logger.info("Initializing PostgreSQL pool...")
    # An unreachable database must not stop the whole app from starting: the
    # SPA, SSO sign-in and /health still work, and /health reports the
    # database as down. A background task keeps retrying, so the app recovers
    # by itself once the database is reachable (firewall rule added, server
    # woken up) instead of staying "degraded" until someone restarts it.
    async def connect_and_prepare() -> bool:
        try:
            await init_db_pool(dsn=dsn)
        except Exception as err:
            # The error type only: a connection error message can echo the host.
            logger.error(f"Could not connect to PostgreSQL ({type(err).__name__}). Check DATABASE_URL and the database firewall.")
            return False

        logger.info("Initializing database schemas...")
        try:
            await initialize_tables()
            logger.info("Database schemas initialized successfully.")
        except Exception as err:
            logger.error(f"Error initializing database schemas: {err}")

        # Lead Matchmaker module: its own schema, then pick up analyses a
        # restart interrupted. A failure here must not stop Lead Gen itself.
        try:
            await initialize_matchmaker_tables()
            await fail_interrupted_potential_searches()
            await resume_unfinished()
        except Exception as err:
            logger.error(f"Error initializing Lead Matchmaker tables: {type(err).__name__}: {err}")
        return True

    async def keep_trying() -> None:
        delay = 10
        while not await connect_and_prepare():
            await asyncio.sleep(delay)
            delay = min(delay * 2, 120)
        logger.info("PostgreSQL is connected.")

    retry_task = None
    if not await connect_and_prepare():
        retry_task = asyncio.create_task(keep_trying())

    yield

    if retry_task is not None:
        retry_task.cancel()

    # Shutdown: Close DB Pool
    logger.info("Closing PostgreSQL pool...")
    await close_db_pool()
    logger.info("PostgreSQL pool closed.")

app = FastAPI(
    title="LeadGen AI - FastAPI Backend",
    version="2.4",
    lifespan=lifespan
)

# CORS configuration
# The Staff Portal's origin (PORTAL_URL) is added so its "Sign out of all
# apps" button can call our /api/auth/logout cross-origin with credentials.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://leadgenerationagent.vercel.app",
        "https://lead-generation-agent-two.vercel.app",
        "http://localhost:5173",
        os.getenv("PORTAL_URL", "http://localhost:3000"),
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include B2B scanner routing APIs
app.include_router(leads_router)
app.include_router(auth_router)
app.include_router(matchmaker_router)
app.include_router(potential_leads_router)

# Healthcheck
@app.get("/health")
async def health():
    try:
        await get_pool()
        database = "ok"
    except RuntimeError:
        database = "unavailable"
    body = {"status": "ok" if database == "ok" else "degraded", "service": "LeadGen AI Backend", "database": database}
    return JSONResponse(status_code=200 if database == "ok" else 503, content=body)

# Production client bundle serving logic (Vite dist)
# Check if static dist files exist, and mount them if so
dist_path = os.path.join(os.getcwd(), "dist")
if os.path.exists(dist_path):
    logger.info(f"Vite static distribution path found at: {dist_path}. Mounting static files.")
    
    # Standard static files mount (CSS, JS, images, etc.)
    # Mount at /assets, /static, etc., but serve index.html via catch_all for React Router compatibility
    app.mount("/assets", StaticFiles(directory=os.path.join(dist_path, "assets")), name="assets")
    
    # Serving single page application index fallback on root or any frontend route
    @app.get("/{catchall:path}")
    async def catch_all(catchall: str):
        # Ignore API routes to let them fall back to 404 naturally
        if catchall.startswith("api/") or catchall == "api" or catchall == "health":
            raise HTTPException(status_code=404, detail="Not Found")
            
        index_file = os.path.join(dist_path, "index.html")
        if os.path.exists(index_file):
            return FileResponse(index_file)
        raise HTTPException(status_code=404, detail="Index file not found")
else:
    logger.info("Vite distribution path not found. Running in API-only dev server mode.")
