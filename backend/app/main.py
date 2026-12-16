import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .api.routes import router as api_router
from .config import get_settings
from .database import SessionLocal, init_db
from .services.followup_engine import run_autonomous_followup_cycle

STATIC_DIR = Path(__file__).resolve().parent / "static"


async def _background_followup_loop():
    """Periodic autonomous follow-up scheduler (runs every 5 minutes when enabled)."""
    while True:
        await asyncio.sleep(300)
        try:
            db = SessionLocal()
            try:
                run_autonomous_followup_cycle(db, execute_immediately=False)
            finally:
                db.close()
        except Exception:
            pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    settings = get_settings()
    task = None
    if settings.auto_scheduler_enabled:
        task = asyncio.create_task(_background_followup_loop())
    yield
    if task:
        task.cancel()


settings = get_settings()
app = FastAPI(
    title="CredResolve End-to-End AI Sales Agent",
    description="Autonomous B2B AI Sales Agent, RAG Knowledge Engine, Follow-Up Orchestrator, Automated BI Reporting, and Evaluation Suite for CredResolve.",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list + ["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_router)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
@app.get("/console")
def serve_spa():
    index_file = STATIC_DIR / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file))
    return {"message": "CredResolve AI Sales Agent API is running. Visit /docs for OpenAPI UI."}
