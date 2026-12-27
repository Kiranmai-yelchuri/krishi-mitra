from contextlib import asynccontextmanager
import os
import secrets

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from prometheus_fastapi_instrumentator import Instrumentator

from app.config import settings
from app.database.mongodb import close_mongo_connection, connect_to_mongo
from app.routers import auth, chat, history, report, schemes, transcribe, tts, upload, weather


@asynccontextmanager
async def lifespan(app: FastAPI):
    await connect_to_mongo()
    yield
    await close_mongo_connection()


app = FastAPI(
    title=settings.APP_NAME,
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:8000"],
    allow_origin_regex=r"https://.*\.vercel\.app",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(upload.router)
app.include_router(chat.router)
app.include_router(transcribe.router)
app.include_router(tts.router)
app.include_router(report.router)
app.include_router(weather.router)
app.include_router(history.router)
app.include_router(schemes.router)

Instrumentator().instrument(app).expose(app)


@app.middleware("http")
async def protect_metrics(request: Request, call_next):
    if request.url.path == "/metrics":
        metrics_token = os.getenv("METRICS_TOKEN", "").strip()
        if metrics_token:
            auth_header = request.headers.get("authorization", "")
            expected = f"Bearer {metrics_token}"
            if not secrets.compare_digest(auth_header, expected):
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Unauthorized"},
                )
    return await call_next(request)


@app.get("/health", tags=["Health"])
async def health_check():
    return {
        "status": "ok",
        "service": settings.APP_NAME,
        "env": settings.APP_ENV,
    }
