from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.config import APP_DIR, UPLOAD_DIR
from app.db import Base, engine
from app.routers import agent, cameras, devices, pages, snapshots, tunnels
from app.services.schema_service import ensure_schema_compatibility


def create_app() -> FastAPI:
    app = FastAPI(title="Cluster-monitor")

    Base.metadata.create_all(bind=engine)
    ensure_schema_compatibility(engine)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

    app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")
    app.mount("/uploads", StaticFiles(directory=str(UPLOAD_DIR)), name="uploads")

    app.include_router(pages.router)
    app.include_router(devices.router)
    app.include_router(cameras.router)
    app.include_router(agent.router)
    app.include_router(snapshots.router)
    app.include_router(tunnels.router)
    return app


app = create_app()
