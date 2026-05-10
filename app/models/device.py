from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


class Device(Base):
    __tablename__ = "raspi_devices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    serial_no: Mapped[str] = mapped_column(String(100), unique=True, nullable=False, index=True)
    username: Mapped[str | None] = mapped_column(String(100))
    password_enc: Mapped[str | None] = mapped_column(String(255))
    location: Mapped[str | None] = mapped_column(String(255))
    remark: Mapped[str | None] = mapped_column(Text)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )

    status: Mapped[DeviceStatus | None] = relationship(
        back_populates="device",
        cascade="all, delete-orphan",
        uselist=False,
    )
    tunnels: Mapped[list[Tunnel]] = relationship(back_populates="device", cascade="all, delete-orphan")
    cameras: Mapped[list[Camera]] = relationship(back_populates="device", cascade="all, delete-orphan")
    snapshots: Mapped[list[Snapshot]] = relationship(back_populates="device", cascade="all, delete-orphan")


class DeviceStatus(Base):
    __tablename__ = "raspi_status"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("raspi_devices.id"), unique=True, nullable=False)
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime)
    is_online: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    agent_version: Mapped[str | None] = mapped_column(String(50))
    lan_ip: Mapped[str | None] = mapped_column(String(50))
    wan_ip: Mapped[str | None] = mapped_column(String(50))
    cpu_temp: Mapped[float | None] = mapped_column(Float)
    cpu_usage: Mapped[float | None] = mapped_column(Float)
    memory_total: Mapped[int | None] = mapped_column(Integer)
    memory_used: Mapped[int | None] = mapped_column(Integer)
    disk_total: Mapped[int | None] = mapped_column(Integer)
    disk_used: Mapped[int | None] = mapped_column(Integer)
    uptime_seconds: Mapped[int | None] = mapped_column(Integer)
    load_avg: Mapped[str | None] = mapped_column(String(50))
    cluster_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    cluster_site_id: Mapped[str | None] = mapped_column(String(100))
    cluster_leader_device_id: Mapped[int | None] = mapped_column(Integer)
    cluster_role: Mapped[str | None] = mapped_column(String(20))
    cluster_score: Mapped[float | None] = mapped_column(Float)
    cluster_assigned_camera_uuids: Mapped[str | None] = mapped_column(Text)
    cluster_online_device_ids: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )

    device: Mapped[Device] = relationship(back_populates="status")


class Tunnel(Base):
    __tablename__ = "raspi_tunnels"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("raspi_devices.id"), nullable=False, index=True)
    type: Mapped[str] = mapped_column(String(50), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    local_port: Mapped[int | None] = mapped_column(Integer)
    remote_host: Mapped[str | None] = mapped_column(String(255))
    remote_port: Mapped[int | None] = mapped_column(Integer)
    public_url: Mapped[str | None] = mapped_column(String(500))
    status: Mapped[str | None] = mapped_column(String(50))
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime)

    device: Mapped[Device] = relationship(back_populates="tunnels")


class Camera(Base):
    __tablename__ = "cameras"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("raspi_devices.id"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    camera_uuid: Mapped[str | None] = mapped_column(String(100), unique=True, index=True)
    rtsp_url: Mapped[str | None] = mapped_column(String(500))
    hls_url: Mapped[str | None] = mapped_column(String(500))
    stream_forward_url: Mapped[str | None] = mapped_column(String(500))
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_frame_at: Mapped[datetime | None] = mapped_column(DateTime)
    remark: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )

    device: Mapped[Device] = relationship(back_populates="cameras")
    snapshots: Mapped[list[Snapshot]] = relationship(back_populates="camera")


class Snapshot(Base):
    __tablename__ = "snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("raspi_devices.id"), nullable=False, index=True)
    camera_id: Mapped[int | None] = mapped_column(ForeignKey("cameras.id"), index=True)
    image_path: Mapped[str | None] = mapped_column(String(500))
    captured_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    detect_info: Mapped[str | None] = mapped_column(Text)
    temperature: Mapped[float | None] = mapped_column(Numeric(6, 2))
    humidity: Mapped[float | None] = mapped_column(Numeric(6, 2))
    info: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)

    device: Mapped[Device] = relationship(back_populates="snapshots")
    camera: Mapped[Camera | None] = relationship(back_populates="snapshots")
