from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Device, Tunnel


router = APIRouter(prefix="/api/tunnels", tags=["tunnels"])


class TunnelCreate(BaseModel):
    device_id: int
    type: str = Field(..., max_length=50)
    name: str = Field(..., max_length=100)
    local_port: int | None = None
    remote_host: str | None = None
    remote_port: int | None = None
    public_url: str | None = None
    status: str | None = None


class TunnelUpdate(BaseModel):
    type: str | None = Field(default=None, max_length=50)
    name: str | None = Field(default=None, max_length=100)
    local_port: int | None = None
    remote_host: str | None = None
    remote_port: int | None = None
    public_url: str | None = None
    status: str | None = None


@router.get("")
def list_tunnels(db: Session = Depends(get_db), device_id: int | None = None):
    query = db.query(Tunnel).order_by(Tunnel.id.desc())
    if device_id is not None:
        query = query.filter(Tunnel.device_id == device_id)
    return query.all()


@router.post("")
def create_tunnel(payload: TunnelCreate, db: Session = Depends(get_db)):
    device = db.query(Device).filter(Device.id == payload.device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="device not found")

    tunnel = Tunnel(**payload.model_dump())
    db.add(tunnel)
    db.commit()
    db.refresh(tunnel)
    return tunnel


@router.get("/{tunnel_id}")
def get_tunnel(tunnel_id: int, db: Session = Depends(get_db)):
    tunnel = db.query(Tunnel).filter(Tunnel.id == tunnel_id).first()
    if not tunnel:
        raise HTTPException(status_code=404, detail="tunnel not found")
    return tunnel


@router.put("/{tunnel_id}")
def update_tunnel(tunnel_id: int, payload: TunnelUpdate, db: Session = Depends(get_db)):
    tunnel = db.query(Tunnel).filter(Tunnel.id == tunnel_id).first()
    if not tunnel:
        raise HTTPException(status_code=404, detail="tunnel not found")

    for key, value in payload.model_dump(exclude_unset=True).items():
        setattr(tunnel, key, value)
    db.commit()
    db.refresh(tunnel)
    return tunnel


@router.delete("/{tunnel_id}")
def delete_tunnel(tunnel_id: int, db: Session = Depends(get_db)):
    tunnel = db.query(Tunnel).filter(Tunnel.id == tunnel_id).first()
    if not tunnel:
        raise HTTPException(status_code=404, detail="tunnel not found")

    db.delete(tunnel)
    db.commit()
    return {"ok": True, "tunnel_id": tunnel_id}
