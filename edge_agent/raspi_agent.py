from __future__ import annotations

import argparse
import json
import logging
import mimetypes
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime
from dataclasses import dataclass, field
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urljoin, urlparse
from urllib.request import Request, urlopen


APP_VERSION = "0.1.0"
DEFAULT_CONFIG_NAME = "raspi_agent_config.json"

mimetypes.add_type("application/vnd.apple.mpegurl", ".m3u8")
mimetypes.add_type("video/mp2t", ".ts")


@dataclass(slots=True)
class ServerConfig:
    base_url: str
    timeout_seconds: float = 10.0


@dataclass(slots=True)
class DeviceConfig:
    device_id: int
    agent_version: str = APP_VERSION


@dataclass(slots=True)
class HeartbeatConfig:
    interval_seconds: int = 30
    cpu_sample_seconds: float = 1.0


@dataclass(slots=True)
class TunnelConfig:
    enabled: bool = True
    interval_seconds: int = 60
    frpc_config_path: str | None = None
    manual_tunnels: list[dict[str, Any]] = field(default_factory=list)


@dataclass(slots=True)
class CameraForwardingConfig:
    enabled: bool = False
    frpc_base_config_path: str = "frp/frpc.toml"
    generated_config_path: str = "frp/frpc_camera_auto.toml"
    local_rtsp_port: int = 554
    public_host: str | None = None
    restart_command: str | None = "systemctl --user restart frpc-camera"
    auto_restart: bool = False


@dataclass(slots=True)
class CameraSyncConfig:
    enabled: bool = True
    interval_seconds: int = 300
    config_path: str | None = None


@dataclass(slots=True)
class HlsConfig:
    enabled: bool = False
    ffmpeg_path: str = "ffmpeg"
    rtsp_transport: str = "tcp"
    output_dir: str = "hls_streams"
    http_host: str = "0.0.0.0"
    http_port: int = 8090
    public_base_url: str | None = None
    frp_remote_port: int | None = 8963
    frp_proxy_name: str = "raspi-hls"
    segment_seconds: int = 2
    playlist_length: int = 6
    video_codec: str = "libx264"
    delete_segments: bool = True


@dataclass(slots=True)
class SnapshotConfig:
    enabled: bool = True
    interval_seconds: int = 300
    capture_dir: str = "captured_snapshots"
    ffmpeg_path: str = "ffmpeg"
    timeout_seconds: int = 20
    rtsp_transport: str = "tcp"
    keep_local_files: bool = False
    default_info_text: str = "rtsp snapshot"


@dataclass(slots=True)
class SensorConfig:
    enabled: bool = True
    type: str = "sht4x"
    high_precision: bool = True


@dataclass(slots=True)
class WanIpConfig:
    enabled: bool = True
    service_url: str = "https://api.ipify.org"
    service_urls: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ClusterConfig:
    enabled: bool = False
    site_id: str = "default-site"
    discovery_port: int = 18765
    broadcast_interval_seconds: int = 3
    peer_timeout_seconds: int = 20
    leader_switch_margin: float = 20.0
    leader_switch_confirmations: int = 3
    min_cpu_headroom: float = 20.0
    max_cpu_temp: float = 75.0
    max_memory_used_percent: float = 85.0
    max_disk_used_percent: float = 90.0


@dataclass(slots=True)
class LoggingConfig:
    level: str = "INFO"


@dataclass(slots=True)
class ExperimentLogConfig:
    enabled: bool = False
    path: str = "experiment_events.jsonl"
    record_heartbeat: bool = True


@dataclass(slots=True)
class AgentConfig:
    server: ServerConfig
    device: DeviceConfig
    heartbeat: HeartbeatConfig = field(default_factory=HeartbeatConfig)
    tunnels: TunnelConfig = field(default_factory=TunnelConfig)
    camera_forwarding: CameraForwardingConfig = field(default_factory=CameraForwardingConfig)
    cameras: CameraSyncConfig = field(default_factory=CameraSyncConfig)
    hls: HlsConfig = field(default_factory=HlsConfig)
    snapshots: SnapshotConfig = field(default_factory=SnapshotConfig)
    sensors: SensorConfig = field(default_factory=SensorConfig)
    wan_ip: WanIpConfig = field(default_factory=WanIpConfig)
    cluster: ClusterConfig = field(default_factory=ClusterConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)
    experiment: ExperimentLogConfig = field(default_factory=ExperimentLogConfig)

    @classmethod
    def load(cls, config_path: Path) -> "AgentConfig":
        raw = json.loads(config_path.read_text(encoding="utf-8"))
        server = ServerConfig(**raw["server"])
        device = DeviceConfig(**raw["device"])
        heartbeat = HeartbeatConfig(**raw.get("heartbeat", {}))
        tunnels = TunnelConfig(**raw.get("tunnels", {}))
        camera_forwarding = CameraForwardingConfig(**raw.get("camera_forwarding", {}))
        cameras = CameraSyncConfig(**raw.get("cameras", {}))
        hls = HlsConfig(**raw.get("hls", {}))
        snapshots = SnapshotConfig(**raw.get("snapshots", {}))
        sensors = SensorConfig(**raw.get("sensors", {}))
        wan_ip_raw = dict(raw.get("wan_ip", {}))
        if "service_urls" not in wan_ip_raw and wan_ip_raw.get("service_url"):
            wan_ip_raw["service_urls"] = [wan_ip_raw["service_url"]]
        wan_ip = WanIpConfig(**wan_ip_raw)
        cluster = ClusterConfig(**raw.get("cluster", {}))
        logging_config = LoggingConfig(**raw.get("logging", {}))
        experiment = ExperimentLogConfig(**raw.get("experiment", {}))
        return cls(
            server=server,
            device=device,
            heartbeat=heartbeat,
            tunnels=tunnels,
            camera_forwarding=camera_forwarding,
            cameras=cameras,
            hls=hls,
            snapshots=snapshots,
            sensors=sensors,
            wan_ip=wan_ip,
            cluster=cluster,
            logging=logging_config,
            experiment=experiment,
        )


class AgentError(RuntimeError):
    pass


class ExperimentEventLogger:
    def __init__(
        self,
        config: ExperimentLogConfig,
        config_path: Path,
        *,
        device_id: int,
        site_id: str,
    ) -> None:
        self.config = config
        self.device_id = device_id
        self.site_id = site_id
        self._lock = threading.Lock()
        self._logger = logging.getLogger("raspi_agent")

        event_path = Path(config.path).expanduser()
        if not event_path.is_absolute():
            event_path = config_path.parent / event_path
        self.path = event_path.resolve()

    def record(self, event: str, **details: Any) -> None:
        if not self.config.enabled:
            return

        now = time.time()
        payload: dict[str, Any] = {
            "timestamp": utc_now_iso(),
            "timestamp_epoch_ms": int(now * 1000),
            "monotonic_time": round(time.monotonic(), 6),
            "event": event,
            "device_id": self.device_id,
            "site_id": self.site_id,
        }
        if details:
            payload["details"] = details

        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            line = json.dumps(payload, ensure_ascii=False, sort_keys=True)
            with self._lock:
                with self.path.open("a", encoding="utf-8") as file:
                    file.write(line + "\n")
        except OSError as exc:
            self._logger.warning("failed to write experiment event %s: %s", event, exc)


def utc_now_iso() -> str:
    return datetime.utcnow().isoformat(timespec="milliseconds") + "Z"


class HlsHttpRequestHandler(SimpleHTTPRequestHandler):
    _HLS_MIME_MAP = {
        ".m3u8": "application/vnd.apple.mpegurl",
        ".ts": "video/mp2t",
        ".m4s": "video/iso.segment",
    }

    def guess_type(self, path: str) -> str:
        suffix = Path(path).suffix.lower()
        if suffix in self._HLS_MIME_MAP:
            return self._HLS_MIME_MAP[suffix]
        return super().guess_type(path)

    def end_headers(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        return


class HlsStreamManager:
    def __init__(
        self,
        config: HlsConfig,
        config_path: Path,
        event_logger: ExperimentEventLogger | None = None,
    ) -> None:
        self.config = config
        self.config_path = config_path
        self.logger = logging.getLogger("raspi_agent")
        self.root_dir = (config_path.parent / config.output_dir).resolve()
        self._http_server: ThreadingHTTPServer | None = None
        self._http_thread: threading.Thread | None = None
        self._processes: dict[str, subprocess.Popen[Any]] = {}
        self._stream_signatures: dict[str, str] = {}
        self.events = event_logger

    def sync(self, cameras: list[dict[str, Any]]) -> dict[str, Any]:
        if not self.config.enabled:
            self.shutdown()
            return {"enabled": False, "running": 0}

        self.root_dir.mkdir(parents=True, exist_ok=True)
        server_started = self.ensure_http_server()
        desired: dict[str, dict[str, Any]] = {}

        for camera in cameras:
            if not camera.get("is_enabled", True):
                continue
            rtsp_url = str(camera.get("rtsp_url") or "").strip()
            if not rtsp_url:
                continue
            stream_id = sanitize_camera_stream_id(str(camera["camera_uuid"]))
            desired[stream_id] = camera

        for stream_id in list(self._processes):
            if stream_id not in desired:
                self.stop_stream(stream_id)

        for stream_id, camera in desired.items():
            self.ensure_stream(stream_id, camera)

        return {
            "enabled": True,
            "http_server_started": server_started,
            "running": sum(1 for proc in self._processes.values() if proc.poll() is None),
            "total_assigned": len(desired),
            "output_dir": str(self.root_dir),
        }

    def build_hls_url(
        self,
        camera_uuid: str,
        lan_ip: str | None,
        *,
        base_url: str | None = None,
    ) -> str | None:
        if not self.config.enabled:
            return None
        resolved_base_url = (
            base_url.strip().rstrip("/")
            if base_url and base_url.strip()
            else resolve_hls_base_url(
                public_base_url=self.config.public_base_url,
                lan_ip=lan_ip,
                port=self.config.http_port,
            )
        )
        if not resolved_base_url:
            return None
        stream_id = quote(sanitize_camera_stream_id(camera_uuid), safe="")
        return f"{resolved_base_url}/{stream_id}/index.m3u8"

    def shutdown(self) -> None:
        for stream_id in list(self._processes):
            self.stop_stream(stream_id)

        if self._http_server:
            try:
                self._http_server.shutdown()
                self._http_server.server_close()
            finally:
                self._http_server = None
                self._http_thread = None

    def ensure_http_server(self) -> bool:
        if self._http_server and self._http_thread and self._http_thread.is_alive():
            return True

        handler = partial(HlsHttpRequestHandler, directory=str(self.root_dir))
        try:
            self._http_server = ThreadingHTTPServer((self.config.http_host, self.config.http_port), handler)
        except OSError as exc:
            self.logger.error(
                "failed to start hls http server on %s:%s: %s",
                self.config.http_host,
                self.config.http_port,
                exc,
            )
            return False

        self._http_server.daemon_threads = True
        self._http_thread = threading.Thread(target=self._http_server.serve_forever, name="hls-http", daemon=True)
        self._http_thread.start()
        self.logger.info("hls http server started on %s:%s", self.config.http_host, self.config.http_port)
        if self.events:
            self.events.record(
                "hls_http_started",
                host=self.config.http_host,
                port=self.config.http_port,
                output_dir=str(self.root_dir),
            )
        return True

    def ensure_stream(self, stream_id: str, camera: dict[str, Any]) -> None:
        rtsp_url = str(camera.get("rtsp_url") or "").strip()
        if not rtsp_url:
            self.stop_stream(stream_id)
            return

        codec = str(self.config.video_codec or "copy").strip() or "copy"
        segment_seconds = max(1, int(self.config.segment_seconds))
        stream_signature = "|".join(
            [
                rtsp_url,
                codec.lower(),
                str(segment_seconds),
                str(max(2, int(self.config.playlist_length))),
                str(bool(self.config.delete_segments)),
                str(self.config.rtsp_transport or ""),
            ]
        )

        running = self._processes.get(stream_id)
        if (
            running
            and running.poll() is None
            and self._stream_signatures.get(stream_id) == stream_signature
        ):
            return
        if running:
            self.stop_stream(stream_id)

        camera_dir = self.root_dir / stream_id
        camera_dir.mkdir(parents=True, exist_ok=True)
        cleanup_hls_artifacts(camera_dir)

        hls_flags = ["independent_segments", "append_list", "omit_endlist"]
        if self.config.delete_segments:
            hls_flags.insert(0, "delete_segments")

        command = [self.config.ffmpeg_path, "-hide_banner", "-loglevel", "warning"]
        if rtsp_url.startswith("rtsp://") and self.config.rtsp_transport:
            command.extend(["-rtsp_transport", self.config.rtsp_transport])
        command.extend(
            [
                "-y",
                "-fflags",
                "nobuffer",
                "-flags",
                "low_delay",
                "-i",
                rtsp_url,
                "-an",
            ]
        )

        if codec.lower() in {"h264", "libx264"}:
            command.extend(
                [
                    "-c:v",
                    "libx264",
                    "-preset",
                    "veryfast",
                    "-tune",
                    "zerolatency",
                    "-pix_fmt",
                    "yuv420p",
                    "-profile:v",
                    "baseline",
                    "-sc_threshold",
                    "0",
                    "-force_key_frames",
                    f"expr:gte(t,n_forced*{segment_seconds})",
                ]
            )
        else:
            command.extend(["-c:v", codec])

        command.extend(
            [
                "-f",
                "hls",
                "-hls_time",
                str(segment_seconds),
                "-hls_list_size",
                str(max(2, self.config.playlist_length)),
                "-hls_flags",
                "+".join(hls_flags),
                "-hls_segment_type",
                "mpegts",
                "-hls_segment_filename",
                str(camera_dir / "segment_%06d.ts"),
                str(camera_dir / "index.m3u8"),
            ]
        )

        try:
            process = subprocess.Popen(
                command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except FileNotFoundError:
            self.logger.error("hls ffmpeg not found: %s", self.config.ffmpeg_path)
            if self.events:
                self.events.record(
                    "hls_stream_start_failed",
                    stream_id=stream_id,
                    camera_uuid=camera.get("camera_uuid"),
                    reason="ffmpeg_not_found",
                )
            return
        except OSError as exc:
            self.logger.error("failed to start hls stream for %s: %s", stream_id, exc)
            if self.events:
                self.events.record(
                    "hls_stream_start_failed",
                    stream_id=stream_id,
                    camera_uuid=camera.get("camera_uuid"),
                    reason=str(exc),
                )
            return

        self._processes[stream_id] = process
        self._stream_signatures[stream_id] = stream_signature
        time.sleep(0.2)
        if process.poll() is not None:
            self._processes.pop(stream_id, None)
            self._stream_signatures.pop(stream_id, None)
            self.logger.error(
                "hls stream exited immediately: %s (codec=%s). check ffmpeg encoder support.",
                stream_id,
                codec,
            )
            if self.events:
                self.events.record(
                    "hls_stream_start_failed",
                    stream_id=stream_id,
                    camera_uuid=camera.get("camera_uuid"),
                    codec=codec,
                    reason="process_exited_immediately",
                )
            return
        self.logger.info("hls stream started: %s (codec=%s)", stream_id, codec)
        if self.events:
            self.events.record(
                "hls_stream_started",
                stream_id=stream_id,
                camera_uuid=camera.get("camera_uuid"),
                codec=codec,
                pid=process.pid,
                segment_seconds=segment_seconds,
                playlist_length=max(2, self.config.playlist_length),
            )

    def stop_stream(self, stream_id: str) -> None:
        process = self._processes.pop(stream_id, None)
        self._stream_signatures.pop(stream_id, None)
        if not process:
            return
        if process.poll() is not None:
            return

        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.logger.warning("failed to stop hls stream process cleanly: %s", stream_id)
        if self.events:
            self.events.record("hls_stream_stopped", stream_id=stream_id, pid=process.pid)

    def resource_snapshot(self) -> list[dict[str, Any]]:
        snapshots: list[dict[str, Any]] = []
        for stream_id, process in self._processes.items():
            if process.poll() is not None:
                continue
            snapshot = read_process_resource_snapshot(process.pid)
            snapshot["stream_id"] = stream_id
            snapshots.append(snapshot)
        return snapshots


class RaspiAgent:
    def __init__(self, config: AgentConfig, config_path: Path) -> None:
        self.config = config
        self.config_path = config_path
        self.logger = logging.getLogger("raspi_agent")
        self._last_cpu_times: dict[str, float] | None = None
        self._last_camera_payload_signature: str | None = None
        self.events = ExperimentEventLogger(
            config.experiment,
            config_path,
            device_id=config.device.device_id,
            site_id=config.cluster.site_id,
        )
        self.cluster = ClusterManager(config, config_path, self.events)
        self.hls = HlsStreamManager(config.hls, config_path, self.events)
        self.events.record(
            "agent_initialized",
            config_path=str(config_path),
            experiment_log_path=str(self.events.path),
        )

    def run_once(self, print_payload: bool = False) -> dict[str, Any]:
        self.events.record("agent_run_once_started")
        heartbeat_payload = self.build_heartbeat_payload()
        active_cameras = self.get_active_cameras()
        self.update_cluster_status(heartbeat_payload, active_cameras=active_cameras)
        forward_result = self.sync_camera_forwarding(active_cameras=active_cameras)
        hls_result = self.sync_hls_streams(active_cameras=active_cameras)
        self.attach_cluster_payload(heartbeat_payload)
        tunnel_payload = self.build_tunnel_payload()
        camera_payload = self.build_camera_payload(
            active_cameras=active_cameras,
            heartbeat_payload=heartbeat_payload,
        )

        if print_payload:
            self.logger.info("heartbeat payload: %s", json.dumps(heartbeat_payload, ensure_ascii=False))
            self.logger.info("tunnel payload: %s", json.dumps(tunnel_payload, ensure_ascii=False))
            self.logger.info("camera payload: %s", json.dumps(camera_payload, ensure_ascii=False))
            self.logger.info("hls status: %s", hls_result)
            if self.config.cluster.enabled:
                self.logger.info("cluster state: %s", json.dumps(self.cluster.describe_state(), ensure_ascii=False))

        heartbeat_result = self.post_json("/api/agent/heartbeat", heartbeat_payload)
        self.record_heartbeat_uploaded(heartbeat_payload, heartbeat_result)
        self.record_forwarding_result(forward_result)
        result: dict[str, Any] = {
            "heartbeat": heartbeat_result,
            "camera_forwarding": forward_result,
            "hls": hls_result,
        }

        if self.config.tunnels.enabled and tunnel_payload["tunnels"]:
            tunnel_result = self.post_json("/api/agent/tunnels", tunnel_payload)
            result["tunnels"] = tunnel_result
            self.events.record("tunnels_uploaded", count=tunnel_result.get("count"))
        elif self.config.tunnels.enabled:
            self.logger.warning("tunnel reporting is enabled but no tunnel definitions were loaded")

        if self.config.cameras.enabled and camera_payload["cameras"]:
            camera_result = self.post_json("/api/agent/cameras/sync", camera_payload)
            result["cameras"] = camera_result
            self.record_camera_sync_result(camera_result)
        elif self.config.cameras.enabled:
            self.logger.warning("camera syncing is enabled but no camera definitions were loaded")

        if self.config.snapshots.enabled:
            result["snapshots"] = self.run_snapshot_cycle(print_payload=print_payload)

        self.events.record("agent_run_once_finished")
        return result

    def run_forever(self, print_payload: bool = False) -> None:
        self.events.record("agent_started")
        self.cluster.start()
        tunnel_interval = max(1, self.config.tunnels.interval_seconds)
        camera_interval = max(1, self.config.cameras.interval_seconds)
        snapshot_interval = max(1, self.config.snapshots.interval_seconds)
        heartbeat_interval = max(1, self.config.heartbeat.interval_seconds)
        last_tunnel_at = 0.0
        last_camera_at = 0.0
        last_snapshot_at = 0.0

        try:
            while True:
                start_time = time.time()
                try:
                    heartbeat_payload = self.build_heartbeat_payload()
                    active_cameras = self.get_active_cameras()
                    self.update_cluster_status(heartbeat_payload, active_cameras=active_cameras)
                    forward_result = self.sync_camera_forwarding(active_cameras=active_cameras)
                    hls_result = self.sync_hls_streams(active_cameras=active_cameras)
                    camera_payload = self.build_camera_payload(
                        active_cameras=active_cameras,
                        heartbeat_payload=heartbeat_payload,
                    )
                    self.attach_cluster_payload(heartbeat_payload)
                    if print_payload:
                        self.logger.info("heartbeat payload: %s", json.dumps(heartbeat_payload, ensure_ascii=False))
                        if self.config.cluster.enabled:
                            self.logger.info("cluster state: %s", json.dumps(self.cluster.describe_state(), ensure_ascii=False))
                    heartbeat_result = self.post_json("/api/agent/heartbeat", heartbeat_payload)
                    self.logger.info("heartbeat ok: %s", heartbeat_result)
                    self.record_heartbeat_uploaded(heartbeat_payload, heartbeat_result)
                    if forward_result.get("changed"):
                        self.logger.info("camera forwarding updated: %s", forward_result)
                    self.record_forwarding_result(forward_result)
                    if hls_result.get("enabled"):
                        self.logger.debug("hls status: %s", hls_result)

                    if self.config.tunnels.enabled and (start_time - last_tunnel_at >= tunnel_interval):
                        tunnel_payload = self.build_tunnel_payload()
                        if print_payload and tunnel_payload["tunnels"]:
                            self.logger.info("tunnel payload: %s", json.dumps(tunnel_payload, ensure_ascii=False))
                        if tunnel_payload["tunnels"]:
                            tunnel_result = self.post_json("/api/agent/tunnels", tunnel_payload)
                            self.logger.info("tunnels ok: %s", tunnel_result)
                            self.events.record("tunnels_uploaded", count=tunnel_result.get("count"))
                        else:
                            self.logger.warning("tunnel reporting is enabled but no tunnel definitions were loaded")
                        last_tunnel_at = start_time

                    if self.config.cameras.enabled:
                        camera_signature = self.camera_payload_signature(camera_payload)
                        camera_changed = camera_signature != self._last_camera_payload_signature
                        camera_due = start_time - last_camera_at >= camera_interval
                        if camera_changed or camera_due:
                            if print_payload and camera_payload["cameras"]:
                                self.logger.info("camera payload: %s", json.dumps(camera_payload, ensure_ascii=False))
                            if camera_payload["cameras"]:
                                camera_result = self.post_json("/api/agent/cameras/sync", camera_payload)
                                self.logger.info("cameras ok: %s", camera_result)
                                self.record_camera_sync_result(camera_result)
                            else:
                                self.logger.warning("camera syncing is enabled but no camera definitions were loaded")
                            self._last_camera_payload_signature = camera_signature
                            last_camera_at = start_time

                    if self.config.snapshots.enabled and (start_time - last_snapshot_at >= snapshot_interval):
                        snapshot_results = self.run_snapshot_cycle(
                            print_payload=print_payload,
                            camera_definitions=active_cameras,
                        )
                        self.logger.info("snapshots cycle finished: %s", json.dumps(snapshot_results, ensure_ascii=False))
                        self.record_snapshot_cycle(snapshot_results)
                        last_snapshot_at = start_time
                except Exception as exc:
                    self.events.record("agent_cycle_failed", error=repr(exc))
                    self.logger.exception("agent cycle failed")

                elapsed = time.time() - start_time
                time.sleep(max(0.0, heartbeat_interval - elapsed))
        finally:
            self.events.record("agent_stopped")
            self.hls.shutdown()

    def record_heartbeat_uploaded(self, heartbeat_payload: dict[str, Any], heartbeat_result: dict[str, Any]) -> None:
        if not self.config.experiment.record_heartbeat:
            return
        cluster = heartbeat_payload.get("cluster") if isinstance(heartbeat_payload.get("cluster"), dict) else {}
        assigned = cluster.get("assigned_camera_uuids") if isinstance(cluster, dict) else []
        online = cluster.get("online_device_ids") if isinstance(cluster, dict) else []
        self.events.record(
            "heartbeat_uploaded",
            ok=bool(heartbeat_result.get("ok")),
            leader_device_id=cluster.get("leader_device_id") if isinstance(cluster, dict) else None,
            role=cluster.get("role") if isinstance(cluster, dict) else None,
            assigned_camera_count=len(assigned) if isinstance(assigned, list) else 0,
            online_device_count=len(online) if isinstance(online, list) else 0,
            cpu_usage=heartbeat_payload.get("cpu_usage"),
            cpu_temp=heartbeat_payload.get("cpu_temp"),
            memory_used=heartbeat_payload.get("memory_used"),
            memory_total=heartbeat_payload.get("memory_total"),
            disk_used=heartbeat_payload.get("disk_used"),
            disk_total=heartbeat_payload.get("disk_total"),
            agent_process=read_process_resource_snapshot(),
            hls_processes=self.hls.resource_snapshot(),
        )

    def record_forwarding_result(self, forward_result: dict[str, Any]) -> None:
        if not forward_result.get("changed"):
            return
        self.events.record(
            "forwarding_updated",
            proxy_count=forward_result.get("count"),
            config_path=forward_result.get("config_path"),
            public_url_count=len(forward_result.get("public_urls") or []),
        )

    def record_camera_sync_result(self, camera_result: dict[str, Any]) -> None:
        self.events.record(
            "camera_sync_uploaded",
            count=camera_result.get("count"),
            created=camera_result.get("created"),
            updated=camera_result.get("updated"),
        )

    def record_snapshot_cycle(self, snapshot_results: list[dict[str, Any]]) -> None:
        success_count = sum(1 for item in snapshot_results if item.get("ok"))
        self.events.record(
            "snapshot_cycle_finished",
            total=len(snapshot_results),
            success_count=success_count,
            failure_count=len(snapshot_results) - success_count,
        )

    def build_heartbeat_payload(self) -> dict[str, Any]:
        server_host = urlparse(self.config.server.base_url).hostname or "127.0.0.1"
        memory_total, memory_used = read_memory_mib()
        disk_total, disk_used = read_disk_mib()

        return {
            "device_id": self.config.device.device_id,
            "lan_ip": detect_lan_ip(server_host),
            "wan_ip": fetch_wan_ip(self.config.wan_ip, self.config.server.timeout_seconds),
            "cpu_temp": read_cpu_temp_celsius(),
            "cpu_usage": self.read_cpu_usage_percent(),
            "memory_total": memory_total,
            "memory_used": memory_used,
            "disk_total": disk_total,
            "disk_used": disk_used,
            "uptime_seconds": read_uptime_seconds(),
            "load_avg": read_load_avg_text(),
            "agent_version": self.config.device.agent_version,
        }

    def read_cpu_usage_percent(self) -> float | None:
        current = read_proc_stat_cpu_times()
        if not current:
            return None

        previous = self._last_cpu_times
        self._last_cpu_times = current
        if previous:
            return calculate_cpu_usage_percent(previous, current)

        sample_seconds = max(0.5, self.config.heartbeat.cpu_sample_seconds)
        time.sleep(sample_seconds)
        second = read_proc_stat_cpu_times()
        if not second:
            return None

        self._last_cpu_times = second
        return calculate_cpu_usage_percent(current, second)

    def build_tunnel_payload(self) -> dict[str, Any]:
        tunnels = collect_tunnels(self.config, self.config_path)
        return {
            "device_id": self.config.device.device_id,
            "tunnels": tunnels,
        }

    def build_camera_payload(
        self,
        *,
        active_cameras: list[dict[str, Any]] | None = None,
        heartbeat_payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        camera_items = active_cameras if active_cameras is not None else self.get_active_cameras()
        hls_base_url = self.resolve_hls_public_base_url(heartbeat_payload=heartbeat_payload)
        rtsp_public_host = self.resolve_rtsp_public_host()
        cameras = [
            camera_to_sync_payload(
                camera,
                rtsp_url=self.resolve_camera_rtsp_url(
                    camera,
                    rtsp_public_host=rtsp_public_host,
                ),
                hls_url=self.resolve_camera_hls_url(
                    camera,
                    heartbeat_payload=heartbeat_payload,
                    hls_base_url=hls_base_url,
                ),
                stream_forward_url=self.resolve_camera_stream_forward_url(
                    camera,
                    rtsp_public_host=rtsp_public_host,
                ),
            )
            for camera in camera_items
        ]
        return {
            "device_id": self.config.device.device_id,
            "cameras": cameras,
        }

    def camera_payload_signature(self, camera_payload: dict[str, Any]) -> str:
        cameras = sorted(
            camera_payload.get("cameras", []),
            key=lambda item: str(item.get("camera_uuid") or ""),
        )
        canonical = {
            "device_id": camera_payload.get("device_id"),
            "cameras": cameras,
        }
        return json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    def run_snapshot_cycle(
        self,
        print_payload: bool = False,
        camera_definitions: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        active = camera_definitions if camera_definitions is not None else self.get_active_cameras()
        snapshot_targets = [
            camera
            for camera in active
            if camera.get("is_enabled", True) and camera.get("snapshot_enabled", True)
        ]

        if not snapshot_targets:
            self.logger.warning("snapshot capture is enabled but no snapshot-enabled cameras were loaded")
            return []

        results: list[dict[str, Any]] = []
        for camera in snapshot_targets:
            camera_uuid = str(camera.get("camera_uuid"))
            try:
                self.events.record("snapshot_capture_started", camera_uuid=camera_uuid)
                result = self.capture_upload_and_record_snapshot(camera, print_payload=print_payload)
                results.append({"camera_uuid": camera_uuid, "ok": True, **result})
                self.events.record(
                    "snapshot_capture_uploaded",
                    camera_uuid=camera_uuid,
                    snapshot_id=result.get("snapshot_id"),
                    image_path=result.get("image_path"),
                )
            except Exception as exc:
                self.logger.exception("snapshot failed for camera %s", camera_uuid)
                results.append({"camera_uuid": camera_uuid, "ok": False, "error": str(exc)})
                self.events.record(
                    "snapshot_capture_failed",
                    camera_uuid=camera_uuid,
                    error=str(exc),
                )
        return results

    def get_active_cameras(self) -> list[dict[str, Any]]:
        cameras = collect_cameras(self.config, self.config_path)
        return self.cluster.filter_assigned_cameras(cameras)

    def update_cluster_status(
        self,
        heartbeat_payload: dict[str, Any],
        *,
        active_cameras: list[dict[str, Any]] | None = None,
    ) -> None:
        camera_items = active_cameras if active_cameras is not None else self.get_active_cameras()
        self.cluster.update_local_status(heartbeat_payload, camera_items)

    def attach_cluster_payload(self, heartbeat_payload: dict[str, Any]) -> None:
        if not self.config.cluster.enabled:
            return
        heartbeat_payload["cluster"] = self.cluster.build_heartbeat_cluster_payload()

    def sync_camera_forwarding(self, *, active_cameras: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        camera_items = active_cameras if active_cameras is not None else self.get_active_cameras()
        return sync_camera_forwarding_config(self.config, self.config_path, camera_items)

    def sync_hls_streams(self, *, active_cameras: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        camera_items = active_cameras if active_cameras is not None else self.get_active_cameras()
        return self.hls.sync(camera_items)

    def resolve_hls_public_base_url(self, *, heartbeat_payload: dict[str, Any] | None = None) -> str | None:
        explicit_base = resolve_hls_base_url(
            public_base_url=self.config.hls.public_base_url,
            lan_ip=None,
            port=self.config.hls.http_port,
        )
        if explicit_base:
            return explicit_base

        for tunnel in collect_tunnels(self.config, self.config_path):
            local_port = coerce_int(tunnel.get("local_port"))
            remote_port = coerce_int(tunnel.get("remote_port"))
            remote_host = str(tunnel.get("remote_host") or "").strip()
            if local_port != self.config.hls.http_port or remote_port is None or not remote_host:
                continue
            return f"http://{remote_host}:{remote_port}"

        if self.config.camera_forwarding.public_host:
            public_host = self.config.camera_forwarding.public_host.strip()
            if public_host:
                mapped_port = coerce_int(self.config.hls.frp_remote_port)
                if mapped_port is not None:
                    return f"http://{public_host}:{mapped_port}"
                return f"http://{public_host}:{self.config.hls.http_port}"

        lan_ip = heartbeat_payload.get("lan_ip") if heartbeat_payload else None
        return resolve_hls_base_url(public_base_url=None, lan_ip=lan_ip, port=self.config.hls.http_port)

    def resolve_rtsp_public_host(self) -> str | None:
        if self.config.camera_forwarding.public_host:
            public_host = self.config.camera_forwarding.public_host.strip()
            if public_host:
                return public_host

        base_path = (self.config_path.parent / self.config.camera_forwarding.frpc_base_config_path).resolve()
        if not base_path.exists():
            return None
        try:
            frpc = parse_frpc_config(base_path)
        except Exception:
            self.logger.warning("failed to parse frpc base config for rtsp public host: %s", base_path, exc_info=True)
            return None
        server_addr = str(frpc.get("serverAddr") or "").strip()
        return server_addr or None

    def resolve_camera_hls_url(
        self,
        camera: dict[str, Any],
        *,
        heartbeat_payload: dict[str, Any] | None = None,
        hls_base_url: str | None = None,
    ) -> str | None:
        configured_hls_url = camera.get("hls_url")
        if isinstance(configured_hls_url, str) and configured_hls_url.strip():
            return configured_hls_url.strip()
        lan_ip = heartbeat_payload.get("lan_ip") if heartbeat_payload else None
        return self.hls.build_hls_url(
            str(camera["camera_uuid"]),
            lan_ip,
            base_url=hls_base_url,
        )

    def resolve_camera_rtsp_url(
        self,
        camera: dict[str, Any],
        *,
        rtsp_public_host: str | None,
    ) -> str | None:
        forwarded = self.resolve_camera_stream_forward_url(camera, rtsp_public_host=rtsp_public_host)
        if forwarded:
            return forwarded

        configured_rtsp_url = camera.get("rtsp_url")
        if isinstance(configured_rtsp_url, str):
            cleaned = configured_rtsp_url.strip()
            return cleaned or None
        return configured_rtsp_url

    def resolve_camera_stream_forward_url(
        self,
        camera: dict[str, Any],
        *,
        rtsp_public_host: str | None,
    ) -> str | None:
        configured_stream_forward_url = camera.get("stream_forward_url")
        if isinstance(configured_stream_forward_url, str) and configured_stream_forward_url.strip():
            return configured_stream_forward_url.strip()

        stream_forward = camera.get("stream_forward")
        if not isinstance(stream_forward, dict) or not stream_forward.get("enabled", False):
            return None

        remote_port = coerce_int(stream_forward.get("remote_port"))
        if remote_port is None or not rtsp_public_host:
            return None
        try:
            return build_camera_public_rtsp_url(rtsp_public_host, remote_port, camera)
        except Exception:
            self.logger.warning(
                "failed to build forwarded rtsp url for camera %s",
                camera.get("camera_uuid"),
                exc_info=True,
            )
            return None

    def capture_upload_and_record_snapshot(
        self,
        camera: dict[str, Any],
        *,
        print_payload: bool = False,
    ) -> dict[str, Any]:
        captured_at = datetime.utcnow().replace(microsecond=0).isoformat()
        output_dir = (self.config_path.parent / self.config.snapshots.capture_dir).resolve()
        output_dir.mkdir(parents=True, exist_ok=True)

        safe_uuid = str(camera["camera_uuid"]).replace("/", "_")
        filename = f"{safe_uuid}_{datetime.utcnow().strftime('%Y%m%d_%H%M%S')}.jpg"
        output_path = output_dir / filename

        capture_snapshot_with_ffmpeg(
            rtsp_url=str(camera["rtsp_url"]),
            output_path=output_path,
            ffmpeg_path=self.config.snapshots.ffmpeg_path,
            timeout_seconds=self.config.snapshots.timeout_seconds,
            rtsp_transport=self.config.snapshots.rtsp_transport,
        )

        try:
            upload_result = self.post_file("/api/agent/upload-snapshot-image", output_path)
            sensor_data = read_environment_sensor(self.config.sensors)
            snapshot_payload = {
                "device_id": self.config.device.device_id,
                "camera_uuid": camera["camera_uuid"],
                "image_path": upload_result["image_path"],
                "captured_at": captured_at,
                "info": camera.get("snapshot_info") or self.config.snapshots.default_info_text,
            }
            if sensor_data["temperature"] is not None:
                snapshot_payload["temperature"] = sensor_data["temperature"]
            if sensor_data["humidity"] is not None:
                snapshot_payload["humidity"] = sensor_data["humidity"]
            if print_payload:
                self.logger.info("snapshot payload: %s", json.dumps(snapshot_payload, ensure_ascii=False))
            snapshot_result = self.post_json("/api/agent/snapshots", snapshot_payload)
            return {
                "image_path": upload_result["image_path"],
                "snapshot_id": snapshot_result.get("snapshot_id"),
            }
        finally:
            if not self.config.snapshots.keep_local_files:
                try:
                    output_path.unlink(missing_ok=True)
                except OSError:
                    self.logger.warning("failed to delete local snapshot file: %s", output_path, exc_info=True)

    def post_json(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        url = urljoin(self.config.server.base_url.rstrip("/") + "/", path.lstrip("/"))
        body = json.dumps(payload).encode("utf-8")
        request = Request(
            url,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=self.config.server.timeout_seconds) as response:
                raw = response.read().decode("utf-8")
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise AgentError(f"{path} failed with {exc.code}: {detail}") from exc
        except URLError as exc:
            raise AgentError(f"{path} request failed: {exc.reason}") from exc

        if not raw:
            return {"ok": True}
        return json.loads(raw)

    def post_file(self, path: str, file_path: Path, field_name: str = "file") -> dict[str, Any]:
        url = urljoin(self.config.server.base_url.rstrip("/") + "/", path.lstrip("/"))
        boundary = f"----raspi-agent-{int(time.time() * 1000)}"
        content_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
        file_bytes = file_path.read_bytes()

        body = bytearray()
        body.extend(f"--{boundary}\r\n".encode("utf-8"))
        body.extend(
            (
                f'Content-Disposition: form-data; name="{field_name}"; filename="{file_path.name}"\r\n'
            ).encode("utf-8")
        )
        body.extend(f"Content-Type: {content_type}\r\n\r\n".encode("utf-8"))
        body.extend(file_bytes)
        body.extend(b"\r\n")
        body.extend(f"--{boundary}--\r\n".encode("utf-8"))

        request = Request(
            url,
            data=bytes(body),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=self.config.server.timeout_seconds) as response:
                raw = response.read().decode("utf-8")
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise AgentError(f"{path} file upload failed with {exc.code}: {detail}") from exc
        except URLError as exc:
            raise AgentError(f"{path} file upload failed: {exc.reason}") from exc

        if not raw:
            return {"ok": True}
        return json.loads(raw)


def detect_lan_ip(target_host: str) -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect((target_host, 80))
            return sock.getsockname()[0]
    except OSError:
        try:
            return socket.gethostbyname(socket.gethostname())
        except OSError:
            return None


def fetch_wan_ip(config: WanIpConfig, timeout_seconds: float) -> str | None:
    if not config.enabled:
        return None

    service_urls = [url for url in config.service_urls if url]
    if not service_urls and config.service_url:
        service_urls = [config.service_url]

    logger = logging.getLogger("raspi_agent")
    for service_url in service_urls:
        request = Request(service_url, method="GET")
        try:
            with urlopen(request, timeout=timeout_seconds) as response:
                return response.read().decode("utf-8").strip() or None
        except Exception as exc:
            logger.warning("wan ip lookup failed via %s: %s", service_url, exc)

    return None


def read_cpu_temp_celsius() -> float | None:
    candidates = (
        Path("/sys/class/thermal/thermal_zone0/temp"),
        Path("/sys/class/hwmon/hwmon0/temp1_input"),
    )
    for path in candidates:
        try:
            raw = path.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        try:
            value = float(raw)
        except ValueError:
            continue
        if value > 1000:
            value /= 1000.0
        return round(value, 2)
    return None


def read_cpu_usage_percent(sample_seconds: float) -> float | None:
    first = read_proc_stat_cpu_times()
    if not first:
        return None
    time.sleep(max(0.5, sample_seconds))
    second = read_proc_stat_cpu_times()
    if not second:
        return None

    return calculate_cpu_usage_percent(first, second)


def calculate_cpu_usage_percent(first: dict[str, float], second: dict[str, float]) -> float | None:
    idle_delta = second["idle"] - first["idle"]
    total_delta = second["total"] - first["total"]
    if total_delta <= 0:
        return None
    usage = 100.0 * (1.0 - idle_delta / total_delta)
    return round(max(0.0, min(100.0, usage)), 2)


def read_proc_stat_cpu_times() -> dict[str, float] | None:
    path = Path("/proc/stat")
    if not path.exists():
        return None
    try:
        first_line = path.read_text(encoding="utf-8").splitlines()[0]
    except (OSError, IndexError):
        return None
    parts = first_line.split()
    if len(parts) < 5 or parts[0] != "cpu":
        return None
    try:
        values = [float(item) for item in parts[1:]]
    except ValueError:
        return None
    idle = values[3] + (values[4] if len(values) > 4 else 0.0)
    return {"idle": idle, "total": sum(values)}


def read_memory_mib() -> tuple[int | None, int | None]:
    meminfo = Path("/proc/meminfo")
    if meminfo.exists():
        values: dict[str, int] = {}
        try:
            for line in meminfo.read_text(encoding="utf-8").splitlines():
                if ":" not in line:
                    continue
                key, raw = line.split(":", 1)
                amount = raw.strip().split()[0]
                values[key] = int(amount)
        except (OSError, ValueError):
            values = {}
        if values:
            total_kib = values.get("MemTotal")
            available_kib = values.get("MemAvailable")
            if total_kib is not None and available_kib is not None:
                used_kib = total_kib - available_kib
                return kib_to_mib(total_kib), kib_to_mib(used_kib)

    if sys.platform == "win32":
        return read_memory_mib_windows()
    return None, None


def read_memory_mib_windows() -> tuple[int | None, int | None]:
    try:
        import ctypes

        class MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = MemoryStatus()
        status.dwLength = ctypes.sizeof(MemoryStatus)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
        total = bytes_to_mib(status.ullTotalPhys)
        used = bytes_to_mib(status.ullTotalPhys - status.ullAvailPhys)
        return total, used
    except Exception:
        return None, None


def read_disk_mib() -> tuple[int | None, int | None]:
    try:
        usage = shutil.disk_usage("/")
    except OSError:
        return None, None
    return bytes_to_mib(usage.total), bytes_to_mib(usage.used)


def read_uptime_seconds() -> int | None:
    uptime_path = Path("/proc/uptime")
    if uptime_path.exists():
        try:
            raw = uptime_path.read_text(encoding="utf-8").split()[0]
            return int(float(raw))
        except (OSError, ValueError, IndexError):
            return None

    if sys.platform == "win32":
        try:
            import ctypes

            return int(ctypes.windll.kernel32.GetTickCount64() / 1000)
        except Exception:
            return None
    return None


def read_load_avg_text() -> str | None:
    try:
        values = os.getloadavg()
    except (AttributeError, OSError):
        return None
    return " ".join(f"{value:.2f}" for value in values)


def read_process_resource_snapshot(pid: int | None = None) -> dict[str, Any]:
    target_pid = pid or os.getpid()
    snapshot: dict[str, Any] = {
        "pid": target_pid,
        "rss_mib": None,
        "vm_size_mib": None,
        "threads": None,
        "utime_ticks": None,
        "stime_ticks": None,
    }

    if sys.platform == "win32":
        return snapshot

    status_path = Path(f"/proc/{target_pid}/status")
    if status_path.exists():
        try:
            for line in status_path.read_text(encoding="utf-8").splitlines():
                if line.startswith("VmRSS:"):
                    snapshot["rss_mib"] = kib_to_mib(int(line.split()[1]))
                elif line.startswith("VmSize:"):
                    snapshot["vm_size_mib"] = kib_to_mib(int(line.split()[1]))
                elif line.startswith("Threads:"):
                    snapshot["threads"] = int(line.split()[1])
        except (OSError, ValueError, IndexError):
            pass

    stat_path = Path(f"/proc/{target_pid}/stat")
    if stat_path.exists():
        try:
            parts = stat_path.read_text(encoding="utf-8").split()
            if len(parts) > 15:
                snapshot["utime_ticks"] = int(parts[13])
                snapshot["stime_ticks"] = int(parts[14])
        except (OSError, ValueError, IndexError):
            pass

    return snapshot


def bytes_to_mib(value: int) -> int:
    return int(value / 1024 / 1024)


def kib_to_mib(value: int) -> int:
    return int(value / 1024)


class ClusterManager:
    def __init__(
        self,
        config: AgentConfig,
        config_path: Path,
        event_logger: ExperimentEventLogger | None = None,
    ) -> None:
        self.config = config
        self.config_path = config_path
        self.logger = logging.getLogger("raspi_agent")
        self.events = event_logger
        self.local_device_id = config.device.device_id
        self.peers: dict[int, dict[str, Any]] = {}
        self.local_status: dict[str, Any] = {}
        self.assignments: dict[str, int] = {}
        self.current_leader_id: int | None = None
        self._leader_candidate_id: int | None = None
        self._leader_candidate_count = 0
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._broadcast_thread: threading.Thread | None = None
        self._listen_thread: threading.Thread | None = None

    def start(self) -> None:
        if not self.config.cluster.enabled:
            return
        if self._broadcast_thread and self._broadcast_thread.is_alive():
            return

        self._stop_event.clear()
        self._listen_thread = threading.Thread(target=self._listen_loop, name="cluster-listen", daemon=True)
        self._broadcast_thread = threading.Thread(target=self._broadcast_loop, name="cluster-broadcast", daemon=True)
        self._listen_thread.start()
        self._broadcast_thread.start()
        self.logger.info(
            "cluster enabled: site=%s port=%s",
            self.config.cluster.site_id,
            self.config.cluster.discovery_port,
        )
        if self.events:
            self.events.record(
                "cluster_started",
                discovery_port=self.config.cluster.discovery_port,
                broadcast_interval_seconds=self.config.cluster.broadcast_interval_seconds,
                peer_timeout_seconds=self.config.cluster.peer_timeout_seconds,
            )

    def update_local_status(self, heartbeat_payload: dict[str, Any], active_cameras: list[dict[str, Any]]) -> None:
        if not self.config.cluster.enabled:
            return

        with self._lock:
            self.local_status = {
                "device_id": self.local_device_id,
                "site_id": self.config.cluster.site_id,
                "lan_ip": heartbeat_payload.get("lan_ip"),
                "cpu_usage": heartbeat_payload.get("cpu_usage"),
                "cpu_temp": heartbeat_payload.get("cpu_temp"),
                "memory_total": heartbeat_payload.get("memory_total"),
                "memory_used": heartbeat_payload.get("memory_used"),
                "disk_total": heartbeat_payload.get("disk_total"),
                "disk_used": heartbeat_payload.get("disk_used"),
                "uptime_seconds": heartbeat_payload.get("uptime_seconds"),
                "load_avg": heartbeat_payload.get("load_avg"),
                "agent_version": heartbeat_payload.get("agent_version"),
                "active_camera_count": len(active_cameras),
                "updated_at": time.time(),
            }
            self._recalculate_assignments_locked()

    def filter_assigned_cameras(self, cameras: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not self.config.cluster.enabled:
            return cameras

        with self._lock:
            self._recalculate_assignments_locked(cameras)
            if not self.assignments:
                return cameras
            return [
                camera
                for camera in cameras
                if self.assignments.get(str(camera["camera_uuid"])) == self.local_device_id
            ]

    def describe_state(self) -> dict[str, Any]:
        if not self.config.cluster.enabled:
            return {"enabled": False}
        with self._lock:
            return {
                "enabled": True,
                "site_id": self.config.cluster.site_id,
                "leader_device_id": self.current_leader_id,
                "local_device_id": self.local_device_id,
                "online_device_ids": [peer["device_id"] for peer in self._online_nodes_locked()],
                "assignments": dict(self.assignments),
            }

    def build_heartbeat_cluster_payload(self) -> dict[str, Any]:
        if not self.config.cluster.enabled:
            return {"enabled": False}

        with self._lock:
            local_score = calculate_leader_score(self.local_status, self.config.cluster) if self.local_status else None
            assigned_camera_uuids = [
                camera_uuid
                for camera_uuid, device_id in sorted(self.assignments.items())
                if device_id == self.local_device_id
            ]
            online_device_ids = [peer["device_id"] for peer in self._online_nodes_locked()]
            leader_device_id = self.current_leader_id
            return {
                "enabled": True,
                "site_id": self.config.cluster.site_id,
                "leader_device_id": leader_device_id,
                "role": "leader" if leader_device_id == self.local_device_id else "follower",
                "score": local_score,
                "assigned_camera_uuids": assigned_camera_uuids,
                "online_device_ids": online_device_ids,
            }

    def _broadcast_loop(self) -> None:
        while not self._stop_event.wait(max(1, self.config.cluster.broadcast_interval_seconds)):
            message = self._build_hello_message()
            if not message:
                continue
            self._send_udp_broadcast(message)

    def _listen_loop(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("", self.config.cluster.discovery_port))
            sock.settimeout(1.0)
            while not self._stop_event.is_set():
                try:
                    data, addr = sock.recvfrom(65535)
                except socket.timeout:
                    continue
                except OSError:
                    break
                self._handle_udp_message(data, addr)
        except OSError as exc:
            self.logger.warning("cluster listener failed: %s", exc)
        finally:
            try:
                sock.close()
            except OSError:
                pass

    def _build_hello_message(self) -> dict[str, Any] | None:
        with self._lock:
            if not self.local_status:
                return None
            score = calculate_leader_score(self.local_status, self.config.cluster)
            message = {
                "type": "raspi-cluster-hello",
                "site_id": self.config.cluster.site_id,
                "device_id": self.local_device_id,
                "leader_device_id": self.current_leader_id,
                "score": score,
                "status": dict(self.local_status),
                "sent_at": time.time(),
            }
            return message

    def _send_udp_broadcast(self, message: dict[str, Any]) -> None:
        payload = json.dumps(message, ensure_ascii=False).encode("utf-8")
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.sendto(payload, ("255.255.255.255", self.config.cluster.discovery_port))
        except OSError as exc:
            self.logger.warning("cluster broadcast failed: %s", exc)
        finally:
            try:
                sock.close()
            except OSError:
                pass

    def _handle_udp_message(self, data: bytes, addr: tuple[str, int]) -> None:
        try:
            message = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return

        if message.get("type") != "raspi-cluster-hello":
            return
        if message.get("site_id") != self.config.cluster.site_id:
            return

        device_id = coerce_int(message.get("device_id"))
        if device_id is None or device_id == self.local_device_id:
            return

        status = message.get("status")
        if not isinstance(status, dict):
            return

        with self._lock:
            first_seen = device_id not in self.peers
            self.peers[device_id] = {
                "device_id": device_id,
                "lan_ip": status.get("lan_ip") or addr[0],
                "score": safe_float(message.get("score")),
                "status": status,
                "last_seen": time.time(),
                "leader_device_id": coerce_int(message.get("leader_device_id")),
            }
            if first_seen and self.events:
                self.events.record(
                    "peer_seen",
                    peer_device_id=device_id,
                    peer_lan_ip=status.get("lan_ip") or addr[0],
                    peer_score=safe_float(message.get("score")),
                )
            self._recalculate_assignments_locked()

    def _online_nodes_locked(self) -> list[dict[str, Any]]:
        now = time.time()
        timeout = max(3, self.config.cluster.peer_timeout_seconds)
        nodes: list[dict[str, Any]] = []

        if self.local_status:
            nodes.append(
                {
                    "device_id": self.local_device_id,
                    "score": calculate_leader_score(self.local_status, self.config.cluster),
                    "status": self.local_status,
                    "last_seen": now,
                    "leader_device_id": self.current_leader_id,
                }
            )

        stale_ids: list[int] = []
        for device_id, peer in self.peers.items():
            if now - float(peer.get("last_seen", 0.0)) <= timeout:
                nodes.append(peer)
            else:
                stale_ids.append(device_id)
        for device_id in stale_ids:
            peer = self.peers.pop(device_id, None)
            if self.events:
                self.events.record(
                    "peer_timeout",
                    peer_device_id=device_id,
                    peer_lan_ip=(peer or {}).get("lan_ip"),
                    seconds_since_last_seen=round(now - float((peer or {}).get("last_seen", 0.0)), 3),
                )

        return nodes

    def _recalculate_assignments_locked(self, cameras: list[dict[str, Any]] | None = None) -> None:
        previous_leader_id = self.current_leader_id
        previous_assignments = dict(self.assignments)
        nodes = self._online_nodes_locked()
        if not nodes:
            self.current_leader_id = self.local_device_id
            self.assignments = {}
            self._record_cluster_state_changes_locked(
                previous_leader_id=previous_leader_id,
                previous_assignments=previous_assignments,
                nodes=nodes,
            )
            return

        self.current_leader_id = self._choose_leader_locked(nodes)
        camera_items = cameras if cameras is not None else collect_cameras(self.config, self.config_path)
        self.assignments = assign_cameras_to_nodes(camera_items, nodes)
        self._record_cluster_state_changes_locked(
            previous_leader_id=previous_leader_id,
            previous_assignments=previous_assignments,
            nodes=nodes,
        )

    def _record_cluster_state_changes_locked(
        self,
        *,
        previous_leader_id: int | None,
        previous_assignments: dict[str, int],
        nodes: list[dict[str, Any]],
    ) -> None:
        if not self.events:
            return

        if previous_leader_id != self.current_leader_id:
            leader_node = next(
                (node for node in nodes if int(node["device_id"]) == self.current_leader_id),
                None,
            )
            self.events.record(
                "leader_changed",
                previous_leader_device_id=previous_leader_id,
                leader_device_id=self.current_leader_id,
                leader_score=safe_float((leader_node or {}).get("score")) if leader_node else None,
                online_device_ids=[int(node["device_id"]) for node in nodes],
            )

        if previous_assignments != self.assignments:
            changed_camera_uuids = sorted(
                camera_uuid
                for camera_uuid in set(previous_assignments) | set(self.assignments)
                if previous_assignments.get(camera_uuid) != self.assignments.get(camera_uuid)
            )
            self.events.record(
                "assignment_changed",
                changed_camera_uuids=changed_camera_uuids,
                assigned_camera_count=len(self.assignments),
                local_assigned_camera_uuids=[
                    camera_uuid
                    for camera_uuid, device_id in sorted(self.assignments.items())
                    if device_id == self.local_device_id
                ],
                assignments=dict(self.assignments),
            )

    def _choose_leader_locked(self, nodes: list[dict[str, Any]]) -> int:
        eligible_nodes = [
            node
            for node in nodes
            if is_leader_eligible(node.get("status", {}), self.config.cluster)
        ]
        if not eligible_nodes:
            eligible_nodes = nodes

        best_node = max(
            eligible_nodes,
            key=lambda node: (safe_float(node.get("score")), -int(node["device_id"])),
        )
        best_id = int(best_node["device_id"])
        leader_claims = {
            leader_id
            for leader_id in (coerce_int(node.get("leader_device_id")) for node in nodes)
            if leader_id is not None
        }
        if len(leader_claims) > 1:
            self._leader_candidate_id = None
            self._leader_candidate_count = 0
            return best_id

        if self.current_leader_id is None:
            return best_id

        current_node = next(
            (node for node in eligible_nodes if int(node["device_id"]) == self.current_leader_id),
            None,
        )
        if current_node is None or not is_leader_eligible(current_node.get("status", {}), self.config.cluster):
            self._leader_candidate_id = None
            self._leader_candidate_count = 0
            return best_id

        current_score = safe_float(current_node.get("score"))
        best_score = safe_float(best_node.get("score"))
        if best_id == self.current_leader_id:
            self._leader_candidate_id = None
            self._leader_candidate_count = 0
            return self.current_leader_id

        if best_score - current_score < self.config.cluster.leader_switch_margin:
            self._leader_candidate_id = None
            self._leader_candidate_count = 0
            return self.current_leader_id

        if self._leader_candidate_id == best_id:
            self._leader_candidate_count += 1
        else:
            self._leader_candidate_id = best_id
            self._leader_candidate_count = 1

        if self._leader_candidate_count >= max(1, self.config.cluster.leader_switch_confirmations):
            self._leader_candidate_id = None
            self._leader_candidate_count = 0
            return best_id

        return self.current_leader_id


def calculate_leader_score(status: dict[str, Any], cluster: ClusterConfig) -> float:
    cpu_usage = clamp_percent(safe_float(status.get("cpu_usage")))
    cpu_temp = safe_float(status.get("cpu_temp"), default=55.0)
    memory_used_percent = calculate_percent(status.get("memory_used"), status.get("memory_total"), default=50.0)
    disk_used_percent = calculate_percent(status.get("disk_used"), status.get("disk_total"), default=50.0)
    active_camera_count = safe_float(status.get("active_camera_count"), default=0.0)
    uptime_seconds = max(0.0, safe_float(status.get("uptime_seconds"), default=0.0))
    uptime_bonus = min(10.0, uptime_seconds / 86400.0 * 10.0)
    temp_headroom = max(0.0, cluster.max_cpu_temp - cpu_temp)

    score = (
        (100.0 - cpu_usage) * 0.30
        + (100.0 - memory_used_percent) * 0.25
        + (100.0 - disk_used_percent) * 0.15
        + temp_headroom * 0.20
        - active_camera_count * 5.0
        + uptime_bonus
    )
    return round(score, 2)


def is_leader_eligible(status: dict[str, Any], cluster: ClusterConfig) -> bool:
    cpu_usage = clamp_percent(safe_float(status.get("cpu_usage")))
    cpu_temp = safe_float(status.get("cpu_temp"), default=55.0)
    memory_used_percent = calculate_percent(status.get("memory_used"), status.get("memory_total"), default=50.0)
    disk_used_percent = calculate_percent(status.get("disk_used"), status.get("disk_total"), default=50.0)

    if cpu_usage > 100.0 - cluster.min_cpu_headroom:
        return False
    if cpu_temp > cluster.max_cpu_temp:
        return False
    if memory_used_percent > cluster.max_memory_used_percent:
        return False
    if disk_used_percent > cluster.max_disk_used_percent:
        return False
    return True


def assign_cameras_to_nodes(cameras: list[dict[str, Any]], nodes: list[dict[str, Any]]) -> dict[str, int]:
    if not cameras or not nodes:
        return {}

    node_ids = {int(node["device_id"]) for node in nodes}
    node_loads = {
        int(node["device_id"]): int(safe_float(node.get("status", {}).get("active_camera_count"), default=0.0))
        for node in nodes
    }
    node_scores = {
        int(node["device_id"]): safe_float(node.get("score"))
        for node in nodes
    }

    assignments: dict[str, int] = {}
    for camera in cameras:
        if not camera.get("is_enabled", True):
            continue
        camera_uuid = str(camera["camera_uuid"])
        preferred_device_id = coerce_int(camera.get("preferred_device_id"))

        if preferred_device_id in node_ids:
            chosen_id = preferred_device_id
        else:
            chosen_id = min(
                node_ids,
                key=lambda device_id: (
                    node_loads.get(device_id, 0),
                    -node_scores.get(device_id, 0.0),
                    device_id,
                ),
            )

        assignments[camera_uuid] = chosen_id
        node_loads[chosen_id] = node_loads.get(chosen_id, 0) + 1

    return assignments


def safe_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def clamp_percent(value: float) -> float:
    return max(0.0, min(100.0, value))


def calculate_percent(used: Any, total: Any, default: float = 0.0) -> float:
    used_value = safe_float(used, default=-1.0)
    total_value = safe_float(total, default=0.0)
    if used_value < 0.0 or total_value <= 0.0:
        return default
    return clamp_percent(used_value * 100.0 / total_value)


def collect_tunnels(config: AgentConfig, config_path: Path) -> list[dict[str, Any]]:
    manual_tunnels = [normalize_tunnel(item) for item in config.tunnels.manual_tunnels]
    if not config.tunnels.enabled:
        return manual_tunnels

    frpc_path = config.tunnels.frpc_config_path
    if not frpc_path:
        return manual_tunnels

    resolved = (config_path.parent / frpc_path).resolve()
    if not resolved.exists():
        logging.getLogger("raspi_agent").warning("frpc config not found: %s", resolved)
        return manual_tunnels

    frpc = parse_frpc_config(resolved)
    frpc_tunnels = build_tunnels_from_frpc(
        frpc,
        fallback_host=urlparse(config.server.base_url).hostname,
    )
    if frpc_tunnels:
        return frpc_tunnels
    return manual_tunnels


def sync_camera_forwarding_config(
    config: AgentConfig,
    config_path: Path,
    active_cameras: list[dict[str, Any]],
) -> dict[str, Any]:
    forwarding = config.camera_forwarding
    if not forwarding.enabled:
        return {"enabled": False, "changed": False, "count": 0}

    base_path = (config_path.parent / forwarding.frpc_base_config_path).resolve()
    generated_path = (config_path.parent / forwarding.generated_config_path).resolve()
    logger = logging.getLogger("raspi_agent")

    if not base_path.exists():
        logger.warning("camera forwarding base frpc config not found: %s", base_path)
        return {"enabled": True, "changed": False, "count": 0, "error": "base frpc config not found"}

    base_config = parse_frpc_config(base_path)
    camera_proxies = build_camera_forwarding_proxies(config, active_cameras)
    hls_proxy = build_hls_forwarding_proxy(config)
    if hls_proxy:
        camera_proxies.append(hls_proxy)
    content = render_camera_frpc_config(base_config, camera_proxies)
    old_content = generated_path.read_text(encoding="utf-8") if generated_path.exists() else None
    changed = old_content != content

    if changed:
        generated_path.parent.mkdir(parents=True, exist_ok=True)
        generated_path.write_text(content, encoding="utf-8")
        if forwarding.auto_restart and forwarding.restart_command:
            restart_camera_forwarding_service(forwarding.restart_command)

    return {
        "enabled": True,
        "changed": changed,
        "count": len(camera_proxies),
        "config_path": str(generated_path),
        "public_urls": [proxy["public_url"] for proxy in camera_proxies if proxy.get("public_url")],
    }


def build_camera_forwarding_proxies(config: AgentConfig, cameras: list[dict[str, Any]]) -> list[dict[str, Any]]:
    forwarding = config.camera_forwarding
    base_frpc_path = Path(forwarding.frpc_base_config_path)
    public_host = forwarding.public_host
    proxies: list[dict[str, Any]] = []

    for camera in cameras:
        stream_forward = camera.get("stream_forward") or {}
        if not isinstance(stream_forward, dict) or not stream_forward.get("enabled", False):
            continue

        remote_port = coerce_int(stream_forward.get("remote_port"))
        if remote_port is None:
            logging.getLogger("raspi_agent").warning(
                "camera forwarding enabled but remote_port is missing: %s",
                camera.get("camera_uuid"),
            )
            continue

        local_ip = str(stream_forward.get("local_ip") or camera.get("ip") or "").strip()
        if not local_ip:
            logging.getLogger("raspi_agent").warning(
                "camera forwarding enabled but camera ip is missing: %s",
                camera.get("camera_uuid"),
            )
            continue

        local_port = coerce_int(stream_forward.get("local_port")) or coerce_int(camera.get("rtsp_port"))
        if local_port is None:
            local_port = forwarding.local_rtsp_port

        proxy_name = sanitize_frp_name(f"cam-{camera['camera_uuid']}-rtsp")
        public_url = None
        if public_host:
            public_url = build_camera_public_rtsp_url(public_host, remote_port, camera)

        proxies.append(
            {
                "name": proxy_name,
                "type": "tcp",
                "local_ip": local_ip,
                "local_port": local_port,
                "remote_port": remote_port,
                "public_url": public_url,
                "base_config": str(base_frpc_path),
            }
        )

    return proxies


def build_hls_forwarding_proxy(config: AgentConfig) -> dict[str, Any] | None:
    if not config.hls.enabled:
        return None

    remote_port = coerce_int(config.hls.frp_remote_port)
    if remote_port is None:
        return None

    local_host = str(config.hls.http_host or "").strip()
    if not local_host or local_host in {"0.0.0.0", "::"}:
        local_host = "127.0.0.1"

    public_url = None
    if config.camera_forwarding.public_host:
        public_host = config.camera_forwarding.public_host.strip()
        if public_host:
            public_url = f"http://{public_host}:{remote_port}"

    base_name = sanitize_frp_name(config.hls.frp_proxy_name or "raspi-hls")
    return {
        "name": sanitize_frp_name(f"{base_name}-{remote_port}"),
        "type": "tcp",
        "local_ip": local_host,
        "local_port": int(config.hls.http_port),
        "remote_port": remote_port,
        "public_url": public_url,
        "base_config": str(Path(config.camera_forwarding.frpc_base_config_path)),
    }


def render_camera_frpc_config(base_config: dict[str, Any], proxies: list[dict[str, Any]]) -> str:
    lines: list[str] = [
        "# Auto-generated by raspi_agent.py. Do not edit manually.",
        "# This file contains camera RTSP/HLS forwarding proxies.",
    ]

    for key, value in base_config.items():
        if key == "proxies":
            continue
        lines.append(format_toml_value(key, value))

    lines.append("")
    if not proxies:
        lines.append("# No camera forwarding proxies are assigned to this Raspberry Pi.")

    for proxy in proxies:
        lines.extend(
            [
                "[[proxies]]",
                format_toml_value("name", proxy["name"]),
                format_toml_value("type", proxy["type"]),
                format_toml_value("localIP", proxy["local_ip"]),
                format_toml_value("localPort", proxy["local_port"]),
                format_toml_value("remotePort", proxy["remote_port"]),
                "",
            ]
        )

    return "\n".join(lines).rstrip() + "\n"


def format_toml_value(key: str, value: Any) -> str:
    if isinstance(value, bool):
        return f"{key} = {'true' if value else 'false'}"
    if isinstance(value, int | float):
        return f"{key} = {value}"
    escaped = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return f'{key} = "{escaped}"'


def sanitize_frp_name(value: str) -> str:
    return "".join(ch if ch.isalnum() or ch in {"-", "_"} else "-" for ch in value)


def sanitize_camera_stream_id(value: str) -> str:
    sanitized = "".join(ch if ch.isalnum() or ch in {"-", "_"} else "-" for ch in value.strip())
    return sanitized or "camera"


def cleanup_hls_artifacts(camera_dir: Path) -> None:
    for ext in ("*.m3u8", "*.ts"):
        for file_path in camera_dir.glob(ext):
            try:
                file_path.unlink(missing_ok=True)
            except OSError:
                logging.getLogger("raspi_agent").warning("failed to cleanup stale hls artifact: %s", file_path)


def resolve_hls_base_url(public_base_url: str | None, lan_ip: str | None, port: int) -> str | None:
    if public_base_url:
        text = public_base_url.strip().rstrip("/")
        if not text:
            return None
        if "://" not in text:
            text = f"http://{text}"
        parsed = urlparse(text)
        if parsed.scheme and parsed.netloc:
            return text
        return None

    if not lan_ip:
        return None
    return f"http://{lan_ip}:{port}"


def build_camera_public_rtsp_url(public_host: str, remote_port: int, camera: dict[str, Any]) -> str:
    username = quote(str(camera.get("username", "")), safe="")
    password = quote(str(camera.get("password", "")), safe="")
    channel = int(camera.get("channel", 1))
    subtype = int(camera.get("subtype", 0))
    credentials = f"{username}:{password}@" if username or password else ""
    return (
        f"rtsp://{credentials}{public_host}:{remote_port}"
        f"/cam/realmonitor?channel={channel}&subtype={subtype}"
    )


def restart_camera_forwarding_service(command: str) -> None:
    try:
        subprocess.run(
            command.split(),
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except Exception as exc:
        logging.getLogger("raspi_agent").warning("camera forwarding restart failed: %s", exc)


def collect_cameras(config: AgentConfig, config_path: Path) -> list[dict[str, Any]]:
    if not config.cameras.enabled or not config.cameras.config_path:
        return []

    resolved = (config_path.parent / config.cameras.config_path).resolve()
    if not resolved.exists():
        logging.getLogger("raspi_agent").warning("camera config not found: %s", resolved)
        return []

    try:
        raw = json.loads(resolved.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        logging.getLogger("raspi_agent").exception("failed to read camera config: %s", resolved)
        return []

    if isinstance(raw, dict):
        camera_items = raw.get("cameras", [])
    elif isinstance(raw, list):
        camera_items = raw
    else:
        logging.getLogger("raspi_agent").warning("unsupported camera config format: %s", resolved)
        return []

    cameras: list[dict[str, Any]] = []
    for item in camera_items:
        try:
            cameras.append(normalize_camera(item))
        except Exception:
            logging.getLogger("raspi_agent").exception("invalid camera item in %s: %s", resolved, item)
    return cameras


def camera_to_sync_payload(
    camera: dict[str, Any],
    *,
    rtsp_url: str | None = None,
    hls_url: str | None = None,
    stream_forward_url: str | None = None,
) -> dict[str, Any]:
    payload_rtsp_url = rtsp_url
    if payload_rtsp_url is None:
        configured_rtsp_url = camera.get("rtsp_url")
        payload_rtsp_url = configured_rtsp_url.strip() if isinstance(configured_rtsp_url, str) else configured_rtsp_url

    payload_hls_url = hls_url
    if payload_hls_url is None:
        configured_hls_url = camera.get("hls_url")
        payload_hls_url = configured_hls_url.strip() if isinstance(configured_hls_url, str) else configured_hls_url

    payload_stream_forward_url = stream_forward_url
    if payload_stream_forward_url is None:
        configured_stream_forward_url = camera.get("stream_forward_url")
        payload_stream_forward_url = (
            configured_stream_forward_url.strip()
            if isinstance(configured_stream_forward_url, str)
            else configured_stream_forward_url
        )

    return {
        "name": camera["name"],
        "camera_uuid": camera["camera_uuid"],
        "rtsp_url": payload_rtsp_url,
        "hls_url": payload_hls_url,
        "stream_forward_url": payload_stream_forward_url,
        "is_enabled": camera.get("is_enabled", True),
        "remark": camera.get("remark"),
    }


def normalize_tunnel(tunnel: dict[str, Any]) -> dict[str, Any]:
    normalized = {
        "type": str(tunnel.get("type", "frp")),
        "name": str(tunnel["name"]),
        "local_port": int(tunnel["local_port"]) if tunnel.get("local_port") is not None else None,
        "remote_host": tunnel.get("remote_host"),
        "remote_port": int(tunnel["remote_port"]) if tunnel.get("remote_port") is not None else None,
        "public_url": tunnel.get("public_url"),
        "status": tunnel.get("status", "configured"),
    }
    return normalized


def normalize_camera(camera: dict[str, Any]) -> dict[str, Any]:
    name = str(camera["name"]).strip()
    camera_uuid = str(camera["camera_uuid"]).strip()
    if not name or not camera_uuid:
        raise ValueError("camera name and camera_uuid are required")

    manufacturer = str(camera.get("manufacturer", "dahua")).strip().lower()
    ip = str(camera["ip"]).strip()
    username = str(camera["username"]).strip()
    password = str(camera["password"]).strip()
    channel = int(camera.get("channel", 1))
    subtype = int(camera.get("subtype", 0))
    rtsp_port = int(camera.get("rtsp_port", 554))
    enabled = bool(camera.get("enabled", True))
    snapshot_enabled = bool(camera.get("snapshot_enabled", True))

    rtsp_url = camera.get("rtsp_url")
    if isinstance(rtsp_url, str):
        rtsp_url = rtsp_url.strip() or None
    if not rtsp_url:
        rtsp_url = build_rtsp_url(
            manufacturer=manufacturer,
            ip=ip,
            username=username,
            password=password,
            channel=channel,
            subtype=subtype,
            rtsp_port=rtsp_port,
        )

    hls_url = camera.get("hls_url")
    if isinstance(hls_url, str):
        hls_url = hls_url.strip() or None

    stream_forward_url = camera.get("stream_forward_url")
    if isinstance(stream_forward_url, str):
        stream_forward_url = stream_forward_url.strip() or None
    stream_forward = camera.get("stream_forward")
    if not isinstance(stream_forward, dict):
        stream_forward = {}

    remark = camera.get("remark")
    if isinstance(remark, str):
        remark = remark.strip() or None

    snapshot_info = camera.get("snapshot_info")
    if isinstance(snapshot_info, str):
        snapshot_info = snapshot_info.strip() or None

    return {
        "name": name,
        "camera_uuid": camera_uuid,
        "ip": ip,
        "username": username,
        "password": password,
        "channel": channel,
        "subtype": subtype,
        "rtsp_port": rtsp_port,
        "rtsp_url": rtsp_url,
        "hls_url": hls_url,
        "stream_forward_url": stream_forward_url,
        "stream_forward": stream_forward,
        "is_enabled": enabled,
        "remark": remark,
        "snapshot_enabled": snapshot_enabled,
        "snapshot_info": snapshot_info,
        "preferred_device_id": coerce_int(camera.get("preferred_device_id")),
    }


def build_rtsp_url(
    *,
    manufacturer: str,
    ip: str,
    username: str,
    password: str,
    channel: int,
    subtype: int,
    rtsp_port: int,
) -> str:
    if manufacturer != "dahua":
        raise ValueError(f"unsupported camera manufacturer: {manufacturer}")

    quoted_username = quote(username, safe="")
    quoted_password = quote(password, safe="")
    return (
        f"rtsp://{quoted_username}:{quoted_password}@{ip}:{rtsp_port}"
        f"/cam/realmonitor?channel={channel}&subtype={subtype}"
    )


def capture_snapshot_with_ffmpeg(
    *,
    rtsp_url: str,
    output_path: Path,
    ffmpeg_path: str,
    timeout_seconds: int,
    rtsp_transport: str,
) -> None:
    command = [ffmpeg_path, "-hide_banner", "-loglevel", "error"]
    if rtsp_url.startswith("rtsp://") and rtsp_transport:
        command.extend(["-rtsp_transport", rtsp_transport])
    command.extend(["-y", "-i", rtsp_url, "-frames:v", "1", "-q:v", "2", str(output_path)])

    try:
        subprocess.run(
            command,
            check=True,
            timeout=timeout_seconds,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as exc:
        raise AgentError(f"ffmpeg not found: {ffmpeg_path}") from exc
    except subprocess.TimeoutExpired as exc:
        raise AgentError(f"ffmpeg capture timed out for {rtsp_url}") from exc
    except subprocess.CalledProcessError as exc:
        message = exc.stderr.strip() or exc.stdout.strip() or "unknown ffmpeg error"
        raise AgentError(f"ffmpeg capture failed for {rtsp_url}: {message}") from exc

    if not output_path.exists() or output_path.stat().st_size <= 0:
        raise AgentError(f"ffmpeg did not produce a snapshot file for {rtsp_url}")


def read_environment_sensor(config: SensorConfig) -> dict[str, float | None]:
    if not config.enabled:
        return {"temperature": None, "humidity": None}

    if config.type.lower() != "sht4x":
        logging.getLogger("raspi_agent").warning("unsupported sensor type: %s", config.type)
        return {"temperature": None, "humidity": None}

    try:
        import board
        import adafruit_sht4x

        i2c = board.I2C()
        sensor = adafruit_sht4x.SHT4x(i2c)
        if config.high_precision:
            sensor.mode = adafruit_sht4x.Mode.NOHEAT_HIGHPRECISION
        temperature, humidity = sensor.measurements
        return {
            "temperature": round(float(temperature), 2),
            "humidity": round(float(humidity), 2),
        }
    except Exception as exc:
        logging.getLogger("raspi_agent").warning("environment sensor read failed: %s", exc)
        return {"temperature": None, "humidity": None}


def parse_frpc_config(path: Path) -> dict[str, Any]:
    root: dict[str, Any] = {"proxies": []}
    current_proxy: dict[str, Any] | None = None

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line == "[[proxies]]":
            current_proxy = {}
            root["proxies"].append(current_proxy)
            continue
        if "=" not in line:
            continue

        key, raw_value = line.split("=", 1)
        key = key.strip()
        value = parse_simple_toml_value(raw_value.strip())
        target = current_proxy if current_proxy is not None else root
        target[key] = value

    return root


def parse_simple_toml_value(raw_value: str) -> Any:
    value = raw_value.split(" #", 1)[0].strip()
    if value.startswith('"') and value.endswith('"'):
        return value[1:-1]
    if value.startswith("'") and value.endswith("'"):
        return value[1:-1]
    if value.lower() in {"true", "false"}:
        return value.lower() == "true"
    try:
        return int(value)
    except ValueError:
        pass
    try:
        return float(value)
    except ValueError:
        return value


def build_tunnels_from_frpc(frpc: dict[str, Any], fallback_host: str | None) -> list[dict[str, Any]]:
    server_addr = str(frpc.get("serverAddr") or fallback_host or "")
    tunnels: list[dict[str, Any]] = []

    for proxy in frpc.get("proxies", []):
        proxy_name = proxy.get("name")
        proxy_type = str(proxy.get("type", "tcp"))
        local_port = coerce_int(proxy.get("localPort"))
        remote_port = coerce_int(proxy.get("remotePort"))
        local_ip = proxy.get("localIP") or proxy.get("localIp") or "127.0.0.1"
        status = "online" if is_local_port_open(str(local_ip), local_port) else "configured"

        if not proxy_name:
            continue

        tunnels.append(
            {
                "type": "frp",
                "name": str(proxy_name),
                "local_port": local_port,
                "remote_host": server_addr or None,
                "remote_port": remote_port,
                "public_url": build_public_url(server_addr, proxy_type, remote_port),
                "status": status,
            }
        )

    return tunnels


def coerce_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def build_public_url(remote_host: str, proxy_type: str, remote_port: int | None) -> str | None:
    if not remote_host or remote_port is None:
        return None
    if proxy_type in {"tcp", "udp"}:
        return f"{proxy_type}://{remote_host}:{remote_port}"
    if proxy_type in {"http", "https"}:
        return f"{proxy_type}://{remote_host}:{remote_port}"
    return f"{remote_host}:{remote_port}"


def is_local_port_open(host: str, port: int | None) -> bool:
    if port is None:
        return False
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


def parse_args() -> argparse.Namespace:
    default_config = Path(__file__).resolve().with_name(DEFAULT_CONFIG_NAME)
    parser = argparse.ArgumentParser(description="Raspberry Pi heartbeat and tunnel agent")
    parser.add_argument("--config", default=str(default_config), help="Path to the agent config JSON file")
    parser.add_argument("--once", action="store_true", help="Run heartbeat and tunnel reporting once")
    parser.add_argument("--mark-event", help="Append a single experiment event and exit, for example failure_injected")
    parser.add_argument("--mark-label", help="Optional label for --mark-event, for example trial-01-stop-pi2")
    parser.add_argument("--print-payload", action="store_true", help="Print request payloads before sending")
    return parser.parse_args()


def configure_logging(level_name: str) -> None:
    level = getattr(logging, level_name.upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )


def main() -> int:
    args = parse_args()
    config_path = Path(args.config).expanduser().resolve()
    config = AgentConfig.load(config_path)
    configure_logging(config.logging.level)
    agent = RaspiAgent(config=config, config_path=config_path)

    if args.mark_event:
        agent.events.record(args.mark_event, label=args.mark_label)
        logging.getLogger("raspi_agent").info("experiment event marked: %s", args.mark_event)
        return 0

    if args.once:
        result = agent.run_once(print_payload=args.print_payload)
        logging.getLogger("raspi_agent").info("run once result: %s", json.dumps(result, ensure_ascii=False))
        return 0

    agent.run_forever(print_payload=args.print_payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
