from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Device


router = APIRouter(prefix="/api/devices", tags=["devices"])


class DeviceCreate(BaseModel):
    name: str = Field(..., max_length=100)
    serial_no: str = Field(..., max_length=100)
    username: str | None = None
    password_enc: str | None = None
    location: str | None = None
    remark: str | None = None
    is_enabled: bool = True


class DeviceUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=100)
    serial_no: str | None = Field(default=None, max_length=100)
    username: str | None = None
    password_enc: str | None = None
    location: str | None = None
    remark: str | None = None
    is_enabled: bool | None = None


@router.get("")
def list_devices(db: Session = Depends(get_db)):
    return db.query(Device).order_by(Device.id.desc()).all()


@router.post("")
def create_device(payload: DeviceCreate, db: Session = Depends(get_db)):
    cleaned_payload = payload.model_dump()
    cleaned_payload["serial_no"] = cleaned_payload["serial_no"].strip()
    cleaned_payload["name"] = cleaned_payload["name"].strip()
    for key in ("username", "password_enc", "location", "remark"):
        value = cleaned_payload.get(key)
        cleaned_payload[key] = value.strip() if isinstance(value, str) and value.strip() else None

    existing = db.query(Device).filter(Device.serial_no == cleaned_payload["serial_no"]).first()
    if existing:
        raise HTTPException(status_code=400, detail="serial_no already exists")

    device = Device(**cleaned_payload)
    db.add(device)
    db.commit()
    db.refresh(device)
    return device


@router.get("/{device_id}")
def get_device(device_id: int, db: Session = Depends(get_db)):
    device = db.query(Device).filter(Device.id == device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="device not found")
    return device


@router.put("/{device_id}")
def update_device(device_id: int, payload: DeviceUpdate, db: Session = Depends(get_db)):
    device = db.query(Device).filter(Device.id == device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="device not found")

    updates = payload.model_dump(exclude_unset=True)
    if "serial_no" in updates and updates["serial_no"] is not None:
        updates["serial_no"] = updates["serial_no"].strip()
        existing = db.query(Device).filter(Device.serial_no == updates["serial_no"], Device.id != device_id).first()
        if existing:
            raise HTTPException(status_code=400, detail="serial_no already exists")
    if "name" in updates and updates["name"] is not None:
        updates["name"] = updates["name"].strip()
    for key in ("username", "password_enc", "location", "remark"):
        if key in updates and isinstance(updates[key], str):
            updates[key] = updates[key].strip() or None

    for key, value in updates.items():
        setattr(device, key, value)
    device.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(device)
    return device


@router.delete("/{device_id}")
def delete_device(device_id: int, db: Session = Depends(get_db)):
    device = db.query(Device).filter(Device.id == device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="device not found")

    db.delete(device)
    db.commit()
    return {"ok": True, "device_id": device_id}
