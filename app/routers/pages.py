import json

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session, joinedload

from app.config import APP_DIR
from app.db import get_db
from app.models import Camera, Device, Snapshot, Tunnel
from app.services.heartbeat_service import recalculate_online_status


router = APIRouter()
templates = Jinja2Templates(directory=str(APP_DIR / "templates"))


def see_other(url: str) -> RedirectResponse:
    return RedirectResponse(url=url, status_code=status.HTTP_303_SEE_OTHER)


def clean_text(value: str) -> str:
    return value.strip()


def optional_text(value: str) -> str | None:
    cleaned = value.strip()
    return cleaned or None


def optional_int(field_label: str, value: str) -> int | None:
    cleaned = value.strip()
    if not cleaned:
        return None
    try:
        return int(cleaned)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"{field_label} must be an integer") from exc


def ensure_device_serial_available(db: Session, serial_no: str, exclude_device_id: int | None = None) -> None:
    query = db.query(Device).filter(Device.serial_no == serial_no)
    if exclude_device_id is not None:
        query = query.filter(Device.id != exclude_device_id)
    if query.first():
        raise HTTPException(status_code=400, detail="serial number already exists")


def ensure_camera_uuid_available(db: Session, camera_uuid: str | None, exclude_camera_id: int | None = None) -> None:
    if not camera_uuid:
        return

    query = db.query(Camera).filter(Camera.camera_uuid == camera_uuid)
    if exclude_camera_id is not None:
        query = query.filter(Camera.id != exclude_camera_id)
    if query.first():
        raise HTTPException(status_code=400, detail="task UUID already exists")


@router.get("/")
def index() -> RedirectResponse:
    return RedirectResponse(url="/devices", status_code=status.HTTP_302_FOUND)


@router.get("/devices")
def devices_page(request: Request, db: Session = Depends(get_db)):
    recalculate_online_status(db)
    devices = (
        db.query(Device)
        .options(joinedload(Device.status), joinedload(Device.tunnels), joinedload(Device.cameras))
        .order_by(Device.id.desc())
        .all()
    )
    cluster_groups = build_cluster_groups(devices)
    return templates.TemplateResponse(
        request=request,
        name="devices.html",
        context={
            "devices": devices,
            "cluster_groups": cluster_groups,
            "request": request,
            "page_title": "Edge Nodes",
        },
    )


def build_cluster_groups(devices: list[Device]) -> list[dict]:
    camera_by_uuid = {
        camera.camera_uuid: camera
        for device in devices
        for camera in device.cameras
        if camera.camera_uuid
    }
    grouped: dict[str, dict] = {}

    for device in devices:
        status_obj = device.status
        if not status_obj or not status_obj.cluster_enabled:
            device.cluster_assigned_camera_labels = []
            continue

        group_key = status_obj.wan_ip or status_obj.cluster_site_id or "unknown"
        group = grouped.setdefault(
            group_key,
            {
                "key": group_key,
                "wan_ip": status_obj.wan_ip,
                "site_id": status_obj.cluster_site_id,
                "leader_device_id": None,
                "devices": [],
            },
        )

        assigned_camera_uuids = parse_json_list(status_obj.cluster_assigned_camera_uuids)
        assigned_cameras = [
            {
                "uuid": camera_uuid,
                "name": camera_by_uuid[camera_uuid].name if camera_uuid in camera_by_uuid else camera_uuid,
            }
            for camera_uuid in assigned_camera_uuids
        ]
        device.cluster_assigned_camera_labels = [camera["name"] for camera in assigned_cameras]
        group["devices"].append(
            {
                "device": device,
                "status": status_obj,
                "assigned_cameras": assigned_cameras,
            }
        )

    for group in grouped.values():
        group["leader_device_id"] = choose_group_leader_device_id(group["devices"])

    return sorted(grouped.values(), key=lambda item: str(item["key"]))


def choose_group_leader_device_id(items: list[dict]) -> int | None:
    claims: dict[int, int] = {}
    for item in items:
        leader_id = item["status"].cluster_leader_device_id
        if leader_id is not None:
            claims[leader_id] = claims.get(leader_id, 0) + 1
    if claims:
        return sorted(
            claims,
            key=lambda leader_id: (
                -claims[leader_id],
                -score_for_device(items, leader_id),
                leader_id,
            ),
        )[0]

    if not items:
        return None
    best_item = max(
        items,
        key=lambda item: (
            item["status"].cluster_score if item["status"].cluster_score is not None else -1.0,
            -item["device"].id,
        ),
    )
    return best_item["device"].id


def score_for_device(items: list[dict], device_id: int) -> float:
    for item in items:
        if item["device"].id == device_id:
            return item["status"].cluster_score if item["status"].cluster_score is not None else -1.0
    return -1.0


def parse_json_list(raw: str | None) -> list:
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return value if isinstance(value, list) else []


@router.get("/devices/new")
def device_create_page(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="device_form.html",
        context={"device": None, "request": request, "page_title": "Add Edge Node"},
    )


@router.post("/devices/new")
def device_create_submit(
    name: str = Form(...),
    serial_no: str = Form(...),
    username: str = Form(""),
    password_enc: str = Form(""),
    location: str = Form(""),
    remark: str = Form(""),
    is_enabled: str | None = Form(None),
    db: Session = Depends(get_db),
):
    cleaned_serial = clean_text(serial_no)
    ensure_device_serial_available(db, cleaned_serial)

    device = Device(
        name=clean_text(name),
        serial_no=cleaned_serial,
        username=optional_text(username),
        password_enc=optional_text(password_enc),
        location=optional_text(location),
        remark=optional_text(remark),
        is_enabled=is_enabled == "on",
    )
    db.add(device)
    db.commit()
    db.refresh(device)
    return see_other(f"/devices/{device.id}")


@router.get("/devices/{device_id}")
def device_detail_page(device_id: int, request: Request, db: Session = Depends(get_db)):
    recalculate_online_status(db)
    device = (
        db.query(Device)
        .options(
            joinedload(Device.status),
            joinedload(Device.tunnels),
            joinedload(Device.cameras),
            joinedload(Device.snapshots),
        )
        .filter(Device.id == device_id)
        .first()
    )
    snapshots = (
        db.query(Snapshot)
        .filter(Snapshot.device_id == device_id)
        .order_by(Snapshot.captured_at.desc())
        .limit(10)
        .all()
    )
    return templates.TemplateResponse(
        request=request,
        name="device_detail.html",
        context={
            "device": device,
            "snapshots": snapshots,
            "request": request,
            "page_title": f"Edge Node #{device_id}",
        },
    )


@router.get("/devices/{device_id}/edit")
def device_edit_page(device_id: int, request: Request, db: Session = Depends(get_db)):
    device = db.query(Device).filter(Device.id == device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="device not found")

    return templates.TemplateResponse(
        request=request,
        name="device_form.html",
        context={"device": device, "request": request, "page_title": f"Edit Edge Node #{device_id}"},
    )


@router.post("/devices/{device_id}/edit")
def device_edit_submit(
    device_id: int,
    name: str = Form(...),
    serial_no: str = Form(...),
    username: str = Form(""),
    password_enc: str = Form(""),
    location: str = Form(""),
    remark: str = Form(""),
    is_enabled: str | None = Form(None),
    db: Session = Depends(get_db),
):
    device = db.query(Device).filter(Device.id == device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="device not found")

    cleaned_serial = clean_text(serial_no)
    ensure_device_serial_available(db, cleaned_serial, exclude_device_id=device_id)

    device.name = clean_text(name)
    device.serial_no = cleaned_serial
    device.username = optional_text(username)
    device.password_enc = optional_text(password_enc)
    device.location = optional_text(location)
    device.remark = optional_text(remark)
    device.is_enabled = is_enabled == "on"
    db.commit()
    return see_other(f"/devices/{device.id}")


@router.post("/devices/{device_id}/delete")
def device_delete_submit(device_id: int, db: Session = Depends(get_db)):
    device = db.query(Device).filter(Device.id == device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="device not found")

    db.delete(device)
    db.commit()
    return see_other("/devices")


@router.get("/cameras")
def cameras_page(request: Request, db: Session = Depends(get_db)):
    cameras = db.query(Camera).options(joinedload(Camera.device)).order_by(Camera.id.desc()).all()
    return templates.TemplateResponse(
        request=request,
        name="cameras.html",
        context={"cameras": cameras, "request": request, "page_title": "Edge Tasks"},
    )


@router.get("/cameras/new")
def camera_create_page(request: Request, db: Session = Depends(get_db), device_id: int | None = None):
    devices = db.query(Device).order_by(Device.name.asc()).all()
    return templates.TemplateResponse(
        request=request,
        name="camera_form.html",
        context={
            "camera": None,
            "devices": devices,
            "selected_device_id": device_id,
            "request": request,
            "page_title": "Add Edge Task",
        },
    )


@router.get("/cameras/{camera_id}/play")
def camera_play_page(camera_id: int, request: Request, db: Session = Depends(get_db)):
    camera = db.query(Camera).options(joinedload(Camera.device)).filter(Camera.id == camera_id).first()
    if not camera:
        raise HTTPException(status_code=404, detail="camera not found")

    return templates.TemplateResponse(
        request=request,
        name="camera_player.html",
        context={
            "camera": camera,
            "request": request,
            "page_title": f"Camera Player #{camera_id}",
        },
    )


@router.post("/cameras/new")
def camera_create_submit(
    device_id: int = Form(...),
    name: str = Form(...),
    camera_uuid: str = Form(""),
    rtsp_url: str = Form(""),
    hls_url: str = Form(""),
    stream_forward_url: str = Form(""),
    remark: str = Form(""),
    is_enabled: str | None = Form(None),
    db: Session = Depends(get_db),
):
    device = db.query(Device).filter(Device.id == device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="device not found")

    cleaned_uuid = optional_text(camera_uuid)
    ensure_camera_uuid_available(db, cleaned_uuid)

    camera = Camera(
        device_id=device_id,
        name=clean_text(name),
        camera_uuid=cleaned_uuid,
        rtsp_url=optional_text(rtsp_url),
        hls_url=optional_text(hls_url),
        stream_forward_url=optional_text(stream_forward_url),
        remark=optional_text(remark),
        is_enabled=is_enabled == "on",
    )
    db.add(camera)
    db.commit()
    return see_other("/cameras")


@router.get("/cameras/{camera_id}/edit")
def camera_edit_page(camera_id: int, request: Request, db: Session = Depends(get_db)):
    camera = db.query(Camera).filter(Camera.id == camera_id).first()
    if not camera:
        raise HTTPException(status_code=404, detail="camera not found")

    devices = db.query(Device).order_by(Device.name.asc()).all()
    return templates.TemplateResponse(
        request=request,
        name="camera_form.html",
        context={
            "camera": camera,
            "devices": devices,
            "selected_device_id": camera.device_id,
            "request": request,
            "page_title": f"Edit Edge Task #{camera_id}",
        },
    )


@router.post("/cameras/{camera_id}/edit")
def camera_edit_submit(
    camera_id: int,
    device_id: int = Form(...),
    name: str = Form(...),
    camera_uuid: str = Form(""),
    rtsp_url: str = Form(""),
    hls_url: str = Form(""),
    stream_forward_url: str = Form(""),
    remark: str = Form(""),
    is_enabled: str | None = Form(None),
    db: Session = Depends(get_db),
):
    camera = db.query(Camera).filter(Camera.id == camera_id).first()
    if not camera:
        raise HTTPException(status_code=404, detail="camera not found")

    device = db.query(Device).filter(Device.id == device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="device not found")

    cleaned_uuid = optional_text(camera_uuid)
    ensure_camera_uuid_available(db, cleaned_uuid, exclude_camera_id=camera_id)

    camera.device_id = device_id
    camera.name = clean_text(name)
    camera.camera_uuid = cleaned_uuid
    camera.rtsp_url = optional_text(rtsp_url)
    camera.hls_url = optional_text(hls_url)
    camera.stream_forward_url = optional_text(stream_forward_url)
    camera.remark = optional_text(remark)
    camera.is_enabled = is_enabled == "on"
    db.commit()
    return see_other("/cameras")


@router.post("/cameras/{camera_id}/delete")
def camera_delete_submit(camera_id: int, db: Session = Depends(get_db)):
    camera = db.query(Camera).filter(Camera.id == camera_id).first()
    if not camera:
        raise HTTPException(status_code=404, detail="camera not found")

    device_id = camera.device_id
    db.delete(camera)
    db.commit()
    return see_other(f"/devices/{device_id}")


@router.get("/snapshots")
def snapshots_page(request: Request, db: Session = Depends(get_db)):
    snapshots = (
        db.query(Snapshot)
        .options(joinedload(Snapshot.device), joinedload(Snapshot.camera))
        .order_by(Snapshot.captured_at.desc())
        .limit(100)
        .all()
    )
    return templates.TemplateResponse(
        request=request,
        name="snapshots.html",
        context={"snapshots": snapshots, "request": request, "page_title": "Snapshots"},
    )


@router.post("/snapshots/{snapshot_id}/delete")
def snapshot_delete_submit(snapshot_id: int, db: Session = Depends(get_db)):
    snapshot = db.query(Snapshot).filter(Snapshot.id == snapshot_id).first()
    if not snapshot:
        raise HTTPException(status_code=404, detail="snapshot not found")

    device_id = snapshot.device_id
    db.delete(snapshot)
    db.commit()
    return see_other(f"/devices/{device_id}")


@router.get("/devices/{device_id}/tunnels/new")
def tunnel_create_page(device_id: int, request: Request, db: Session = Depends(get_db)):
    device = db.query(Device).filter(Device.id == device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="device not found")

    return templates.TemplateResponse(
        request=request,
        name="tunnel_form.html",
        context={
            "device": device,
            "tunnel": None,
            "request": request,
            "page_title": f"Add Tunnel #{device_id}",
        },
    )


@router.post("/devices/{device_id}/tunnels/new")
def tunnel_create_submit(
    device_id: int,
    type: str = Form(...),
    name: str = Form(...),
    local_port: str = Form(""),
    remote_host: str = Form(""),
    remote_port: str = Form(""),
    public_url: str = Form(""),
    status_text: str = Form(""),
    db: Session = Depends(get_db),
):
    device = db.query(Device).filter(Device.id == device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="device not found")

    tunnel = Tunnel(
        device_id=device_id,
        type=clean_text(type),
        name=clean_text(name),
        local_port=optional_int("local port", local_port),
        remote_host=optional_text(remote_host),
        remote_port=optional_int("remote port", remote_port),
        public_url=optional_text(public_url),
        status=optional_text(status_text),
    )
    db.add(tunnel)
    db.commit()
    return see_other(f"/devices/{device_id}")


@router.get("/tunnels/{tunnel_id}/edit")
def tunnel_edit_page(tunnel_id: int, request: Request, db: Session = Depends(get_db)):
    tunnel = db.query(Tunnel).options(joinedload(Tunnel.device)).filter(Tunnel.id == tunnel_id).first()
    if not tunnel:
        raise HTTPException(status_code=404, detail="tunnel not found")

    return templates.TemplateResponse(
        request=request,
        name="tunnel_form.html",
        context={
            "device": tunnel.device,
            "tunnel": tunnel,
            "request": request,
            "page_title": f"Edit Tunnel #{tunnel_id}",
        },
    )


@router.post("/tunnels/{tunnel_id}/edit")
def tunnel_edit_submit(
    tunnel_id: int,
    type: str = Form(...),
    name: str = Form(...),
    local_port: str = Form(""),
    remote_host: str = Form(""),
    remote_port: str = Form(""),
    public_url: str = Form(""),
    status_text: str = Form(""),
    db: Session = Depends(get_db),
):
    tunnel = db.query(Tunnel).filter(Tunnel.id == tunnel_id).first()
    if not tunnel:
        raise HTTPException(status_code=404, detail="tunnel not found")

    tunnel.type = clean_text(type)
    tunnel.name = clean_text(name)
    tunnel.local_port = optional_int("local port", local_port)
    tunnel.remote_host = optional_text(remote_host)
    tunnel.remote_port = optional_int("remote port", remote_port)
    tunnel.public_url = optional_text(public_url)
    tunnel.status = optional_text(status_text)
    db.commit()
    return see_other(f"/devices/{tunnel.device_id}")


@router.post("/tunnels/{tunnel_id}/delete")
def tunnel_delete_submit(tunnel_id: int, db: Session = Depends(get_db)):
    tunnel = db.query(Tunnel).filter(Tunnel.id == tunnel_id).first()
    if not tunnel:
        raise HTTPException(status_code=404, detail="tunnel not found")

    device_id = tunnel.device_id
    db.delete(tunnel)
    db.commit()
    return see_other(f"/devices/{device_id}")
