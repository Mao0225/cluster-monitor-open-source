import json
from datetime import datetime

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Camera, Device, Snapshot, Tunnel
from app.services.heartbeat_service import get_or_create_status
from app.services.snapshot_service import save_upload


router = APIRouter(prefix="/api/agent", tags=["agent"])


class HeartbeatPayload(BaseModel):
    device_id: int
    lan_ip: str | None = None
    wan_ip: str | None = None
    cpu_temp: float | None = None
    cpu_usage: float | None = None
    memory_total: int | None = None
    memory_used: int | None = None
    disk_total: int | None = None
    disk_used: int | None = None
    uptime_seconds: int | None = None
    load_avg: str | None = None
    agent_version: str | None = None
    cluster: dict | None = None


class TunnelItem(BaseModel):
    type: str
    name: str
    local_port: int | None = None
    remote_host: str | None = None
    remote_port: int | None = None
    public_url: str | None = None
    status: str | None = None


class TunnelReportPayload(BaseModel):
    device_id: int
    tunnels: list[TunnelItem]


class CameraSyncItem(BaseModel):
    name: str
    camera_uuid: str
    rtsp_url: str | None = None
    hls_url: str | None = None
    stream_forward_url: str | None = None
    is_enabled: bool = True
    remark: str | None = None


class CameraSyncPayload(BaseModel):
    device_id: int
    cameras: list[CameraSyncItem]


class SnapshotPayload(BaseModel):
    device_id: int
    camera_id: int | None = None
    camera_uuid: str | None = None
    image_path: str | None = None
    captured_at: datetime | None = None
    detect_info: str | None = None
    temperature: float | None = None
    humidity: float | None = None
    info: str | None = None


@router.post("/heartbeat")
def report_heartbeat(payload: HeartbeatPayload, db: Session = Depends(get_db)):
    device = db.query(Device).filter(Device.id == payload.device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="device not found")

    status = get_or_create_status(db, device)
    status.last_heartbeat_at = datetime.utcnow()
    status.is_online = True
    status.lan_ip = payload.lan_ip
    status.wan_ip = payload.wan_ip
    status.cpu_temp = payload.cpu_temp
    status.cpu_usage = payload.cpu_usage
    status.memory_total = payload.memory_total
    status.memory_used = payload.memory_used
    status.disk_total = payload.disk_total
    status.disk_used = payload.disk_used
    status.uptime_seconds = payload.uptime_seconds
    status.load_avg = payload.load_avg
    status.agent_version = payload.agent_version
    apply_cluster_status(status, payload.cluster)
    status.updated_at = datetime.utcnow()
    db.commit()
    return {"ok": True, "device_id": device.id}


def apply_cluster_status(status, cluster: dict | None) -> None:
    if not cluster:
        status.cluster_enabled = False
        status.cluster_site_id = None
        status.cluster_leader_device_id = None
        status.cluster_role = None
        status.cluster_score = None
        status.cluster_assigned_camera_uuids = None
        status.cluster_online_device_ids = None
        return

    status.cluster_enabled = bool(cluster.get("enabled"))
    status.cluster_site_id = clean_optional_text(cluster.get("site_id"))
    status.cluster_leader_device_id = clean_optional_int(cluster.get("leader_device_id"))
    status.cluster_role = clean_optional_text(cluster.get("role"))
    status.cluster_score = clean_optional_float(cluster.get("score"))
    status.cluster_assigned_camera_uuids = json.dumps(
        clean_string_list(cluster.get("assigned_camera_uuids")),
        ensure_ascii=False,
    )
    status.cluster_online_device_ids = json.dumps(
        clean_int_list(cluster.get("online_device_ids")),
        ensure_ascii=False,
    )


def clean_optional_text(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def clean_optional_int(value) -> int | None:
    try:
        if value is None or value == "":
            return None
        return int(value)
    except (TypeError, ValueError):
        return None


def clean_optional_float(value) -> float | None:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def clean_string_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def clean_int_list(value) -> list[int]:
    if not isinstance(value, list):
        return []
    result: list[int] = []
    for item in value:
        cleaned = clean_optional_int(item)
        if cleaned is not None:
            result.append(cleaned)
    return result


@router.post("/tunnels")
def report_tunnels(payload: TunnelReportPayload, db: Session = Depends(get_db)):
    device = db.query(Device).filter(Device.id == payload.device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="device not found")

    db.query(Tunnel).filter(Tunnel.device_id == device.id).delete()
    for item in payload.tunnels:
        db.add(
            Tunnel(
                device_id=device.id,
                type=item.type,
                name=item.name,
                local_port=item.local_port,
                remote_host=item.remote_host,
                remote_port=item.remote_port,
                public_url=item.public_url,
                status=item.status,
                last_checked_at=datetime.utcnow(),
            )
        )
    db.commit()
    return {"ok": True, "count": len(payload.tunnels)}


@router.post("/cameras/sync")
def sync_cameras(payload: CameraSyncPayload, db: Session = Depends(get_db)):
    device = db.query(Device).filter(Device.id == payload.device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="device not found")

    created = 0
    updated = 0

    for item in payload.cameras:
        name = item.name.strip()
        camera_uuid = item.camera_uuid.strip()
        if not name or not camera_uuid:
            raise HTTPException(status_code=400, detail="camera name and camera_uuid are required")

        rtsp_url = item.rtsp_url.strip() if item.rtsp_url and item.rtsp_url.strip() else None
        hls_url = item.hls_url.strip() if item.hls_url and item.hls_url.strip() else None
        stream_forward_url = (
            item.stream_forward_url.strip()
            if item.stream_forward_url and item.stream_forward_url.strip()
            else None
        )
        remark = item.remark.strip() if item.remark and item.remark.strip() else None

        camera = db.query(Camera).filter(Camera.camera_uuid == camera_uuid).first()
        if camera:
            updated += 1
        else:
            camera = Camera(device_id=device.id, name=name, camera_uuid=camera_uuid)
            db.add(camera)
            created += 1

        camera.device_id = device.id
        camera.name = name
        camera.rtsp_url = rtsp_url
        camera.hls_url = hls_url
        camera.stream_forward_url = stream_forward_url
        camera.is_enabled = item.is_enabled
        camera.remark = remark

    db.commit()
    return {"ok": True, "count": len(payload.cameras), "created": created, "updated": updated}


@router.post("/upload-snapshot-image")
def upload_snapshot_image(file: UploadFile = File(...)):
    stored_path = save_upload(file)
    return {"ok": True, "image_path": f"/{stored_path}"}


@router.post("/snapshots")
def create_snapshot(payload: SnapshotPayload, db: Session = Depends(get_db)):
    device = db.query(Device).filter(Device.id == payload.device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="device not found")

    camera_id = payload.camera_id
    if not camera_id and payload.camera_uuid:
        camera = db.query(Camera).filter(Camera.camera_uuid == payload.camera_uuid).first()
        if camera:
            camera_id = camera.id
            camera.last_frame_at = payload.captured_at or datetime.utcnow()

    snapshot = Snapshot(
        device_id=device.id,
        camera_id=camera_id,
        image_path=payload.image_path,
        captured_at=payload.captured_at or datetime.utcnow(),
        detect_info=payload.detect_info,
        temperature=payload.temperature,
        humidity=payload.humidity,
        info=payload.info,
    )
    db.add(snapshot)
    db.commit()
    db.refresh(snapshot)
    return {"ok": True, "snapshot_id": snapshot.id}
