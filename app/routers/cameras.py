from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Camera, Device


router = APIRouter(prefix="/api/cameras", tags=["cameras"])


class CameraCreate(BaseModel):
    device_id: int
    name: str = Field(..., max_length=100)
    camera_uuid: str | None = Field(default=None, max_length=100)
    rtsp_url: str | None = None
    hls_url: str | None = None
    stream_forward_url: str | None = None
    is_enabled: bool = True
    remark: str | None = None


class CameraUpdate(BaseModel):
    device_id: int | None = None
    name: str | None = Field(default=None, max_length=100)
    camera_uuid: str | None = Field(default=None, max_length=100)
    rtsp_url: str | None = None
    hls_url: str | None = None
    stream_forward_url: str | None = None
    is_enabled: bool | None = None
    remark: str | None = None


@router.get("")
def list_cameras(db: Session = Depends(get_db)):
    return db.query(Camera).order_by(Camera.id.desc()).all()


@router.post("")
def create_camera(payload: CameraCreate, db: Session = Depends(get_db)):
    device = db.query(Device).filter(Device.id == payload.device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="device not found")

    data = payload.model_dump()
    data["name"] = data["name"].strip()
    data["camera_uuid"] = data["camera_uuid"].strip() if data["camera_uuid"] and data["camera_uuid"].strip() else None
    for key in ("rtsp_url", "hls_url", "stream_forward_url", "remark"):
        value = data.get(key)
        data[key] = value.strip() if isinstance(value, str) and value.strip() else None

    if data["camera_uuid"]:
        existing = db.query(Camera).filter(Camera.camera_uuid == data["camera_uuid"]).first()
        if existing:
            raise HTTPException(status_code=400, detail="camera_uuid already exists")

    camera = Camera(**data)
    db.add(camera)
    db.commit()
    db.refresh(camera)
    return camera


@router.get("/{camera_id}")
def get_camera(camera_id: int, db: Session = Depends(get_db)):
    camera = db.query(Camera).filter(Camera.id == camera_id).first()
    if not camera:
        raise HTTPException(status_code=404, detail="camera not found")
    return camera


@router.put("/{camera_id}")
def update_camera(camera_id: int, payload: CameraUpdate, db: Session = Depends(get_db)):
    camera = db.query(Camera).filter(Camera.id == camera_id).first()
    if not camera:
        raise HTTPException(status_code=404, detail="camera not found")

    updates = payload.model_dump(exclude_unset=True)
    if "device_id" in updates:
        device = db.query(Device).filter(Device.id == updates["device_id"]).first()
        if not device:
            raise HTTPException(status_code=404, detail="device not found")
    if "name" in updates and updates["name"] is not None:
        updates["name"] = updates["name"].strip()
    if "camera_uuid" in updates:
        uuid_value = updates["camera_uuid"]
        updates["camera_uuid"] = uuid_value.strip() if uuid_value and uuid_value.strip() else None
        if updates["camera_uuid"]:
            existing = db.query(Camera).filter(Camera.camera_uuid == updates["camera_uuid"], Camera.id != camera_id).first()
            if existing:
                raise HTTPException(status_code=400, detail="camera_uuid already exists")
    for key in ("rtsp_url", "hls_url", "stream_forward_url", "remark"):
        if key in updates and isinstance(updates[key], str):
            updates[key] = updates[key].strip() or None

    for key, value in updates.items():
        setattr(camera, key, value)
    camera.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(camera)
    return camera


@router.delete("/{camera_id}")
def delete_camera(camera_id: int, db: Session = Depends(get_db)):
    camera = db.query(Camera).filter(Camera.id == camera_id).first()
    if not camera:
        raise HTTPException(status_code=404, detail="camera not found")

    db.delete(camera)
    db.commit()
    return {"ok": True, "camera_id": camera_id}
