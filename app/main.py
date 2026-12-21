from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from app.database import database
from app.routers import health, youtube, analyze

@asynccontextmanager
async def lifespan(app: FastAPI):
    await database.initialize()
    yield

app = FastAPI(title="YouTube AI Comment Analyzer", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(health.router)
app.include_router(youtube.router)
app.include_router(analyze.router)

static_path = Path(__file__).resolve().parent.parent / "static"
if static_path.is_dir():
    app.mount("/static", StaticFiles(directory=static_path), name="static")

    @app.get("/", include_in_schema=False)
    async def index():
        return FileResponse(static_path / "index.html")

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon():
        return RedirectResponse("/static/favicon.svg", status_code=307)


@app.get("/health", include_in_schema=False)
async def health_check():
    return {"status": "ok"}

