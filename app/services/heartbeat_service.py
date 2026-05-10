from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app.config import HEARTBEAT_TIMEOUT_SECONDS
from app.models import Device, DeviceStatus


def recalculate_online_status(db: Session) -> None:
    cutoff = datetime.utcnow() - timedelta(seconds=HEARTBEAT_TIMEOUT_SECONDS)
    statuses = db.query(DeviceStatus).all()
    for status in statuses:
        status.is_online = bool(status.last_heartbeat_at and status.last_heartbeat_at >= cutoff)
    db.commit()


def get_or_create_status(db: Session, device: Device) -> DeviceStatus:
    if device.status:
        return device.status

    status = DeviceStatus(device=device)
    db.add(status)
    db.flush()
    return status
